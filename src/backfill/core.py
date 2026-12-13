# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Bringing a project's log folder up to date: transcript copy, readable history, journal, index, project registry."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from backfill import __version__
from backfill.capture import sync_transcript
from backfill.layout import AGENT_LABEL, Layout
from backfill.redact import Redactor
from backfill.transcript import offset_after_lines, read_entries
from backfill.util import Context, advisory_lock, append_jsonl, iso_utc_now, read_json, write_json, write_text_atomic

JOURNAL_SKIPPED_KEYS = ("hook_event_name", "session_id", "transcript_path", "cwd")
TOOL_OUTPUT_KEYS = ("tool_response", "tool_output", "tool_result", "output")
MEGABYTE = 1024 * 1024


class Adapter(Protocol):
    """What differs between agents: how a transcript is summarized and rendered, and what else is copied."""

    name: str

    def summarize(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """Reduce the entries of a transcript to the facts kept in the session state: title, model, turn and tool-call counts, token usage."""
        ...

    def render(self, entries: list[dict[str, Any]], state: dict[str, Any], config: Mapping[str, Any]) -> str:
        """Render the entries of a transcript as the readable markdown history of the session."""
        ...

    def sync_artifacts(
        self, layout: Layout, session_id: str, ctx: Context, transcript: Path | None, config: Mapping[str, Any], redactor: Redactor
    ) -> dict[str, int]:
        """Copy what a session produced besides its transcript (plans, scratchpad files, generated images) into the log folder; returns counts per kind."""
        ...


def cap_value(value: Any, limit: int) -> Any:
    """Recursively replace oversized strings by a marker that keeps their length and first ``limit`` characters."""
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return {"truncated": True, "chars": len(value), "head": value[:limit]}
    if isinstance(value, list):
        return [cap_value(item, limit) for item in value]
    if isinstance(value, dict):
        return {str(key): cap_value(item, limit) for key, item in value.items()}
    return value


def journal_event(layout: Layout, payload: Mapping[str, Any], config: Mapping[str, Any], redactor: Redactor) -> None:
    """Append one hook event to today's event journal, redacted and size-capped; the output of tools listed in ``exclude_tools`` is
    replaced by a note.
    """
    limit = int(config["capture"]["event_value_limit"])
    excluded = set(config["capture"].get("exclude_tools") or [])
    omit_output = bool(excluded) and str(payload.get("tool_name") or "") in excluded
    data = {
        key: ("(output omitted: exclude_tools)" if omit_output and key in TOOL_OUTPUT_KEYS else cap_value(redactor.obj(value, str(key)), limit))
        for key, value in payload.items()
        if key not in JOURNAL_SKIPPED_KEYS
    }
    append_jsonl(
        layout.daily("events"),
        {
            "timestamp_utc": iso_utc_now(),
            "event": payload.get("hook_event_name") or payload.get("type"),
            "session_id": payload.get("session_id"),
            "cwd": payload.get("cwd"),
            "data": data,
        },
    )


def ingest_session(
    layout: Layout,
    adapter: Adapter,
    ctx: Context,
    config: Mapping[str, Any],
    redactor: Redactor,
    session_id: str,
    transcript: Path | None,
    *,
    cwd: str | None = None,
    full: bool = False,
    extra_state: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Copy the transcript and extend the readable history with the lines not seen before.

    Returns the updated session state and the new transcript entries. ``full`` re-renders the whole history.
    """
    state_path = layout.state_path(session_id)
    state = read_json(state_path)
    if full:
        state.pop("copy_offset", None)
    present = transcript is not None and transcript.is_file()

    offset = 0
    if not full:
        if isinstance(state.get("processed_bytes"), int):
            offset = state["processed_bytes"]
        elif present and int(state.get("processed_line_count") or 0) > 0:
            offset = offset_after_lines(transcript, int(state["processed_line_count"]))

    entries: list[dict[str, Any]] = []
    new_offset = offset
    if present:
        entries, new_offset = read_entries(transcript, offset)
    mode = str(config["capture"]["transcripts"])
    copied = sync_transcript(layout, session_id, transcript, mode, redactor, state) if present else layout.transcript_path(session_id).exists()

    render_state: dict[str, Any] = {} if full else dict(state.get("render") or {})
    markdown = redactor.text(adapter.render(entries, render_state, config["capture"])) if entries or full else ""
    title_line = f"# {AGENT_LABEL[adapter.name]} session {session_id}\n\n"
    history = layout.history_path(session_id)
    history.parent.mkdir(parents=True, exist_ok=True)
    cap = int(config["capture"].get("session_max_mb") or 0) * MEGABYTE
    capped = bool(state.get("history_capped"))
    if cap and markdown:
        have = history.stat().st_size if history.exists() and not full else len(title_line)
        if capped or have >= cap:
            markdown, capped = "", True
        elif have + len(markdown.encode("utf-8")) > cap:
            markdown = markdown.encode("utf-8")[: max(cap - have, 0)].decode("utf-8", errors="ignore")
            markdown += f"\n\n_(history capped at {cap // MEGABYTE} MB by `session_max_mb`; the raw transcript keeps everything)_"
            capped = True
    if full or not history.exists():
        write_text_atomic(history, title_line + (markdown + "\n" if markdown else ""))
    elif markdown:
        with history.open("a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")

    stats = adapter.summarize(entries)
    now = iso_utc_now()
    new_state: dict[str, Any] = {
        **state,
        "agent": adapter.name,
        "session_id": session_id,
        "first_seen_at": state.get("first_seen_at") or now,
        "last_seen_at": now,
        "turn_count": int(state.get("turn_count") or 0),
        "processed_bytes": new_offset,
        "entry_count": (0 if full else int(state.get("entry_count") or 0)) + stats["entry_count"],
        "title": stats["title"] or state.get("title") or "",
        "first_prompt": state.get("first_prompt")
        or (redactor.text(stats["user_messages"][0][:160]) if stats["user_messages"] else ""),
        "model": (stats["models"][-1] if stats.get("models") else None) or state.get("model"),
        "cwd": cwd or state.get("cwd"),
        "transcript_path": str(transcript) if transcript is not None else state.get("transcript_path"),
        "transcript_copied": copied,
        "logger_version": __version__,
        "history_capped": capped,
        "render": {"role": render_state.get("role"), "tool_names": render_state.get("tool_names", {})},
        **(extra_state or {}),
    }
    new_state.pop("processed_line_count", None)
    for key in ("input_tokens", "output_tokens", "cache_read_tokens"):  # running totals for `backfill summary`
        new_state[key] = (0 if full else int(state.get(key) or 0)) + int(stats.get("token_totals", {}).get(key, 0))
    new_state["tool_calls"] = (0 if full else int(state.get("tool_calls") or 0)) + len(stats.get("tool_calls", []))
    if config["capture"]["copy_artifacts"]:
        copied_artifacts = adapter.sync_artifacts(layout, session_id, ctx, transcript, config, redactor)
        if copied_artifacts:
            new_state["artifacts_copied"] = copied_artifacts
    write_json(state_path, new_state)
    return new_state, entries


def write_index(layout: Layout) -> None:
    """``INDEX.md``: one line per logged session, oldest first."""
    rows = []
    for path in layout.state.glob("*.json"):
        state = read_json(path)
        if state.get("session_id"):
            rows.append(state)
    rows.sort(key=lambda item: str(item.get("first_seen_at") or ""))
    lines = [
        f"# {AGENT_LABEL[layout.agent]} sessions of this project",
        "",
        "| Started | Last activity | Turns | Title | First prompt | Session |",
        "|---|---|---|---|---|---|",
    ]
    for state in rows:
        name = layout.history_path(str(state["session_id"])).name
        cells = [
            str(state.get("first_seen_at") or "")[:16].replace("T", " "),
            str(state.get("last_seen_at") or "")[:16].replace("T", " "),
            str(state.get("turn_count") or 0),
            str(state.get("title") or "").replace("|", "/").replace("\n", " ")[:80],
            str(state.get("first_prompt") or "").replace("|", "/").replace("\n", " ")[:90],
            f"[{str(state['session_id'])[:8]}](history/{name})",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    write_text_atomic(layout.log_dir / "INDEX.md", "\n".join(lines) + "\n")


def registry_path(ctx: Context) -> Path:
    """The file listing every project backfill has logged (``projects.json`` in the data folder)."""
    return ctx.shared_root / "projects.json"


def registry_touch(ctx: Context, root: Path, agent: str, session_id: str | None = None) -> None:
    """Remember a logged project so that ``status --all`` and ``list`` can find it."""
    path = registry_path(ctx)
    with advisory_lock(path.with_name(path.name + ".lock")):
        data = read_json(path)
        projects = data.setdefault("projects", {})
        entry = projects.setdefault(str(root), {"first_seen_at": iso_utc_now()})
        entry["last_seen_at"] = iso_utc_now()
        agents = set(entry.get("agents") or [])
        agents.add(agent)
        entry["agents"] = sorted(agents)
        if session_id:
            entry["last_session"] = session_id
        write_json(path, data)


def registered_projects(ctx: Context) -> list[Path]:
    """The project folders recorded in the registry, in registry order; empty when it is missing or damaged."""
    projects = read_json(registry_path(ctx)).get("projects", {})
    return [Path(name) for name in projects] if isinstance(projects, dict) else []


def turn_entry(
    layout: Layout,
    session_id: str,
    turn_number: int,
    cwd: str | None,
    summary: Mapping[str, Any],
    repo: Mapping[str, Any],
    extra: Mapping[str, Any] | None = None,
    redactor: Redactor | None = None,
) -> dict[str, Any]:
    """Append one completed-turn record and refresh ``latest-turn.json``."""
    redactor = redactor or Redactor(False)
    entry = {
        "timestamp_utc": iso_utc_now(),
        "event_type": "agent-turn-complete",
        "agent": layout.agent,
        "session_id": session_id,
        "turn_number": turn_number,
        "cwd": cwd,
        "repo": repo,
        "message_summary": redactor.obj(
            {k: v for k, v in summary.items() if k not in {"user_messages", "assistant_messages"}}
        ),
        **dict(extra or {}),
    }
    append_jsonl(layout.daily("turns"), entry)
    write_json(layout.log_dir / "latest-turn.json", entry)
    return entry


def session_lock(layout: Layout, session_id: str):
    """Serialises everything that reads and extends one session's files (see ``advisory_lock``)."""
    return advisory_lock(layout.state_path(session_id).with_suffix(".lock"))


def metadata_snapshot(env: Mapping[str, str], root: Path) -> dict[str, Any]:
    """Where a session ran: workspace, IDE, host, user, free-form tags (``BACKFILL_TAGS=a,b``); helps with several IDEs on one repo."""
    import platform

    return {
        "workspace": env.get("BACKFILL_WORKSPACE_LABEL") or env.get("CODEX_REPO_LOG_WORKSPACE_LABEL") or root.name,
        "ide": env.get("BACKFILL_IDE") or env.get("CODEX_REPO_LOG_IDE") or env.get("IDE_NAME") or env.get("TERM_PROGRAM"),
        "host": env.get("BACKFILL_HOST") or platform.node(),
        "user": env.get("USERNAME") or env.get("USER"),
        "tags": [t.strip() for t in (env.get("BACKFILL_TAGS") or env.get("CODEX_REPO_LOG_TAGS") or "").split(",") if t.strip()],
    }


def dumps(value: Any) -> str:
    """Compact JSON text for a journal or log line: non-ASCII kept as is, unknown types turned into strings."""
    return json.dumps(value, ensure_ascii=False, default=str)

