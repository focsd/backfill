# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill init --knowledge`` : the folders knowledge mining writes into, created only where they are missing."""

from __future__ import annotations

from pathlib import Path

from backfill import letters
from backfill.digest import DEFAULT_INBOX

INBOX_README = """# Knowledge inbox

`backfill mine --digest` (also run by `backfill schedule install`) writes one dated file here, `YYYY-MM-DD.md`, listing the candidates,
letters and knowledge artifacts found since its last run. Nothing in it is verified. Read it, then decide each candidate
(`backfill mine --decide ID accept|promote|reject`) or run a capture session (`backfill mine --print-prompt --mode CAPTURE`).
Delete a digest only after promoting what matters.
"""

AGENTS_SNIPPET = """\
## Knowledge and letters

- Before a new task, run `backfill letters search WORDS` and apply the Prevention rules of matching post-mortem letters
  (`.claude-letters/`, `.codex-letters/`; the other agent's folder counts).
- After an avoidable mistake, write a letter: `backfill letters new TITLE --keywords a,b,c`, then fill in every field.
- Do not probe with writes to find out whether something works; read, then ask.
- Never copy secrets into letters, digests or memory; run `backfill mine --check-secrets --staged` before committing them.
- Digests land in `docs/knowledge/inbox/` (`backfill mine --digest`); they are proposals, not facts.
"""


def create(root: Path, inbox: str = DEFAULT_INBOX) -> dict[str, list[str]]:
    """Create what is missing; an existing file or folder is never touched. Returns the paths created and skipped."""
    wanted = {root / inbox / "README.md": INBOX_README}
    for agent, folder in letters.FOLDERS.items():
        wanted[root / folder / "README.md"] = letters.README_TEXT.format(agent=agent.capitalize())
    created, skipped = [], []
    for path, text in wanted.items():
        if path.exists():
            skipped.append(path.relative_to(root).as_posix())
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as handle:
            handle.write(text)
        created.append(path.relative_to(root).as_posix())
    return {"created": created, "skipped": skipped}
