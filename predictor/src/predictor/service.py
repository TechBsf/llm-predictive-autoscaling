"""Toutes les 15 s : lit la charge dans Prometheus, prédit la charge à +90 s, l'expose
pour KEDA. Si ça échoue, la série est supprimée (pas de vieille valeur) et KEDA passe en
fallback."""

from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
from prometheus_client import CollectorRegistry, Counter, Gauge, start_http_server

from predictor.features import LOAD_QUERY, N_HISTORY, STEP_S, WINDOW_S, feature_vector
from predictor.model import LoadedModel, load_model

log = logging.getLogger("predictor")


@dataclass(frozen=True)
class Settings:
    prometheus_url: str
    models_dir: Path
    model_version: str
    port: int = 8000
    interval_s: float = STEP_S

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            prometheus_url=os.environ.get(
                "PROMETHEUS_URL", "http://kps-prometheus.monitoring.svc:9090"
            ),
            models_dir=Path(os.environ.get("MODELS_DIR", "/app/models")),
            model_version=os.environ["MODEL_VERSION"],
            port=int(os.environ.get("PORT", "8000")),
        )


class PredictorMetrics:
    def __init__(self, registry: CollectorRegistry, model: LoadedModel):
        self.predicted = Gauge(
            "llm_predicted_inflight",
            "Charge prévue (requêtes en cours) à l'horizon du modèle",
            ["model_version", "horizon_s"],
            registry=registry,
        )
        self.load_now = Gauge(
            "llm_predictor_load_now", "Charge actuelle lue par le predictor", registry=registry
        )
        self.runs = Counter(
            "llm_predictor_runs", "Cycles de prévision", ["status"], registry=registry
        )
        self.last_success = Gauge(
            "llm_predictor_last_success_timestamp_seconds",
            "Instant de la dernière prévision réussie",
            registry=registry,
        )
        info = Gauge(
            "llm_predictor_info",
            "Modèle servi par le predictor",
            ["model_version", "model_type", "horizon_s"],
            registry=registry,
        )
        info.labels(model.version, model.model_type, str(model.horizon_s)).set(1)
        self._labels = (model.version, str(model.horizon_s))

    def success(self, load_now: float, prediction: float) -> None:
        self.predicted.labels(*self._labels).set(prediction)
        self.load_now.set(load_now)
        self.last_success.set(time.time())
        self.runs.labels("ok").inc()

    def failure(self, reason: str) -> None:
        self.predicted.clear()  # KEDA passe en fallback
        self.runs.labels(reason).inc()


def fetch_history(client: httpx.Client, now: float) -> tuple[float, list[float]]:
    end = math.floor(now / STEP_S) * STEP_S
    r = client.get(
        "/api/v1/query_range",
        params={"query": LOAD_QUERY, "start": end - WINDOW_S, "end": end, "step": STEP_S},
    )
    r.raise_for_status()
    result = r.json()["data"]["result"]
    if not result:
        raise LookupError("aucune donnée de charge")
    points = {float(t): float(v) for t, v in result[0]["values"]}
    grid = [end - WINDOW_S + i * STEP_S for i in range(N_HISTORY)]
    if any(t not in points for t in grid):
        raise LookupError("historique incomplet")
    return end, [points[t] for t in grid]


def predict_once(
    client: httpx.Client,
    model: LoadedModel,
    metrics: PredictorMetrics,
    now: float | None = None,
) -> None:
    try:
        t, history = fetch_history(client, time.time() if now is None else now)
    except LookupError as exc:
        log.warning("prévision impossible : %s", exc)
        metrics.failure("no_data")
        return
    except httpx.HTTPError as exc:
        log.warning("Prometheus injoignable : %s", exc)
        metrics.failure("prometheus_error")
        return
    x = feature_vector(history, t, model.period_s)
    prediction = model.predict(x)
    metrics.success(history[-1], prediction)
    log.info("charge=%.2f prévue(+%ss)=%.2f", history[-1], model.horizon_s, prediction)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # une ligne par requête sinon
    settings = Settings.from_env()
    # crash au démarrage si la version n'existe pas (comme les prompts de la gateway)
    model = load_model(settings.models_dir, settings.model_version)
    registry = CollectorRegistry()
    metrics = PredictorMetrics(registry, model)
    start_http_server(settings.port, registry=registry)
    log.info("modèle %s (%s, horizon %ss)", model.version, model.model_type, model.horizon_s)
    with httpx.Client(base_url=settings.prometheus_url, timeout=10.0) as client:
        while True:
            started = time.monotonic()
            predict_once(client, model, metrics)
            time.sleep(max(0.0, settings.interval_s - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
