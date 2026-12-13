# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill clean``: a map of what the agents keep on this machine, and a safe way to prune it.

Rules that make it safe:
* a dry run unless ``--apply``; applied removals go to ``<backfill data>/trash/<time>/`` first (``--delete`` removes for good);
* an agent's own transcript is only offered for removal when backfill has verified a complete copy of that session in a project;
* only things older than ``--older-than`` days are touched (a running session is never that old);
* databases, credentials, config, memory, skills and plugins are never candidates, at most listed as "report only".
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backfill.capture import scratch_dirs
from backfill.config import AGENTS, load_config
from backfill.core import registered_projects
from backfill.layout import Layout
from backfill.util import Context, folder_size, read_json

SESSION_ID_TAIL = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
SKIP_SCAN_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "Library", "AppData", ".Trash", "dist", "build", "target"}
LOG_DIR_NAMES = {"claude": (".claude-logs", "_claude_logs"), "codex": (".codex-logs", "_codex_logs")}
LOG_NAMES = {name for names in LOG_DIR_NAMES.values() for name in names}
CATEGORIES = ("transcripts", "caches", "scratchpads")
PROTECTED = {"auth.json", "config.toml", "settings.json", "CLAUDE.md", "AGENTS.md", "hooks.json", "memories", "skills", "plugins", "rules"}


@dataclass
class Item:
    """One thing the agents keep on this machine (a transcript, cache, scratchpad, database or project log folder): its size, newest
    file, and whether it is a candidate for removal.
    """
    category: str  # transcripts | caches | scratchpads | databases | project-logs
    label: str
    path: Path
    bytes: int
    files: int
    newest: float
    prune: bool  # True: a candidate for removal (old enough and, for transcripts, saved)
    note: str = ""
    session: str | None = None
    agent: str | None = None


@dataclass
class Report:
    """The result of a scan: every item found, the age limit used and the size of backfill's own saved copies."""
    items: list[Item] = field(default_factory=list)
    older_than_days: int = 30
    saved_index_size: int = 0


def _tree_stats(path: Path) -> tuple[int, int, float]:
    """(bytes, file count, newest mtime) of a file or folder; symbolic links count as links, not as what they point to."""
    try:
        info = path.lstat()
        if not path.is_dir() or path.is_symlink():
            return (0 if path.is_symlink() else info.st_size), 1, info.st_mtime
        total = count = 0
        newest = info.st_mtime
        for current, _dirs, files in os.walk(path, followlinks=False):
            for name in files:
                try:
                    stat = (Path(current) / name).lstat()
                except OSError:
                    continue
                count += 1
                newest = max(newest, stat.st_mtime)
                if not (stat.st_mode & 0o170000) == 0o120000:  # not a symlink
                    total += stat.st_size
        return total, count, newest
    except OSError:
        return 0, 0, time.time()


# --- which sessions backfill has saved ---------------------------------------------------------------------------


def log_folders(root: Path) -> Iterator[tuple[str, Path]]:
    """The backfill log folders (``.claude-logs``, ``.codex-logs`` and older names) that exist in a project, as ``(agent, path)``."""
    for agent, names in LOG_DIR_NAMES.items():
        for name in names:
            if (root / name).is_dir():
                yield agent, root / name


def discover_projects(ctx: Context, scan: list[Path], depth: int = 4) -> list[Path]:
    """Registered projects plus any folder under ``scan`` that holds log folders (bounded walk)."""
    found: dict[str, Path] = {str(p): p for p in registered_projects(ctx) if p.is_dir()}
    for base in scan:
        base = base.expanduser().resolve()
        if not base.is_dir():
            continue
        for current, dirs, _ in os.walk(base):
            here = Path(current)
            if LOG_NAMES & set(dirs):
                found.setdefault(str(here), here)
            dirs[:] = [d for d in dirs if d not in SKIP_SCAN_DIRS and not d.startswith(".") and d not in LOG_NAMES]
            if len(here.relative_to(base).parts) >= depth:
                dirs[:] = []
    return list(found.values())


def saved_index(ctx: Context, projects: list[Path]) -> dict[tuple[str, str], dict[str, Any]]:
    """(agent, session id) -> where backfill keeps its copy of that session."""
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for root in projects:
        config = load_config(ctx, root)
        for agent in AGENTS:
            layout = Layout(root, agent, config)
            if not layout.state.is_dir():
                continue
            for state_file in layout.state.glob("*.json"):
                state = read_json(state_file)
                sid = str(state.get("session_id") or "")
                if sid:
                    index[(agent, sid)] = {"layout": layout, "mode": config["capture"]["transcripts"], "state": state}
    return index


def is_saved(entry: dict[str, Any] | None, source: Path) -> bool:
    """True when backfill's copy holds the whole of ``source`` (raw: same or larger size; redacted: consumed to the end)."""
    if not entry or entry["mode"] == "off":
        return False
    layout: Layout = entry["layout"]
    sid = str(entry["state"]["session_id"])
    try:
        size = source.stat().st_size
        copy = layout.transcript_path(sid)
        if not copy.is_file():
            return False
        if entry["mode"] == "raw":
            return copy.stat().st_size >= size
        return int(entry["state"].get("copy_offset") or 0) >= size
    except OSError:
        return False


# --- scanning ----------------------------------------------------------------------------------------------------


def _old(newest: float, days: int) -> bool:
    return newest < time.time() - days * 86400


def _session_of(path: Path) -> str | None:
    match = SESSION_ID_TAIL.search(path.stem)
    return match.group(1) if match else None


def scan(ctx: Context, *, older_than_days: int = 30, scan_roots: list[Path] | None = None) -> Report:
    """Map what the agents keep on this machine. Candidates are items older than ``older_than_days``; a transcript is a candidate only
    when backfill holds a complete saved copy. Nothing is changed.
    """
    report = Report(older_than_days=older_than_days)
    projects = discover_projects(ctx, scan_roots or [])
    index = saved_index(ctx, projects)
    report.saved_index_size = len(index)
    add = report.items.append

    def transcript(agent: str, path: Path, sid: str | None, label: str) -> None:
        size, count, newest = _tree_stats(path)
        old = _old(newest, older_than_days)
        saved = bool(sid) and is_saved(index.get((agent, sid or "")), path)
        note = "" if saved else ("not saved in any project yet: `backfill sync --all`" if old else "")
        add(Item("transcripts", label, path, size, count, newest, old and saved, note, sid, agent))

    # Claude: ~/.claude/projects/<project>/<session>.jsonl (+ <session>/ for subagents and tool results)
    projects_dir = ctx.claude_home / "projects"
    if projects_dir.is_dir():
        for folder in sorted(p for p in projects_dir.iterdir() if p.is_dir()):
            for file in sorted(folder.glob("*.jsonl")):
                transcript("claude", file, file.stem, f"claude {folder.name}/{file.name}")
            for extra in sorted(p for p in folder.iterdir() if p.is_dir()):  # <session>/: subagent transcripts and tool results
                main = folder / f"{extra.name}.jsonl"
                if main.is_file():
                    size, count, newest = _tree_stats(extra)
                    saved = is_saved(index.get(("claude", extra.name)), main)
                    add(Item("transcripts", f"claude {folder.name}/{extra.name}/ (subagents, tool results)", extra, size, count, newest,
                             _old(newest, older_than_days) and saved, "", extra.name, "claude"))
    # Codex: rollouts, also in archived_sessions
    for base in (ctx.codex_home / "sessions", ctx.codex_home / "archived_sessions"):
        if base.is_dir():
            for file in sorted(base.rglob("rollout-*.jsonl")):
                transcript("codex", file, _session_of(file), f"codex {file.relative_to(ctx.codex_home).as_posix()}")

    def cache(label: str, path: Path, note: str = "", *, session: str | None = None, agent: str | None = None, need_saved: bool = False) -> None:
        size, count, newest = _tree_stats(path)
        old = _old(newest, older_than_days)
        saved = True
        if need_saved:
            saved = bool(session) and (agent or "", session or "") in index
            note = note or ("" if saved else "session not logged by backfill")
        add(Item("caches", label, path, size, count, newest, old and saved, note, session, agent))

    # Claude: edit backups, todos, shell snapshots, pasted content, per-session env
    for name, keyed in (("file-history", True), ("todos", False), ("shell-snapshots", False), ("paste-cache", False), ("session-env", True)):
        folder = ctx.claude_home / name
        if folder.is_dir():
            for entry in sorted(folder.iterdir()):
                sid = entry.name.split("-agent-")[0] if name == "todos" else entry.name
                cache(f"claude {name}/{entry.name}", entry, session=sid if keyed or name == "todos" else None, agent="claude", need_saved=keyed)
    # Codex: shell snapshots and the cache folder (rebuilt on demand)
    for name in ("shell_snapshots", "cache", "tmp"):
        folder = ctx.codex_home / name
        if folder.is_dir():
            for entry in sorted(folder.iterdir()):
                # tmp/arg0*/ holds one throw-away folder per Codex launch: judge each by its own age
                children = sorted(entry.iterdir()) if name == "tmp" and entry.is_dir() and not entry.is_symlink() else [entry]
                for child in children:
                    cache(f"codex {child.relative_to(ctx.codex_home).as_posix()}", child, agent="codex")
    images = ctx.codex_home / "generated_images"
    if images.is_dir():
        for entry in sorted(images.iterdir()):
            owner = index.get(("codex", entry.name))
            kept = owner is not None and (owner["layout"].session_artifacts(entry.name) / "generated_images").is_dir()
            size, count, newest = _tree_stats(entry)
            add(Item("caches", f"codex generated_images/{entry.name}", entry, size, count, newest, _old(newest, older_than_days) and kept,
                     "" if kept else "images not copied (set capture.scratchpad = \"copy\")", entry.name, "codex"))

    # scratchpads of Claude Code sessions: <tmp>/claude-<uid>/<project>/<session>/
    seen: set[str] = set()
    for sid_folder in _scratch_session_folders(ctx):
        if str(sid_folder) in seen:
            continue
        seen.add(str(sid_folder))
        size, count, newest = _tree_stats(sid_folder)
        entry = index.get(("claude", sid_folder.name))
        kept = "manifest" if entry and (entry["layout"].session_artifacts(sid_folder.name) / "scratchpad-manifest.json").is_file() else "not recorded"
        add(Item("scratchpads", f"scratchpad {sid_folder.parent.name}/{sid_folder.name}", sid_folder, size, count, newest,
                 _old(newest, older_than_days), f"files {kept}", sid_folder.name, "claude"))

    # report only: databases and project log folders
    for home, agent in ((ctx.codex_home, "codex"), (ctx.claude_home, "claude")):
        if home.is_dir():
            for db in sorted(home.glob("*.sqlite")):
                size, count, newest = _tree_stats(db)
                if size >= 10 * 1024 * 1024:
                    add(Item("databases", f"{agent} {db.name}", db, size, count, newest, False, "not pruned: the agent's own database", None, agent))
    for root in projects:
        for agent, folder in log_folders(root):
            size, count, newest = _tree_stats(folder)
            add(Item("project-logs", f"{root.name}/{folder.name}", folder, size, count, newest, False,
                     f"prune with `backfill retain --project {root} --days N`", None, agent))
    return report


def _scratch_session_folders(ctx: Context) -> list[Path]:
    folders: list[Path] = []
    for scratch in scratch_dirs(ctx.env, "*"):
        folders.append(scratch.parent)
    return folders


# --- applying ----------------------------------------------------------------------------------------------------


def candidates(report: Report, only: tuple[str, ...] = CATEGORIES) -> list[Item]:
    """The items of the report that are removal candidates, limited to the categories in ``only``."""
    return [item for item in report.items if item.prune and item.category in only]


def _guard(item: Item, ctx: Context) -> None:
    """Last line of defence: only agent folders, and scratchpad folders shaped ``<tmp>/claude[-uid]/<project>/<session>``."""
    resolved = item.path.resolve()
    inside_agent_home = any(home.resolve() in resolved.parents for home in (ctx.claude_home, ctx.codex_home) if home.exists())
    uid = os.getuid() if hasattr(os, "getuid") else None
    scratch = item.category == "scratchpads" and resolved.parent.parent.name in {"claude", f"claude-{uid}"}
    if item.path.name in PROTECTED or not (scratch or (inside_agent_home and item.category != "scratchpads")):
        raise ValueError(f"refusing to remove {item.path}")


def apply(report: Report, ctx: Context, *, only: tuple[str, ...] = CATEGORIES, delete: bool = False) -> dict[str, Any]:
    """Remove the candidates: move them to ``<data>/trash/<time>`` with a manifest (so ``restore`` can undo it), or delete them with
    ``delete``. Never touches protected files; returns counts and bytes.
    """
    chosen = candidates(report, only)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    trash = ctx.shared_root / "trash" / stamp
    moved: list[dict[str, str]] = []
    freed = errors = 0
    for item in chosen:
        try:
            _guard(item, ctx)
            if delete:
                shutil.rmtree(item.path) if item.path.is_dir() else item.path.unlink(missing_ok=True)
            else:
                target = trash / item.category / re.sub(r"[^\w.-]+", "_", item.label)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item.path), str(target))
                moved.append({"from": str(item.path), "to": str(target)})
            freed += item.bytes
        except (OSError, ValueError):
            errors += 1
    if moved:
        (trash / "manifest.json").write_text(json.dumps({"moved": moved}, indent=1), encoding="utf-8")
    return {"removed": len(chosen) - errors, "errors": errors, "bytes": freed, "trash": str(trash) if moved else None, "deleted": delete}


def empty_trash(ctx: Context) -> dict[str, Any]:
    """Delete the whole trash folder for good; returns the bytes freed."""
    trash = ctx.shared_root / "trash"
    size = folder_size(trash) if trash.is_dir() else 0
    if trash.is_dir():
        shutil.rmtree(trash)
    return {"bytes": size}


def restore(ctx: Context, stamp: str) -> int:
    """Move the items of one trash batch back to where they came from (never overwrites)."""
    manifest = read_json(ctx.shared_root / "trash" / stamp / "manifest.json")
    count = 0
    for entry in manifest.get("moved", []):
        source, target = Path(entry["to"]), Path(entry["from"])
        if source.exists() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            count += 1
    return count


# --- text ----------------------------------------------------------------------------------------------------------


def render(report: Report, *, only: tuple[str, ...] = CATEGORIES, top: int = 8) -> str:
    """Format a report as text: totals per category and the largest items, ``top`` per category."""
    from backfill.util import human_bytes

    lines = [f"What the agents keep on this machine (prune candidates are older than {report.older_than_days} days"
             f"{' and already saved by backfill' if 'transcripts' in only else ''}):", ""]
    titles = {
        "transcripts": "Agent transcripts (Claude, Codex)",
        "caches": "Caches, snapshots, edit backups, images",
        "scratchpads": "Scratchpads in the temp folder",
        "databases": "Agent databases (report only)",
        "project-logs": "Project log folders (report only)",
    }
    total_free = 0
    for category, title in titles.items():
        if category in CATEGORIES and category not in only:
            continue
        items = [i for i in report.items if i.category == category]
        if not items:
            continue
        size = sum(i.bytes for i in items)
        prunable = [i for i in items if i.prune and category in only]
        free = sum(i.bytes for i in prunable)
        total_free += free
        lines.append(f"{title}: {len(items)} items, {human_bytes(size)}" + (f"; prunable {len(prunable)} items, {human_bytes(free)}" if category in CATEGORIES else ""))
        for item in sorted(items, key=lambda i: i.bytes, reverse=True)[:top]:
            mark = "prune" if item.prune and category in only else "keep "
            lines.append(f"  [{mark}] {human_bytes(item.bytes):>9}  {item.label}" + (f"  ({item.note})" if item.note else ""))
        if len(items) > top:
            lines.append(f"  ... and {len(items) - top} more")
        lines.append("")
    waiting = sum(1 for i in report.items if i.category == "transcripts" and i.note.startswith("not saved"))
    if waiting:
        lines.append(f"{waiting} old transcript(s) are not saved by backfill yet and are kept: run `backfill sync --all`, then clean again.")
    lines.append(f"Would free {human_bytes(total_free)}. Dry run: add --apply to move it to the trash (--delete removes for good).")
    return "\n".join(lines)


def to_json(report: Report) -> dict[str, Any]:
    """The report as a JSON-ready dict."""
    return {
        "older_than_days": report.older_than_days,
        "items": [
            {"category": i.category, "label": i.label, "path": str(i.path), "bytes": i.bytes, "files": i.files, "prune": i.prune, "note": i.note}
            for i in report.items
        ],
        "prunable_bytes": sum(i.bytes for i in candidates(report)),
    }
