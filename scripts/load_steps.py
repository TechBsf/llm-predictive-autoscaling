"""Charge par paliers de concurrence, pour observer l'autoscaling (étape e).

Ce n'est pas le test de charge du projet (Locust, étape h) : un outil minimal pour
déclencher une montée puis une descente et savoir quand chaque requête a eu lieu.

    python scripts/load_steps.py --url http://localhost:8000 --steps 1:60,6:300,0:300

Chaque palier `utilisateurs:secondes` garde N utilisateurs qui enchaînent des requêtes
sans pause. Les prompts varient (sujet x consigne) pour ne pas mesurer seulement le cache
de prompt de llama.cpp. Sortie : un CSV par requête et un résumé par palier.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import random
import statistics
import time
from pathlib import Path

import httpx

TOPICS = [
    "les conteneurs",
    "le load balancing",
    "les bases de données relationnelles",
    "le cache HTTP",
    "les files de messages",
    "la supervision d'un service",
    "les certificats TLS",
    "le DNS",
    "les sauvegardes",
    "les tests unitaires",
    "l'autoscaling",
    "les quotas de ressources",
]
TASKS = [
    "Explique {t} en trois phrases.",
    "Donne deux avantages et un inconvénient de {t}.",
    "Comment expliquer {t} à un débutant ?",
    "Quelle erreur fréquente commet-on avec {t} ?",
    "Résume {t} en une phrase puis donne un exemple.",
]


def parse_steps(text: str) -> list[tuple[int, float]]:
    steps = []
    for part in text.split(","):
        users, seconds = part.split(":")
        steps.append((int(users), float(seconds)))
    return steps


async def user_loop(client, url, max_tokens, stop_at, step_idx, rows, rng):
    while time.time() < stop_at:
        prompt = rng.choice(TASKS).format(t=rng.choice(TOPICS))
        start = time.time()
        status, tokens = "ok", 0
        try:
            r = await client.post(
                f"{url}/v1/chat/completions",
                json={
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    "temperature": 0.7,
                },
            )
            if r.status_code == 200:
                tokens = r.json().get("usage", {}).get("completion_tokens", 0)
            else:
                status = f"http_{r.status_code}"
        except httpx.HTTPError as exc:
            status = type(exc).__name__
        rows.append(
            {
                "step": step_idx,
                "start": round(start, 3),
                "duration_s": round(time.time() - start, 3),
                "status": status,
                "completion_tokens": tokens,
            }
        )


async def run(url: str, steps, max_tokens: int, timeout: float, seed: int) -> list[dict]:
    rows: list[dict] = []
    rng = random.Random(seed)  # noqa: S311 - choix de prompts reproductible, pas de crypto
    limits = httpx.Limits(max_connections=256)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        for idx, (users, seconds) in enumerate(steps):
            t0 = time.strftime("%H:%M:%S")
            print(f"[{t0}] palier {idx} : {users} utilisateurs pendant {seconds:.0f} s", flush=True)
            stop_at = time.time() + seconds
            if users == 0:
                await asyncio.sleep(seconds)
                continue
            # Une requête commencée avant la fin du palier se termine (pas d'annulation).
            await asyncio.gather(
                *(user_loop(client, url, max_tokens, stop_at, idx, rows, rng) for _ in range(users))
            )
    return rows


def summarize(rows: list[dict], steps) -> None:
    for idx, (users, _) in enumerate(steps):
        sel = [r for r in rows if r["step"] == idx]
        if not sel:
            continue
        ok = sorted(r["duration_s"] for r in sel if r["status"] == "ok")
        p50 = statistics.median(ok) if ok else float("nan")
        p95 = ok[int(0.95 * (len(ok) - 1))] if ok else float("nan")
        print(
            f"palier {idx} ({users} u.) : {len(sel)} requêtes, {len(sel) - len(ok)} erreurs, "
            f"durée p50={p50:.1f} s p95={p95:.1f} s"
        )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--steps", default="1:60,6:300,0:300", help="utilisateurs:secondes,...")
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--output", default="loadtest/results/raw/steps.csv")
    ap.add_argument(
        "--print-csv", action="store_true", help="recopie le CSV sur la sortie (Job Kubernetes)"
    )
    args = ap.parse_args()

    steps = parse_steps(args.steps)
    rows = asyncio.run(run(args.url, steps, args.max_tokens, args.timeout, args.seed))
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["step", "start", "duration_s", "status", "completion_tokens"]
        )
        writer.writeheader()
        writer.writerows(rows)
    summarize(rows, steps)
    print(f"détail : {out}")
    if args.print_csv:
        print("--- CSV ---")
        print(out.read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    main()
