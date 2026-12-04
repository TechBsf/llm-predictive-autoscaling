"""Extrait les groupes de règles d'un PrometheusRule (CRD) vers un fichier de règles
Prometheus classique, le seul format que `promtool test rules` sait lire.

Usage : python scripts/extract_rules.py <prometheusrule.yaml> <sortie.yaml>
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml


def extract(source: Path) -> dict:
    with source.open(encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    if doc.get("kind") != "PrometheusRule":
        raise ValueError(f"{source} n'est pas un PrometheusRule")
    return {"groups": doc["spec"]["groups"]}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    source, target = Path(argv[0]), Path(argv[1])
    with target.open("w", encoding="utf-8") as f:
        yaml.safe_dump(extract(source), f, allow_unicode=True, sort_keys=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
