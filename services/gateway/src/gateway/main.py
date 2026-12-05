"""Gateway compatible OpenAI devant le serveur LLM (llama.cpp en local, vLLM sur GKE).

- injecte le prompt système de la version active (PROMPT_VERSION) ;
- interroge toujours le backend en streaming pour mesurer le temps avant le premier token,
  même si le client demande une réponse complète ;
- expose les métriques de latence vues par l'utilisateur sur /metrics.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest

from .config import Settings
from .metrics import GatewayMetrics, RequestRecord
from .prompts import inject_system, load_prompt


class BackendError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    registry: CollectorRegistry | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    prompt = load_prompt(
        settings.prompts_dir, settings.prompt_version
    )  # échoue au démarrage si invalide
    registry = registry if registry is not None else CollectorRegistry()
    metrics = GatewayMetrics(registry)
    state: dict = {"model": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        timeout = httpx.Timeout(settings.request_timeout_s, connect=5.0)
        # Pas de keep-alive vers le backend : le Service Kubernetes répartit les CONNEXIONS,
        # pas les requêtes. Des connexions réutilisées resteraient collées aux anciens pods
        # et un réplica ajouté par l'autoscaler ne recevrait presque rien. Une connexion TCP
        # par requête coûte ~1 ms, une réponse LLM plusieurs secondes.
        limits = httpx.Limits(max_keepalive_connections=0)
        async with httpx.AsyncClient(
            base_url=settings.backend_url, timeout=timeout, transport=transport, limits=limits
        ) as client:
            app.state.client = client
            yield

    app = FastAPI(title="llm-gateway", lifespan=lifespan)

    async def model_id(client: httpx.AsyncClient) -> str:
        """Identifiant du modèle servi (alias du backend = version du registre), mis en cache."""
        if state["model"] is None:
            try:
                r = await client.get("/v1/models", timeout=5.0)
                r.raise_for_status()
                state["model"] = r.json()["data"][0]["id"]
            except (httpx.HTTPError, KeyError, IndexError, ValueError):
                return "unknown"
        return state["model"]

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request):
        try:
            r = await request.app.state.client.get("/health", timeout=3.0)
        except httpx.HTTPError:
            return JSONResponse({"status": "backend injoignable"}, status_code=503)
        if r.status_code != 200:
            return JSONResponse({"status": "backend pas prêt"}, status_code=503)
        return {"status": "ok"}

    @app.get("/metrics")
    async def prometheus_metrics():
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/version")
    async def version(request: Request):
        return {
            "model": await model_id(request.app.state.client),
            "prompt_version": prompt.version,
            "prompt_description": prompt.description,
        }

    @app.get("/v1/models")
    async def models(request: Request):
        r = await request.app.state.client.get("/v1/models")
        return JSONResponse(r.json(), status_code=r.status_code)

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "corps JSON invalide") from exc
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise HTTPException(400, "le champ messages doit être une liste non vide")

        client: httpx.AsyncClient = request.app.state.client
        model = await model_id(client)
        client_stream = bool(body.get("stream"))
        payload = {
            **body,
            "messages": inject_system(messages, prompt.system),
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        rec = RequestRecord()
        metrics.inflight.inc()
        try:
            upstream = await client.send(
                client.build_request("POST", "/v1/chat/completions", json=payload), stream=True
            )
        except httpx.TimeoutException as exc:
            _finish(rec, model, "timeout")
            raise HTTPException(504, "délai dépassé en attendant le backend") from exc
        except httpx.HTTPError as exc:
            _finish(rec, model, "backend_error")
            raise HTTPException(502, f"backend injoignable : {type(exc).__name__}") from exc

        if upstream.status_code != 200:
            detail = (await upstream.aread()).decode(errors="replace")[:500]
            await upstream.aclose()
            _finish(rec, model, "backend_error")
            raise HTTPException(502, f"erreur du backend ({upstream.status_code}) : {detail}")

        if client_stream:
            return StreamingResponse(
                _relay_sse(upstream, rec, model), media_type="text/event-stream"
            )

        status = "ok"
        try:
            async for _ in _chunks(upstream, rec):
                pass
        except httpx.TimeoutException as exc:
            status = "timeout"
            raise HTTPException(504, "délai dépassé pendant la génération") from exc
        except (httpx.HTTPError, BackendError) as exc:
            status = "backend_error"
            raise HTTPException(502, "flux du backend interrompu") from exc
        finally:
            await upstream.aclose()
            _finish(rec, model, status)

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": rec.content},
                    "finish_reason": rec.finish_reason,
                }
            ],
            "usage": rec.usage,
        }

    def _finish(rec: RequestRecord, model: str, status: str) -> None:
        rec.ended_at = time.perf_counter()
        metrics.record(rec, model, prompt.version, status)
        metrics.inflight.dec()

    async def _chunks(upstream: httpx.Response, rec: RequestRecord) -> AsyncIterator[dict]:
        async for line in upstream.aiter_lines():
            if not line.startswith("data: "):
                continue
            data = line[len("data: ") :].strip()
            if data == "[DONE]":
                return
            try:
                chunk = json.loads(data)
            except ValueError as exc:
                raise BackendError(502, f"chunk SSE invalide : {data[:100]}") from exc
            if "error" in chunk:
                raise BackendError(502, str(chunk["error"])[:300])
            rec.observe_chunk(chunk)
            yield chunk

    async def _relay_sse(upstream: httpx.Response, rec: RequestRecord, model: str):
        status = "cancelled"  # si le client se déconnecte, le générateur est fermé avant la fin
        try:
            async for chunk in _chunks(upstream, rec):
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
            status = "ok"
        except httpx.TimeoutException:
            status = "timeout"
        except (httpx.HTTPError, BackendError):
            status = "backend_error"
        finally:
            await upstream.aclose()
            _finish(rec, model, status)

    return app


def app() -> FastAPI:
    """Fabrique utilisée par uvicorn : `uvicorn gateway.main:app --factory`."""
    return create_app()
