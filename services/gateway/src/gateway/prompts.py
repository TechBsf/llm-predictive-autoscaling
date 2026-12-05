"""Versions de prompts système : prompts/<version>/system.yaml (immuables)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class PromptVersion:
    version: str
    description: str
    system: str


def list_versions(prompts_dir: str | Path) -> list[str]:
    root = Path(prompts_dir)
    return sorted(p.parent.name for p in root.glob("*/system.yaml"))


def load_prompt(prompts_dir: str | Path, version: str) -> PromptVersion:
    path = Path(prompts_dir) / version / "system.yaml"
    if not path.is_file():
        available = ", ".join(list_versions(prompts_dir)) or "aucune"
        raise FileNotFoundError(
            f"version de prompt {version!r} introuvable (disponibles : {available})"
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data.get("version") != version:
        raise ValueError(
            f"{path} : le champ version ({data.get('version')!r}) != dossier {version!r}"
        )
    if not data.get("system", "").strip():
        raise ValueError(f"{path} : prompt système vide")
    return PromptVersion(
        version=version, description=data.get("description", ""), system=data["system"].strip()
    )


def inject_system(messages: list[dict], system: str) -> list[dict]:
    """Place le prompt système versionné en tête. Les éventuels messages système du client
    sont conservés après lui : la gateway garde la main sur les consignes de base."""
    return [{"role": "system", "content": system}, *messages]
