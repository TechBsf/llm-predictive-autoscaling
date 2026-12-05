"""Générateur de charge pour tester l'autoscaling (étapes e et f).

    python scripts/loadgen.py --steps 1:60,6:300,0:300
    python scripts/loadgen.py --profile day --period 900 --duration 3600 --seed 1

Boucle fermée : chaque utilisateur actif enchaîne ses requêtes, donc requêtes en cours =
nombre d'utilisateurs. Le profil "day" dépend de l'heure (temps unix modulo la période) et
la graine fixe le bruit et les pics, pour pouvoir rejouer exactement la même charge.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import random
import statistics
import time
from collections.abc import Callable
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

# Une "journée" : (phase, utilisateurs) -> nuit, montée, pic, creux de midi, 2e pic, soir
DAY_KNOTS: list[tuple[float, float]] = [
    (0.00, 1.0),
    (0.15, 1.0),
    (0.30, 5.0),
    (0.45, 6.0),
    (0.55, 4.0),
    (0.70, 6.0),
    (0.85, 2.0),
    (1.00, 1.0),
]
TICK_S = 15  # le nombre d'utilisateurs change au plus toutes les 15 s


def parse_steps(text: str) -> list[tuple[int, float]]:
    steps = []
    for part in text.split(","):
        users, seconds = part.split(":")
        steps.append((int(users), float(seconds)))
    return steps


def interpolate(knots: list[tuple[float, float]], phase: float) -> float:
    for (x0, y0), (x1, y1) in zip(knots, knots[1:], strict=False):
        if x0 <= phase <= x1:
            return y0 + (y1 - y0) * (phase - x0) / (x1 - x0)
    return knots[-1][1]


def day_baseline(unix_t: float, period_s: float) -> float:
    return interpolate(DAY_KNOTS, (unix_t % period_s) / period_s)


def steps_schedule(steps: list[tuple[int, float]]) -> tuple[Callable[[float], int], float]:
    total = sum(s for _, s in steps)

    def users_at(elapsed: float, _unix_t: float) -> int:
        acc = 0.0
        for users, seconds in steps:
            acc += seconds
            if elapsed < acc:
                return users
        return 0

    return users_at, total


def day_schedule(
    period_s: float,
    duration_s: float,
    seed: int,
    noise_std: float,
    spikes_per_hour: float,
    spike_users: int,
    spike_s: float,
    max_users: int,
):
    rng = random.Random(seed)  # noqa: S311 - charge reproductible, pas de crypto
    n_ticks = int(duration_s // TICK_S) + 1
    noise = [rng.gauss(0.0, noise_std) for _ in range(n_ticks)]
    n_spikes = int(round(spikes_per_hour * duration_s / 3600))
    spikes = sorted(rng.uniform(0, max(duration_s - spike_s, 0)) for _ in range(n_spikes))

    def users_at(elapsed: float, unix_t: float) -> int:
        tick = min(int(elapsed // TICK_S), n_ticks - 1)
        tick_t = unix_t - (elapsed - tick * TICK_S)  # le profil est lu au début du tick
        users = day_baseline(tick_t, period_s) + noise[tick]
        if any(s <= elapsed < s + spike_s for s in spikes):
            users += spike_users
        return max(0, min(max_users, round(users)))

    return users_at, duration_s, spikes


async def worker(idx, state, client, url, max_tokens, rows, rng):
    while not state["done"]:
        if idx >= state["users"]:
            await asyncio.sleep(0.5)
            continue
        prompt = rng.choice(TASKS).format(t=rng.choice(TOPICS))
        start = time.time()
        users_at_start = state["users"]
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
                "start": round(start, 3),
                "duration_s": round(time.time() - start, 3),
                "status": status,
                "completion_tokens": tokens,
                "users": users_at_start,
            }
        )


async def run(url, users_at, duration_s, max_users, max_tokens, timeout, seed):
    rows: list[dict] = []
    schedule: list[tuple[float, int]] = []
    rng = random.Random(seed)  # noqa: S311 - choix de prompts reproductible, pas de crypto
    state = {"users": 0, "done": False}
    limits = httpx.Limits(max_connections=256)
    async with httpx.AsyncClient(timeout=timeout, limits=limits) as client:
        tasks = [
            asyncio.create_task(worker(i, state, client, url, max_tokens, rows, rng))
            for i in range(max_users)
        ]
        t0 = time.time()
        while (elapsed := time.time() - t0) < duration_s:
            users = users_at(elapsed, time.time())
            if users != state["users"]:
                print(f"[{time.strftime('%H:%M:%S')}] {users} utilisateurs", flush=True)
            state["users"] = users
            schedule.append((round(time.time(), 3), users))
            await asyncio.sleep(1.0)
        state["users"] = 0
        state["done"] = True
        # Les requêtes en cours se terminent (pas d'annulation).
        await asyncio.gather(*tasks)
    return rows, schedule


def summarize(rows: list[dict]) -> None:
    ok = sorted(r["duration_s"] for r in rows if r["status"] == "ok")
    if not ok:
        print(f"{len(rows)} requêtes, aucune réussie")
        return
    p95 = ok[int(0.95 * (len(ok) - 1))]
    print(
        f"{len(rows)} requêtes, {len(rows) - len(ok)} erreurs, "
        f"durée p50={statistics.median(ok):.1f} s p95={p95:.1f} s"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--profile", choices=["steps", "day"], default="steps")
    ap.add_argument("--steps", default="1:60,6:300,0:300", help="utilisateurs:secondes,...")
    ap.add_argument("--period", type=float, default=900, help="durée d'une journée simulée (s)")
    ap.add_argument("--duration", type=float, default=3600)
    ap.add_argument("--noise", type=float, default=0.4, help="écart-type du bruit (utilisateurs)")
    ap.add_argument("--spikes-per-hour", type=float, default=4)
    ap.add_argument("--spike-users", type=int, default=2)
    ap.add_argument("--spike-seconds", type=float, default=60)
    ap.add_argument("--max-users", type=int, default=8)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument(
        "--align",
        action="store_true",
        help="attend le début du prochain cycle : chaque mode comparé voit la même charge",
    )
    ap.add_argument("--output", default="loadtest/results/raw/requests.csv")
    ap.add_argument(
        "--print-csv", action="store_true", help="recopie les CSV sur la sortie (Job Kubernetes)"
    )
    args = ap.parse_args()

    if args.profile == "steps":
        steps = parse_steps(args.steps)
        users_at, duration = steps_schedule(steps)
        max_users = max(u for u, _ in steps)
    else:
        users_at, duration, spikes = day_schedule(
            args.period,
            args.duration,
            args.seed,
            args.noise,
            args.spikes_per_hour,
            args.spike_users,
            args.spike_seconds,
            args.max_users,
        )
        max_users = args.max_users
        print(f"pics aléatoires à t+{[round(s) for s in spikes]} s", flush=True)
        if args.align:
            wait = -time.time() % args.period
            print(f"attente de {wait:.0f} s (début du prochain cycle)", flush=True)
            time.sleep(wait)

    rows, schedule = asyncio.run(
        run(args.url, users_at, duration, max_users, args.max_tokens, args.timeout, args.seed)
    )
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["start", "duration_s", "status", "completion_tokens", "users"]
        )
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: r["start"]))
    sched_out = out.with_name(out.stem + ".schedule.csv")
    with sched_out.open("w", newline="", encoding="utf-8") as f:
        f.write("time,users\n")
        f.writelines(f"{t},{u}\n" for t, u in schedule)
    summarize(rows)
    print(f"détail : {out} et {sched_out}")
    if args.print_csv:
        print("--- CSV ---")
        print(out.read_text(encoding="utf-8"), end="")
        print("--- SCHEDULE ---")
        print(sched_out.read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    main()
