from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_versions_are_consistent():
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_versions.py")], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout

