# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Shared fixtures: a temporary home, agent homes and project, so no test ever touches the real ``~/.claude``, ``~/.codex`` or ``~/.backfill``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backfill.util import Context


@pytest.fixture
def world(tmp_path: Path) -> dict:
    home = tmp_path / "home"
    project = tmp_path / "work" / "demo"
    (project / ".git").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    ctx = Context.from_environment({}, home=home, claude_home=home / ".claude", codex_home=home / ".codex", shared_root=home / ".backfill")
    return {"ctx": ctx, "project": project.resolve(), "tmp": tmp_path, "home": home}


def write_lines(path: Path, entries: list[dict], mode: str = "w") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as handle:
        handle.write("".join(json.dumps(item) + "\n" for item in entries))
    return path


def read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
