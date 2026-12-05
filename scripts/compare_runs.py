"""Résume un run d'autoscaling (requêtes du générateur + réplicas lus dans Prometheus).

    python scripts/compare_runs.py --run loadtest/results/raw/reactive-1 --mode reactive \\
        --prometheus http://localhost:9090 --summary loadtest/results/summary-autoscaling.csv

Mesures, identiques pour chaque mode :
- latence de bout en bout p50 / p95, et p95 des requêtes lancées pendant une montée du profil ;
- part des requêtes au-delà du SLO (20 s, seuil de l'alerte LLMLatencyP95High) ;
- coût : réplicas-secondes (pods existants, prêts ou non : un pod qui démarre se paie) ;
- temps en sous-capacité : réplicas prêts < réplicas nécessaires (ceil(utilisateurs / 2),
  plafonné au maximum autorisé).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

import httpx

from loadgen import DAY_KNOTS

SLO_S = 20.0
SLOTS_PER_REPLICA = 2
STEP_S = 15


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def pct(values: list[float], q: float) -> float:
    if not values:
        return math.nan
    s = sorted(values)
    return s[int(q * (len(s) - 1))]


def rising(unix_t: float, period_s: float) -> bool:
    """Le profil de base monte-t-il à cet instant ? (phase dans un segment croissant)"""
    phase = (unix_t % period_s) / period_s
    for (x0, y0), (x1, y1) in zip(DAY_KNOTS, DAY_KNOTS[1:], strict=False):
        if x0 <= phase < x1:
            return y1 > y0
    return False


def prom_range(prometheus: str, query: str, start: float, end: float) -> dict[float, float]:
    # même grille de 15 s que le planning de charge, sinon les instants ne correspondent pas
    start = math.floor(start / STEP_S) * STEP_S
    r = httpx.get(
        f"{prometheus}/api/v1/query_range",
        params={"query": query, "start": start, "end": end, "step": STEP_S},
        timeout=30,
    )
    r.raise_for_status()
    result = r.json()["data"]["result"]
    return {float(t): float(v) for t, v in result[0]["values"]} if result else {}


def summarize(run: Path, mode: str, prometheus: str, period_s: float, max_replicas: int) -> dict:
    requests = read_csv(run.with_suffix(".csv"))
    schedule = read_csv(run.with_suffix(".schedule.csv"))
    start, end = float(schedule[0]["time"]), float(schedule[-1]["time"])
    ok = [r for r in requests if r["status"] == "ok"]
    dur = [float(r["duration_s"]) for r in ok]
    dur_rising = [float(r["duration_s"]) for r in ok if rising(float(r["start"]), period_s)]

    sel = '{namespace="llm", deployment="llm-server"}'
    existing = prom_range(prometheus, f"max(kube_deployment_status_replicas{sel})", start, end)
    ready_q = f"max(kube_deployment_status_replicas_available{sel})"
    ready = prom_range(prometheus, ready_q, start, end)
    users_at = {}
    for row in schedule:  # utilisateurs demandés, ramenés sur la grille de Prometheus
        users_at[math.floor(float(row["time"]) / STEP_S) * STEP_S] = int(row["users"])
    grid = sorted(t for t in ready if t in users_at)
    if len(grid) < 0.9 * len(users_at):
        raise RuntimeError(f"seulement {len(grid)}/{len(users_at)} instants comparables")
    need = {t: min(max_replicas, max(1, math.ceil(users_at[t] / SLOTS_PER_REPLICA))) for t in grid}
    under = [t for t in grid if ready[t] < need[t]]

    return {
        "mode": mode,
        "run": run.name,
        "requests": len(requests),
        "errors": len(requests) - len(ok),
        "p50_s": round(statistics.median(dur), 2) if dur else math.nan,
        "p95_s": round(pct(dur, 0.95), 2),
        "p95_rising_s": round(pct(dur_rising, 0.95), 2),
        "over_slo_pct": round(100 * sum(d > SLO_S for d in dur) / max(len(dur), 1), 1),
        "replica_seconds": round(sum(existing.values()) * STEP_S),
        "mean_replicas": round(statistics.mean(existing.values()), 2) if existing else math.nan,
        "under_capacity_pct": round(100 * len(under) / max(len(grid), 1), 1),
        "duration_s": round(end - start),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", required=True, help="chemin sans extension (.csv, .schedule.csv)")
    ap.add_argument("--mode", required=True)
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--period", type=float, default=900)
    ap.add_argument("--max-replicas", type=int, default=3)
    ap.add_argument("--summary", help="CSV de synthèse auquel ajouter une ligne")
    args = ap.parse_args()
    s = summarize(Path(args.run), args.mode, args.prometheus, args.period, args.max_replicas)
    print(json.dumps(s, ensure_ascii=False, indent=2))
    if args.summary:
        path = Path(args.summary)
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(s))
            if new:
                w.writeheader()
            w.writerow(s)


if __name__ == "__main__":
    main()
