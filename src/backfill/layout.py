"""Folder layout inside a project's log directory (``.claude-logs`` / ``.codex-logs``), identical for both agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backfill.util import day_stamp, slugify

README_TEMPLATE = """# {dir}

Written automatically by backfill for {agent} sessions in this project.
Do not commit this folder: it holds complete conversations and ignores itself in git.

- `INDEX.md` - one line per session: title, first prompt, turns, time span
- `history/<session>.md` - readable conversation: prompts, answers, tool calls and (capped) results
- `transcripts/<session>.jsonl` - the agent's own raw transcript, refreshed after every turn
- `events-YYYY-MM-DD.jsonl` - live journal of hook events
- `turns-YYYY-MM-DD.jsonl` - one summary entry per completed turn
- `sessions-YYYY-MM-DD.jsonl` - session start, end and backfill events
- `artifacts/<session>/` - edit backups, todo lists and subagent data (Claude)
- `session_state/` - bookkeeping so each transcript line is processed once

Secrets are removed from the journals and history by default (see `[redact]` in `.agents/backfill.toml`).
"""

AGENT_LABEL = {"claude": "Claude Code", "codex": "Codex"}


class Layout:
    def __init__(self, root: Path, agent: str, config: dict[str, Any]) -> None:
        self.root = root
        self.agent = agent
        self.dir_name = config["logs"][f"{agent}_dir"]
        self.log_dir = root / self.dir_name
        self.transcripts = self.log_dir / "transcripts"
        self.history = self.log_dir / "history"
        self.state = self.log_dir / "session_state"
        self.artifacts = self.log_dir / "artifacts"

    def daily(self, base: str) -> Path:
        return self.log_dir / f"{base}-{day_stamp()}.jsonl"

    def ensure(self) -> None:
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
        return self.state / f"{slugify(session_id)}.json"

    def history_path(self, session_id: str) -> Path:
        return self.history / f"{slugify(session_id)}.md"

    def transcript_path(self, session_id: str) -> Path:
        return self.transcripts / f"{slugify(session_id)}.jsonl"

    def session_artifacts(self, session_id: str) -> Path:
        return self.artifacts / slugify(session_id)
