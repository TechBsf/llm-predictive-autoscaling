"""Smoke tests du conteneur llm-server (il doit tourner : `make run-llm`).

Ils vérifient que le service répond, pas la qualité des réponses :
la qualité est le rôle du jeu d'évaluation (étape d).
"""

import json
import os

import httpx
import pytest

BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:8080")
EXPECTED_MODEL_ID = os.environ.get("EXPECTED_MODEL_ID")

pytestmark = pytest.mark.smoke


@pytest.fixture(scope="module")
def client():
    with httpx.Client(base_url=BASE_URL, timeout=120) as c:
        yield c


def test_health_ready(client):
    r = client.get("/health")
    assert r.status_code == 200, r.text


def test_models_endpoint_exposes_model_version(client):
    r = client.get("/v1/models")
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["data"]]
    assert ids
    if EXPECTED_MODEL_ID:
        assert EXPECTED_MODEL_ID in ids


def test_chat_completion(client):
    r = client.post(
        "/v1/chat/completions",
        json={
            "messages": [
                {"role": "user", "content": "Quelle est la capitale de la France ? Un mot."}
            ],
            "temperature": 0,
            "max_tokens": 16,
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    content = body["choices"][0]["message"]["content"]
    assert "paris" in content.lower()
    assert 0 < body["usage"]["completion_tokens"] <= 16


def test_streaming_returns_sse_chunks(client):
    """Le streaming est nécessaire pour mesurer le temps avant le premier token."""
    chunks = []
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": "Compte de 1 à 5."}],
            "temperature": 0,
            "max_tokens": 24,
            "stream": True,
        },
    ) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: ") and line != "data: [DONE]":
                chunks.append(json.loads(line[len("data: ") :]))
    assert len(chunks) > 1


def test_prometheus_metrics_exposed(client):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "llamacpp:" in r.text
