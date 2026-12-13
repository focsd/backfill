#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Fail unless every package manifest carries the same version (optionally: the one given as argument)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def versions() -> dict[str, str]:
    """The version each manifest carries: the Python package and, when present, the Homebrew formula's sdist."""
    init = (ROOT / "src" / "backfill" / "__init__.py").read_text(encoding="utf-8")
    found = {"python (src/backfill/__init__.py)": re.search(r'__version__\s*=\s*"([^"]+)"', init).group(1)}
    formula = ROOT / "packaging" / "homebrew" / "backfill.rb"  # only in the private source repo; the public tap holds its own copy
    if formula.exists():
        found["homebrew (backfill-X.tar.gz)"] = re.search(r"backfill-([0-9][^\"]*)\.tar\.gz", formula.read_text(encoding="utf-8")).group(1)
    return found


def main(argv: list[str]) -> int:
    """Print each version and return 1 when any differs from the expected one: the package's own, or the one given as argument. Without
    an argument the formula may lag, because it can only follow a release; with one it must match.
    """
    found = versions()
    strict = len(argv) > 1
    expected = argv[1] if strict else found["python (src/backfill/__init__.py)"]
    bad = {}
    for name, value in found.items():
        if value == expected:
            print(f"ok  {name}: {value}")
        elif name.startswith("homebrew") and not strict:
            # the formula points at a published PyPI sdist, so it can only follow a release; the source may be ahead of it
            print(f"note {name}: {value} (source is {expected}; update the formula after the PyPI release)")
        else:
            bad[name] = value
            print(f"BAD {name}: {value}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
