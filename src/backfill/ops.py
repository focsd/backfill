# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Working with the logs of a project: summary, search, show, digest, export, retention and the secret audit."""

from __future__ import annotations

import re
import zipfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backfill.config import AGENTS, load_config
from backfill.layout import AGENT_LABEL, Layout
from backfill.redact import Redactor, redactor_for
from backfill.util import Context, folder_size, parse_time, read_json, write_text_atomic

DAILY_NAME = re.compile(r"^(events|turns|sessions)-(\d{4}-\d{2}-\d{2})\.jsonl$")  # journal files, flat or inside a month folder


def layouts_for(root: Path, ctx: Context, *, existing_only: bool = True) -> list[Layout]:
    """The log layouts of a project: one per enabled agent, only those whose log folder exists unless ``existing_only`` is false."""
    config = load_config(ctx, root)
    layouts = [Layout(root, agent, config) for agent in AGENTS]
    return [layout for layout in layouts if layout.log_dir.is_dir()] if existing_only else layouts


STAMP = re.compile(r"(?m)^## (?:User|Assistant)\b[^\n]*?_\((\d{4}-\d{2}-\d{2}T[0-9:.]+Z?)\)_")
TAIL_BYTES = 131072


def real_activity(history: Path) -> str:
    """When a session really last did something: the newest time stamp in the tail of its readable history ('' when there is none).
    The state's ``last_seen_at`` is refreshed whenever ``sync`` or ``install`` saves the session again, so it says when backfill last
    looked, not when the work happened."""
    try:
        with history.open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - TAIL_BYTES))
            tail = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    for stamp in reversed(STAMP.findall(tail)):
        moment = parse_time(stamp)
        if moment:
            return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return ""


def session_states(layout: Layout) -> list[dict[str, Any]]:
    """The saved state of every session, oldest activity first. ``last_seen_at`` is the session's real last activity (see ``real_activity``);
    the time backfill last saved it stays available as ``saved_at``."""
    states = [read_json(path) for path in layout.state.glob("*.json")] if layout.state.is_dir() else []
    states = [s for s in states if s.get("session_id")]
    for state in states:
        real = real_activity(layout.history_path(str(state["session_id"])))
        if real:
            state["saved_at"] = state.get("last_seen_at")
            state["last_seen_at"] = real
    states.sort(key=lambda s: str(s.get("last_seen_at") or ""))
    return states


# --- digest / resume -------------------------------------------------------------------------------------------


def last_exchange(history: Path) -> tuple[str, str]:
    """(last user prompt, tail of the last assistant text) from a readable history file."""
    try:
        text = history.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", ""
    blocks = re.split(r"(?m)^## ", text)[1:]
    user = assistant = ""
    for block in blocks:
        head, _, body = block.partition("\n")
        body = body.strip()
        if head.startswith("User") and body and not body.startswith("_(injected"):
            user = body
        elif head.startswith("Assistant"):
            prose = [
                line for line in body.splitlines()
                if line.strip() and not line.startswith(("**Tool", "<details", "</details", "```", "<summary"))
            ]
            candidate = "\n".join(prose).strip()
            if candidate:
                assistant = candidate
    return user, assistant


def _clip(text: str, limit: int, *, tail: bool = False) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return ("..." + text[-limit:]) if tail else (text[:limit] + "...")


def resume_digest(layout: Layout) -> str:
    """Short account of the most recent finished session in this log folder ('' when there is none)."""
    states = [s for s in session_states(layout) if int(s.get("turn_count") or 0) > 0]
    if not states:
        return ""
    state = states[-1]
    user, assistant = last_exchange(layout.history_path(str(state["session_id"])))
    lines = [
        f"- session {str(state['session_id'])[:8]} ({AGENT_LABEL[layout.agent]}, {state.get('turn_count')} turns, "
        f"last activity {str(state.get('last_seen_at') or '')[:16].replace('T', ' ')}): "
        f"{_clip(str(state.get('title') or state.get('first_prompt') or ''), 120)}"
    ]
    if user:
        lines.append(f"- last request: {_clip(user, 300)}")
    if assistant:
        lines.append(f"- last reply (end): {_clip(assistant, 400, tail=True)}")
    lines.append(f"- full history: {layout.history_path(str(state['session_id']))}")
    return "\n".join(lines)


def digest(root: Path, ctx: Context, sessions: int = 3) -> str:
    """Markdown hand-off of the latest sessions of the project, newest first, across agents."""
    rows: list[tuple[str, Layout, dict[str, Any]]] = []
    for layout in layouts_for(root, ctx):
        for state in session_states(layout):
            rows.append((str(state.get("last_seen_at") or ""), layout, state))
    rows.sort(key=lambda r: r[0], reverse=True)
    if not rows:
        return f"No logged sessions for {root}.\n"
    out = [f"# Recent sessions in {root.name}", ""]
    for _, layout, state in rows[:sessions]:
        user, assistant = last_exchange(layout.history_path(str(state["session_id"])))
        out += [
            f"## {AGENT_LABEL[layout.agent]} · {str(state['session_id'])[:8]} · {str(state.get('last_seen_at') or '')[:16].replace('T', ' ')}",
            f"- turns: {state.get('turn_count') or 0}, tool calls: {state.get('tool_calls') or 0}, model: {state.get('model') or '-'}",
            f"- started with: {_clip(str(state.get('first_prompt') or ''), 200) or '-'}",
        ]
        if user:
            out.append(f"- last request: {_clip(user, 300)}")
        if assistant:
            out.append(f"- last reply (end): {_clip(assistant, 500, tail=True)}")
        out += [f"- history: {layout.history_path(str(state['session_id']))}", ""]
    return "\n".join(out)


# --- summary ---------------------------------------------------------------------------------------------------


def summary(root: Path, ctx: Context, days: int = 14) -> dict[str, Any]:
    """Counts for ``backfill summary``: per agent the sessions, turns, tool calls, tokens and size of all logs, plus the number of
    sessions per day over the last ``days`` days and the most used models.
    """
    cutoff = datetime.now(UTC) - timedelta(days=days)
    per_agent: dict[str, Any] = {}
    per_day: Counter[str] = Counter()
    models: Counter[str] = Counter()
    for layout in layouts_for(root, ctx):
        states = session_states(layout)
        totals = {"sessions": len(states), "turns": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
        for state in states:
            for key in ("turns", "tool_calls", "input_tokens", "output_tokens", "cache_read_tokens"):
                totals[key] += int(state.get("turn_count" if key == "turns" else key) or 0)
            if state.get("model"):
                models[str(state["model"])] += 1
            seen = parse_time(state.get("last_seen_at"))
            if seen and seen >= cutoff:
                per_day[seen.strftime("%Y-%m-%d")] += 1
        totals["size_bytes"] = folder_size(layout.log_dir)
        per_agent[layout.agent] = totals
    return {"root": str(root), "agents": per_agent, "sessions_per_day": dict(sorted(per_day.items())), "models": dict(models.most_common(5)), "days": days}


# --- recap -----------------------------------------------------------------------------------------------------


def parse_since(text: str, now: datetime | None = None) -> datetime:
    """``today``, ``yesterday``, ``36h``, ``7d``, ``2w`` or ``YYYY-MM-DD`` as a moment in time (UTC)."""
    now = now or datetime.now(UTC)
    text = text.strip().lower()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if text == "today":
        return midnight
    if text == "yesterday":
        return midnight - timedelta(days=1)
    match = re.fullmatch(r"(\d+)\s*([hdw])", text)
    if match:
        unit = {"h": "hours", "d": "days", "w": "weeks"}[match.group(2)]
        return now - timedelta(**{unit: int(match.group(1))})
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as exc:
        raise ValueError(f"cannot read '{text}' as a time (use today, yesterday, 36h, 7d, 2w or YYYY-MM-DD)") from exc


def recap(ctx: Context, roots: list[Path], since: datetime) -> str:
    """Markdown overview of what happened since ``since`` in each project: one block per project, one line per session."""
    blocks: list[str] = []
    total_sessions = total_turns = 0
    for root in roots:
        lines: list[str] = []
        for layout in layouts_for(root, ctx):
            for state in session_states(layout):
                seen = parse_time(state.get("last_seen_at"))
                if not seen or seen < since:
                    continue
                total_sessions += 1
                turns = int(state.get("turn_count") or 0)
                total_turns += turns
                _, assistant = last_exchange(layout.history_path(str(state["session_id"])))
                title = str(state.get("title") or state.get("first_prompt") or "(untitled)").replace("\n", " ")
                lines.append(
                    f"- {seen.astimezone().strftime('%m-%d %H:%M')} **{layout.agent}** {_clip(title, 90)} - {turns} turns, "
                    f"{int(state.get('tool_calls') or 0)} tool calls"
                    + (f"\n  - ended with: {_clip(assistant, 220, tail=True)}" if assistant else "")
                )
        if lines:
            blocks.append(f"## {root.name}  \n`{root}`\n\n" + "\n".join(lines))
    if not blocks:
        return f"Nothing logged since {since.astimezone().strftime('%Y-%m-%d %H:%M')}."
    head = f"# Recap since {since.astimezone().strftime('%Y-%m-%d %H:%M')}\n\n{total_sessions} session(s), {total_turns} turn(s) in {len(blocks)} project(s).\n"
    return head + "\n" + "\n\n".join(blocks)


# --- search / show ---------------------------------------------------------------------------------------------


def search(root: Path, ctx: Context, query: str, *, limit: int = 30, agent: str | None = None) -> list[dict[str, Any]]:
    """Find ``query`` (case-insensitive) in the readable histories, newest history first; each hit names the agent, session, file, line
    and the clipped line. Stops after ``limit`` hits; ``agent`` restricts it to one agent.
    """
    needle = query.casefold()
    hits: list[dict[str, Any]] = []
    for layout in layouts_for(root, ctx):
        if agent and layout.agent != agent:
            continue
        for path in sorted(layout.history_files(), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if needle in line.casefold():
                    hits.append({"agent": layout.agent, "session": path.stem, "file": str(path), "line": number, "text": _clip(line.strip(), 160)})
                    if len(hits) >= limit:
                        return hits
    return hits


def find_history(root: Path, ctx: Context, prefix: str | None) -> Path | None:
    """History file of a session id prefix, or the most recent session's when ``prefix`` is empty."""
    candidates: list[tuple[str, Path]] = []
    for layout in layouts_for(root, ctx):
        for state in session_states(layout):
            session_id = str(state["session_id"])
            if not prefix or session_id.startswith(prefix):
                candidates.append((str(state.get("last_seen_at") or ""), layout.history_path(session_id)))
    candidates.sort(reverse=True)
    for _, path in candidates:
        if path.is_file():
            return path
    return None


# --- export / retention ----------------------------------------------------------------------------------------


def export_project(root: Path, ctx: Context, output: Path) -> dict[str, Any]:
    """Write every file of the project's log folders (temporary and lock files excluded) into the zip ``output``, with paths relative
    to the project. Raises ``FileNotFoundError`` when nothing is logged. Returns the archive path, file count and size.
    """
    layouts = layouts_for(root, ctx)
    if not layouts:
        raise FileNotFoundError(f"no backfill logs in {root}")
    count = 0
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for layout in layouts:
            for item in sorted(layout.log_dir.rglob("*")):
                if item.is_file() and not item.name.endswith((".tmp", ".lock")):
                    archive.write(item, item.relative_to(root).as_posix())
                    count += 1
    return {"archive": str(output), "files": count, "bytes": output.stat().st_size}


def retention_candidates(root: Path, ctx: Context, days: int, *, include_sessions: bool = False) -> list[Path]:
    """The files ``backfill retain`` would delete: daily journals older than ``days`` days and, with ``include_sessions``, every file
    of sessions whose last activity is older. Raises ``ValueError`` below one day.
    """
    if days < 1:
        raise ValueError("retention days must be at least 1")
    cutoff = datetime.now(UTC) - timedelta(days=days)
    doomed: list[Path] = []
    for layout in layouts_for(root, ctx):
        for path in layout.journal_files():
            match = DAILY_NAME.match(path.name)
            if match and datetime.strptime(match.group(2), "%Y-%m-%d").replace(tzinfo=UTC) < cutoff:
                doomed.append(path)
        if include_sessions:
            for state in session_states(layout):
                seen = parse_time(state.get("last_seen_at"))
                if seen and seen < cutoff:
                    doomed += list(layout.iter_session_files(str(state["session_id"])))
    return doomed


def apply_retention(paths: list[Path], root: Path) -> int:
    """Delete ``paths`` (refusing any outside ``root``), then remove month folders left empty. Returns how many were deleted."""
    import shutil

    removed = 0
    for path in paths:
        path.resolve().relative_to(root.resolve())  # never delete outside the project
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        removed += 1
    for path in {p.parent for p in paths}:  # month folders (and history/ etc.) left empty
        for folder in (path, path.parent):
            try:
                if folder.resolve() != root.resolve() and folder.is_dir() and not any(folder.iterdir()) and folder.name != "session_state":
                    folder.rmdir()
            except OSError:
                pass
    return removed


# --- secret audit ----------------------------------------------------------------------------------------------


def audit(root: Path, ctx: Context, *, fix: bool = False, include_transcripts: bool = False) -> dict[str, Any]:
    """Look for secrets in the log folders; ``fix`` redacts them in the journals and histories (and, only when
    asked, in the raw transcript copies - those are not edited by default because they are the agent's own record)."""
    redactor = redactor_for(load_config(ctx, root)) if load_config(ctx, root)["redact"]["enabled"] else Redactor(True)
    files: list[dict[str, Any]] = []
    for layout in layouts_for(root, ctx):
        for path in sorted(layout.log_dir.rglob("*")):
            if not path.is_file() or path.suffix not in {".md", ".jsonl", ".json"} or path.name == "README.md":
                continue
            raw = "transcripts" in path.relative_to(layout.log_dir).parts
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            found = redactor.count(text)
            if not found:
                continue
            entry = {"file": str(path), "findings": found, "raw_transcript": raw, "fixed": False}
            if fix and (not raw or include_transcripts):
                write_text_atomic(path, redactor.text(text))
                entry["fixed"] = True
            files.append(entry)
    return {"root": str(root), "files_with_findings": len(files), "total": sum(sum(f["findings"].values()) for f in files), "files": files}

