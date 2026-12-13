# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Claude Code: hook handler, ``~/.claude/settings.json`` installation, and import of existing history."""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from backfill import __version__
from backfill import transcript as tr
from backfill.agents import session_context
from backfill.capture import MEGABYTE, git_snapshot, mirror_tree, scratch_dirs, snapshot_files
from backfill.config import load_config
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
    hook_parts,
    system_python,
    with_instruction_block,
    without_instruction_block,
)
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

NAME = "claude"
HOOK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "Notification",
    "Stop",
    "SubagentStop",
    "PreCompact",
    "SessionEnd",
)
SYNC_EVENTS = ("Stop", "SubagentStop", "PreCompact", "SessionEnd")  # transcript copied, history extended
HOOK_TIMEOUT_SECONDS = 30
LEGACY_COMMAND_MARKERS = ("claude_logger_launcher.py", "claude_repo_logger.py")  # the loggers backfill replaces
UNSET = "<unset>"
CLAUDE_DEFAULT_CLEANUP_DAYS = 30
CWD_SCAN_LINES = 80


def settings_path(ctx: Context) -> Path:
    """Claude Code's user settings file (``settings.json`` in the Claude home)."""
    return ctx.claude_home / "settings.json"


def memory_path(ctx: Context) -> Path:
    """Claude Code's user instruction file (``CLAUDE.md`` in the Claude home), where backfill's instruction block goes."""
    return ctx.claude_home / "CLAUDE.md"


def project_dir_name(path: Path) -> str:
    """How Claude Code names a project's folder under ``~/.claude/projects``."""
    import re

    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


# --- adapter ---------------------------------------------------------------------------------------------------


class ClaudeAdapter:
    """The Claude Code side of logging: summarises and renders its transcripts and copies the files it produces besides them (see
    ``Adapter`` in ``core``).
    """
    name = NAME

    def summarize(self, entries: list[dict[str, Any]]) -> dict[str, Any]:
        """The transcript summary plus ``token_totals``: input tokens (cache creation included), output tokens and cache-read tokens."""
        stats = tr.summarize_entries(entries)
        usage = stats["usage"]
        stats["token_totals"] = {
            "input_tokens": usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "cache_read_tokens": usage.get("cache_read_input_tokens", 0),
        }
        return stats

    def render(self, entries: list[dict[str, Any]], state: dict[str, Any], config: Mapping[str, Any]) -> str:
        """Render the transcript entries as the readable markdown history."""
        return tr.render_markdown(entries, state, config)

    def sync_artifacts(
        self, layout: Layout, session_id: str, ctx: Context, transcript: Path | None, config: Mapping[str, Any], redactor: Redactor
    ) -> dict[str, int]:
        """Edit backups, todo lists, the folder next to the transcript (subagents) and the scratchpad (manifest or copy)."""
        copied: dict[str, int] = {}
        target = layout.session_artifacts(session_id)
        sources: list[tuple[str, Path]] = [("file-history", ctx.claude_home / "file-history" / session_id)]
        if transcript is not None:
            sources.append(("session", transcript.with_suffix("")))
        for name, source in sources:
            if source.is_dir():
                count = mirror_tree(source, target / name)
                if count:
                    copied[name] = count
        todos = ctx.claude_home / "todos"
        if todos.is_dir():
            count = 0
            for item in todos.glob(f"{session_id}*.json"):
                destination = target / "todos" / item.name
                try:
                    if not destination.exists() or destination.stat().st_size != item.stat().st_size:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(item, destination)
                        count += 1
                except OSError:
                    continue
            if count:
                copied["todos"] = count
        capture = config["capture"]
        for scratch in scratch_dirs(ctx.env, session_id):
            copied.update(snapshot_files(scratch, target, "scratchpad", capture["scratchpad"], int(capture["scratchpad_max_mb"]) * MEGABYTE, redactor))
        return copied


ADAPTER: Adapter = ClaudeAdapter()


# --- hook ------------------------------------------------------------------------------------------------------


def handle_event(payload: Mapping[str, Any], ctx: Context | None = None) -> dict[str, Any] | None:
    """Process one hook event; returns the JSON Claude Code should read on stdout, if any."""
    ctx = ctx or Context.from_environment()
    event = str(payload.get("hook_event_name") or "")
    if event not in HOOK_EVENTS:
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
    session_id = str(payload.get("session_id") or "session-unknown")
    transcript = Path(str(payload["transcript_path"])) if payload.get("transcript_path") else None
    cwd = str(payload.get("cwd") or "") or None
    with session_lock(layout, session_id):  # async/overlapping hooks of one session take turns
        return _process(payload, event, ctx, root, config, redactor, layout, session_id, transcript, cwd)


def _process(payload, event, ctx, root, config, redactor, layout, session_id, transcript, cwd):  # noqa: ANN001

    if config["capture"]["journal_events"] and event not in ("SessionStart", "SessionEnd"):
        journal_event(layout, payload, config, redactor)

    if event == "SessionStart":
        first_time = not layout.state_path(session_id).exists()
        append_jsonl(
            layout.daily("sessions"),
            {
                "timestamp_utc": iso_utc_now(),
                "event_type": "session-start",
                "agent": NAME,
                "session_id": session_id,
                "source": payload.get("source"),
                "model": payload.get("model"),
                "cwd": cwd,
                "transcript_path": payload.get("transcript_path"),
                "first_seen": first_time,
                "metadata": metadata_snapshot(ctx.env, root),
                "repo": git_snapshot(root),
                "logger_version": __version__,
            },
        )
        context = session_context(layout, config)  # computed before this session joins the index
        if first_time:
            write_json(
                layout.state_path(session_id),
                {
                    "agent": NAME,
                    "session_id": session_id,
                    "first_seen_at": iso_utc_now(),
                    "last_seen_at": iso_utc_now(),
                    "turn_count": 0,
                    "cwd": cwd,
                    "transcript_path": payload.get("transcript_path"),
                },
            )
        registry_touch(ctx, root, NAME, session_id)
        write_index(layout)
        if not context:
            return None
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}

    if event not in SYNC_EVENTS:
        return None

    state, entries = ingest_session(layout, ADAPTER, ctx, config, redactor, session_id, transcript, cwd=cwd)
    if event == "Stop":
        turn_count = int(state.get("turn_count") or 0) + 1
        state["turn_count"] = turn_count
        write_json(layout.state_path(session_id), state)
        turn_entry(
            layout,
            session_id,
            turn_count,
            cwd,
            ADAPTER.summarize(entries),
            git_snapshot(root),
            {"permission_mode": payload.get("permission_mode")},
            redactor,
        )
    elif event == "SessionEnd":
        append_jsonl(
            layout.daily("sessions"),
            {
                "timestamp_utc": iso_utc_now(),
                "event_type": "session-end",
                "agent": NAME,
                "session_id": session_id,
                "reason": payload.get("reason"),
                "turn_count": state.get("turn_count"),
            },
        )
    write_json(layout.log_dir / "latest-session.json", read_json(layout.state_path(session_id)))
    if event in ("Stop", "SessionEnd"):
        write_index(layout)
        registry_touch(ctx, root, NAME, session_id)
        _nudge(ctx, root, config, layout, session_id, event == "SessionEnd")
    return None


def _nudge(ctx, root, config, layout, session_id, ending):  # noqa: ANN001
    """The capture reminder never gets in the way of logging: a failure is recorded and the hook goes on."""
    try:
        from backfill import nudge

        nudge.consider(ctx, root, config, NAME, session_id, read_json(layout.state_path(session_id)) or {}, layout.history_path(session_id), ending=ending)
    except Exception as exc:  # noqa: BLE001
        record_error(ctx, exc)


# --- settings.json ---------------------------------------------------------------------------------------------


def hook_command(ctx: Context, python_exe: str) -> str:
    """The command line registered for every Claude Code hook event: the launcher with ``hook claude``, quoted for the shell Claude
    Code uses.
    """
    return command_line(hook_parts(ctx, python_exe, "hook", NAME), bash_style=True)


def is_backfill_command(command: str, ctx: Context | None = None) -> bool:
    """Whether a hook command is backfill's own (it runs ``run.py`` with ``hook claude``)."""
    return " hook claude" in command and "run.py" in command


def is_legacy_command(command: str) -> bool:
    """Whether a hook command belongs to one of the older Claude loggers backfill replaces."""
    return any(marker in command for marker in LEGACY_COMMAND_MARKERS)


def _group_has(group: Any, predicate) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hooks, list) and any(isinstance(h, dict) and predicate(str(h.get("command", ""))) for h in hooks)


def load_settings(path: Path) -> dict[str, Any]:
    """Read a settings file as a dict; ``{}`` when it does not exist. A file that is not valid JSON, or not a JSON object, raises, so
    the install stops and never overwrites it.
    """
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))  # invalid JSON must stop the install, not be overwritten
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a JSON object")
    return value


def merge_hooks(settings: dict[str, Any], command: str) -> dict[str, Any]:
    """Register ``command`` for every hook event in the settings, replacing backfill's earlier entry and removing older loggers; other
    hooks stay. Raises ``ValueError`` when ``hooks`` is not an object.
    """
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings.json: 'hooks' must be an object")
    for event in HOOK_EVENTS:
        groups = [
            g
            for g in hooks.get(event, [])
            if not _group_has(g, is_backfill_command) and not _group_has(g, is_legacy_command)
        ]
        groups.append({"matcher": "", "hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT_SECONDS}]})
        hooks[event] = groups
    return settings


def strip_hooks(settings: dict[str, Any]) -> int:
    """Remove backfill's and the older loggers' hook entries from the settings, dropping empty events and an empty ``hooks`` key.
    Returns how many entries were removed.
    """
    removed = 0
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = [g for g in groups if not _group_has(g, is_backfill_command) and not _group_has(g, is_legacy_command)]
        removed += len(groups) - len(kept)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return removed


def registered_events(settings: dict[str, Any]) -> list[str]:
    """The hook events that have backfill's hook registered, in the standard order."""
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        return []
    return [
        e for e in HOOK_EVENTS if isinstance(hooks.get(e), list) and any(_group_has(g, is_backfill_command) for g in hooks[e])
    ]


def has_legacy_hooks(settings: dict[str, Any]) -> bool:
    """Whether the settings still register an older logger's hook."""
    hooks = settings.get("hooks", {})
    return isinstance(hooks, dict) and any(
        isinstance(groups, list) and any(_group_has(g, is_legacy_command) for g in groups) for groups in hooks.values()
    )


def install(
    ctx: Context, *, python_exe: str | None = None, instructions: bool = True, retain_days: int | None = None, dry_run: bool = False
) -> dict[str, Any]:
    """Register backfill's hooks in Claude Code's settings and add the instruction block to ``CLAUDE.md``, backing up each file first;
    ``retain_days`` also sets Claude's own transcript retention (the previous value is saved for uninstall). With ``dry_run`` only
    the report is built. Returns what was or would be changed.
    """
    command = hook_command(ctx, python_exe or system_python())
    settings = load_settings(settings_path(ctx))
    migrated_legacy = has_legacy_hooks(settings)
    settings = merge_hooks(settings, command)
    manifest = read_json(ctx.shared_root / "install.json")
    if retain_days is not None:
        if retain_days < 1:
            raise ValueError("--retain-days must be a positive number of days")
        saved = manifest.setdefault("claude", {})
        if "previous_cleanup_period_days" not in saved:
            saved["previous_cleanup_period_days"] = load_settings(settings_path(ctx)).get("cleanupPeriodDays", UNSET)
        settings["cleanupPeriodDays"] = retain_days
    report: dict[str, Any] = {
        "agent": NAME,
        "settings": str(settings_path(ctx)),
        "events": list(HOOK_EVENTS),
        "command": command,
        "instructions": str(memory_path(ctx)) if instructions else None,
        "replaced_legacy_logger": migrated_legacy,
        "cleanup_period_days": settings.get("cleanupPeriodDays"),
    }
    if dry_run:
        return report
    ctx.claude_home.mkdir(parents=True, exist_ok=True)
    report["settings_backup"] = str(backup_to(settings_path(ctx), ctx.shared_root / "backups") or "")
    write_json(settings_path(ctx), settings)
    if instructions:
        current = memory_path(ctx).read_text(encoding="utf-8") if memory_path(ctx).exists() else ""
        updated = with_instruction_block(current)
        if updated != current:
            report["instructions_backup"] = str(backup_to(memory_path(ctx), ctx.shared_root / "backups") or "")
            write_text_atomic(memory_path(ctx), updated)
    write_json(ctx.shared_root / "install.json", {**manifest, **_manifest_update(ctx, manifest, command, python_exe)})
    return report


def _manifest_update(ctx: Context, manifest: dict[str, Any], command: str, python_exe: str | None) -> dict[str, Any]:
    claude = dict(manifest.get("claude") or {})
    claude.update({"command": command, "installed_at": iso_utc_now()})
    return {"version": __version__, "python": python_exe or system_python(), "claude": claude}


def uninstall(ctx: Context) -> dict[str, Any]:
    """Remove backfill's hooks and instruction block, restore the retention setting changed by ``install`` and back up each file first.
    Returns the counts removed.
    """
    report: dict[str, Any] = {"agent": NAME, "hooks_removed": 0, "instructions_removed": False}
    manifest = read_json(ctx.shared_root / "install.json")
    saved = manifest.get("claude") or {}
    if settings_path(ctx).exists():
        settings = load_settings(settings_path(ctx))
        removed = strip_hooks(settings)
        restored = "previous_cleanup_period_days" in saved
        if restored:
            previous = saved["previous_cleanup_period_days"]
            if previous == UNSET:
                settings.pop("cleanupPeriodDays", None)
            else:
                settings["cleanupPeriodDays"] = previous
            report["cleanup_period_restored"] = previous
        if removed or restored:
            backup_to(settings_path(ctx), ctx.shared_root / "backups")
            write_json(settings_path(ctx), settings)
        report["hooks_removed"] = removed
    if memory_path(ctx).exists():
        text = memory_path(ctx).read_text(encoding="utf-8")
        cleaned = without_instruction_block(text)
        if cleaned != text:
            backup_to(memory_path(ctx), ctx.shared_root / "backups")
            write_text_atomic(memory_path(ctx), cleaned)
            report["instructions_removed"] = True
    return report


def installation(ctx: Context) -> dict[str, Any]:
    """The state of the Claude Code installation as a dict: whether the home exists, which hook events are registered and whether all
    are, older loggers, the instruction block, the retention setting and any problem reading the settings.
    """
    try:
        settings, error = load_settings(settings_path(ctx)), None
    except (OSError, ValueError) as exc:
        settings, error = {}, str(exc)
    events = registered_events(settings)
    cleanup = settings.get("cleanupPeriodDays")
    memory = memory_path(ctx)
    return {
        "agent": NAME,
        "home": str(ctx.claude_home),
        "home_exists": ctx.claude_home.is_dir(),
        "hooks_registered": events,
        "all_hooks_registered": events == list(HOOK_EVENTS),
        "legacy_hooks": has_legacy_hooks(settings),
        "instructions_present": memory.exists() and INSTRUCTION_START in memory.read_text(encoding="utf-8"),
        "cleanup_period_days": cleanup if cleanup is not None else f"{CLAUDE_DEFAULT_CLEANUP_DAYS} (Claude Code default)",
        "settings_error": error,
    }


# --- existing history ------------------------------------------------------------------------------------------


def recover_cwd(source_dir: Path) -> str | None:
    """The working directory a project folder of ``~/.claude/projects`` belongs to (its name is lossy)."""
    for transcript in sorted(source_dir.glob("*.jsonl")):
        try:
            with transcript.open("r", encoding="utf-8", errors="replace") as handle:
                for index, raw in enumerate(handle):
                    if index >= CWD_SCAN_LINES:
                        break
                    try:
                        value = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(value, dict) and isinstance(value.get("cwd"), str) and value["cwd"]:
                        return value["cwd"]
        except OSError:
            continue
    return None


def source_dirs_for(root: Path, ctx: Context) -> list[Path]:
    """History folders of ``root``: its own, plus those of sub-folders where sessions were started."""
    projects = ctx.claude_home / "projects"
    exact = projects / project_dir_name(root)
    found: list[Path] = [exact] if exact.is_dir() else []
    if projects.is_dir():
        prefix = project_dir_name(root) + "-"
        for candidate in sorted(projects.iterdir()):
            if not candidate.is_dir() or candidate == exact or not candidate.name.startswith(prefix):
                continue
            cwd = recover_cwd(candidate)
            if cwd and same_path(find_root(cwd, ctx.env, ctx.home, ctx.shared_root) or Path(cwd), root):
                found.append(candidate)
    return found


def unlogged_sessions(layout: Layout, ctx: Context) -> list[str]:
    """Session ids Claude Code still has for this project that are not saved yet."""
    missing = []
    for source_dir in source_dirs_for(layout.root, ctx):
        for transcript in source_dir.glob("*.jsonl"):
            if not layout.state_path(transcript.stem).exists() and not layout.transcript_path(transcript.stem).exists():
                missing.append(transcript.stem)
    return missing


def backfill(root: Path, ctx: Context, source_dirs: list[Path] | None = None) -> dict[str, Any]:
    """Save the existing Claude Code history of ``root`` into its log folder."""
    config = load_config(ctx, root)
    layout = Layout(root, NAME, config)
    redactor = redactor_for(config)
    dirs = source_dirs if source_dirs is not None else source_dirs_for(root, ctx)
    summary: dict[str, Any] = {"agent": NAME, "root": str(root), "log_dir": str(layout.log_dir), "sessions": [], "memory_files": 0}
    if not dirs:
        summary["note"] = "no Claude Code history found for this project"
        return summary
    layout.ensure()
    for source_dir in dirs:
        for transcript in sorted(source_dir.glob("*.jsonl")):
            session_id = transcript.stem
            previous_turns = int(read_json(layout.state_path(session_id)).get("turn_count") or 0)
            state, entries = ingest_session(
                layout, ADAPTER, ctx, config, redactor, session_id, transcript,
                full=True, cwd=recover_cwd(source_dir), extra_state={"backfilled": True, "turn_count": previous_turns},
            )
            stats = ADAPTER.summarize(entries)
            if not previous_turns:  # no live turn count for history that predates the hooks: use the prompts
                state["turn_count"] = stats["user_message_count"]
                write_json(layout.state_path(session_id), state)
            append_jsonl(
                layout.daily("sessions"),
                {
                    "timestamp_utc": iso_utc_now(),
                    "event_type": "backfill",
                    "agent": NAME,
                    "session_id": session_id,
                    "transcript_bytes": state.get("processed_bytes"),
                    "user_message_count": stats["user_message_count"],
                    "assistant_message_count": stats["assistant_message_count"],
                    "tools_used": stats["tools_used"],
                },
            )
            summary["sessions"].append({"session_id": session_id, "user_messages": stats["user_message_count"]})
        memory_dir = source_dir / "memory"
        if memory_dir.is_dir():
            target = layout.log_dir / "project-memory"
            shutil.copytree(memory_dir, target, dirs_exist_ok=True)
            summary["memory_files"] = sum(1 for item in target.rglob("*") if item.is_file())
    prompts = ctx.claude_home / "history.jsonl"
    if prompts.is_file():
        kept = 0
        lines: list[str] = []
        for raw in prompts.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("project") and same_path(Path(str(item["project"])), root):
                lines.append(json.dumps(redactor.obj(item), ensure_ascii=False))
                kept += 1
        write_text_atomic(layout.log_dir / "prompt-history.jsonl", "".join(line + "\n" for line in lines))
        summary["prompt_history_entries"] = kept
    write_index(layout)
    registry_touch(ctx, root, NAME)
    return summary


def backfill_all(ctx: Context) -> dict[str, Any]:
    """Backfill every project that has history under ``~/.claude/projects`` and may be logged."""
    projects = ctx.claude_home / "projects"
    grouped: dict[Path, list[Path]] = {}
    skipped: list[dict[str, str]] = []
    if projects.is_dir():
        for source_dir in sorted(projects.iterdir()):
            if not source_dir.is_dir() or not any(source_dir.glob("*.jsonl")):
                continue
            cwd = recover_cwd(source_dir)
            if not cwd or not Path(cwd).is_dir():
                skipped.append({"source": str(source_dir), "reason": "working directory unknown or missing"})
                continue
            root = find_root(cwd, ctx.env, ctx.home, ctx.shared_root)
            reason = skip_reason(root, ctx, NAME) if root else "no project root"
            if root is None or reason:
                skipped.append({"source": str(source_dir), "reason": reason})
                continue
            grouped.setdefault(root, []).append(source_dir)
    return {"projects": [backfill(root, ctx, dirs) for root, dirs in grouped.items()], "skipped": skipped}


