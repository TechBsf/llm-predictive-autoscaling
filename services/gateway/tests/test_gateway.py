"""Tests de la gateway contre un faux backend (httpx.MockTransport) : pas de LLM nécessaire."""

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from gateway.config import Settings
from gateway.main import create_app
from gateway.prompts import inject_system, list_versions, load_prompt

PROMPTS_DIR = Path(__file__).resolve().parents[3] / "prompts"


def sse(*chunks: dict) -> bytes:
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return body.encode()


def fake_backend(seen: list, content_tokens=("Pa", "ris"), status=200, usage=True):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "fake-model-v1"}]})
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        seen.append(json.loads(request.content))
        if status != 200:
            return httpx.Response(status, text="boom")
        chunks = [
            {"choices": [{"delta": {"content": t}, "finish_reason": None}]} for t in content_tokens
        ]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        if usage:
            chunks.append({"choices": [], "usage": {"completion_tokens": len(content_tokens)}})
        return httpx.Response(
            200, content=sse(*chunks), headers={"content-type": "text/event-stream"}
        )

    return httpx.MockTransport(handler)


@pytest.fixture
def registry():
    return CollectorRegistry()


def make_client(transport, registry, version="v1"):
    settings = Settings(
        backend_url="http://backend", prompt_version=version, prompts_dir=str(PROMPTS_DIR)
    )
    return TestClient(create_app(settings, transport=transport, registry=registry))


def metric(registry, name, labels=None):
    return registry.get_sample_value(name, labels or {})


def test_all_prompt_versions_are_valid():
    versions = list_versions(PROMPTS_DIR)
    assert "v1" in versions
    for v in versions:
        assert load_prompt(PROMPTS_DIR, v).system


def test_unknown_prompt_version_fails_at_startup(registry):
    with pytest.raises(FileNotFoundError):
        make_client(fake_backend([]), registry, version="v999")


def test_inject_system_prepends_versioned_prompt():
    out = inject_system([{"role": "user", "content": "q"}], "SYS")
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[1]["content"] == "q"


def test_non_stream_request_is_streamed_upstream_and_aggregated(registry):
    seen = []
    with make_client(fake_backend(seen), registry) as c:
        r = c.post(
            "/v1/chat/completions", json={"messages": [{"role": "user", "content": "Capitale ?"}]}
        )
    assert r.status_code == 200
    body = r.json()
    assert body["choices"][0]["message"]["content"] == "Paris"
    assert body["model"] == "fake-model-v1"
    # Le backend a reçu une requête en streaming, avec le prompt système de v1 en tête.
    assert seen[0]["stream"] is True
    assert seen[0]["messages"][0]["role"] == "system"
    assert seen[0]["messages"][0]["content"] == load_prompt(PROMPTS_DIR, "v1").system


def test_metrics_recorded_for_successful_request(registry):
    with make_client(fake_backend([]), registry) as c:
        c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]})
    labels = {"model": "fake-model-v1", "prompt_version": "v1"}
    assert metric(registry, "llm_requests_total", {**labels, "status": "ok"}) == 1
    assert metric(registry, "llm_request_duration_seconds_count", labels) == 1
    assert metric(registry, "llm_time_to_first_token_seconds_count", labels) == 1
    assert metric(registry, "llm_output_tokens_sum", labels) == 2
    assert metric(registry, "llm_gateway_inflight_requests") == 0


def test_output_tokens_fallback_without_usage(registry):
    with make_client(fake_backend([], content_tokens=("a", "b", "c"), usage=False), registry) as c:
        c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]})
    assert (
        metric(
            registry, "llm_output_tokens_sum", {"model": "fake-model-v1", "prompt_version": "v1"}
        )
        == 3
    )


def test_streaming_request_relays_sse(registry):
    with make_client(fake_backend([]), registry) as c:
        r = c.post(
            "/v1/chat/completions",
            json={"messages": [{"role": "user", "content": "x"}], "stream": True},
        )
        lines = [ln for ln in r.text.splitlines() if ln.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"
    contents = [
        c["delta"].get("content")
        for ln in lines[:-1]
        for c in json.loads(ln[6:]).get("choices", [])
    ]
    assert "".join(x for x in contents if x) == "Paris"
    labels = {"model": "fake-model-v1", "prompt_version": "v1", "status": "ok"}
    assert metric(registry, "llm_requests_total", labels) == 1


def test_backend_error_returns_502_and_counts_error(registry):
    with make_client(fake_backend([], status=500), registry) as c:
        r = c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 502
    labels = {"model": "fake-model-v1", "prompt_version": "v1"}
    assert metric(registry, "llm_requests_total", {**labels, "status": "backend_error"}) == 1
    # Les erreurs ne polluent pas l'histogramme de latence (SLO sur les requêtes réussies).
    assert metric(registry, "llm_request_duration_seconds_count", labels) is None
    assert metric(registry, "llm_gateway_inflight_requests") == 0


def test_invalid_request_returns_400(registry):
    with make_client(fake_backend([]), registry) as c:
        r = c.post("/v1/chat/completions", json={"messages": []})
    assert r.status_code == 400


def test_version_endpoint(registry):
    with make_client(fake_backend([]), registry, version="v2") as c:
        r = c.get("/version")
    assert r.json()["model"] == "fake-model-v1"
    assert r.json()["prompt_version"] == "v2"


def test_readyz_follows_backend(registry):
    with make_client(fake_backend([]), registry) as c:
        assert c.get("/readyz").status_code == 200
        assert c.get("/healthz").status_code == 200
