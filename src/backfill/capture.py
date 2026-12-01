"""Copying what an agent keeps for a session into the project's log folder."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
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
        layout.transcripts.mkdir(parents=True, exist_ok=True)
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
