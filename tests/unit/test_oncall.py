import httpx
import pytest

import oncall

RUNBOOK = """# Runbooks

## LLMQueueBacklog

Des requêtes attendent.

## LLMServerUnavailable

Aucun réplica prêt.
"""


def test_runbook_section_stops_at_next_title():
    assert oncall.runbook_section("LLMQueueBacklog", RUNBOOK) == "Des requêtes attendent."
    assert oncall.runbook_section("LLMServerUnavailable", RUNBOOK) == "Aucun réplica prêt."
    assert "pas de runbook" in oncall.runbook_section("Inconnue", RUNBOOK)


def test_every_alert_has_a_runbook():
    text = oncall.RUNBOOKS.read_text(encoding="utf-8")
    rules = (oncall.RUNBOOKS.parents[1] / "monitoring/prometheus/llm-rules.yaml").read_text(
        encoding="utf-8"
    )
    alerts = [line.split(":")[1].strip() for line in rules.splitlines() if "- alert:" in line]
    assert alerts
    for alert in alerts:
        assert "pas de runbook" not in oncall.runbook_section(alert, text), alert


def fake_prometheus(monkeypatch, handler):
    def get(url, **kw):
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return c.get(url, **kw)

    monkeypatch.setattr(oncall.httpx, "get", get)


def test_firing_alerts_keeps_only_llm_firing(monkeypatch):
    alerts = [
        {"state": "firing", "labels": {"alertname": "LLMQueueBacklog"}},
        {"state": "pending", "labels": {"alertname": "LLMLatencyP95High"}},
        {"state": "firing", "labels": {"alertname": "Watchdog"}},
    ]
    fake_prometheus(monkeypatch, lambda req: httpx.Response(200, json={"data": {"alerts": alerts}}))
    assert oncall.firing_alerts("http://prom") == ["LLMQueueBacklog"]


def test_read_metrics_handles_missing_series(monkeypatch):
    def handler(req):
        if "replicas_available" in str(req.url):
            return httpx.Response(200, json={"data": {"result": [{"value": [0, "2"]}]}})
        return httpx.Response(200, json={"data": {"result": []}})

    fake_prometheus(monkeypatch, handler)
    m = oncall.read_metrics("http://prom")
    assert m["réplicas prêts"] == "2.00"
    assert m["requêtes en cours"] == "pas de donnée"


@pytest.mark.parametrize("key", [None, "test-key"])
def test_ask_llm_sends_prompt_and_optional_key(monkeypatch, key):
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = req.content.decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": " piste "}}]})

    def post(url, **kw):
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            return c.post(url, **kw)

    monkeypatch.setattr(oncall.httpx, "post", post)
    assert oncall.ask_llm("http://llm", "contexte", key) == "piste"
    assert "contexte" in seen["body"]
    assert seen["auth"] == (f"Bearer {key}" if key else None)
