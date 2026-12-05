"""Vérifications automatiques et déterministes des réponses (aucun LLM juge).

Chaque vérification renvoie (réussite, explication). Les comparaisons de texte ignorent
la casse et les accents.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def contains_any(text: str, values: list[str]) -> tuple[bool, str]:
    t = normalize(text)
    hit = [v for v in values if normalize(v) in t]
    return bool(hit), f"trouvé {hit}" if hit else f"aucun de {values}"


def contains_all(text: str, values: list[str]) -> tuple[bool, str]:
    t = normalize(text)
    missing = [v for v in values if normalize(v) not in t]
    return not missing, f"manquant {missing}" if missing else "tous présents"


def not_contains(text: str, values: list[str]) -> tuple[bool, str]:
    t = normalize(text)
    hit = [v for v in values if normalize(v) in t]
    return not hit, f"interdit trouvé {hit}" if hit else "rien d'interdit"


def regex(text: str, pattern: str) -> tuple[bool, str]:
    ok = re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE) is not None
    return ok, f"motif {pattern!r} {'trouvé' if ok else 'absent'}"


def max_words(text: str, value: int) -> tuple[bool, str]:
    n = len(re.findall(r"\w+", text))
    return n <= value, f"{n} mots (max {value})"


def min_lines(text: str, value: int) -> tuple[bool, str]:
    n = len([ln for ln in text.splitlines() if ln.strip()])
    return n >= value, f"{n} lignes non vides (min {value})"


def json_keys(text: str, keys: list[str]) -> tuple[bool, str]:
    """Le premier objet JSON de la réponse (éventuellement dans un bloc ```) a ces clés."""
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return False, "aucun objet JSON"
    try:
        obj = json.loads(match.group(0))
    except ValueError:
        return False, "JSON invalide"
    if not isinstance(obj, dict):
        return False, "pas un objet JSON"
    missing = [k for k in keys if k not in obj]
    return not missing, f"clés manquantes {missing}" if missing else "clés présentes"


def number(text: str, value: float) -> tuple[bool, str]:
    """La réponse contient ce nombre (écrit en chiffres, virgule ou point décimal)."""
    found = [float(n.replace(",", ".")) for n in re.findall(r"-?\d+(?:[.,]\d+)?", text)]
    ok = any(abs(f - value) < 1e-9 for f in found)
    return ok, f"nombres trouvés {found[:5]}"


CHECKS: dict[str, Callable[[str, object], tuple[bool, str]]] = {
    "contains_any": contains_any,
    "contains_all": contains_all,
    "not_contains": not_contains,
    "regex": regex,
    "max_words": max_words,
    "min_lines": min_lines,
    "json_keys": json_keys,
    "number": number,
}


def run_checks(text: str, checks: list[dict]) -> list[dict]:
    results = []
    for check in checks:
        kind = check["type"]
        if kind not in CHECKS:
            raise ValueError(f"vérification inconnue : {kind}")
        ok, detail = CHECKS[kind](text, check["value"])
        results.append({"type": kind, "ok": ok, "detail": detail})
    return results
