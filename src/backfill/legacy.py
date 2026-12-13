# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Importing the log folders of the earlier loggers: ``_codex_logs`` (3 generations), ``_claude_logs``, ``.claude/logs/transcripts``.

Non-destructive: the old folders are only read, never changed or deleted. Dated journals are copied (secrets redacted on the way)
into the current log folder when not already there; undated generation-0 files go to ``legacy/``; raw transcripts are ingested
like any other history; sessions that only have turn records get a readable history built from those records.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from backfill.agents import claude, codex
from backfill.config import load_config
from backfill.core import ingest_session, registry_touch, write_index
from backfill.layout import AGENT_LABEL, Layout
from backfill.redact import Redactor, redactor_for
from backfill.roots import skip_reason
from backfill.util import Context, iso_utc_now, iter_jsonl, read_json, slugify, write_json, write_text_atomic

LEGACY_DIRS = {
    "codex": ("_codex_logs",),
    "claude": ("_claude_logs", ".claude/logs"),
}
DATED = re.compile(r"^(turns|sessions|commands|events)-\d{4}-\d{2}-\d{2}\.jsonl$")
UNDATED = re.compile(r"^(turns|sessions|commands|events)\.jsonl$")
MODULES = {"claude": claude, "codex": codex}


def legacy_dirs(root: Path, agent: str) -> list[Path]:
    """The older logger folders of an agent that exist in the project."""
    return [root / name for name in LEGACY_DIRS[agent] if (root / name).is_dir()]


def _copy_redacted(source: Path, target: Path, redactor: Redactor) -> bool:
    if target.exists():
        return False
    try:
        text = source.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    write_text_atomic(target, redactor.text(text))
    return True


def _history_from_turns(layout: Layout, session_id: str, turns: list[dict[str, Any]], redactor: Redactor) -> None:
    parts = [f"# {AGENT_LABEL[layout.agent]} session {session_id}\n\n_(rebuilt from turn records of an older logger; no transcript was kept)_\n"]
    for turn in turns:
        stamp = str(turn.get("timestamp_utc") or "")
        messages = turn.get("input_messages") or []
        messages = messages if isinstance(messages, list) else [messages]
        user = "\n\n".join(m if isinstance(m, str) else str(m.get("content", m)) if isinstance(m, dict) else str(m) for m in messages).strip()
        if user:
            parts.append(f"## User  _({stamp})_\n\n{redactor.text(user)}\n")
        answer = str(turn.get("last_assistant_message") or "").strip()
        if answer:
            parts.append(f"## Assistant  _({stamp})_\n\n{redactor.text(answer)}\n")
    write_text_atomic(layout.history_path(session_id), "\n".join(parts))


def migrate_agent(root: Path, ctx: Context, agent: str) -> dict[str, Any]:
    """Import one agent's older logger logs into backfill's log folder, redacted: the daily journals are copied, and each session is
    rebuilt from its saved transcript or, failing that, from the turn records. Returns the source folders, the number of journals
    copied and the sessions rebuilt.
    """
    sources = legacy_dirs(root, agent)
    report: dict[str, Any] = {"agent": agent, "root": str(root), "sources": [str(s) for s in sources], "journals_copied": 0, "sessions": []}
    if not sources:
        return report
    config = load_config(ctx, root)
    redactor = redactor_for(config)
    layout = Layout(root, agent, config)
    layout.ensure()
    module = MODULES[agent]
    turns_by_session: dict[str, list[dict[str, Any]]] = {}
    firsts: dict[str, str] = {}
    lasts: dict[str, str] = {}

    for source in sources:
        for path in sorted(source.glob("*.jsonl")):
            if path.name.startswith("._"):
                continue
            if DATED.match(path.name):
                report["journals_copied"] += _copy_redacted(path, layout.log_dir / path.name, redactor)
            elif UNDATED.match(path.name):
                report["journals_copied"] += _copy_redacted(path, layout.log_dir / "legacy" / path.name, redactor)
            else:
                continue
            if path.name.startswith("turns"):
                for turn in iter_jsonl(path):
                    sid = str(turn.get("session_id") or turn.get("thread_id") or "")
                    if sid:
                        turns_by_session.setdefault(sid, []).append(turn)
                        stamp = str(turn.get("timestamp_utc") or "")
                        firsts[sid] = min(firsts.get(sid, stamp), stamp) if stamp else firsts.get(sid, "")
                        lasts[sid] = max(lasts.get(sid, stamp), stamp)
        transcripts = [source / "transcripts", source / "transcripts" / "raw"]
        for folder in transcripts:
            for transcript in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
                if transcript.name.startswith("._") or ".prev-" in transcript.name:
                    continue
                session_id = transcript.stem
                if layout.state_path(session_id).exists() and not read_json(layout.state_path(session_id)).get("legacy"):
                    continue  # already logged by the live hooks
                previous = len(turns_by_session.get(session_id, []))
                state, entries = ingest_session(
                    layout, module.ADAPTER, ctx, config, redactor, session_id, transcript, full=True,
                    extra_state={"legacy": True, "backfilled": True, "turn_count": previous or 0},
                )
                if not previous:
                    state["turn_count"] = module.ADAPTER.summarize(entries)["user_message_count"]
                    write_json(layout.state_path(session_id), state)
                report["sessions"].append({"session_id": session_id, "from": "transcript"})

    for session_id, turns in turns_by_session.items():
        if layout.state_path(session_id).exists():
            continue
        _history_from_turns(layout, session_id, turns, redactor)
        first_prompt = ""
        for turn in turns:
            messages = turn.get("input_messages") or []
            if messages:
                first = messages[0]
                first_prompt = redactor.text((first if isinstance(first, str) else str(first))[:160])
                break
        write_json(
            layout.state_path(session_id),
            {
                "agent": agent, "session_id": session_id, "first_seen_at": firsts.get(session_id) or iso_utc_now(),
                "last_seen_at": lasts.get(session_id) or iso_utc_now(), "turn_count": len(turns), "first_prompt": first_prompt,
                "cwd": turns[0].get("cwd"), "legacy": True, "backfilled": True,
                "title": "", "model": None, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "tool_calls": 0,
            },
        )
        report["sessions"].append({"session_id": slugify(session_id), "from": "turn records"})
    write_index(layout)
    registry_touch(ctx, root, agent)
    return report


def migrate(root: Path, ctx: Context, agent: str | None = None) -> list[dict[str, Any]]:
    """Import the older logs of ``agent``, or of both agents, in a project; agents without an older folder are left out of the result."""
    out = []
    for name in ("claude", "codex"):
        if agent and agent != name:
            continue
        if not legacy_dirs(root, name):
            continue
        reason = skip_reason(root, ctx, name)
        out.append({"agent": name, "root": str(root), "skipped": reason} if reason else migrate_agent(root, ctx, name))
    return out
