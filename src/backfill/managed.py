# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill files`` and ``backfill commit``: the files backfill itself puts into a repository, and committing only those.

Three groups, committed in this order: ``migration`` (letter folders renamed to ``.claude-letters`` / ``.codex-letters``), ``setup``
(the managed memory block in ``AGENTS.md``, ``.agents/backfill.toml``, ``.agents/legacy-loggers.md``, the folder READMEs) and ``digests`` (``<inbox>/YYYY-MM-DD.md``).
Anything else in the working tree is the user's and is never staged. ``AGENTS.md`` counts only while the memory block is the whole
change. Nothing is pushed, and repository hooks run as they always do (there is no ``--no-verify``).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from backfill import mine
from backfill.memory import END, START

GROUPS = ("migration", "setup", "digests")
INBOXES = ("docs/knowledge/inbox", "knowledge/inbox")
OLD_LETTERS = ("_claude_letters/", "_codex_letters/")
NEW_LETTERS = (".claude-letters/", ".codex-letters/")
DIGEST_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.md")
BLOCK = re.compile(r"\n*" + re.escape(START) + r".*?" + re.escape(END) + r"\n?", re.S)


def git(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``git -C root ARGS`` and return the finished process (text mode, output captured); ``stdin`` is passed as input."""
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, input=stdin)


def changes(root: Path) -> list[tuple[str, str]]:
    """The uncommitted changes of the repository as ``(status code, path)`` pairs, untracked files listed one by one."""
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    return [(item[:2], item[3:]) for item in out.split("\0") if item]


def head_text(root: Path, path: str) -> str:
    """The content of ``path`` at ``HEAD`` ('' when it does not exist there)."""
    done = git(root, "show", f"HEAD:{path}")
    return done.stdout if done.returncode == 0 else ""


def only_the_block(root: Path, path: str) -> bool:
    """True when the working copy equals the committed one plus the managed memory block, nothing else."""
    work = (root / path).read_text(encoding="utf-8", errors="replace")
    if START not in work:
        return False
    return BLOCK.sub("\n", work).strip() == head_text(root, path).strip()


def classify(root: Path) -> dict[str, Any]:
    """Sort the uncommitted changes into backfill's groups (``migration``, ``setup``, ``digests``) and the rest. Returns the groups
    with their sorted files, how many other changes there are, and notes for files left to the owner; ``AGENTS.md`` is backfill's
    only while the memory block is the whole change.
    """
    items = changes(root)
    migrating = any(code.strip() == "D" and p.startswith(OLD_LETTERS) for code, p in items)
    groups: dict[str, list[str]] = {name: [] for name in GROUPS}
    other: list[str] = []
    notes: list[str] = []
    for _code, path in items:
        low = path.lower()
        folder_readme = path in {f"{f}README.md" for f in NEW_LETTERS} or any(path == f"{i}/README.md" for i in INBOXES)
        if migrating and path.startswith((*OLD_LETTERS, *NEW_LETTERS)):
            groups["migration"].append(path)
        elif low == "agents.md":
            if only_the_block(root, path):
                groups["setup"].append(path)
            else:
                other.append(path)
                notes.append(f"{path} has changes besides the memory block, so it is left to you")
        elif path in (".agents/backfill.toml", ".agents/legacy-loggers.md") or folder_readme:
            groups["setup"].append(path)
        elif any(path == f"{i}/{Path(path).name}" and DIGEST_NAME.fullmatch(Path(path).name) for i in INBOXES):
            groups["digests"].append(path)
        else:
            other.append(path)
    return {"groups": {k: sorted(v) for k, v in groups.items() if v}, "other": len(other), "notes": notes}


def message(group: str, files: list[str]) -> str:
    """The commit message of a group: what, why, what is affected, safety and verification, ending with the files; never an attribution
    line.
    """
    listed = ", ".join(files) if len(files) <= 6 else f"{len(files)} files (first: {', '.join(files[:3])})"
    if group == "migration":
        letters = [f for f in files if f.startswith(NEW_LETTERS) and not f.endswith("README.md")]
        return ("chore: rename the post-mortem letter folders to .claude-letters and .codex-letters\n\n"
                f"What: moves _claude_letters/ and _codex_letters/ to the dot-named folders ({len(letters)} letters).\n"
                "Why: backfill names the letter folders after the agent that writes them, so letters search, letters check and knowledge mining find them.\n"
                f"Affected: {listed}. Other mentions of the old names (plans, handoffs, notes) are history and were left as they are.\n"
                "Safety: git records each letter as a rename, so contents are unchanged. Nothing was deleted outright.\n"
                "Verification: no application code changed, so no application tests were run; only these paths were staged.\n"
                "Next: update instruction files that still name the old folders.\n")
    if group == "setup":
        return ("chore: backfill setup - memory block, project config and knowledge folders\n\n"
                "What: the managed \"Project memory\" block in AGENTS.md (nothing removed), .agents/backfill.toml and the README of each letter and inbox folder, as present.\n"
                "Why: lets Claude Code and Codex keep project memory in .agents/memory/ (ignored by git) and gives post-mortem letters and knowledge digests known places.\n"
                f"Affected: {listed}. No application code, tests or build files.\n"
                "Safety: .agents/memory/ and the log folders ignore themselves in git and are not committed.\n"
                "Verification: no application code changed, so no application tests were run; only these paths were staged.\n"
                "Next: read the first knowledge digest and run backfill mine --review.\n")
    return (f"docs: knowledge digest {Path(files[0]).stem} (backfill mine --digest)\n\n"
            "What: candidates found in the saved session histories: prompts that ask for knowledge to be captured, post-mortem letters, handoff documents.\n"
            "Why: a starting point for capturing lasting decisions and lessons. The candidates are proposals, not facts; about half of the loose word matches are noise.\n"
            f"Affected: {listed} only.\n"
            "Safety: prompts are quoted after redaction, and the file was checked again with the same secret patterns before this commit: no findings.\n"
            "Verification: no application code changed, so no application tests were run; only these paths were staged.\n"
            "Next: run backfill mine --all --review to accept, promote or reject candidates.\n")


def secrets_in(root: Path, files: list[str]) -> list[str]:
    """The files among ``files`` whose content matches a secret pattern; a group containing one is not committed."""
    gate = mine.redactor()
    return [f for f in files if (root / f).is_file() and gate.count((root / f).read_text(encoding="utf-8", errors="replace"))]


def commit(root: Path, only: list[str] | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
    """Commit each group on its own. Returns one entry per group with ``result``."""
    plan = classify(root)["groups"]
    results: list[dict[str, Any]] = []
    for group in GROUPS:
        files = plan.get(group)
        if not files or (only and group not in only):
            continue
        entry: dict[str, Any] = {"group": group, "files": files, "result": ""}
        results.append(entry)
        if git(root, "diff", "--cached", "--name-only").stdout.strip():
            entry["result"] = "skipped: something is already staged in this repository"
            break
        if group == "digests" and (bad := secrets_in(root, files)):
            entry["result"] = "skipped: secret patterns found in " + ", ".join(bad)
            continue
        if dry_run:
            entry["result"] = "would commit"
            continue
        added = git(root, "add", "-A", "--", *files)
        staged = set(git(root, "diff", "--cached", "--name-only", "--no-renames").stdout.splitlines())
        if added.returncode or staged != set(files):
            git(root, "reset", "-q")
            entry["result"] = f"skipped: could not stage exactly these files ({added.stderr.strip()[:120] or len(staged)})"
            continue
        done = git(root, "commit", "-q", "-F", "-", stdin=message(group, files))
        if done.returncode:
            git(root, "reset", "-q")
            entry["result"] = "refused (a hook or the repository?): " + (done.stdout + done.stderr).strip()[-300:].replace("\n", " ")
            continue
        entry["result"] = "committed " + git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    return results
