#!/usr/bin/env python3
"""Fail unless every package manifest carries the same version (optionally: the one given as argument)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def versions() -> dict[str, str]:
    init = (ROOT / "src" / "backfill" / "__init__.py").read_text(encoding="utf-8")
    found = {"python (src/backfill/__init__.py)": re.search(r'__version__\s*=\s*"([^"]+)"', init).group(1)}
    formula = ROOT / "packaging" / "homebrew" / "backfill.rb"  # only in the private source repo; the public tap holds its own copy
    if formula.exists():
        found["homebrew (backfill-X.tar.gz)"] = re.search(r"backfill-([0-9][^\"]*)\.tar\.gz", formula.read_text(encoding="utf-8")).group(1)
    return found


def main(argv: list[str]) -> int:
    found = versions()
    expected = argv[1] if len(argv) > 1 else next(iter(found.values()))
    bad = {name: v for name, v in found.items() if v != expected}
    for name, value in found.items():
        print(f"{'ok ' if value == expected else 'BAD'} {name}: {value}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
