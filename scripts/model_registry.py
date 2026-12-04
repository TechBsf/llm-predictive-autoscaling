"""Lecture du registre de modèles (models/registry.yaml).

Usage :
    python scripts/model_registry.py default            -> identifiant du modèle par défaut
    python scripts/model_registry.py build-args [ID]    -> arguments --build-arg pour Docker
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

REGISTRY_PATH = Path(__file__).resolve().parent.parent / "models" / "registry.yaml"
REQUIRED_FIELDS = ("repo", "revision", "file", "sha256", "quantization", "format", "license")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")


def load_registry(path: Path = REGISTRY_PATH) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def validate(registry: dict) -> list[str]:
    """Retourne la liste des erreurs (vide si le registre est valide)."""
    errors: list[str] = []
    models = registry.get("models") or {}
    if registry.get("default") not in models:
        errors.append(f"modèle par défaut inconnu : {registry.get('default')!r}")
    for model_id, spec in models.items():
        missing = [f for f in REQUIRED_FIELDS if not spec.get(f)]
        if missing:
            errors.append(f"{model_id} : champs manquants {missing}")
            continue
        if not SHA256_RE.match(spec["sha256"]):
            errors.append(f"{model_id} : sha256 invalide")
        if not REVISION_RE.match(spec["revision"]):
            errors.append(f"{model_id} : revision doit être un commit complet (40 caractères)")
        if spec["format"] == "gguf" and not spec["file"].endswith(".gguf"):
            errors.append(f"{model_id} : le fichier ne finit pas par .gguf")
    return errors


def build_args(registry: dict, model_id: str | None = None) -> list[str]:
    model_id = model_id or registry["default"]
    if model_id not in registry["models"]:
        raise KeyError(f"modèle inconnu : {model_id}")
    spec = registry["models"][model_id]
    values = {
        "MODEL_ID": model_id,
        "MODEL_REPO": spec["repo"],
        "MODEL_REVISION": spec["revision"],
        "MODEL_FILE": spec["file"],
        "MODEL_SHA256": spec["sha256"],
    }
    args: list[str] = []
    for key, value in values.items():
        args += ["--build-arg", f"{key}={value}"]
    return args


def main(argv: list[str]) -> int:
    registry = load_registry()
    errors = validate(registry)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    if argv[:1] == ["default"]:
        print(registry["default"])
        return 0
    if argv[:1] == ["build-args"]:
        print(" ".join(build_args(registry, argv[1] if len(argv) > 1 else None)))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
