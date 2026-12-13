# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Post-mortem letters : search them before a task, create one from the template, check their format.

A letter is a short markdown file in ``.claude-letters/`` or ``.codex-letters/`` of a project (the folder of the other agent counts too).
The folder is named after the agent that writes the letter, like the log folders (``.claude-logs``, ``.codex-logs``). The older names
``_claude_letters/`` and ``_codex_letters/`` are still read; ``backfill letters migrate`` renames them.
Two shapes exist on this machine and both are read:

* the template of the folders' READMEs: ``- Date:``, ``- Keywords:``, ``- Trigger:``, ``- Impact:``, ``- Correction:``, ``- Prevention:``;
* the older section shape: ``## What happened``, ``## Why it happened``, ``## Correction``, ``## Prevention rule``, ``## Keywords``.

``backfill letters new`` always writes the template shape. Reading is done through the shared index (``minedb.refresh_letters``), so a
search over every project does not walk the folders again.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from backfill import mine

FOLDERS = {"claude": ".claude-letters", "codex": ".codex-letters"}
LEGACY_FOLDERS = {"claude": "_claude_letters", "codex": "_codex_letters"}
TEMPLATE_FIELDS = ("Date", "Keywords", "Trigger", "Impact", "Correction", "Prevention")
# older letters use sections; each maps onto the template field it plays the role of
SECTION_ALIASES = {
    "what happened": "Trigger",
    "why it happened": "Impact",
    "prevention rule": "Prevention",
}
NAME_DATE = re.compile(r"-(\d{4}-\d{2}-\d{2})\.md$")
BULLET = re.compile(r"^- (Date|Keywords|Trigger|Impact|Correction|Prevention):[ \t]*(.*)$", re.I)
SECTION = re.compile(r"^#{2,3}\s+(.+?)\s*$")
PLACEHOLDER = "TODO"
README_TEXT = """# {agent} Letters

This folder stores short post-mortem style lessons for avoidable mistakes.

Recommended file shape:

```md
# <title>

- Date: YYYY-MM-DD
- Keywords: keyword-one, keyword-two, keyword-three
- Trigger: short description of the failure
- Impact: what went wrong
- Correction: what fixed it
- Prevention: the new rule or check
```

Naming rule: start with the main keywords and end with the date, for example `desktop-port-config-2026-05-22.md`.

Planning rule: before a new task, review the letters whose keywords match the task (`backfill letters search WORDS`).
"""


def letter_files(root: Path) -> list[tuple[Path, str]]:
    """``(file, agent)`` of every letter below ``root``, the README of each folder left out."""
    found: list[tuple[Path, str]] = []
    for path, is_dir in mine._walk(root, 5):
        if is_dir and mine.LETTER_DIR.match(path.name):
            agent = "codex" if "codex" in path.name else "claude"
            found += [(p, agent) for p in sorted(path.glob("*.md")) if p.name != "README.md"]
    return found


def parse(text: str, name: str = "") -> dict[str, Any]:
    """Title and the template fields (``Date`` ... ``Prevention``) of a letter in either shape, as plain strings."""
    title, fields, current, section = "", {}, None, None
    for line in text.splitlines():
        if not title and line.startswith("# "):
            title = line[2:].strip()
            continue
        bullet = BULLET.match(line)
        if bullet:
            current, section = bullet.group(1).capitalize(), None
            fields[current] = bullet.group(2).strip()
            continue
        head = SECTION.match(line)
        if head:
            label = head.group(1).strip().lower()
            section, current = SECTION_ALIASES.get(label, label.capitalize()), None
            fields.setdefault(section, "")
            continue
        target = current or section
        if target and line.strip():
            fields[target] = (fields.get(target, "") + " " + line.strip()).strip()
    stamp = NAME_DATE.search(name)
    if not fields.get("Date") and stamp:
        fields["Date"] = stamp.group(1)
    return {"title": title, "fields": fields}


def check_text(text: str, name: str) -> list[str]:
    """Problems of one letter, empty when it follows the format."""
    parsed, problems = parse(text, name), []
    if not NAME_DATE.search(name):
        problems.append("file name does not end with -YYYY-MM-DD.md")
    if not parsed["title"]:
        problems.append("no '# title' line")
    for field in TEMPLATE_FIELDS:
        value = parsed["fields"].get(field, "")
        if not value:
            problems.append(f"missing {field}")
        elif PLACEHOLDER in value.split():
            problems.append(f"{field} still holds the {PLACEHOLDER} placeholder")
    return problems


def check(roots: list[Path]) -> list[dict[str, str]]:
    """Check every letter of the given projects against the letter format; returns ``{file, problem}`` rows, empty when all are fine."""
    out = []
    for root in roots:
        for path, _agent in letter_files(root):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                out.append({"file": str(path), "problem": f"unreadable: {exc}"})
                continue
            out += [{"file": str(path), "problem": problem} for problem in check_text(text, path.name)]
    return out


def _words(query: list[str]) -> list[str]:
    seen: list[str] = []
    for part in query:
        for word in re.split(r"[^a-z0-9]+", part.lower()):
            if len(word) >= 2 and word not in seen:
                seen.append(word)
    return seen


def score(row: dict[str, Any], words: list[str]) -> float:
    """Keyword hits 3, title hits 2, body hits 1 for each search word; 0 when nothing matches."""
    keywords, title, body = (str(row.get(k) or "").lower() for k in ("keywords", "title", "body"))
    return sum(3.0 * (w in keywords) + 2.0 * (w in title) + 1.0 * (w in body) for w in words)


def search(rows: list[dict[str, Any]], query: list[str], *, current: str = "", limit: int = 10) -> list[dict[str, Any]]:
    """Best matches first; on equal scores the current project's letters come first, then the newest."""
    words = _words(query)
    hits = [{**row, "score": points} for row in rows if words and (points := score(row, words))]
    hits.sort(key=lambda r: str(r.get("date") or ""), reverse=True)
    hits.sort(key=lambda r: (-r["score"], r["project"] != current))
    return hits[:limit]


def slug(text: str) -> str:
    """A file-name slug: lower case, every run of other characters turned into one hyphen, no hyphen at either end."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def new(root: Path, title: str, keywords: list[str], agent: str, *, today: date | None = None) -> Path:
    """Write ``<keywords>-YYYY-MM-DD.md`` from the template; an existing file is never replaced (``FileExistsError``)."""
    words = [slug(k) for k in keywords if slug(k)]
    if not title.strip() or not words:
        raise ValueError("a letter needs a title and at least one keyword")
    stamp = (today or date.today()).isoformat()
    folder = root / FOLDERS[agent]
    folder.mkdir(parents=True, exist_ok=True)
    readme = folder / "README.md"
    if not readme.exists():
        readme.write_text(README_TEXT.format(agent=agent.capitalize()), encoding="utf-8")
    path = folder / f"{'-'.join(words[:3])}-{stamp}.md"
    body = (
        f"# {title.strip()}\n\n- Date: {stamp}\n- Keywords: {', '.join(keywords)}\n- Trigger: {PLACEHOLDER}\n"
        f"- Impact: {PLACEHOLDER}\n- Correction: {PLACEHOLDER}\n- Prevention: {PLACEHOLDER}\n"
    )
    with path.open("x", encoding="utf-8") as handle:  # "x": fail instead of replacing
        handle.write(body)
    return path


def detect_agent(env: Mapping[str, str]) -> str | None:
    """The agent this process runs under, or None when it is neither or both.

    Claude Code sets ``CLAUDECODE`` in the shell of its tools (seen in a live session); Codex tool environments carry ``CODEX_CI``
    (seen in a Codex session log) and the older loggers read ``CODEX_THREAD_ID``.
    """
    claude = bool(env.get("CLAUDECODE"))
    codex = bool(env.get("CODEX_CI") or env.get("CODEX_THREAD_ID"))
    return "claude" if claude and not codex else "codex" if codex and not claude else None


def default_agent(root: Path, env: Mapping[str, str] | None = None) -> str:
    """Whose folder a new letter goes to: the agent in use now; else the one folder the project has; else claude."""
    found = detect_agent(os.environ if env is None else env)
    if found:
        return found
    have = [agent for agent in FOLDERS if (root / FOLDERS[agent]).is_dir() or (root / LEGACY_FOLDERS[agent]).is_dir()]
    return have[0] if len(have) == 1 else "claude"


def migrate(root: Path) -> dict[str, list[str]]:
    """Rename ``_claude_letters`` / ``_codex_letters`` to the dot names; files move one by one and an existing file is never replaced."""
    moved: list[str] = []
    kept: list[str] = []
    for agent, old in LEGACY_FOLDERS.items():
        source, target = root / old, root / FOLDERS[agent]
        if not source.is_dir():
            continue
        if not target.exists():
            source.rename(target)
            moved.append(f"{old}/ -> {FOLDERS[agent]}/")
            continue
        for item in sorted(source.iterdir()):
            if (target / item.name).exists():
                kept.append(f"{old}/{item.name} (a file of that name is already in {FOLDERS[agent]}/)")
            else:
                item.rename(target / item.name)
                moved.append(f"{old}/{item.name} -> {FOLDERS[agent]}/")
        try:
            source.rmdir()
        except OSError:
            pass
    return {"moved": moved, "kept": kept}
