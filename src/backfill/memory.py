# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Project memory kept inside the project instead of in the agents' own folders.

The store is ``<project>/.agents/memory/`` (configurable, always inside the project). It ignores itself in git, so
nothing in it is ever committed. ``backfill sync`` makes both agents use it:

* Claude Code: ``autoMemoryDirectory`` in the project's ``.claude/settings.local.json`` (an absolute path, which is
  why it goes in the untracked local settings file and not in the committed one). Memory that Claude already wrote
  under ``~/.claude/projects/<project>/memory`` is imported first, so nothing is lost.
* Codex has no such setting: a short managed block in the project's ``AGENTS.md`` tells it to read and write the
  same folder, in the same file format.

Nothing is ever deleted. A file that is overwritten is first copied to ``.backups/`` inside the store.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from backfill.agents import claude
from backfill.util import Context, backup_to, iso_utc_now, read_json, write_json, write_text_atomic

START = "<!-- backfill-memory:start -->"
END = "<!-- backfill-memory:end -->"
SETTING = "autoMemoryDirectory"
BACKUPS = ".backups"
GLOBAL = "global"  # the project's mirror of the machine-wide store
MANIFEST = ".global.json"  # rel path -> sha256 of the global file as last mirrored
INDEX_START = "<!-- backfill-global:start -->"
INDEX_END = "<!-- backfill-global:end -->"

README = """# Project memory

Shared by Claude Code and Codex for this project and managed by `backfill sync`. This folder ignores itself in
git: it is never committed. One fact per file, with a one-line pointer in `MEMORY.md`. Never store secrets here.
Replaced files are kept in `.backups/`. `global/` mirrors the machine-wide memory (`~/.backfill/memory/`): do not edit it
in place; change the original, or run `backfill memory promote <file>` to publish an edit.
"""


def global_dir(ctx: Context) -> Path:
    """The machine-wide memory folder (``memory`` in the data folder), shared by every project."""
    return ctx.shared_root / "memory"


def store_dir(root: Path, config: dict[str, Any]) -> Path:
    """The project's memory folder (``[memory] dir``, ``.agents/memory`` by default)."""
    return root / config["memory"]["dir"]


def _import_from_claude(root: Path, ctx: Context, store: Path) -> list[str]:
    """Copy memory Claude wrote in its own folder into the store (new files, and newer versions of existing ones)."""
    imported: list[str] = []
    for source_dir in claude.source_dirs_for(root, ctx):
        source = source_dir / "memory"
        if not source.is_dir():
            continue
        for item in sorted(p for p in source.rglob("*") if p.is_file()):
            relative = item.relative_to(source)
            target = store / relative
            if target.exists():
                if target.read_bytes() == item.read_bytes() or item.stat().st_mtime <= target.stat().st_mtime:
                    continue
                kept = store / BACKUPS / f"{relative.as_posix().replace('/', '__')}.{iso_utc_now().replace(':', '')}"
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, kept)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            imported.append(relative.as_posix())
    return imported


def _claude_setting(root: Path, ctx: Context, store: Path) -> dict[str, Any]:
    path = root / ".claude" / "settings.local.json"
    try:
        settings = claude.load_settings(path)
    except (OSError, ValueError) as exc:
        return {"problem": f"{path} was left alone: {exc}"}
    wanted = str(store.resolve())
    if settings.get(SETTING) == wanted:
        return {"settings": str(path), "changed": False}
    backup_to(path, ctx.shared_root / "backups")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {**settings, SETTING: wanted})
    return {"settings": str(path), "changed": True}


def instruction_block(config: dict[str, Any]) -> str:
    """The managed block for ``AGENTS.md`` that tells Codex where the project memory is and how to add to it, between the start and end
    markers.
    """
    folder = config["memory"]["dir"].strip("/")
    return (
        f"{START}\n"
        "## Project memory\n\n"
        f"This project keeps agent memory in `{folder}/` (local: ignored by git; shared by Claude Code and Codex).\n"
        "Read `MEMORY.md` there at the start of a session. To remember something durable, write one fact per file\n"
        "with a frontmatter header (`name`, `description`, `metadata.type`: user, feedback, project or reference) and\n"
        "add a one-line pointer to `MEMORY.md`. Update an existing file instead of adding a duplicate, and never\n"
        "store passwords, tokens or keys. Files in `global/` are shared by every project: do not edit them in place\n"
        "(`backfill memory promote <file>` publishes an edit).\n"
        f"{END}\n"
    )


def with_block(text: str, block: str) -> str:
    """Put ``block`` into ``text``: replace the existing managed block, or append it after exactly one blank line."""
    if START in text and END in text:
        before, _, rest = text.partition(START)
        _, _, after = rest.partition(END)
        return before + block.rstrip("\n") + after
    if not text.strip():
        return block
    return text.rstrip("\n") + "\n\n" + block


def _codex_instructions(root: Path, ctx: Context, config: dict[str, Any]) -> dict[str, Any]:
    path = root / "AGENTS.md"
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    updated = with_block(current, instruction_block(config))
    if updated == current:
        return {"instructions": str(path), "changed": False}
    backup_to(path, ctx.shared_root / "backups")
    write_text_atomic(path, updated)
    return {"instructions": str(path), "changed": True}


def sync(root: Path, ctx: Context, config: dict[str, Any]) -> dict[str, Any]:
    """Set up the project's memory store and point both agents at it (safe to repeat)."""
    report: dict[str, Any] = {"agent": "memory", "root": str(root), "sessions": [], "log_dir": ""}
    if not config["enabled"] or not config["memory"]["enabled"]:
        report["skipped"] = "memory is switched off for this project"
        return report
    store = store_dir(root, config)
    report["store"] = str(store)
    store.mkdir(parents=True, exist_ok=True)
    if not (store / ".gitignore").exists():
        write_text_atomic(store / ".gitignore", "*\n")
    if not (store / "README.md").exists():
        write_text_atomic(store / "README.md", README)
    report["global"] = pull_global(ctx, store)
    agents = config["agents"]
    if "claude" in agents:
        report["imported"] = _import_from_claude(root, ctx, store)
        report["claude"] = _claude_setting(root, ctx, store)
    if "codex" in agents:
        report["codex"] = _codex_instructions(root, ctx, config)
    return report


# --- machine-wide ("global") memory ----------------------------------------------------------------------------


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(folder: Path) -> list[Path]:
    """Memory files of a folder: markdown, not the index, nothing hidden."""
    if not folder.is_dir():
        return []
    return sorted(
        p for p in folder.rglob("*.md")
        if p.name != "MEMORY.md" and not any(part.startswith(".") for part in p.relative_to(folder).parts)
    )


def _describe(path: Path) -> str:
    """The ``description`` of a memory file's frontmatter (empty when it has none)."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if lines[:1] == ["---"]:
        for line in lines[1:30]:
            if line.strip() == "---":
                break
            if line.startswith("description:"):
                return line.partition(":")[2].strip()
    return ""


def _save_manifest(store: Path, manifest: dict[str, str]) -> None:
    write_json(store / MANIFEST, manifest)


def pull_global(ctx: Context, store: Path, *, dry_run: bool = False) -> dict[str, list[str]]:
    """Mirror the machine-wide memory into ``<store>/global/``. A file edited in the project is never overwritten."""
    source = global_dir(ctx)
    manifest: dict[str, str] = {k: v for k, v in read_json(store / MANIFEST).items() if isinstance(v, str)}
    out: dict[str, list[str]] = {k: [] for k in ("added", "updated", "unchanged", "local_edits", "conflicts", "deleted_locally", "removed_upstream")}
    seen: set[str] = set()
    for item in _files(source):
        rel = item.relative_to(source).as_posix()
        seen.add(rel)
        mirror = store / GLOBAL / rel
        wanted, recorded = _digest(item), manifest.get(rel)
        if not mirror.exists():
            if recorded is not None:
                out["deleted_locally"].append(rel)  # the project dropped it on purpose: do not bring it back
                continue
            out["added"].append(rel)
        else:
            local = _digest(mirror)
            if local == wanted:
                manifest[rel] = wanted
                out["unchanged"].append(rel)
                continue
            if recorded == local:
                out["updated"].append(rel)
            elif recorded == wanted:
                out["local_edits"].append(rel)
                continue
            else:
                out["conflicts"].append(rel)
                continue
        if not dry_run:
            if mirror.exists():
                kept = store / BACKUPS / f"{GLOBAL}__{rel.replace('/', '__')}.{iso_utc_now().replace(':', '')}"
                kept.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(mirror, kept)
            mirror.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, mirror)
            manifest[rel] = wanted
    out["removed_upstream"] = sorted(rel for rel in manifest if rel not in seen)
    if not dry_run:
        _save_manifest(store, manifest)
        _write_index(store)
    return out


def _write_index(store: Path) -> None:
    """Keep a managed section of the project's ``MEMORY.md`` that lists the mirrored global files."""
    mirrored = _files(store / GLOBAL)
    lines = [INDEX_START, "## Global memory (shared by every project; managed by backfill)", ""]
    for item in mirrored:
        rel = item.relative_to(store).as_posix()
        description = _describe(item)
        lines.append(f"- [{item.stem}]({rel})" + (f" - {description}" if description else ""))
    lines.append(INDEX_END)
    block = "\n".join(lines) + "\n"
    path = store / "MEMORY.md"
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    if not mirrored and INDEX_START not in current:
        return
    if INDEX_START in current and INDEX_END in current:
        before, _, rest = current.partition(INDEX_START)
        _, _, after = rest.partition(INDEX_END)
        updated = before + block.rstrip("\n") + after
    else:
        updated = current + ("" if not current or current.endswith("\n") else "\n") + ("\n" if current.strip() else "") + block
    if updated != current:
        write_text_atomic(path, updated)


def promote(ctx: Context, store: Path, path: Path, *, force: bool = False) -> dict[str, Any]:
    """Publish a file of the project's store to the machine-wide memory (every project receives it on its next sync)."""
    source = path if path.is_absolute() else Path.cwd() / path
    source = source.resolve()
    try:
        relative = source.relative_to(store.resolve())
    except ValueError:
        raise ValueError(f"{path} is not inside {store}") from None
    if not source.is_file() or source.suffix != ".md" or source.name == "MEMORY.md" or relative.parts[0].startswith("."):
        raise ValueError(f"{relative} is not a memory file (expected a .md file other than MEMORY.md)")
    from_mirror = relative.parts[0] == GLOBAL
    rel = Path(*relative.parts[1:]) if from_mirror else relative
    if from_mirror and len(relative.parts) < 2:
        raise ValueError(f"{relative} is not a memory file")
    target = global_dir(ctx) / rel
    if target.exists() and not from_mirror and not force:
        raise ValueError(f"{rel.as_posix()} already exists in the global memory (use --force to replace it, or edit it there)")
    report: dict[str, Any] = {"file": rel.as_posix(), "global": str(target)}
    if target.exists() and target.read_bytes() != source.read_bytes():
        kept = target.parent / BACKUPS / f"{target.name}.{iso_utc_now().replace(':', '')}"
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, kept)
        report["backup"] = str(kept)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    manifest = {k: v for k, v in read_json(store / MANIFEST).items() if isinstance(v, str)}
    if from_mirror:
        manifest[rel.as_posix()] = _digest(target)  # this project's copy is now the global one
        _save_manifest(store, manifest)
    else:
        report["note"] = "the original stays in the project; the next sync adds the global copy under global/ (remove the original if you like)"
    return report


def global_status(ctx: Context, store: Path) -> dict[str, Any]:
    """The global memory as a dict: its folder and files, the project folder, and what ``pull`` would change."""
    return {"global_store": str(global_dir(ctx)), "global_files": [p.relative_to(global_dir(ctx)).as_posix() for p in _files(global_dir(ctx))],
            "project_store": str(store), "pending": pull_global(ctx, store, dry_run=True)}
