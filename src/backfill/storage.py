# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""What one repository's agent artifacts occupy on this machine: ``backfill status --map`` (the "storage" section).

Two places, because that is where the bytes are:

* the agents' own homes (outside the repo): Claude's ``projects/<repo>`` folder (transcripts, subagent and tool-result folders, its own
  memory), ``file-history``, ``session-env``, ``todos`` and scratchpads of the repo's sessions, and the repo's share of ``history.jsonl``;
  Codex's rollouts (live and archived), ``generated_images``, ``shell_snapshots`` and the repo's share of ``session_index.jsonl``;
* the repo itself: backfill's log folders, older loggers' folders, project memory, letters, digests and the agents' project folders.

A file is the repo's when its folder is named after the repo (Claude), its rollout's working directory is inside the repo (Codex), or its
name carries the id of one of those sessions. Shared things (databases, the log of the agent, plugins) are not attributable and are left out;
``unattributed`` lists what was left out so the totals are not read as "everything the agent keeps".
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from backfill import letters, managed
from backfill.agents import claude, codex
from backfill.capture import scratch_dirs
from backfill.clean import _tree_stats
from backfill.config import AGENTS
from backfill.layout import Layout
from backfill.legacy import legacy_dirs
from backfill.util import Context, human_bytes

UNATTRIBUTED = ("~/.claude/shell-snapshots, paste-cache, plugins, skills, telemetry", "~/.codex/*.sqlite, log/, plugins, skills, cache, tmp")


def part(group: str, label: str, shown: Path | str, *paths: Path) -> dict[str, Any]:
    """One row: the total of ``paths`` (or of ``shown`` itself when it is a path and none are given); missing paths count as nothing."""
    if not paths and isinstance(shown, Path):
        paths = (shown,)
    size = files = 0
    newest = 0.0
    for item in paths:
        if item.exists() or item.is_symlink():
            s, f, n = _tree_stats(item)
            size, files, newest = size + s, files + f, max(newest, n)
    return {"group": group, "label": label, "path": str(shown), "bytes": size, "files": files, "newest": newest or None}


def share_of_lines(path: Path, keep: Any) -> tuple[int, int]:
    """(bytes, lines) of the lines of a JSON-lines file whose parsed object satisfies ``keep``."""
    size = count = 0
    try:
        with path.open("rb") as handle:
            for raw in handle:
                try:
                    if keep(json.loads(raw)):
                        size, count = size + len(raw), count + 1
                except ValueError:
                    continue
    except OSError:
        pass
    return size, count


def claude_parts(ctx: Context, root: Path) -> tuple[list[dict[str, Any]], dict[str, Path]]:
    """The parts of a project's footprint in the Claude home (transcripts and the folders named after the project), and the transcripts
    by session id.
    """
    home = ctx.claude_home
    names = {claude.project_dir_name(root), claude.project_dir_name(root.resolve())}
    folders = sorted({p for p in (home / "projects").glob("*") if p.is_dir() and any(p.name == n or p.name.startswith(n + "--") for n in names)}) if (home / "projects").is_dir() else []
    sources: dict[str, Path] = {}
    transcripts: list[Path] = []
    subfolders: list[Path] = []
    own_memory: list[Path] = []
    other: list[Path] = []
    for folder in folders:
        for entry in folder.iterdir():
            if entry.is_file() and entry.suffix == ".jsonl":
                transcripts.append(entry)
                sources[entry.stem] = entry
            elif entry.is_dir() and entry.name == "memory":
                own_memory.append(entry)
            elif entry.is_dir():
                subfolders.append(entry)
            else:
                other.append(entry)
    sids = set(sources)
    parts = [
        part("claude", "transcripts", "~/.claude/projects/<repo>/*.jsonl", *transcripts),
        part("claude", "subagents and tool results", "~/.claude/projects/<repo>/<session>/", *subfolders),
        part("claude", "Claude's own memory of the repo", "~/.claude/projects/<repo>/memory/", *own_memory),
        part("claude", "edit backups (file-history)", "~/.claude/file-history/<session>/", *[home / "file-history" / s for s in sorted(sids)]),
        part("claude", "per-session environment", "~/.claude/session-env/<session>/", *[home / "session-env" / s for s in sorted(sids)]),
        part("claude", "todo lists", "~/.claude/todos/<session>*.json", *[p for s in sorted(sids) for p in (home / "todos").glob(f"{s}*.json")]),
        part("claude", "scratchpads (temp folder)", "<tmp>/claude-<uid>/<repo>/<session>/", *[p for s in sorted(sids) for p in scratch_dirs(ctx.env, s)]),
    ]
    if other:
        parts.append(part("claude", "other files in the project folder", "~/.claude/projects/<repo>/", *other))
    history = home / "history.jsonl"
    prefix = str(root) + os.sep
    size, lines = share_of_lines(history, lambda d: isinstance(d, dict) and isinstance(d.get("project"), str) and (d["project"] == str(root) or d["project"].startswith(prefix)))
    parts.append({"group": "claude", "label": "prompt history (this repo's lines)", "path": "~/.claude/history.jsonl", "bytes": size, "files": lines, "newest": None, "unit": "lines"})
    return parts, sources


def codex_parts(ctx: Context, root: Path, scanned: list[tuple[Path, str, str]] | None) -> tuple[list[dict[str, Any]], dict[str, Path]]:
    """The parts of a project's footprint in the Codex home (the rollout files of its sessions and the files named by those session
    ids), and the rollouts by session id.
    """
    home = ctx.codex_home
    rollouts = codex.rollouts_for(root, ctx, scanned)
    sources = {sid: path for path, sid, _ in rollouts}
    sids = set(sources)
    live = [p for p, _, _ in rollouts if "archived_sessions" not in p.parts]
    archived = [p for p, _, _ in rollouts if "archived_sessions" in p.parts]
    snapshots = [p for s in sorted(sids) for p in (home / "shell_snapshots").glob(f"{s}*")] if (home / "shell_snapshots").is_dir() else []
    parts = [
        part("codex", "rollouts (sessions)", "~/.codex/sessions/…/rollout-*.jsonl", *live),
        part("codex", "rollouts (archived)", "~/.codex/archived_sessions/", *archived),
        part("codex", "generated images", "~/.codex/generated_images/<session>/", *[home / "generated_images" / s for s in sorted(sids)]),
        part("codex", "shell snapshots", "~/.codex/shell_snapshots/<session>*", *snapshots),
    ]
    size, lines = share_of_lines(home / "session_index.jsonl", lambda d: isinstance(d, dict) and d.get("id") in sids)
    parts.append({"group": "codex", "label": "session index (this repo's lines)", "path": "~/.codex/session_index.jsonl", "bytes": size, "files": lines, "newest": None, "unit": "lines"})
    return parts, sources


def repo_parts(ctx: Context, root: Path, config: dict[str, Any]) -> list[dict[str, Any]]:
    """The parts inside the repository: each agent's backfill log folder with its largest subfolders, older logger folders,
    ``.agents``, the letters folders, the knowledge inbox and the ``.claude`` and ``.codex`` project folders.
    """
    parts: list[dict[str, Any]] = []
    for agent in AGENTS:
        layout = Layout(root, agent, config)
        row = part("repo", f"backfill {agent} logs", layout.log_dir)
        kinds = sorted((c for c in layout.log_dir.iterdir() if c.is_dir()), key=lambda c: -_tree_stats(c)[0])[:3] if layout.log_dir.is_dir() else []
        row["detail"] = ", ".join(f"{c.name} {human_bytes(_tree_stats(c)[0])}" for c in kinds)
        parts.append(row)
        for old in legacy_dirs(root, agent):
            parts.append(part("repo", f"older {agent} logger folder", old))
    parts.append(part("repo", "project memory and config (.agents)", root / ".agents"))
    parts.append(part("repo", "letters", "letters folders", *[root / f for f in (*letters.FOLDERS.values(), *letters.LEGACY_FOLDERS.values())]))
    parts.append(part("repo", "knowledge inbox (digests)", "knowledge inbox", *[root / p for p in managed.INBOXES]))
    parts.append(part("repo", "agents' project folders (.claude, .codex)", ".claude and .codex", root / ".claude", root / ".codex"))
    return parts


def also_kept(root: Path, config: dict[str, Any], agent: str, sources: dict[str, Path]) -> int:
    """Bytes of the agent's own transcripts that backfill already holds a complete copy of (what ``backfill clean`` may prune later)."""
    layout = Layout(root, agent, config)
    total = 0
    for sid, source in sources.items():
        try:
            copy = layout.transcript_path(sid)
            if copy.is_file() and copy.stat().st_size >= source.stat().st_size:
                total += source.stat().st_size
        except OSError:
            continue
    return total


def footprint(ctx: Context, root: Path, config: dict[str, Any], scanned: list[tuple[Path, str, str]] | None = None) -> dict[str, Any]:
    """Every attributable artifact of ``root``, grouped; ``scanned`` is ``codex.scan_rollouts(ctx)`` when many repos are measured."""
    claude_rows, claude_sources = claude_parts(ctx, root)
    codex_rows, codex_sources = codex_parts(ctx, root, scanned)
    rows = [r for r in (*claude_rows, *codex_rows, *repo_parts(ctx, root, config)) if r["bytes"] or r["files"]]
    totals = {g: sum(r["bytes"] for r in rows if r["group"] == g) for g in ("claude", "codex", "repo")}
    return {"rows": rows, "totals": {**totals, "agent_homes": totals["claude"] + totals["codex"], "all": sum(totals.values())},
            "sessions": {"claude": len(claude_sources), "codex": len(codex_sources)},
            "duplicated": {"claude": also_kept(root, config, "claude", claude_sources), "codex": also_kept(root, config, "codex", codex_sources)},
            "unattributed": list(UNATTRIBUTED)}


GROUP_TITLES = {"claude": "Claude Code home (~/.claude)", "codex": "Codex home (~/.codex)", "repo": "in the repository"}


def render(data: dict[str, Any]) -> list[str]:
    """Format the storage figures as text lines: a heading with the session counts, each group (Claude home, Codex home, repository)
    with its rows, and the totals.
    """
    lines = [f"Storage used by this repository's artifacts ({data['sessions']['claude']} Claude and {data['sessions']['codex']} Codex session(s) found in the agents' homes)"]
    for group, title in GROUP_TITLES.items():
        rows = [r for r in data["rows"] if r["group"] == group]
        if not rows:
            continue
        lines.append(f"  {title}: {human_bytes(data['totals'][group])}")
        for r in sorted(rows, key=lambda r: -r["bytes"]):
            unit = r.get("unit", "files")
            extra = f"  [{r['detail']}]" if r.get("detail") else ""
            lines.append(f"      {human_bytes(r['bytes']):>9}  {r['label']} ({r['files']} {unit}){extra}")
    lines.append(f"  total: {human_bytes(data['totals']['all'])}  (agent homes {human_bytes(data['totals']['agent_homes'])}, repository {human_bytes(data['totals']['repo'])})")
    dup = data["duplicated"]["claude"] + data["duplicated"]["codex"]
    if dup:
        lines.append(f"  of the agent homes, {human_bytes(dup)} are transcripts that backfill also holds a complete copy of (`backfill clean` can prune the agent's copy once it is old enough)")
    lines.append("  not counted, shared between repos: " + "; ".join(data["unattributed"]))
    return lines
