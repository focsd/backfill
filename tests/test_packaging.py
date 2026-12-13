# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Packaging: the version is the same in every manifest (see ``scripts/check_versions.py``)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_versions_are_consistent():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_versions.py")], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout

