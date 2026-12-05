"""Assistant d'astreinte : alerte + runbook + métriques, puis une piste de diagnostic du LLM.

python scripts/oncall.py                       # alertes LLM en cours (firing)
python scripts/oncall.py --alert LLMQueueBacklog   # pour tester sans alerte réelle
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import httpx

RUNBOOKS = Path(__file__).resolve().parents[1] / "docs" / "runbooks.md"

# Ce que je regarde en premier pendant une alerte (règles de monitoring/prometheus).
METRICS = {
    "réplicas prêts": "llm:replicas_available",
    "réplicas voulus par le HPA": "llm:hpa_desired_replicas",
    "requêtes en cours": "llm:gateway_inflight:sum",
    "requêtes en attente d'un slot": "llm:requests_deferred:sum",
    "latence p95 (s)": "llm:request_duration_seconds:p95_5m",
    "CPU utilisé / limite": "llm:cpu_usage:ratio",
}

SYSTEM = (
    "Tu aides une personne d'astreinte sur un service LLM dans Kubernetes. "
    "À partir de l'alerte, des métriques et du runbook, donne en 5 lignes maximum : "
    "la cause la plus probable, puis les vérifications à faire dans l'ordre. "
    "Ne propose que des actions présentes dans le runbook. Réponds en français."
)


def firing_alerts(prometheus: str) -> list[str]:
    r = httpx.get(f"{prometheus}/api/v1/alerts", timeout=10)
    r.raise_for_status()
    alerts = r.json()["data"]["alerts"]
    names = {
        a["labels"]["alertname"]
        for a in alerts
        if a["state"] == "firing" and a["labels"]["alertname"].startswith("LLM")
    }
    return sorted(names)


def runbook_section(alert: str, text: str) -> str:
    # une section = du titre "## <alerte>" jusqu'au titre suivant
    m = re.search(rf"^## {re.escape(alert)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else "(pas de runbook pour cette alerte)"


def read_metrics(prometheus: str) -> dict[str, str]:
    values = {}
    for label, query in METRICS.items():
        try:
            r = httpx.get(f"{prometheus}/api/v1/query", params={"query": query}, timeout=10)
            r.raise_for_status()
            result = r.json()["data"]["result"]
            values[label] = f"{float(result[0]['value'][1]):.2f}" if result else "pas de donnée"
        except httpx.HTTPError:
            values[label] = "Prometheus injoignable"
    return values


def build_prompt(alert: str, metrics: dict[str, str], runbook: str) -> str:
    lines = [f"Alerte : {alert}", "", "Métriques actuelles :"]
    lines += [f"- {k} : {v}" for k, v in metrics.items()]
    lines += ["", "Runbook :", runbook]
    return "\n".join(lines)


def ask_llm(url: str, prompt: str, api_key: str | None) -> str:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    body = {
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 250,
    }
    r = httpx.post(f"{url}/v1/chat/completions", json=body, headers=headers, timeout=120)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--llm", default="http://localhost:8000", help="API compatible OpenAI")
    ap.add_argument("--alert", help="nom d'alerte à analyser (sinon : alertes en cours)")
    args = ap.parse_args()

    alerts = [args.alert] if args.alert else firing_alerts(args.prometheus)
    if not alerts:
        print("aucune alerte LLM en cours")
        return 0
    runbooks = RUNBOOKS.read_text(encoding="utf-8")
    metrics = read_metrics(args.prometheus)
    for alert in alerts:
        prompt = build_prompt(alert, metrics, runbook_section(alert, runbooks))
        print("=" * 70)
        print(prompt)
        print("\n--- Piste du LLM (à vérifier, le modèle peut se tromper) ---")
        try:
            print(ask_llm(args.llm, prompt, os.environ.get("LLM_API_KEY")))
        except httpx.HTTPError as e:
            # le contexte ci-dessus reste utile même sans le LLM
            print(f"LLM indisponible ({e.__class__.__name__}), suivre le runbook.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
