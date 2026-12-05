import json
import math
import random
import sys

import httpx
import pytest
from prometheus_client import CollectorRegistry

import train
from predictor.features import FEATURES, N_HISTORY, STEP_S, build_dataset, feature_vector
from predictor.model import Linear, load_model
from predictor.service import PredictorMetrics, fetch_history, predict_once

PERIOD = 900.0


def test_feature_vector_shape_and_values():
    history = [float(i) for i in range(N_HISTORY)]  # charge qui monte de 1 par pas
    x = feature_vector(history, t=0.0, period_s=PERIOD)
    assert len(x) == len(FEATURES)
    row = dict(zip(FEATURES, x, strict=True))
    now = history[-1]
    assert row["load_now"] == now
    assert row["lag_15s"] == now - 1
    assert row["lag_240s"] == now - 240 // STEP_S
    assert row["delta_60s"] == 60 // STEP_S
    assert row["max_300s"] == now
    assert row["phase_sin"] == pytest.approx(0.0)
    assert row["phase_cos"] == pytest.approx(1.0)


def test_feature_vector_phase_is_time_of_cycle():
    history = [1.0] * N_HISTORY
    a = feature_vector(history, t=PERIOD / 4, period_s=PERIOD)
    b = feature_vector(history, t=PERIOD / 4 + 3 * PERIOD, period_s=PERIOD)
    assert a == pytest.approx(b)  # même moment du cycle -> mêmes variables
    assert a[FEATURES.index("phase_sin")] == pytest.approx(1.0)


def test_feature_vector_rejects_short_history():
    with pytest.raises(ValueError):
        feature_vector([1.0] * (N_HISTORY - 1), 0.0, PERIOD)


def test_build_dataset_target_is_future_and_skips_gaps():
    n = 60
    times = [i * STEP_S for i in range(n)]
    values = [float(i) for i in range(n)]
    xs, ys, ts = build_dataset(times, values, horizon_s=90, period_s=PERIOD)
    assert ys[0] == values[N_HISTORY - 1 + 90 // STEP_S]
    assert ts[0] == times[N_HISTORY - 1]
    values[30] = math.nan
    xs2, _, ts2 = build_dataset(times, values, horizon_s=90, period_s=PERIOD)
    assert len(xs2) < len(xs)
    # aucune fenêtre ne contient le trou ni ne le prend pour cible
    for t in ts2:
        i = int(t // STEP_S)
        assert not (i - N_HISTORY + 1 <= 30 <= i) and i + 90 // STEP_S != 30


def write_model(tmp_path, version="v-test", **overrides):
    meta = {
        "version": version,
        "model_type": "linear",
        "features": FEATURES,
        "horizon_s": 90,
        "period_s": PERIOD,
        "coef": [0.0] * len(FEATURES),
        "intercept": 3.0,
    }
    meta.update(overrides)
    (tmp_path / version).mkdir()
    (tmp_path / version / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")


def test_load_linear_model_and_clip_negative(tmp_path):
    write_model(tmp_path)
    m = load_model(tmp_path, "v-test")
    assert m.model_type == "linear"
    assert m.predict([0.0] * len(FEATURES)) == 3.0
    neg = Linear((0.0,) * len(FEATURES), -5.0)
    assert neg.predict([0.0] * len(FEATURES)) == -5.0
    write_model(tmp_path, version="v-neg", intercept=-5.0)
    assert load_model(tmp_path, "v-neg").predict([0.0] * len(FEATURES)) == 0.0


def test_load_model_guards(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_model(tmp_path, "absent")
    write_model(tmp_path, version="v-bad", features=["autre"])
    with pytest.raises(ValueError, match="variables"):
        load_model(tmp_path, "v-bad")


def prometheus_transport(values_by_time):
    def handler(request: httpx.Request) -> httpx.Response:
        values = [[t, str(v)] for t, v in values_by_time.items()]
        result = [{"metric": {}, "values": values}] if values else []
        return httpx.Response(200, json={"status": "success", "data": {"result": result}})

    return httpx.MockTransport(handler)


def test_fetch_history_and_predict_once(tmp_path):
    now = 10_000.0
    end = now - now % STEP_S
    points = {end - 300 + i * STEP_S: 2.0 for i in range(N_HISTORY)}
    client = httpx.Client(base_url="http://prom", transport=prometheus_transport(points))
    t, hist = fetch_history(client, now)
    assert t == end and len(hist) == N_HISTORY

    write_model(tmp_path)
    model = load_model(tmp_path, "v-test")
    registry = CollectorRegistry()
    metrics = PredictorMetrics(registry, model)
    predict_once(client, model, metrics, now=now)
    labels = {"model_version": "v-test", "horizon_s": "90"}
    assert registry.get_sample_value("llm_predicted_inflight", labels) == 3.0

    # Historique incomplet : la série disparaît (KEDA passera en repli), pas de valeur périmée.
    del points[end]
    predict_once(client, model, metrics, now=now)
    assert registry.get_sample_value("llm_predicted_inflight", labels) is None
    assert registry.get_sample_value("llm_predictor_runs_total", {"status": "no_data"}) == 1


def write_series(path, values):
    with path.open("w", encoding="utf-8") as f:
        f.write("time,value\n")
        f.writelines(f"{i * STEP_S},{v:.4f}\n" for i, v in enumerate(values))


def periodic_load(n, seed):
    rng = random.Random(seed)
    return [
        3.5 + 2.5 * math.sin(2 * math.pi * (i * STEP_S) / PERIOD) + rng.gauss(0, 0.1)
        for i in range(n)
    ]


def test_train_promotes_on_predictable_load(tmp_path, monkeypatch, capsys):
    data = tmp_path / "train.csv"
    write_series(data, periodic_load(4 * int(PERIOD // STEP_S), seed=1))
    monkeypatch.setattr(
        sys,
        "argv",
        ["train", "--data", str(data), "--version", "v1", "--models-dir", str(tmp_path)],
    )
    assert train.main() == 0
    meta = json.loads((tmp_path / "v1" / "metadata.json").read_text(encoding="utf-8"))
    assert meta["gate"]["approved"] is True
    assert meta["features"] == FEATURES
    m = load_model(tmp_path, "v1")  # le modèle écrit se recharge côté service
    assert m.horizon_s == 90
    # Une version est immuable.
    assert train.main() == 1


def test_train_gate_rejects_unpredictable_load(tmp_path, monkeypatch):
    rng = random.Random(3)
    data = tmp_path / "noise.csv"
    write_series(data, [3.0 + rng.choice([-2.0, 2.0]) for _ in range(400)])
    monkeypatch.setattr(
        sys,
        "argv",
        ["train", "--data", str(data), "--version", "v2", "--models-dir", str(tmp_path)],
    )
    # Charge tirée au hasard (1 ou 5) : aucune prévision ne fait mieux qu'une MAE de 2,
    # comme la persistance. La porte refuse et aucun modèle n'est écrit.
    assert train.main() == 1
    assert not (tmp_path / "v2").exists()
