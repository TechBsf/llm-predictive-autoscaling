"""Entraîne le modèle de prévision de charge (même démarche que le projet 1).

    python predictor/train.py --data predictor/data/train-1.csv --version load-h90-v1

Split chronologique, baseline = persistance (ce que fait le réactif), candidats linéaire et
XGBoost, porte de promotion : il faut battre la persistance d'au moins 10 % de MAE.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from predictor.features import FEATURES, STEP_S, build_dataset

VAL_FRACTION = 0.25
MIN_GAIN_VS_PERSISTENCE = 0.10
XGB_MIN_GAIN = 0.01
SLOTS_PER_REPLICA = 2  # = LLAMA_ARG_N_PARALLEL = cible KEDA
SEED = 42


def read_series(path: Path) -> tuple[list[float], list[float]]:
    times, values = [], []
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            times.append(float(row["time"]))
            values.append(float(row["value"]))
    for a, b in zip(times, times[1:], strict=False):
        if b - a != STEP_S:
            raise ValueError(f"{path} : grille irrégulière ({a} -> {b})")
    return times, values


def replicas(load: np.ndarray) -> np.ndarray:
    return np.maximum(1, np.ceil(load / SLOTS_PER_REPLICA - 1e-9))


def evaluate(y: np.ndarray, pred: np.ndarray) -> dict[str, float]:
    pred = np.maximum(pred, 0.0)
    need, got = replicas(y), replicas(pred)
    return {
        "mae": float(np.mean(np.abs(pred - y))),
        "rmse": float(np.sqrt(np.mean((pred - y) ** 2))),
        # % du temps où la prévision aurait donné trop peu de réplicas
        "under_provision_rate": float(np.mean(got < need)),
        "over_provision_replicas": float(np.mean(np.maximum(got - need, 0))),
    }


def fit_linear(x: np.ndarray, y: np.ndarray):
    from sklearn.linear_model import LinearRegression

    return LinearRegression().fit(x, y)


def fit_xgb(x: np.ndarray, y: np.ndarray):
    from xgboost import XGBRegressor

    model = XGBRegressor(
        n_estimators=300,
        max_depth=3,
        learning_rate=0.05,
        subsample=0.8,
        random_state=SEED,
        n_jobs=1,
    )
    return model.fit(x, y)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data", nargs="+", required=True, help="CSV time,value (ordre chronologique)")
    ap.add_argument("--version", required=True)
    ap.add_argument("--horizon", type=int, default=90, help="secondes")
    ap.add_argument("--period", type=float, default=900, help="période du profil (s)")
    ap.add_argument("--models-dir", default="predictor/models")
    args = ap.parse_args()

    xs: list[list[float]] = []
    ys: list[float] = []
    files = sorted(Path(p) for p in args.data)
    for path in files:  # une fenêtre ne traverse jamais deux fichiers
        times, values = read_series(path)
        x, y, _ = build_dataset(times, values, args.horizon, args.period)
        xs += x
        ys += y
    x_all, y_all = np.asarray(xs), np.asarray(ys)
    n_val = int(len(y_all) * VAL_FRACTION)
    if n_val < 20:
        print(f"trop peu d'exemples ({len(y_all)})", file=sys.stderr)
        return 1
    x_tr, y_tr, x_va, y_va = x_all[:-n_val], y_all[:-n_val], x_all[-n_val:], y_all[-n_val:]

    i_now = FEATURES.index("load_now")
    linear = fit_linear(x_tr, y_tr)
    xgb = fit_xgb(x_tr, y_tr)
    metrics = {
        "persistence": evaluate(y_va, x_va[:, i_now]),
        "linear": evaluate(y_va, linear.predict(x_va)),
        "xgboost": evaluate(y_va, xgb.predict(x_va)),
    }
    xgb_gain = 1 - metrics["xgboost"]["mae"] / metrics["linear"]["mae"]
    chosen = "xgboost" if xgb_gain >= XGB_MIN_GAIN else "linear"
    gain = 1 - metrics[chosen]["mae"] / metrics["persistence"]["mae"]
    gate = {
        "candidate": chosen,
        "xgboost_gain_vs_linear": round(xgb_gain, 4),
        "gain_vs_persistence": round(gain, 4),
        "minimum_gain_vs_persistence": MIN_GAIN_VS_PERSISTENCE,
        "approved": gain >= MIN_GAIN_VS_PERSISTENCE,
    }

    print(f"exemples : {len(y_tr)} entraînement, {len(y_va)} validation (horizon {args.horizon}s)")
    for name, m in metrics.items():
        print(
            f"  {name:12s} MAE={m['mae']:.3f} RMSE={m['rmse']:.3f} "
            f"sous-provisionnement={m['under_provision_rate']:.1%} "
            f"réplicas en trop={m['over_provision_replicas']:.2f}"
        )
    print(f"retenu : {chosen} (gain XGBoost vs linéaire {xgb_gain:+.1%})")
    print(f"gain vs persistance : {gain:+.1%} (minimum {MIN_GAIN_VS_PERSISTENCE:.0%})")
    if not gate["approved"]:
        print("porte de promotion : ÉCHEC, aucun modèle écrit", file=sys.stderr)
        return 1

    out = Path(args.models_dir) / args.version
    if out.exists():
        print(f"{out} existe déjà : une version est immuable", file=sys.stderr)
        return 1
    out.mkdir(parents=True)
    meta = {
        "version": args.version,
        "model_type": chosen,
        "features": FEATURES,
        "target": "charge moyenne sur 1 min (requêtes en cours) à t + horizon",
        "horizon_s": args.horizon,
        "period_s": args.period,
        "step_s": STEP_S,
        "slots_per_replica": SLOTS_PER_REPLICA,
        "data": [{"file": p.name, "sha256": sha256(p)} for p in files],
        "n_examples": {"train": len(y_tr), "validation": len(y_va)},
        "split": "chronologique, validation = derniers 25 %",
        "validation_metrics": metrics,
        "gate": gate,
        "refit_on_all_data": True,
        "trained_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "seed": SEED,
    }
    if chosen == "linear":
        final = fit_linear(x_all, y_all)
        meta["coef"] = [float(c) for c in final.coef_]
        meta["intercept"] = float(final.intercept_)
    else:
        final = fit_xgb(x_all, y_all)
        final.get_booster().feature_names = FEATURES
        final.get_booster().save_model(str(out / "model.xgb.json"))
    (out / "metadata.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"porte de promotion : OK -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
