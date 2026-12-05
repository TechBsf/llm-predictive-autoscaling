"""Configuration de la gateway, lue depuis l'environnement (ConfigMap / env Kubernetes)."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    backend_url: str = "http://localhost:8080"
    prompt_version: str = "v1"
    prompts_dir: str = "prompts"
    # Une génération longue sur CPU peut durer plusieurs minutes sous charge.
    request_timeout_s: float = 300.0

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            backend_url=os.environ.get("LLM_BACKEND_URL", cls.backend_url),
            prompt_version=os.environ.get("PROMPT_VERSION", cls.prompt_version),
            prompts_dir=os.environ.get("PROMPTS_DIR", cls.prompts_dir),
            request_timeout_s=float(os.environ.get("REQUEST_TIMEOUT_S", cls.request_timeout_s)),
        )
