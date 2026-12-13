# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Codex: notify + lifecycle-hook handler, ``config.toml`` / ``hooks.json`` installation, and import of rollouts."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from backfill import __version__
from backfill.agents import session_context
from backfill.capture import MEGABYTE, git_snapshot, snapshot_files
from backfill.config import CODEX_PROFILES, load_config
from backfill.core import (
    Adapter,
    ingest_session,
    journal_event,
    metadata_snapshot,
    registry_touch,
    session_lock,
    turn_entry,
    write_index,
)
from backfill.layout import Layout
from backfill.redact import Redactor, redactor_for
from backfill.roots import find_root, skip_reason
from backfill.runtime import (
    INSTRUCTION_START,
    command_line,
    system_python,
    with_instruction_block,
    without_instruction_block,
)
from backfill.transcript import cut, fenced, preview
from backfill.util import (
    Context,
    append_jsonl,
    backup_to,
    iso_utc_now,
    read_json,
    record_error,
    same_path,
    write_json,
    write_text_atomic,
)

NAME = "codex"
CAPTURE_PROFILE_EVENTS: dict[str, tuple[str, ...]] = {
    "minimal": ("SessionStart", "SessionEnd"),
    "standard": ("SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "PostCompact", "SubagentStop", "Stop", "SessionEnd"),
    "full": (
        "SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact",
        "PostCompact", "SubagentStart", "SubagentStop", "Stop", "Interrupt", "SessionEnd",
    ),
}
SUPPORTED_EVENTS = set(CAPTURE_PROFILE_EVENTS["full"])
SYNC_EVENTS = {"Stop", "PreCompact", "PostCompact", "SubagentStop", "SessionEnd"}
LEGACY_NOTIFY_NAMES = {"codex_notify_router.py", "codex_notify_fanout.py", "codex_repo_router.py", "codex_notify.sh"}  # loggers backfill replaces
LEGACY_HANDLER_FILES = ("codex_repo_router.py",)
MANAGED_DESCRIPTION = "backfill lifecycle hooks."
STATUS_PREFIX = "backfill: "


def instructions_path(home: Path) -> Path:
    """A Codex home's user instruction file (``AGENTS.md``), where backfill's instruction block goes."""
    return home / "AGENTS.md"


# --- transcript (rollout) understanding -----------------------------------------------------------------------


def _payload(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    value = entry.get("payload")
    return value if isinstance(value, dict) else {}


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    parts: list[str] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
    return parts


def _is_real_user_text(text: str) -> bool:
    stripped = text.lstrip()
    return bool(stripped) and not stripped.startswith("<")  # <environment_context>, <user_instructions>, ...


class CodexAdapter:
    """The Codex side of logging: summarises and renders its rollout files (see ``Adapter`` in ``core``)."""
    name = NAME

    def summarize(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """Reduce the rollout entries to the session facts: the user and assistant messages, tool calls and results, the models used
        and the token usage (input without its cached part, output, and cache read).
        """
        users: list[str] = []
        assistants: list[str] = []
        calls: list[dict[str, str]] = []
        results = 0
        models: list[str] = []
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
        for entry in entries:
            kind, payload = entry.get("type"), _payload(entry)
            if kind == "turn_context" and payload.get("model"):
                models.append(str(payload["model"]))
            elif kind == "event_msg" and payload.get("type") == "token_count":
                last = (payload.get("info") or {}).get("last_token_usage") or {}
                cached = int(last.get("cached_input_tokens") or 0)
                usage["input_tokens"] += max(int(last.get("input_tokens") or 0) - cached, 0)
                usage["cache_read_tokens"] += cached
                usage["output_tokens"] += int(last.get("output_tokens") or 0)
            elif kind == "response_item":
                item = payload.get("type")
                if item == "message":
                    text = "\n".join(_texts(payload.get("content"))).strip()
                    if payload.get("role") == "user" and _is_real_user_text(text):
                        users.append(text[:2000])
                    elif payload.get("role") == "assistant" and text:
                        assistants.append(text[:2000])
                elif item in ("function_call", "custom_tool_call", "local_shell_call"):
                    calls.append({"tool_name": str(payload.get("name") or item), "input_preview": preview(payload.get("arguments") or payload.get("input"))})
                elif item in ("function_call_output", "custom_tool_call_output"):
                    results += 1
        return {
            "entry_count": len(entries),
            "title": "",
            "user_message_count": len(users),
            "assistant_message_count": len(assistants),
            "user_messages": users,
            "assistant_messages": assistants,
            "models": list(dict.fromkeys(models)),
            "usage": usage,
            "token_totals": usage,
            "tools_used": sorted({c["tool_name"] for c in calls}),
            "tool_calls": calls,
            "tool_result_count": results,
            "tool_error_count": 0,
        }

    def render(self, entries: list[dict[str, Any]], state: dict[str, Any], config: Mapping[str, Any]) -> str:
        """Render the rollout entries as the readable markdown history, applying the text, tool-input and tool-output limits and the
        ``exclude_tools`` setting.
        """
        text_limit = int(config.get("markdown_text_limit", 20000))
        input_limit = int(config.get("markdown_tool_input_limit", 2000))
        output_limit = int(config.get("markdown_tool_output_limit", 4000))
        excluded = set(config.get("exclude_tools") or [])
        names: dict[str, str] = state.setdefault("tool_names", {})
        parts: list[str] = []

        def heading(role: str, entry: Mapping[str, Any]) -> None:
            if state.get("role") == role:
                return
            state["role"] = role
            stamp = str(entry.get("timestamp") or "")
            parts.append(f"## {'User' if role == 'user' else 'Assistant'}{f'  _({stamp})_' if stamp else ''}\n")

        for entry in entries:
            if entry.get("type") != "response_item":
                continue
            payload = _payload(entry)
            kind = payload.get("type")
            if kind == "message":
                role = payload.get("role")
                text = "\n".join(_texts(payload.get("content"))).strip()
                if role == "user" and _is_real_user_text(text):
                    heading("user", entry)
                    parts.append(cut(text, text_limit) + "\n")
                elif role == "assistant" and text:
                    heading("assistant", entry)
                    parts.append(cut(text, text_limit) + "\n")
            elif kind == "reasoning":
                summary = "\n".join(_texts(payload.get("summary"))).strip()
                heading("assistant", entry)
                if summary:
                    parts.append(f"<details><summary>Reasoning</summary>\n\n{cut(summary, text_limit)}\n\n</details>\n")
            elif kind in ("function_call", "custom_tool_call", "local_shell_call"):
                heading("assistant", entry)
                name = str(payload.get("name") or kind)
                call_id = str(payload.get("call_id") or "")
                if call_id:
                    names[call_id] = name
                    while len(names) > 300:
                        names.pop(next(iter(names)))
                body = payload.get("arguments") or payload.get("input") or payload.get("action") or ""
                body = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, indent=2, default=str)
                parts.append(f"**Tool call:** `{name}`\n\n{fenced(cut(body, input_limit))}\n")
            elif kind in ("function_call_output", "custom_tool_call_output"):
                name = names.get(str(payload.get("call_id") or ""), "tool")
                output = payload.get("output")
                body = output if isinstance(output, str) else "\n".join(_texts(output))
                parts.append(f"**Tool result:** `{name}`\n")
                if name in excluded:
                    parts.append("_(output omitted: exclude_tools)_\n")
                elif body.strip():
                    parts.append(fenced(cut(body.strip(), output_limit)) + "\n")
        return "\n".join(parts)

    def sync_artifacts(
        self, layout: Layout, session_id: str, ctx: Context, transcript: Path | None, config: Mapping[str, Any], redactor: Redactor
    ) -> dict[str, int]:
        """Generated images of the session (manifest or copy, per ``capture.scratchpad``)."""
        capture = config["capture"]
        images = ctx.codex_home / "generated_images" / session_id
        return snapshot_files(images, layout.session_artifacts(session_id), "generated_images", capture["scratchpad"], int(capture["scratchpad_max_mb"]) * MEGABYTE, redactor)


ADAPTER: Adapter = CodexAdapter()


# --- locating rollouts -----------------------------------------------------------------------------------------


def rollout_dirs(ctx: Context) -> list[Path]:
    """The folders where Codex keeps rollout files: ``sessions`` and ``archived_sessions`` in its home."""
    return [ctx.codex_home / "sessions", ctx.codex_home / "archived_sessions"]


def read_session_meta(path: Path) -> dict[str, Any]:
    """The ``session_meta`` payload (id, cwd, ...) from the first line of a rollout file."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
        value = json.loads(first)
    except (OSError, ValueError):
        return {}
    if isinstance(value, dict) and value.get("type") == "session_meta" and isinstance(value.get("payload"), dict):
        return value["payload"]
    return {}


def find_rollout(ctx: Context, session_id: str) -> Path | None:
    """The rollout file of a session id (the last match by name), or ``None``."""
    for base in rollout_dirs(ctx):
        if base.is_dir():
            matches = sorted(base.rglob(f"rollout-*{session_id}*.jsonl"))
            if matches:
                return matches[-1]
    return None


def scan_rollouts(ctx: Context) -> list[tuple[Path, str, str]]:
    """Every rollout Codex has stored: (file, session id, working directory)."""
    found: list[tuple[Path, str, str]] = []
    for base in rollout_dirs(ctx):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("rollout-*.jsonl")):
            meta = read_session_meta(path)
            session_id, cwd = meta.get("id") or meta.get("session_id"), meta.get("cwd")
            if isinstance(session_id, str) and isinstance(cwd, str) and cwd:
                found.append((path, session_id, cwd))
    return found


def rollouts_for(root: Path, ctx: Context, scanned: list[tuple[Path, str, str]] | None = None) -> list[tuple[Path, str, str]]:
    """The rollouts that belong to a project: those whose working directory resolves to ``root``. ``scanned`` is a scan done earlier,
    so many projects can share one.
    """
    result = []
    for path, session_id, cwd in scanned if scanned is not None else scan_rollouts(ctx):
        found = find_root(cwd, ctx.env, ctx.home, ctx.shared_root) if Path(cwd).exists() else None
        if found is not None and same_path(found, root):
            result.append((path, session_id, cwd))
    return result


def unlogged_sessions(layout: Layout, ctx: Context) -> list[str]:
    """The ids of the project's Codex sessions that backfill has not saved yet (no state and no transcript copy)."""
    return [sid for _, sid, _ in rollouts_for(layout.root, ctx) if not layout.state_path(sid).exists() and not layout.transcript_path(sid).exists()]


# --- handler ---------------------------------------------------------------------------------------------------


def event_name(payload: Mapping[str, Any]) -> str:
    """The name of a Codex event payload (``type``, else ``hook_event_name``), or ``unknown``."""
    return str(payload.get("type") or payload.get("hook_event_name") or "unknown")


def session_identifier(payload: Mapping[str, Any], env: Mapping[str, str]) -> str:
    """The session id of a Codex event, taken from the environment or the payload (thread id first, then session id, then turn id)."""
    for candidate in (
        env.get("CODEX_THREAD_ID"), payload.get("thread-id"), payload.get("thread_id"), env.get("CODEX_SESSION_ID"),
        payload.get("session_id"), payload.get("turn-id"), payload.get("turn_id"),
    ):
        if candidate:
            return str(candidate)
    return "session-unknown"


def handle_payload(payload: Mapping[str, Any], ctx: Context | None = None, *, source: str = "hook") -> dict[str, Any] | None:
    """Process one Codex notify payload or lifecycle-hook event."""
    ctx = ctx or Context.from_environment()
    name = event_name(payload)
    is_turn = name == "agent-turn-complete"
    if not (is_turn or name in SUPPORTED_EVENTS):
        return None
    root = find_root(str(payload.get("cwd") or "") or None, ctx.env, ctx.home, ctx.shared_root)
    if root is None or skip_reason(root, ctx, NAME):
        return None

    config = load_config(ctx, root)
    redactor = redactor_for(config)
    layout = Layout(root, NAME, config)
    try:
        layout.ensure()
    except PermissionError:
        return None  # e.g. a session started in C:\Program Files: nothing can be written there, and that is not an error
    session_id = session_identifier(payload, ctx.env)
    cwd = str(payload.get("cwd") or "") or None
    with session_lock(layout, session_id):  # async hooks and the notify command of one session take turns
        return _process(payload, name, is_turn, source, ctx, root, config, redactor, layout, session_id, cwd)


def _process(payload, name, is_turn, source, ctx, root, config, redactor, layout, session_id, cwd):  # noqa: ANN001
    state = read_json(layout.state_path(session_id))
    first_time = not state

    transcript: Path | None = None
    if payload.get("transcript_path"):
        transcript = Path(str(payload["transcript_path"]))
    elif state.get("transcript_path"):
        transcript = Path(str(state["transcript_path"]))
    if (transcript is None or not transcript.is_file()) and (is_turn or name in SYNC_EVENTS):
        transcript = find_rollout(ctx, session_id)

    if config["capture"]["journal_events"] and not is_turn and name not in ("SessionStart", "SessionEnd"):
        journal_event(layout, {**payload, "session_id": session_id}, config, redactor)

    if first_time:
        write_json(
            layout.state_path(session_id),
            {
                "agent": NAME, "session_id": session_id, "first_seen_at": iso_utc_now(), "last_seen_at": iso_utc_now(),
                "turn_count": 0, "cwd": cwd, "model": payload.get("model"),
                "transcript_path": str(transcript) if transcript else None,
            },
        )
        append_jsonl(
            layout.daily("sessions"),
            {
                "timestamp_utc": iso_utc_now(), "event_type": "session-start", "agent": NAME, "session_id": session_id,
                "cwd": cwd, "source": source, "model": payload.get("model"), "metadata": metadata_snapshot(ctx.env, root), "repo": git_snapshot(root),
                "logger_version": __version__,
            },
        )
    elif payload.get("model") or transcript:
        state.update({"model": payload.get("model") or state.get("model"), "transcript_path": str(transcript) if transcript else state.get("transcript_path")})
        write_json(layout.state_path(session_id), state)

    output: dict[str, Any] | None = None
    if name == "SessionStart":
        context = session_context(layout, config)
        if context:
            output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}

    entries: list[dict[str, Any]] = []
    if is_turn or name in SYNC_EVENTS:
        state, entries = ingest_session(
            layout, ADAPTER, ctx, config, redactor, session_id, transcript, cwd=cwd,
            extra_state={"model": payload["model"]} if payload.get("model") else None,
        )

    if is_turn:
        turn_count = int(state.get("turn_count") or 0) + 1
        state["turn_count"] = turn_count
        write_json(layout.state_path(session_id), state)
        messages = payload.get("input-messages", [])
        messages = messages if isinstance(messages, list) else [messages]
        assistant = payload.get("last-assistant-message", "")
        assistant = assistant if isinstance(assistant, str) else str(assistant)
        summary = ADAPTER.summarize(entries)
        turn_entry(
            layout, session_id, turn_count, cwd, summary, git_snapshot(root),
            {
                "turn_id": payload.get("turn-id") or payload.get("turn_id"),
                "source": source,
                "input_messages": redactor.obj(messages),
                "last_assistant_message": redactor.text(assistant),
            },
            redactor,
        )
    elif name == "SessionEnd":
        append_jsonl(
            layout.daily("sessions"),
            {
                "timestamp_utc": iso_utc_now(), "event_type": "session-end", "agent": NAME, "session_id": session_id,
                "reason": payload.get("reason"), "turn_count": state.get("turn_count"),
            },
        )
    write_json(layout.log_dir / "latest-session.json", read_json(layout.state_path(session_id)))
    write_index(layout)
    registry_touch(ctx, root, NAME, session_id)
    if is_turn or name == "SessionEnd":
        try:
            from backfill import nudge

            nudge.consider(ctx, root, config, NAME, session_id, read_json(layout.state_path(session_id)) or {}, layout.history_path(session_id), ending=name == "SessionEnd")
        except Exception as exc:  # noqa: BLE001  the reminder never gets in the way of logging
            record_error(ctx, exc)
    return output


def run_previous_notify(previous: list[str], payload_text: str) -> None:
    """Hand the notify payload on to the command that was configured before backfill (best effort, detached)."""
    import subprocess

    try:
        subprocess.Popen([*previous, payload_text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


# --- config.toml / hooks.json ----------------------------------------------------------------------------------


def discover_homes(ctx: Context, *, extra: Iterable[Path] = (), jetbrains: bool = True) -> list[Path]:
    """Every Codex home to configure: the main one, ``extra`` ones, and with ``jetbrains`` the Codex homes of JetBrains IDEs found in
    their cache folders. Duplicates are removed.
    """
    homes = [ctx.codex_home, *extra]
    if jetbrains:
        env = ctx.env
        roots: list[Path] = []
        if os.name == "nt":
            roots += [Path(env[k]) / "JetBrains" for k in ("LOCALAPPDATA", "APPDATA") if env.get(k)]
        elif os.uname().sysname == "Darwin":
            roots.append(ctx.home / "Library" / "Caches" / "JetBrains")
        else:
            roots.append(ctx.home / ".cache" / "JetBrains")
        for base in roots:
            if base.is_dir():
                homes += [p for p in sorted(base.glob("*/aia/codex")) if p.is_dir()]
    unique: list[Path] = []
    for home in homes:
        resolved = home.expanduser().resolve()
        if not any(same_path(resolved, other) for other in unique):
            unique.append(resolved)
    return unique


def notify_command(ctx: Context, python_exe: str, previous: list[str] | None = None) -> list[str]:
    """The ``notify`` command backfill registers: the Python, the launcher and ``notify``; ``previous`` is kept chained behind it
    through ``--previous-notify``.
    """
    command = [python_exe, str(ctx.launcher), "notify"]
    if previous:
        command += ["--previous-notify", json.dumps(previous, separators=(",", ":"))]
    return command


def _base_name(part: str) -> str:
    """File name of a path written with either separator (a Windows config can be read on any OS)."""
    return re.split(r"[\\/]", part)[-1]


def is_backfill_notify(command: list[str]) -> bool:
    """Whether a notify command is backfill's own (it runs ``run.py`` with ``notify``)."""
    return "notify" in command and any(_base_name(part) == "run.py" for part in command)


def is_legacy_notify(command: list[str]) -> bool:
    """Whether a notify command runs one of the older Codex loggers."""
    return bool({_base_name(part).lower() for part in command} & LEGACY_NOTIFY_NAMES)


def parse_previous(command: list[str]) -> list[str] | None:
    """The command nested in a notify command's ``--previous-notify`` argument; ``None`` when it is missing or not a list of strings."""
    if "--previous-notify" not in command:
        return None
    index = command.index("--previous-notify")
    try:
        value = json.loads(command[index + 1])
    except (IndexError, ValueError):
        return None
    return value if isinstance(value, list) and all(isinstance(v, str) for v in value) else None


def chain_links(command: list[str]) -> list[list[str]]:
    """``[outer, inner, ...]``: a notify command and the commands nested through ``--previous-notify``.

    Codex's own Computer Use plugin writes ``[exe, "turn-ended", "--previous-notify", "<json>"]``, so loggers sit
    *inside* a wrapper they must keep.
    """
    links, current = [], command
    while len(links) < 8:
        links.append(current)
        nested = parse_previous(current)
        if nested is None:
            break
        current = nested
    return links


def with_previous(command: list[str], previous: list[str] | None) -> list[str]:
    """``command`` with its ``--previous-notify`` argument set to ``previous`` (or removed when None)."""
    if "--previous-notify" in command:
        index = command.index("--previous-notify")
        head, tail = command[:index], command[index + 2:]
    else:
        head, tail = list(command), []
    return [*head, "--previous-notify", json.dumps(previous, separators=(",", ":")), *tail] if previous else [*head, *tail]


def rebuild_chain(links: list[list[str]]) -> list[str]:
    """Put a notify chain back together from its links, outermost first, each link keeping the next one as its ``--previous-notify``."""
    result = links[-1]
    for outer in reversed(links[:-1]):
        result = with_previous(outer, result)
    return result


def managed_index(links: list[list[str]]) -> int | None:
    """The position of the first link in a notify chain that is backfill's or an older logger's; ``None`` when there is none."""
    for index, link in enumerate(links):
        if is_backfill_notify(link) or is_legacy_notify(link):
            return index
    return None


def unwrap_legacy(command: list[str]) -> list[str] | None:
    """The foreign command kept behind a (backfill or old-logger) link of the chain, if any."""
    links = chain_links(command)
    index = managed_index(links)
    return links[index + 1] if index is not None and index + 1 < len(links) else None


def parse_notify(content: str) -> tuple[list[str] | None, re.Match[str] | None]:
    """The ``notify`` command of a ``config.toml`` text and the regex match of its line; ``(None, None)`` when there is none. Raises
    ``ValueError`` when it is not an array of strings.
    """
    match = re.search(r"(?m)^notify[ \t]*=[ \t]*(\[[^\r\n]*\])[ \t]*$", content)
    if not match:
        return None, None
    try:
        parsed = tomllib.loads(f"notify = {match.group(1)}\n").get("notify")
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot parse the existing notify setting: {exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(v, str) for v in parsed):
        raise ValueError("the existing notify setting is not an array of strings")
    return parsed, match


def merge_notify(content: str, ctx: Context, python_exe: str) -> tuple[str, str, list[str] | None]:
    """New config.toml text, a status word, and the foreign command that is kept chained (or None)."""
    existing, match = parse_notify(content)
    if existing is None or match is None:
        line = f"notify = {json.dumps(notify_command(ctx, python_exe))}"
        return line + ("\n\n" + content.lstrip() if content.strip() else "\n"), "added", None
    links = chain_links(existing)
    index = managed_index(links)
    if index is None:  # a foreign command: keep it, chain it behind backfill
        previous, status = existing, "chained-after-existing"
        desired = notify_command(ctx, python_exe, previous)
    else:  # replace our (or an old logger's) link in place; wrappers around it stay outermost
        status = "updated" if is_backfill_notify(links[index]) else "replaced-old-logger"
        previous = links[index + 1] if index + 1 < len(links) else None
        replacement = notify_command(ctx, python_exe, previous)
        desired = rebuild_chain([*links[:index], replacement])
    if existing == desired:
        return content, "already-configured", previous
    return content[: match.start()] + f"notify = {json.dumps(desired)}" + content[match.end():], status, previous


def lifecycle_handler(ctx: Context, python_exe: str, event: str) -> dict[str, Any]:
    """The hook handler registered for one Codex lifecycle event; every event except start and end runs asynchronously."""
    command = command_line([python_exe, str(ctx.launcher), "hook", NAME])
    handler: dict[str, Any] = {
        "type": "command", "command": command, "commandWindows": command, "timeout": 30,
        "statusMessage": f"{STATUS_PREFIX}{event}",
    }
    if event not in {"SessionStart", "SessionEnd"}:
        handler["async"] = True
    return handler


def _is_managed_handler(handler: Any) -> bool:
    if not isinstance(handler, dict):
        return False
    command = str(handler.get("commandWindows") or handler.get("command") or "").replace("/", "\\").lower()
    status = str(handler.get("statusMessage") or "")
    ours = status.startswith(STATUS_PREFIX) and "run.py" in command and " hook codex" in command
    legacy = any(name in command for name in LEGACY_HANDLER_FILES) and (
        status == "Attaching repository logger" or status.startswith("Logging Codex ")
    )
    return ours or legacy


def merge_lifecycle_hooks(existing: dict[str, Any], ctx: Context, python_exe: str, profile: str) -> tuple[dict[str, Any], str]:
    """Add backfill's handlers for the events of the capture ``profile`` to a ``hooks.json`` content, replacing earlier copies and
    older loggers' handlers and leaving other hooks alone. Returns the new content and ``updated`` or ``already-configured``; raises
    ``ValueError`` for an unknown profile or a malformed file.
    """
    if profile not in CODEX_PROFILES:
        raise ValueError(f"unknown capture profile: {profile}")
    result = json.loads(json.dumps(existing))
    hooks = result.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks.json: 'hooks' must be an object")
    selected = set(CAPTURE_PROFILE_EVENTS[profile])
    for event in sorted(SUPPORTED_EVENTS):
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"hooks.json: {event} must be an array")
        kept = [
            g for g in groups
            if not (isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(_is_managed_handler(h) for h in g["hooks"]))
        ]
        if event in selected:
            group: dict[str, Any] = {"hooks": [lifecycle_handler(ctx, python_exe, event)]}
            if event == "SessionStart":
                group["matcher"] = "startup|resume|clear|compact"
            kept.append(group)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not hooks:
        result.pop("hooks", None)
    elif not result.get("description"):
        result["description"] = MANAGED_DESCRIPTION
    return result, "updated" if result != existing else "already-configured"


def strip_lifecycle_hooks(existing: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Remove backfill's and the older loggers' handlers from a ``hooks.json`` content. Returns the new content and how many handlers
    were removed.
    """
    result = json.loads(json.dumps(existing))
    hooks = result.get("hooks")
    removed = 0
    if isinstance(hooks, dict):
        for event in list(hooks):
            groups = hooks[event]
            if not isinstance(groups, list):
                continue
            kept = [
                g for g in groups
                if not (isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(_is_managed_handler(h) for h in g["hooks"]))
            ]
            removed += len(groups) - len(kept)
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not hooks:
            result.pop("hooks", None)
            if result.get("description") == MANAGED_DESCRIPTION:
                result.pop("description")
    return result, removed


def _load_hooks(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.read_bytes().strip():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"cannot parse {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def install(
    ctx: Context, *, python_exe: str | None = None, instructions: bool = True, profile: str = "standard",
    homes: list[Path] | None = None, dry_run: bool = False,
) -> dict[str, Any]:
    """Register backfill in every Codex home: the ``notify`` entry (an existing foreign command stays chained behind it), the lifecycle
    hooks of the capture ``profile`` and the instruction block, backing up each changed file first. With ``dry_run`` nothing is
    written. Returns what was or would be changed per home.
    """
    python_exe = python_exe or system_python()
    targets = homes or discover_homes(ctx)
    report: dict[str, Any] = {"agent": NAME, "profile": profile, "homes": []}
    manifest = read_json(ctx.shared_root / "install.json")
    for home in targets:
        config_path, hooks_path = home / "config.toml", home / "hooks.json"
        content = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        new_content, notify_status, previous = merge_notify(content, ctx, python_exe)
        existing_hooks = _load_hooks(hooks_path)
        new_hooks, hooks_status = merge_lifecycle_hooks(existing_hooks, ctx, python_exe, profile)
        entry = {"home": str(home), "notify": notify_status, "lifecycle_hooks": hooks_status, "chained_command": previous}
        if not dry_run:
            home.mkdir(parents=True, exist_ok=True)
            if new_content != content:
                entry["config_backup"] = str(backup_to(config_path, ctx.shared_root / "backups") or "")
                write_text_atomic(config_path, new_content)
            if new_hooks != existing_hooks:
                entry["hooks_backup"] = str(backup_to(hooks_path, ctx.shared_root / "backups") or "")
                write_text_atomic(hooks_path, json.dumps(new_hooks, ensure_ascii=False, indent=2) + "\n")
            if instructions:
                path = instructions_path(home)
                current = path.read_text(encoding="utf-8") if path.exists() else ""
                updated = with_instruction_block(current)
                if updated != current:
                    entry["instructions_backup"] = str(backup_to(path, ctx.shared_root / "backups") or "")
                    write_text_atomic(path, updated)
        report["homes"].append(entry)
    if not dry_run:
        manifest["codex"] = {"homes": [str(h) for h in targets], "profile": profile, "installed_at": iso_utc_now()}
        write_json(ctx.shared_root / "install.json", {**manifest, "version": __version__, "python": python_exe})
    return report


def uninstall(ctx: Context) -> dict[str, Any]:
    """Remove the notify entry (restoring any chained command), lifecycle hooks and the instruction block from every home."""
    recorded = [Path(p) for p in (read_json(ctx.shared_root / "install.json").get("codex") or {}).get("homes", [])]
    report: dict[str, Any] = {"agent": NAME, "homes": []}
    for home in discover_homes(ctx, extra=recorded):
        entry: dict[str, Any] = {"home": str(home), "notify_removed": False, "hooks_removed": 0, "instructions_removed": False}
        config_path = home / "config.toml"
        if config_path.exists():
            content = config_path.read_text(encoding="utf-8")
            existing, match = parse_notify(content)
            links = chain_links(existing) if existing is not None else []
            index = next((i for i, link in enumerate(links) if is_backfill_notify(link)), None)
            if existing is not None and match is not None and index is not None:
                kept = links[index + 1] if index + 1 < len(links) else None
                restored = kept  # wrappers around our link lose their --previous-notify (or get what we had chained)
                for outer in reversed(links[:index]):
                    restored = with_previous(outer, restored)
                replacement = f"notify = {json.dumps(restored)}" if restored else ""
                new = content[: match.start()] + replacement + content[match.end():]
                backup_to(config_path, ctx.shared_root / "backups")
                write_text_atomic(config_path, new.lstrip("\n") if not restored else new)
                entry["notify_removed"] = True
        hooks_path = home / "hooks.json"
        if hooks_path.exists():
            existing_hooks = _load_hooks(hooks_path)
            stripped, removed = strip_lifecycle_hooks(existing_hooks)
            if removed:
                backup_to(hooks_path, ctx.shared_root / "backups")
                write_text_atomic(hooks_path, json.dumps(stripped, ensure_ascii=False, indent=2) + "\n")
            entry["hooks_removed"] = removed
        path = instructions_path(home)
        if path.exists():
            text = path.read_text(encoding="utf-8")
            cleaned = without_instruction_block(text)
            if cleaned != text:
                backup_to(path, ctx.shared_root / "backups")
                write_text_atomic(path, cleaned)
                entry["instructions_removed"] = True
        report["homes"].append(entry)
    return report


def installation(ctx: Context) -> dict[str, Any]:
    """The state of the Codex installation as a dict: per home whether it exists, the notify state, the registered lifecycle hooks, the
    instruction block and any problem reading its files.
    """
    homes = []
    for home in discover_homes(ctx):
        info: dict[str, Any] = {"home": str(home), "exists": home.is_dir(), "notify": "missing", "hooks_registered": [], "error": None}
        try:
            config_path = home / "config.toml"
            existing, _ = parse_notify(config_path.read_text(encoding="utf-8")) if config_path.exists() else (None, None)
            if existing is not None:
                links = chain_links(existing)
                ours = next((link for link in links if is_backfill_notify(link)), None)
                info["notify"] = "backfill" if ours else ("old-logger" if any(is_legacy_notify(link) for link in links) else "other")
                info["chained_command"] = parse_previous(ours) if ours else None
            hooks = _load_hooks(home / "hooks.json").get("hooks", {})
            if isinstance(hooks, dict):
                info["hooks_registered"] = [
                    e for e in CAPTURE_PROFILE_EVENTS["full"]
                    if isinstance(hooks.get(e), list)
                    and any(isinstance(g, dict) and any(_is_managed_handler(h) for h in g.get("hooks", [])) for g in hooks[e])
                ]
            path = instructions_path(home)
            info["instructions_present"] = path.exists() and INSTRUCTION_START in path.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            info["error"] = str(exc)
        homes.append(info)
    return {"agent": NAME, "homes": homes}


# --- existing history ------------------------------------------------------------------------------------------


def backfill(root: Path, ctx: Context, rollouts: list[tuple[Path, str, str]] | None = None) -> dict[str, Any]:
    """Save the existing Codex sessions of ``root`` into its log folder."""
    config = load_config(ctx, root)
    layout = Layout(root, NAME, config)
    redactor = redactor_for(config)
    items = rollouts if rollouts is not None else rollouts_for(root, ctx)
    summary: dict[str, Any] = {"agent": NAME, "root": str(root), "log_dir": str(layout.log_dir), "sessions": []}
    if not items:
        summary["note"] = "no Codex history found for this project"
        return summary
    layout.ensure()
    for path, session_id, cwd in items:
        previous_turns = int(read_json(layout.state_path(session_id)).get("turn_count") or 0)
        state, entries = ingest_session(
            layout, ADAPTER, ctx, config, redactor, session_id, path, full=True, cwd=cwd,
            extra_state={"backfilled": True, "turn_count": previous_turns},
        )
        stats = ADAPTER.summarize(entries)
        if not previous_turns:  # Codex notifies per turn; a backfilled session has no live count, so use its prompts
            state["turn_count"] = stats["user_message_count"]
            write_json(layout.state_path(session_id), state)
        append_jsonl(
            layout.daily("sessions"),
            {
                "timestamp_utc": iso_utc_now(), "event_type": "backfill", "agent": NAME, "session_id": session_id,
                "transcript_bytes": state.get("processed_bytes"), "user_message_count": stats["user_message_count"],
                "assistant_message_count": stats["assistant_message_count"], "tools_used": stats["tools_used"],
            },
        )
        summary["sessions"].append({"session_id": session_id, "user_messages": stats["user_message_count"]})
    write_index(layout)
    registry_touch(ctx, root, NAME)
    return summary


def backfill_all(ctx: Context) -> dict[str, Any]:
    """Save the earlier Codex sessions of every project found in the rollouts, grouping them by project; sessions whose folder is gone
    or whose project is skipped are listed with the reason.
    """
    grouped: dict[Path, list[tuple[Path, str, str]]] = {}
    skipped: list[dict[str, str]] = []
    for item in scan_rollouts(ctx):
        cwd = item[2]
        if not Path(cwd).is_dir():
            skipped.append({"source": str(item[0]), "reason": "working directory missing"})
            continue
        root = find_root(cwd, ctx.env, ctx.home, ctx.shared_root)
        reason = skip_reason(root, ctx, NAME) if root else "no project root"
        if root is None or reason:
            skipped.append({"source": str(item[0]), "reason": reason})
            continue
        grouped.setdefault(root, []).append(item)
    return {"projects": [backfill(root, ctx, items) for root, items in grouped.items()], "skipped": skipped}
