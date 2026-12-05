"""Exporte la série de charge depuis Prometheus vers un CSV (time,value) pour l'entraînement.

    python predictor/collect.py --prometheus http://localhost:9090 \\
        --start 2026-12-05T13:00:00Z --end 2026-12-05T14:00:00Z --out predictor/data/train-1.csv

Grille régulière de pas STEP_S ; un point absent est écrit `nan` (train.py ignore les
fenêtres qui le touchent au lieu de le combler).
"""

from __future__ import annotations

import argparse
import math
from datetime import datetime
from pathlib import Path

import httpx

from predictor.features import LOAD_QUERY, STEP_S


def to_unix(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def collect(prometheus: str, start: float, end: float) -> list[tuple[float, float]]:
    start = math.ceil(start / STEP_S) * STEP_S
    end = math.floor(end / STEP_S) * STEP_S
    r = httpx.get(
        f"{prometheus}/api/v1/query_range",
        params={"query": LOAD_QUERY, "start": start, "end": end, "step": STEP_S},
        timeout=30,
    )
    r.raise_for_status()
    result = r.json()["data"]["result"]
    points = {float(t): float(v) for t, v in result[0]["values"]} if result else {}
    n = int((end - start) // STEP_S) + 1
    return [(start + i * STEP_S, points.get(start + i * STEP_S, math.nan)) for i in range(n)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--start", required=True, help="ISO 8601 (UTC) ou temps Unix")
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    rows = collect(args.prometheus, to_unix(args.start), to_unix(args.end))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write("time,value\n")
        f.writelines(f"{int(t)},{v:.4f}\n" for t, v in rows)
    missing = sum(1 for _, v in rows if math.isnan(v))
    print(f"{len(rows)} points ({missing} manquants) -> {out}")


if __name__ == "__main__":
    main()
