"""Chargement des modèles (sans pickle) : coefficients en JSON pour le linéaire, format
natif pour XGBoost."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from predictor.features import FEATURES


class Model(Protocol):
    def predict(self, x: list[float]) -> float: ...


@dataclass(frozen=True)
class Persistence:
    # baseline : dans 90 s ce sera comme maintenant (= le réactif)

    def predict(self, x: list[float]) -> float:
        return x[FEATURES.index("load_now")]


@dataclass(frozen=True)
class Linear:
    coef: tuple[float, ...]
    intercept: float

    def predict(self, x: list[float]) -> float:
        return self.intercept + sum(c * v for c, v in zip(self.coef, x, strict=True))


class XGBoost:
    def __init__(self, path: Path):
        import xgboost  # import tardif : inutile si le modèle promu est linéaire

        self._booster = xgboost.Booster()
        self._booster.load_model(str(path))
        self._xgb = xgboost

    def predict(self, x: list[float]) -> float:
        import numpy as np

        dm = self._xgb.DMatrix(np.asarray([x], dtype=float), feature_names=FEATURES)
        return float(self._booster.predict(dm)[0])


@dataclass(frozen=True)
class LoadedModel:
    version: str
    model_type: str
    horizon_s: int
    period_s: float
    model: Model

    def predict(self, x: list[float]) -> float:
        return max(0.0, self.model.predict(x))


def load_model(models_dir: Path, version: str) -> LoadedModel:
    root = models_dir / version
    meta_path = root / "metadata.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"modèle inconnu : {meta_path}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta["version"] != version:
        raise ValueError(f"version incohérente : dossier {version}, metadata {meta['version']}")
    if meta["features"] != FEATURES:
        raise ValueError("les variables du modèle ne correspondent pas à features.FEATURES")
    kind = meta["model_type"]
    if kind == "linear":
        model: Model = Linear(tuple(meta["coef"]), float(meta["intercept"]))
    elif kind == "xgboost":
        model = XGBoost(root / "model.xgb.json")
    elif kind == "persistence":
        model = Persistence()
    else:
        raise ValueError(f"type de modèle inconnu : {kind}")
    return LoadedModel(version, kind, int(meta["horizon_s"]), float(meta["period_s"]), model)
