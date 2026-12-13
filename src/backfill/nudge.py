# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Passive end-of-session nudge remind you once that a knowledge capture is available.

The best capture came from asking at the end of a long, fresh session, and that request is easy to forget. When a session crosses a
threshold (turns or tool calls) and nothing in it already asked for a capture, one entry is written to ``~/.backfill/nudges.json``;
``backfill status`` shows it. Nothing is printed by the hook and nothing blocks: the caller wraps this in the usual error logging.

Off by default; ``[nudge] enabled = true`` in the project's ``.agents/backfill.toml`` turns it on.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backfill import mine
from backfill.util import Context, iso_utc_now, write_json

FILE_NAME = "nudges.json"
KEEP_DAYS = 14
WORDS = mine.Words()


def _path(ctx: Context) -> Path:
    return ctx.shared_root / FILE_NAME


def load(ctx: Context) -> dict[str, dict[str, dict[str, Any]]]:
    """The stored capture reminders as ``{project: {session id: reminder}}``; empty when the file is missing or damaged."""
    try:
        data = json.loads(_path(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _captured(history: Path) -> bool:
    """True when the session's history already holds a prompt asking for a capture (a strong word match)."""
    try:
        text = history.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(WORDS.classify(prompt) == "strong" for _stamp, prompt in mine.user_prompts(text))


def _message(turns: int, calls: int) -> str:
    return f"Long session ({turns} turns, {calls} tool calls): consider a knowledge capture (`backfill mine --print-prompt --mode CAPTURE` prints the prompt)"


def consider(ctx: Context, root: Path, config: Mapping[str, Any], agent: str, session_id: str, state: Mapping[str, Any], history: Path, *, ending: bool = False) -> bool:
    """Record or withdraw the nudge of one session; returns True when an entry was written."""
    setting = config.get("nudge") or {}
    if not setting.get("enabled"):
        return False
    turns, calls = int(state.get("turn_count") or 0), int(state.get("tool_calls") or 0)
    crossed = turns >= int(setting.get("turns") or 0) > 0 or calls >= int(setting.get("tool_calls") or 0) > 0
    data = load(ctx)
    key = str(root)
    seen = data.get(key, {}).get(session_id)
    if not crossed or (seen is not None and not ending):
        return False  # below the threshold, or already nudged (once per session)
    if _captured(history):
        if seen is not None:  # the capture happened after the nudge was written
            del data[key][session_id]
            _save(ctx, data)
        return False
    if seen is not None:
        return False
    data.setdefault(key, {})[session_id] = {"agent": agent, "turns": turns, "tool_calls": calls, "at": iso_utc_now(), "message": _message(turns, calls)}
    _save(ctx, data)
    return True


def _save(ctx: Context, data: dict[str, dict[str, dict[str, Any]]]) -> None:
    cutoff = (datetime.now(UTC) - timedelta(days=KEEP_DAYS)).isoformat()
    for root in list(data):
        data[root] = {s: v for s, v in data[root].items() if str(v.get("at") or "") >= cutoff[:19]}
        if not data[root]:
            del data[root]
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    write_json(_path(ctx), data)


def pending(ctx: Context, root: Path | None = None) -> list[dict[str, Any]]:
    """Nudges still showing, newest first; for one project, or for every project when ``root`` is None."""
    data = load(ctx)
    rows = [{"root": r, "session": s, **v} for r, items in data.items() if root is None or r == str(root) for s, v in items.items()]
    return sorted(rows, key=lambda row: str(row.get("at") or ""), reverse=True)
