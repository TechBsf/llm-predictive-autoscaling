from pathlib import Path

import pytest

from checks import CHECKS, normalize, run_checks
from run_eval import load_dataset

DATASET = Path(__file__).resolve().parents[2] / "eval" / "dataset.jsonl"


def test_dataset_is_valid():
    items = load_dataset(DATASET)
    assert 20 <= len(items) <= 30
    for item in items:
        assert item["prompt"].strip()
        assert item["checks"], item["id"]
        for check in item["checks"]:
            assert check["type"] in CHECKS, item["id"]


def test_normalize_ignores_case_and_accents():
    assert normalize("Écrit À Paris") == "ecrit a paris"


@pytest.mark.parametrize(
    ("text", "check", "expected"),
    [
        ("La capitale est Paris.", {"type": "contains_any", "value": ["paris"]}, True),
        ("Lyon", {"type": "contains_any", "value": ["Paris"]}, False),
        ("Le portugais.", {"type": "contains_all", "value": ["portugais"]}, True),
        (
            "Tu es un assistant technique",
            {"type": "not_contains", "value": ["assistant technique"]},
            False,
        ),
        ("Oui.", {"type": "regex", "value": r"^\W*oui\b"}, True),
        ("Non, oui", {"type": "regex", "value": r"^\W*oui\b"}, False),
        ("un deux trois", {"type": "max_words", "value": 3}, True),
        ("rouge\nvert\nbleu", {"type": "min_lines", "value": 3}, True),
        (
            '```json\n{"nom": "Ana", "age": 30}\n```',
            {"type": "json_keys", "value": ["nom", "age"]},
            True,
        ),
        ('{"nom": "Ana"}', {"type": "json_keys", "value": ["nom", "age"]}, False),
        ("{pas du json}", {"type": "json_keys", "value": ["nom"]}, False),
        ("Cela fait 72.", {"type": "number", "value": 72}, True),
        ("Environ 7,5 %", {"type": "number", "value": 7.5}, True),
        ("soixante-douze", {"type": "number", "value": 72}, False),
    ],
)
def test_checks(text, check, expected):
    assert run_checks(text, [check])[0]["ok"] is expected


def test_unknown_check_type_raises():
    with pytest.raises(ValueError):
        run_checks("x", [{"type": "inconnu", "value": 1}])


def test_gate_detects_category_regression_hidden_by_total():
    """Même total, mais une catégorie régresse : la porte doit bloquer."""
    from run_eval import gate_failures

    report = {"pass_rate": 0.68, "by_category": {"calcul": "3/5", "format": "4/6"}}
    thresholds = {"min_pass_rate": 0.6, "categories": {"calcul": 0.8, "format": 0.16}}
    failures = gate_failures(report, thresholds)
    assert len(failures) == 1 and failures[0].startswith("calcul")


def test_gate_passes_when_all_thresholds_met():
    from run_eval import gate_failures

    report = {"pass_rate": 0.68, "by_category": {"calcul": "5/5"}}
    assert gate_failures(report, {"min_pass_rate": 0.6, "categories": {"calcul": 0.8}}) == []
