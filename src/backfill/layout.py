# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Folder layout inside a project's log directory (``.claude-logs`` / ``.codex-logs``), identical for both agents."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from backfill.util import day_stamp, slugify

MONTH_DIR = re.compile(r"^\d{4}-\d{2}$")
DAILY_JOURNAL = re.compile(r"^(events|turns|sessions)-\d{4}-\d{2}-\d{2}\.jsonl$")

README_TEMPLATE = """# {dir}

Written automatically by backfill for {agent} sessions in this project.
Do not commit this folder: it holds complete conversations and ignores itself in git.

- `INDEX.md` - one line per session: title, first prompt, turns, time span
- with `layout = "monthly"` the journals, `history/`, `transcripts/` and `artifacts/` below live in `YYYY-MM/` folders
- `history/<session>.md` - readable conversation: prompts, answers, tool calls and (capped) results
- `transcripts/<session>.jsonl` - the agent's own raw transcript, refreshed after every turn
- `events-YYYY-MM-DD.jsonl` - live journal of hook events
- `turns-YYYY-MM-DD.jsonl` - one summary entry per completed turn
- `sessions-YYYY-MM-DD.jsonl` - session start, end and backfill events
- `artifacts/<session>/` - edit backups, todo lists, subagent data, scratchpad files or their manifest (Claude); generated images (Codex)
- `session_state/` - bookkeeping so each transcript line is processed once

Secrets are removed from the journals and history by default (see `[redact]` in `.agents/backfill.toml`).
"""

AGENT_LABEL = {"claude": "Claude Code", "codex": "Codex"}


class Layout:
    """Where one agent's logs of one project live: the log folder, the daily journals, and the ``history``, ``transcripts``,
    ``artifacts`` and ``session_state`` folders. New files go to the current period (the folder itself, or a ``YYYY-MM`` folder in
    the monthly layout); existing files are found wherever they are, so changing the layout loses nothing.
    """
    def __init__(self, root: Path, agent: str, config: dict[str, Any]) -> None:
        self.root = root
        self.agent = agent
        self.dir_name = config["logs"][f"{agent}_dir"]
        self.monthly = config["logs"].get("layout") == "monthly"
        self.log_dir = root / self.dir_name
        self.state = self.log_dir / "session_state"
        # Where *new* files go. Existing files are found wherever they are, so switching layout later loses nothing.
        self.period = self.log_dir / day_stamp()[:7] if self.monthly else self.log_dir
        self.transcripts = self.period / "transcripts"
        self.history = self.period / "history"
        self.artifacts = self.period / "artifacts"

    def daily(self, base: str) -> Path:
        """The journal file of today for ``base`` (``events``, ``turns`` or ``sessions``), in the current period."""
        return self.period / f"{base}-{day_stamp()}.jsonl"

    def month_dirs(self) -> list[Path]:
        """The ``YYYY-MM`` folders inside the log folder, oldest first; empty when there are none or the folder cannot be read."""
        try:
            return sorted(p for p in self.log_dir.iterdir() if p.is_dir() and MONTH_DIR.match(p.name))
        except OSError:
            return []

    def kind_dirs(self, kind: str) -> list[Path]:
        """Every existing ``<kind>`` folder: the flat one and those inside month folders."""
        folders = [self.log_dir / kind, *(month / kind for month in self.month_dirs())]
        return [folder for folder in folders if folder.is_dir()]

    def _find(self, kind: str, name: str) -> Path:
        flat = self.log_dir / kind / name
        if flat.exists():
            return flat
        for month in reversed(self.month_dirs()):
            found = month / kind / name
            if found.exists():
                return found
        return self.period / kind / name

    def history_files(self) -> list[Path]:
        """Every readable history file (``*.md``) of the project, in the flat folder and in month folders."""
        return [item for folder in self.kind_dirs("history") for item in folder.glob("*.md")]

    def transcript_files(self) -> list[Path]:
        """Every saved raw transcript (``*.jsonl``) of the project, in the flat folder and in month folders."""
        return [item for folder in self.kind_dirs("transcripts") for item in folder.glob("*.jsonl")]

    def journal_files(self) -> list[Path]:
        """Every daily journal file (events, turns, sessions), oldest first, in the log folder and in month folders."""
        folders = [self.log_dir, *self.month_dirs()]
        return sorted(item for folder in folders if folder.is_dir() for item in folder.iterdir() if DAILY_JOURNAL.match(item.name))

    def ensure(self) -> None:
        """Create the log folders, the self-ignoring ``.gitignore`` and the ``README.md`` explaining the folder; leaves an up-to-date
        README untouched.
        """
        for folder in (self.log_dir, self.transcripts, self.history, self.state):
            folder.mkdir(parents=True, exist_ok=True)
        gitignore = self.log_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text("*\n", encoding="utf-8")
        readme = self.log_dir / "README.md"
        text = README_TEMPLATE.format(dir=self.dir_name, agent=AGENT_LABEL[self.agent])
        if not readme.exists() or readme.read_text(encoding="utf-8") != text:
            readme.write_text(text, encoding="utf-8")

    def state_path(self, session_id: str) -> Path:
        """The state file of a session (counters, title, model, time stamps)."""
        return self.state / f"{slugify(session_id)}.json"

    def history_path(self, session_id: str) -> Path:
        """The readable history of a session: the existing file wherever it is, else where a new one would be written."""
        return self._find("history", f"{slugify(session_id)}.md")

    def transcript_path(self, session_id: str) -> Path:
        """The raw transcript copy of a session: the existing file wherever it is, else where a new one would be written."""
        return self._find("transcripts", f"{slugify(session_id)}.jsonl")

    def session_artifacts(self, session_id: str) -> Path:
        """The folder of artifacts (plans, scratchpad files, generated images) saved for a session."""
        return self._find("artifacts", slugify(session_id))

    def iter_session_files(self, session_id: str) -> Iterator[Path]:
        """Yield every existing file that belongs to a session: its state, history, transcript and artifacts."""
        for path in (self.state_path(session_id), self.history_path(session_id), self.transcript_path(session_id), self.session_artifacts(session_id)):
            if path.exists():
                yield path
