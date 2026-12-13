# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Copying what an agent keeps for a session into the project's log folder."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from backfill.layout import Layout
from backfill.redact import Redactor


def sync_transcript(
    layout: Layout, session_id: str, source: Path, mode: str, redactor: Redactor, state: dict[str, Any]
) -> bool:
    """Make ``transcripts/<session>.jsonl`` follow the live transcript. True when a copy is present afterwards.

    ``raw``: byte-for-byte; normally only the new bytes are appended. ``redacted``: the same, line by line, with
    secrets removed (``state['copy_offset']`` remembers how much of the source was consumed). ``off``: no copy.
    """
    destination = layout.transcript_path(session_id)
    if mode == "off" or not source.is_file():
        return destination.exists()
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        source_size = source.stat().st_size
        if mode == "redacted":
            return _sync_redacted(source, destination, source_size, redactor, state)
        have = destination.stat().st_size if destination.exists() else -1
        if have == source_size:
            return True
        if 0 < have < source_size:
            with source.open("rb") as reader:
                reader.seek(have)
                chunk = reader.read(source_size - have)
            with destination.open("ab") as writer:
                writer.write(chunk)
            if destination.stat().st_size == source_size:
                return True
        if have > source_size:  # the source shrank or was rewritten: keep what we had instead of overwriting it
            shutil.copyfile(destination, destination.with_name(f"{destination.stem}.prev-{time.strftime('%Y%m%dT%H%M%S')}.jsonl"))
        temporary = destination.with_name(destination.name + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    except OSError:
        return destination.exists()
    return True


def _sync_redacted(source: Path, destination: Path, source_size: int, redactor: Redactor, state: dict[str, Any]) -> bool:
    offset = int(state.get("copy_offset") or 0)
    if offset > source_size or not destination.exists():
        offset = 0  # source shrank (or the copy vanished): start over
        destination.unlink(missing_ok=True)
    if offset == source_size:
        return True
    with source.open("rb") as reader:
        reader.seek(offset)
        data = reader.read()
    end = data.rfind(b"\n") + 1  # only whole lines; a half-written last line waits for the next call
    if end == 0:
        return destination.exists()
    text = data[:end].decode("utf-8", errors="replace")
    with destination.open("ab") as writer:
        writer.write(redactor.text(text).encode("utf-8"))
    state["copy_offset"] = offset + end
    return True


def mirror_tree(source: Path, destination: Path) -> int:
    """Copy files that are missing or changed from ``source`` into ``destination``; returns how many were copied."""
    copied = 0
    for item in source.rglob("*"):
        try:
            if not item.is_file():
                continue
            target = destination / item.relative_to(source)
            if target.exists() and target.stat().st_size == item.stat().st_size:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied += 1
        except OSError:
            continue
    return copied


def git_snapshot(root: Path) -> dict[str, Any]:
    """The repository state recorded with a session: branch, ``HEAD`` commit and number of changed files; ``None`` values when git is
    missing or it is no repository.
    """
    def run(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    status = run("status", "--short")
    return {
        "branch": run("rev-parse", "--abbrev-ref", "HEAD"),
        "head": run("rev-parse", "HEAD"),
        "changed_files": len(status.splitlines()) if status else 0,
    }


TEXT_SUFFIXES = {
    ".txt", ".md", ".json", ".jsonl", ".csv", ".tsv", ".log", ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".xml", ".yml", ".yaml",
    ".toml", ".ini", ".cfg", ".sh", ".ps1", ".bat", ".sql", ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".swift", ".diff", ".patch",
}
MEGABYTE = 1024 * 1024


def scratch_dirs(env: Mapping[str, str], session_id: str) -> list[Path]:
    """Claude Code's scratchpad folders of a session: ``<tmp>/claude-<uid>/<project>/<session>/scratchpad`` (``<tmp>/claude/...`` on Windows)."""
    configured = env.get("BACKFILL_TMP_DIRS", "")
    bases = [Path(p) for p in configured.split(os.pathsep) if p] if configured else [Path("/tmp"), Path(tempfile.gettempdir())]
    uid = os.getuid() if hasattr(os, "getuid") else None
    names = ["claude"] + ([f"claude-{uid}"] if uid is not None else [])
    found: dict[str, Path] = {}
    for base in bases:
        for name in names:
            try:
                for candidate in (base / name).glob(f"*/{session_id}/scratchpad"):
                    if candidate.is_dir():
                        found[str(candidate.resolve())] = candidate
            except OSError:
                continue
    return list(found.values())


def snapshot_files(source: Path, target: Path, label: str, mode: str, max_bytes: int, redactor: Redactor) -> dict[str, int]:
    """``manifest``: ``<label>-manifest.json`` (names, sizes, times, hashes). ``copy``: also keep the files of at most ``max_bytes``
    (text with secrets removed). Returns counts for the session state."""
    if mode == "off" or not source.is_dir():
        return {}
    files: list[dict[str, object]] = []
    copied = 0
    for item in sorted(source.rglob("*")):
        try:
            if not item.is_file() or item.name.startswith("._"):
                continue
            info = item.stat()
            relative = item.relative_to(source).as_posix()
            entry: dict[str, object] = {"path": relative, "bytes": info.st_size, "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(info.st_mtime))}
            if info.st_size <= max_bytes:
                entry["sha256"] = hashlib.sha256(item.read_bytes()).hexdigest()
            files.append(entry)
            if mode == "copy" and info.st_size <= max_bytes:
                destination = target / label / relative
                if destination.exists() and destination.stat().st_mtime >= info.st_mtime:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                if item.suffix.lower() in TEXT_SUFFIXES:
                    destination.write_text(redactor.text(item.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
                else:
                    shutil.copy2(item, destination)
                copied += 1
        except OSError:
            continue
    if not files:
        return {}
    target.mkdir(parents=True, exist_ok=True)
    manifest = target / f"{label}-manifest.json"
    text = json.dumps({"source": str(source), "files": files}, ensure_ascii=False, indent=1)
    if not manifest.exists() or manifest.read_text(encoding="utf-8") != text:
        manifest.write_text(text, encoding="utf-8")
    return {f"{label}_files": len(files), f"{label}_copied": copied} if copied else {f"{label}_files": len(files)}
