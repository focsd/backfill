# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill agent [TASK]``: the prompts backfill hands to an agent session, in one place.

Every task is the same pattern: backfill prints a self-contained prompt with the facts it can collect itself filled in; the agent reads it,
does the work with the tools it already has (including other ``backfill`` commands), and a ``backfill`` command checks the result.

* ``handoff``: write the handoff for recent work into the knowledge folder (``backfill handoff`` is the shortcut; ``--check`` verifies it).
* ``capture``: update the project's lasting documents from the session (the knowledge-mining prompt, may commit; never pushes unless told).
* ``digest``: write one dated digest of candidates into the inbox (no document edits, no push).
* ``repair``: diagnose a broken backfill setup from the doctor report.
* ``letter``: write a post-mortem letter for a mistake that cost time.
"""

from __future__ import annotations

TASKS: dict[str, tuple[str, bool]] = {  # name -> (what it does, needs a project)
    "handoff": ("write the handoff for recent work into the knowledge folder (`backfill handoff`; `--check FILE` verifies it)", True),
    "capture": ("update the project's lasting documents from this session's lessons (may commit; pushes only with --push yes)", False),
    "digest": ("write one dated digest of knowledge candidates into the inbox (no document edits, no push)", False),
    "repair": ("diagnose a broken backfill setup from the doctor report and propose fixes", False),
    "letter": ("write a post-mortem letter for a mistake that cost time, after searching the existing ones", True),
}
LETTER_VERSION = 1

LETTER = """\
# Write a post-mortem letter for a mistake that cost time in `{name}` (backfill letter prompt, version {version})

Write ONE short letter so that the same mistake is not made again, by any agent or person, in this repository. Letters are searched by keyword before related work starts, so the keywords matter as much as the text.

## Rules (read first)

1. **Only a real, avoidable mistake or trap qualifies**: something that cost time and that a sentence of advice would have prevented. An ordinary bug fixed in the normal flow is not a letter.
2. **Search first.** `backfill letters search WORDS --all` with the words of the error message and the tools involved. If a letter already covers it, add the new occurrence and a sharper prevention line to that letter instead of writing another, and say so.
3. **Facts only**: what happened, the symptom you saw, the root cause, the fix, how to prevent it. Exact commands, paths and error text. No blame, no story.
4. **Never copy secrets**; never edit, delete or commit backfill's logs (`.claude-logs/`, `.codex-logs/`). Do not commit the letter unless the owner asked.

## Steps

1. Name the mistake in one sentence. Pick three to six keywords someone would type when about to repeat it (words from the error, the tool, the file).
2. Search: `backfill letters search WORDS --all`.
3. Create it: `backfill letters new TITLE --keywords a,b,c` (it writes the file from the template into this repository's letters folder and prints the path).
4. Fill in every field of the template: what happened, impact, root cause, fix, prevention. No `TODO` may remain.
5. Run `backfill letters check` and fix every problem reported for the new file.
6. Final answer to the owner: the file path and the one-line prevention.
"""


def letter_prompt(name: str) -> str:
    """The prompt for the ``letter`` task, with the project's name and the prompt version filled in."""
    return LETTER.format(name=name, version=LETTER_VERSION)


def listing() -> str:
    """The text printed by ``backfill agent``: what the command does, one line per task, and an example."""
    width = max(len(name) for name in TASKS)
    lines = ["backfill agent TASK prints a prompt for an agent session (Claude Code or Codex). Paste it, or pipe it in; the agent does the rest.", ""]
    lines += [f"  {name.ljust(width)}  {summary}" for name, (summary, _) in TASKS.items()]
    lines += ["", "Example: backfill agent handoff   (then, after the agent has written it: backfill handoff --check FILE)"]
    return "\n".join(lines)
