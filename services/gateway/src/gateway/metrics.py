"""Métriques Prometheus de la gateway : ce que l'utilisateur vit réellement.

Labels volontairement peu nombreux (modèle, version de prompt, statut) pour éviter
l'explosion de cardinalité.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

LABELS = ("model", "prompt_version")

# Buckets adaptés à un petit modèle sur CPU ; à revoir pour le GPU (étape k).
DURATION_BUCKETS = (0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, 90, 120, 180)
TTFT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 8, 10, 15, 20, 30, 60)
OUTPUT_TOKEN_BUCKETS = (1, 8, 16, 32, 64, 128, 256, 512, 1024)
TPS_BUCKETS = (1, 2, 3, 5, 8, 10, 15, 20, 30, 50, 75, 100, 150)


class GatewayMetrics:
    def __init__(self, registry: CollectorRegistry):
        self.requests = Counter(
            "llm_requests", "Requêtes traitées par statut", (*LABELS, "status"), registry=registry
        )
        self.duration = Histogram(
            "llm_request_duration_seconds",
            "Durée de bout en bout des requêtes réussies",
            LABELS,
            buckets=DURATION_BUCKETS,
            registry=registry,
        )
        self.ttft = Histogram(
            "llm_time_to_first_token_seconds",
            "Temps avant le premier token (file d'attente + traitement du prompt)",
            LABELS,
            buckets=TTFT_BUCKETS,
            registry=registry,
        )
        self.output_tokens = Histogram(
            "llm_output_tokens",
            "Longueur des réponses en tokens",
            LABELS,
            buckets=OUTPUT_TOKEN_BUCKETS,
            registry=registry,
        )
        self.tokens_per_second = Histogram(
            "llm_generation_tokens_per_second",
            "Vitesse de génération par requête, après le premier token",
            LABELS,
            buckets=TPS_BUCKETS,
            registry=registry,
        )
        self.inflight = Gauge(
            "llm_gateway_inflight_requests", "Requêtes en cours dans la gateway", registry=registry
        )

    def record(self, rec: RequestRecord, model: str, prompt_version: str, status: str) -> None:
        labels = {"model": model, "prompt_version": prompt_version}
        self.requests.labels(**labels, status=status).inc()
        if status != "ok":
            return
        end = rec.ended_at or time.perf_counter()
        self.duration.labels(**labels).observe(end - rec.started_at)
        if rec.first_token_at is not None:
            self.ttft.labels(**labels).observe(rec.first_token_at - rec.started_at)
            tokens = rec.output_tokens
            self.output_tokens.labels(**labels).observe(tokens)
            decode_time = end - rec.first_token_at
            if tokens > 1 and decode_time > 0:
                self.tokens_per_second.labels(**labels).observe((tokens - 1) / decode_time)


@dataclass
class RequestRecord:
    """Suivi d'une requête à partir des chunks SSE du backend (format OpenAI)."""

    started_at: float = field(default_factory=time.perf_counter)
    first_token_at: float | None = None
    ended_at: float | None = None
    content_chunks: int = 0
    parts: list[str] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict | None = None

    def observe_chunk(self, chunk: dict) -> None:
        for choice in chunk.get("choices") or []:
            content = (choice.get("delta") or {}).get("content")
            if content:
                if self.first_token_at is None:
                    self.first_token_at = time.perf_counter()
                self.content_chunks += 1
                self.parts.append(content)
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
        if chunk.get("usage"):
            self.usage = chunk["usage"]

    @property
    def content(self) -> str:
        return "".join(self.parts)

    @property
    def output_tokens(self) -> int:
        """Nombre exact si le backend renvoie usage, sinon nombre de chunks (≈ tokens)."""
        if self.usage and self.usage.get("completion_tokens") is not None:
            return int(self.usage["completion_tokens"])
        return self.content_chunks
