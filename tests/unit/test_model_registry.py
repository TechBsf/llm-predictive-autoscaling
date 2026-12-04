import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import model_registry as mr  # noqa: E402


@pytest.fixture(scope="module")
def registry():
    return mr.load_registry()


def test_registry_is_valid(registry):
    assert mr.validate(registry) == []


def test_build_args_default_model(registry):
    args = mr.build_args(registry)
    pairs = dict(a.split("=", 1) for a in args if a != "--build-arg")
    assert pairs["MODEL_ID"] == registry["default"]
    assert pairs["MODEL_SHA256"] == registry["models"][registry["default"]]["sha256"]


def test_build_args_unknown_model(registry):
    with pytest.raises(KeyError):
        mr.build_args(registry, "modele-inexistant")


def test_validate_detects_bad_sha():
    bad = {
        "default": "m",
        "models": {
            "m": {
                "repo": "a/b",
                "revision": "0" * 40,
                "file": "x.gguf",
                "sha256": "pas-un-sha",
                "quantization": "Q4_K_M",
                "format": "gguf",
                "license": "apache-2.0",
            }
        },
    }
    assert any("sha256" in e for e in mr.validate(bad))


def test_validate_detects_unknown_default():
    assert mr.validate({"default": "absent", "models": {}})
