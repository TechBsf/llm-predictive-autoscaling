"""Évalue la combinaison servie (modèle + version de prompt) à travers la gateway.

Usage :
    python eval/run_eval.py --url http://localhost:8000 [--min-pass-rate 0.8]

- température 0 et graine fixe : résultats reproductibles pour un même modèle et un même prompt ;
- résultat détaillé en JSON dans eval/results/raw/ (ignoré par Git) ;
- une ligne de synthèse ajoutée à eval/results/history.csv (versionné) ;
- avec --thresholds : code de sortie 1 si le total OU une catégorie passe sous son seuil
  (porte de qualité en CI).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml

from checks import run_checks

ROOT = Path(__file__).resolve().parent


def load_dataset(path: Path) -> list[dict]:
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    ids = [i["id"] for i in items]
    if len(ids) != len(set(ids)):
        raise ValueError("identifiants de questions en double")
    return items


def ask(client: httpx.Client, prompt: str, max_tokens: int) -> tuple[str, float]:
    start = time.perf_counter()
    r = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "seed": 42,
            "max_tokens": max_tokens,
        },
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"] or "", time.perf_counter() - start


def evaluate(url: str, dataset: Path, max_tokens: int) -> dict:
    items = load_dataset(dataset)
    with httpx.Client(base_url=url, timeout=300) as client:
        version = client.get("/version").raise_for_status().json()
        results = []
        for item in items:
            answer, latency = ask(client, item["prompt"], item.get("max_tokens", max_tokens))
            checks = run_checks(answer, item["checks"])
            passed = all(c["ok"] for c in checks)
            results.append(
                {
                    **item,
                    "answer": answer,
                    "latency_s": round(latency, 3),
                    "passed": passed,
                    "check_results": checks,
                }
            )
            mark = "OK " if passed else "KO "
            print(f"{mark} {item['id']:<12} {latency:5.1f}s  {answer[:70]!r}", flush=True)

    by_cat: dict[str, list[bool]] = defaultdict(list)
    for r in results:
        by_cat[r["category"]].append(r["passed"])
    latencies = [r["latency_s"] for r in results]
    passed = sum(r["passed"] for r in results)
    return {
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "model": version["model"],
        "prompt_version": version["prompt_version"],
        "dataset_sha256": hashlib.sha256(dataset.read_bytes()).hexdigest()[:12],
        "n": len(results),
        "passed": passed,
        "pass_rate": round(passed / len(results), 3),
        "by_category": {c: f"{sum(v)}/{len(v)}" for c, v in sorted(by_cat.items())},
        "latency_p50_s": round(statistics.median(latencies), 2),
        "latency_max_s": round(max(latencies), 2),
        "results": results,
    }


def save(report: dict, output_dir: Path, history: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = report["timestamp"].replace(":", "").replace("-", "")
    out = output_dir / f"{stamp}__{report['model']}__{report['prompt_version']}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    new_file = not history.exists()
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(
                [
                    "timestamp",
                    "model",
                    "prompt_version",
                    "dataset_sha256",
                    "n",
                    "passed",
                    "pass_rate",
                    "latency_p50_s",
                    "by_category",
                ]
            )
        w.writerow(
            [
                report["timestamp"],
                report["model"],
                report["prompt_version"],
                report["dataset_sha256"],
                report["n"],
                report["passed"],
                report["pass_rate"],
                report["latency_p50_s"],
                json.dumps(report["by_category"], ensure_ascii=False),
            ]
        )
    return out


def gate_failures(report: dict, thresholds: dict) -> list[str]:
    """Porte de qualité : seuil global ET seuil par catégorie.

    Un score global identique peut cacher une régression dans une catégorie
    (constaté : prompt v2 gagne en format mais perd en calcul)."""
    failures = []
    min_total = thresholds.get("min_pass_rate", 0.0)
    if report["pass_rate"] < min_total:
        failures.append(f"total {report['pass_rate']:.0%} < {min_total:.0%}")
    for category, min_rate in (thresholds.get("categories") or {}).items():
        passed, total = (int(x) for x in report["by_category"].get(category, "0/0").split("/"))
        rate = passed / total if total else 0.0
        if rate < min_rate:
            failures.append(f"{category} {passed}/{total} ({rate:.0%}) < {min_rate:.0%}")
    return failures


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--dataset", type=Path, default=ROOT / "dataset.jsonl")
    p.add_argument("--max-tokens", type=int, default=96)
    p.add_argument(
        "--thresholds", type=Path, default=None, help="seuils (ex. eval/thresholds.yaml)"
    )
    p.add_argument("--output-dir", type=Path, default=ROOT / "results" / "raw")
    p.add_argument("--history", type=Path, default=ROOT / "results" / "history.csv")
    args = p.parse_args(argv)

    report = evaluate(args.url, args.dataset, args.max_tokens)
    out = save(report, args.output_dir, args.history)
    print(
        f"\nmodèle={report['model']}  prompt={report['prompt_version']}  "
        f"réussite={report['passed']}/{report['n']} ({report['pass_rate']:.0%})  "
        f"latence p50={report['latency_p50_s']} s"
    )
    for cat, score in report["by_category"].items():
        print(f"  {cat:<12} {score}")
    print(f"détail : {out}")
    if args.thresholds:
        thresholds = yaml.safe_load(args.thresholds.read_text(encoding="utf-8"))
        failures = gate_failures(report, thresholds)
        if failures:
            print("ÉCHEC de la porte de qualité :", *failures, sep="\n  ", file=sys.stderr)
            return 1
        print("porte de qualité : OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
