"""Variables du modèle. Utilisé à l'entraînement ET dans le service, pour éviter un
écart entre les deux (même idée que src/schema.py dans le projet 1)."""

from __future__ import annotations

import math
from collections.abc import Sequence

LOAD_QUERY = 'sum(avg_over_time(llm_gateway_inflight_requests{namespace="llm"}[1m]))'
STEP_S = 15
LAGS_S = (15, 30, 60, 120, 240)
WINDOW_S = 300  # historique nécessaire : 5 min
N_HISTORY = WINDOW_S // STEP_S + 1  # nombre d'échantillons à fournir (le dernier = maintenant)

FEATURES = [
    "load_now",
    *(f"lag_{lag}s" for lag in LAGS_S),
    "delta_60s",
    "delta_120s",
    "mean_300s",
    "max_300s",
    "phase_sin",
    "phase_cos",
]


def feature_vector(history: Sequence[float], t: float, period_s: float) -> list[float]:
    # history : valeurs toutes les 15 s, la dernière = maintenant (t)
    if len(history) < N_HISTORY:
        raise ValueError(f"historique trop court : {len(history)} < {N_HISTORY} échantillons")
    h = list(history[-N_HISTORY:])
    now = h[-1]
    lags = [h[-1 - lag // STEP_S] for lag in LAGS_S]
    phase = 2 * math.pi * ((t % period_s) / period_s)
    return [
        now,
        *lags,
        now - h[-1 - 60 // STEP_S],
        now - h[-1 - 120 // STEP_S],
        sum(h) / len(h),
        max(h),
        math.sin(phase),
        math.cos(phase),
    ]


def build_dataset(
    times: Sequence[float], values: Sequence[float], horizon_s: int, period_s: float
) -> tuple[list[list[float]], list[float], list[float]]:
    # cible = charge à t + horizon ; on saute les fenêtres avec un trou (NaN)
    if horizon_s % STEP_S:
        raise ValueError("l'horizon doit être un multiple de STEP_S")
    ahead = horizon_s // STEP_S
    xs, ys, ts = [], [], []
    for i in range(N_HISTORY - 1, len(values) - ahead):
        window = values[i - N_HISTORY + 1 : i + 1]
        target = values[i + ahead]
        if any(math.isnan(v) for v in window) or math.isnan(target):
            continue
        xs.append(feature_vector(window, times[i], period_s))
        ys.append(target)
        ts.append(times[i])
    return xs, ys, ts
