# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The knowledge-mining prompt shipped with backfill so it cannot drift from the commands it names.

``backfill mine --print-prompt [--mode DIGEST|CAPTURE] [--push yes|no] [--inbox DIR]`` prints it with the values filled in. A test
checks that every ``backfill ...`` command and flag written in backticks below exists in the CLI, and that the safety rules stay in.

Changes to the text are listed in CHANGELOG.md; bump ``VERSION`` with each one.
"""

from __future__ import annotations

VERSION = 2
MODES = ("DIGEST", "CAPTURE")
DEFAULTS = {"MODE": "DIGEST", "PUSH": "no", "INBOX": "docs/knowledge/inbox"}

TEXT = """\
You are running a knowledge-mining pass for the repository in the current directory. (prompt version {{VERSION}})

MODE: {{MODE}}      (DIGEST writes only {{INBOX}}/YYYY-MM-DD.md; CAPTURE updates the curated docs)
PUSH: {{PUSH}}

GOAL
Turn what recent AI sessions, post-mortem letters and project artifacts learned into repository
knowledge. Keep the owner's own words, exactly as typed. Never invent facts. If nothing new was
found, say so and write nothing.

RULES BEFORE YOU START
- Read AGENTS.md, CLAUDE.md and any README of the docs folders. Obey them (for example the
  repository's attribution and character rules). They override this prompt where they conflict.
- Logs are read-only: .claude-logs/ and .codex-logs/ (history/*.md, INDEX.md) must never be edited,
  deleted, moved or committed. Read them with your file-reading tool, not with shell editors. Quote from them only in the digest
  or docs, with their source.
- Never copy secrets. Redact tokens, passwords, keys, cookies and personal data of other people,
  and refer to a file or an id instead.
- Work in this repository only. Read sibling repositories only to find prompts, letters and
  artifacts that name this one, and never write into them.
- If the working tree has unrelated uncommitted changes, do not touch them. Stage only your own files.

STEP 1: FIND WHAT IS NEW
Run `backfill mine --all --rank --explain --limit 30`. It lists, since the last run, the owner's prompts ranked by signals
(capture words, corrections, the same instruction in several projects, long sessions that wrote documents and committed), each with
the reason for its score. Plain `backfill mine --all` also lists post-mortem letters and knowledge artifacts. Also read this
repository's git log and test or check output since the last run. The scan only proposes candidates: read each one and judge it by
meaning. Candidates the owner already decided (accepted, promoted or rejected) are not listed again.

STEP 2: CLASSIFY EVERY ITEM YOU KEEP
- OWNER STATEMENT: something the owner declared or decided, in their words. Never rewrite it.
- ENGINEERING DECISION: a choice made to make the work function, with the evidence behind it.
- GOTCHA: something that surprised or failed, with the rule it produced.
- POST-MORTEM LESSON: an avoidable mistake. Use the letter format: Date, Keywords, Trigger,
  Impact, Correction, Prevention. Run `backfill letters search WORDS --all` first and extend an existing letter instead of duplicating it.
- REUSABLE SCRIPT: a command or snippet that was run inline more than once or written ad hoc.
- MISSING DOCUMENTATION: a feature, script or command without a doc, or a doc that disagrees with the code.
- OPEN ITEM: work not done, a decision waiting for the owner, or something unverified.
Drop items that are already documented. Drop noise.

STEP 3: VERIFY BEFORE YOU WRITE
Confirm each fact from the code, a log, a command result or a test, not from memory. Tag every
statement: verified (you observed it), declared (the owner said it), or unverified. Correct
earlier wrong statements openly; do not hide them.

STEP 4: WRITE
DIGEST: create {{INBOX}}/YYYY-MM-DD.md with: a one-paragraph summary; the items by class
with sources (repository, tool, session id, UTC time, file path); owner prompts as verbatim
blockquotes; proposed letters as ready-to-copy text; proposed script and doc changes as short
descriptions, not applied; open questions for the owner. If the file for today exists, append.
Do not edit any existing document in DIGEST mode, and do not decide candidates for the owner.
CAPTURE: also update, creating what is missing and extending what exists: a handoff document, a decision
register that keeps owner statements (O ids) apart from engineering decisions (D ids), engineering
notes with gotchas and a work log, reusable scripts in scripts/ or tools/ with a catalog entry and a
test where cheap, letters for new failures (create them with `backfill letters new TITLE --keywords a,b,c` and fill in every field),
and pointers from AGENTS.md or the handbook. Refresh checksums or catalogs the repository keeps. Lasting facts about the project or the
owner go to the project memory (`backfill mine --decide ID accept`); a rule that holds in every project goes to the global memory
(`backfill mine --decide ID promote`); noise is rejected (`backfill mine --decide ID reject`) so it is not offered again.

STEP 5: CHECK AND RECORD
Run the repository's tests and static checks, `backfill letters check` when you touched letters, and `backfill mine --check-secrets --staged`
before committing (it exits 1 when staged changes hold something that looks like a secret; fix that first). Commit only your own files with a clear message that
follows the repository's attribution rule. Push only if PUSH is yes. `backfill mine` remembers the time of this run by itself.

STEP 6: REPORT
End with a short report: what was found, what you wrote and where, what needs the owner's decision,
what is unverified, and anything you skipped and why. Do not paste log contents into the report.

LIMITS
At most 30 items per run. Never delete anything. Stop and report if a rule above cannot be met.
"""


def render(mode: str = DEFAULTS["MODE"], push: str = DEFAULTS["PUSH"], inbox: str = DEFAULTS["INBOX"]) -> str:
    """The prompt with ``MODE``, ``PUSH`` and ``INBOX`` filled in; raises ``ValueError`` for a value it does not accept."""
    mode = mode.upper()
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if push.lower() not in ("yes", "no"):
        raise ValueError("push must be yes or no")
    if mode == "DIGEST" and push.lower() == "yes":
        raise ValueError("DIGEST mode never pushes: use push=no (or MODE CAPTURE)")
    values = {"VERSION": str(VERSION), "MODE": mode, "PUSH": push.lower(), "INBOX": inbox.strip().rstrip("/") or DEFAULTS["INBOX"]}
    text = TEXT
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text
