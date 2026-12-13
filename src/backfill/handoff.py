# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill handoff``: the prompt that makes an agent write the handoff for recent work, and the check that closes the loop.

``backfill handoff`` prints a prompt with a *context pack* filled in (git state, commits and sessions of the window, earlier handoffs) so the
agent starts from evidence. The agent writes one document into the project's knowledge folder; ``backfill handoff --check FILE`` then verifies
what a machine can verify: the sections, that every path and commit it names exists, that no placeholder or secret is left.

The structure comes from the handoffs that worked in practice (a state paragraph, what changed in order with commits, gotchas, rules, open
items for the owner, an honest verification status, numbered first steps). Changes to the text are listed in CHANGELOG.md; bump ``VERSION``.
"""

from __future__ import annotations

import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backfill import mine, ops
from backfill.layout import AGENT_LABEL
from backfill.util import Context, parse_time

VERSION = 1
SINCE_LAST = "last-handoff"  # the window that starts at the newest handoff of the project
DEFAULT_WINDOW = SINCE_LAST
FALLBACK_WINDOW = "7d"  # used while the project has no handoff yet
MINIMUM_WINDOW = timedelta(days=1)  # never shorter, so a pack asked for right after a handoff is not empty
DATED = re.compile(r"(\d{4}-\d{2}-\d{2})")
LETTER_FOLDERS = (".claude-letters", ".codex-letters", "_claude_letters", "_codex_letters")
SECTIONS = (  # (heading start, required)
    ("state", True), ("standing rules", False), ("what changed", True), ("decisions", False), ("open items", False), ("in progress", False),
    ("gotchas", False), ("verification status", True), ("corrections", False), ("first steps", True),
)
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME|XXX)\b|<[A-Za-z][^<>\n]{0,40}>|lorem ipsum", re.I)
SKIP_LINE = re.compile(r"\((to create|missing|removed|archived|new|planned)\)", re.I)
PATHISH = re.compile(r"^[\w.@+\-]+(?:/[\w.@+\-]+)+/?$")
HASH = re.compile(r"^(?=.*\d)[0-9a-f]{7,40}$")


# --- where the document goes ---------------------------------------------------------------------------------------


def handoff_dir(root: Path, config: dict[str, Any]) -> str:
    """The knowledge folder for handoffs, relative to the project: the configured one, else next to the digest inbox the project already has."""
    configured = str(config.get("handoff", {}).get("dir") or "")
    if configured:
        return configured
    if (root / "knowledge").is_dir() and not (root / "docs" / "knowledge").is_dir():
        return "knowledge/handoffs"
    return "docs/knowledge/handoffs"


def handoffs(root: Path, config: dict[str, Any]) -> list[Path]:
    """The ``*.md`` files in the handoff folder (README excluded), newest name first."""
    folder = root / handoff_dir(root, config)
    return sorted((p for p in folder.glob("*.md") if p.name.lower() != "readme.md"), reverse=True) if folder.is_dir() else []


def discover(root: Path, config: dict[str, Any]) -> list[Path]:
    """Every handoff of the project, newest first: the knowledge folder, plus any tracked ``*handoff*.md`` / ``*handover*.md`` elsewhere
    (``tasks/``, ``docs/``, next to an app); templates and READMEs are not handoffs."""
    found = {p.resolve(): p for p in handoffs(root, config)}
    listed = git(root, "ls-files", ":(icase)*handoff*.md", ":(icase)*handover*.md")
    for line in listed.splitlines():
        path = root / line
        if path.is_file() and path.name.lower() != "readme.md" and "template" not in path.name.lower():
            found.setdefault(path.resolve(), path)
    return sorted(found.values(), key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def latest(root: Path, config: dict[str, Any]) -> Path | None:
    """The newest handoff of the project, or ``None``; see ``discover`` for where handoffs are looked for."""
    found = discover(root, config)
    return found[0] if found else None


def written_at(path: Path) -> datetime:
    """When a handoff was written: the ``YYYY-MM-DD`` in its file name (midnight UTC, and it survives a fresh clone), else the file's age."""
    match = DATED.search(path.name)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def resolve_window(root: Path, config: dict[str, Any], window: str, now: datetime | None = None) -> tuple[datetime, str]:
    """The start of the context pack and the text that names it (``recap --since`` understands it).

    A duration or date (``7d``, ``2026-12-01``) is used as given. ``last-handoff`` starts at the newest handoff of the project (see
    ``discover``), or ``FALLBACK_WINDOW`` back while there is none, and is never shorter than ``MINIMUM_WINDOW``. Raises ``ValueError`` for text
    that is neither.
    """
    now = now or datetime.now(UTC)
    window = window.strip().lower()
    if window != SINCE_LAST:
        return ops.parse_since(window, now), window
    found = discover(root, config)
    since = max(written_at(p) for p in found) if found else ops.parse_since(FALLBACK_WINDOW, now)
    since = min(since, now - MINIMUM_WINDOW)
    return since, since.strftime("%Y-%m-%d")


# --- the context pack ----------------------------------------------------------------------------------------------


def git(root: Path, *args: str) -> str:
    """Run ``git -C root ARGS`` and return its trimmed output; '' on failure, timeout (20 s) or when git is missing."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def last_reply(history: Path) -> str:
    """The last thing the assistant said in words: tool calls, tool results and fenced blocks are left out."""
    try:
        text = history.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for block in reversed(re.split(r"(?m)^## ", text)[1:]):
        head, _, body = block.partition("\n")
        if not head.startswith("Assistant"):
            continue
        body = re.sub(r"(?s)<details.*?</details>", "", body)
        kept, fenced = [], False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):  # a fence opens or closes; what is inside (tool input and output) is not prose
                fenced = not fenced
            elif stripped and not fenced and not stripped.startswith(("**Tool", "<summary", "</", "_(reasoning block")):
                kept.append(stripped)
        if kept:
            return " ".join(kept)
    return ""


def collect(ctx: Context, root: Path, config: dict[str, Any], since: datetime, *, now: datetime | None = None) -> dict[str, Any]:
    """Everything backfill can know without asking a model. Prompts and replies are redacted and stripped of dead file links."""
    now = now or datetime.now(UTC)
    cap = config.get("handoff", {})
    redact = mine.redactor().text

    def clean(text: str, limit: int, *, tail: bool = False) -> str:
        return ops._clip(redact(mine.plain_links(text)), limit, tail=tail)

    sessions = []
    for layout in ops.layouts_for(root, ctx):
        for state in ops.session_states(layout):
            seen = parse_time(state.get("last_seen_at"))
            if not seen or seen < since:
                continue
            history = layout.history_path(str(state["session_id"]))
            reply = last_reply(history)
            try:
                shown = history.relative_to(root).as_posix()
            except ValueError:
                shown = str(history)
            sessions.append({
                "agent": layout.agent, "id": str(state["session_id"])[:8], "seen": seen.astimezone().strftime("%Y-%m-%d %H:%M"), "_seen": seen,
                "turns": int(state.get("turn_count") or 0), "tool_calls": int(state.get("tool_calls") or 0),
                "title": clean(str(state.get("title") or state.get("first_prompt") or "(untitled)"), 120),
                "ended_with": clean(reply, 240, tail=True) if reply else "", "history": shown,
            })
    sessions.sort(key=lambda s: s["_seen"], reverse=True)
    for item in sessions:
        del item["_seen"]
    folder = handoff_dir(root, config)
    day = now.astimezone().strftime("%Y-%m-%d")
    earlier = discover(root, config)
    status = git(root, "status", "--short").splitlines()
    letters = sorted(
        f"{name}/{p.name}" for name in LETTER_FOLDERS if (root / name).is_dir() for p in (root / name).glob("*.md")
        if p.name.lower() != "readme.md" and datetime.fromtimestamp(p.stat().st_mtime, UTC) >= since
    )
    tasks = sorted(
        p.relative_to(root).as_posix() for p in (root / "tasks").glob("*.md")
        if p.name.lower() != "readme.md" and datetime.fromtimestamp(p.stat().st_mtime, UTC) >= since
    ) if (root / "tasks").is_dir() else []
    iso = since.astimezone().strftime("%Y-%m-%d %H:%M")
    upstream = git(root, "rev-list", "--left-right", "--count", "@{u}...HEAD")
    behind, ahead = (upstream.split() + ["?", "?"])[:2] if upstream else ("?", "?")
    shown = int(cap.get("commits", 30))
    commits = git(root, "log", f"--since={iso}", "--date=short", "--format=%h %ad %s", f"-n{shown}").splitlines()
    commits_total = int(git(root, "rev-list", "--count", f"--since={iso}", "HEAD") or 0)
    return {
        "name": root.name, "root": str(root), "now": now.astimezone().strftime("%Y-%m-%d %H:%M"), "day": day, "since": iso,
        "branch": git(root, "rev-parse", "--abbrev-ref", "HEAD") or "(not a git repository)", "head": git(root, "rev-parse", "--short", "HEAD"),
        "ahead": ahead, "behind": behind, "dirty": [clean(line, 110) for line in status[:25]], "dirty_total": len(status),
        "commits": [clean(line, 130) for line in commits], "commits_total": commits_total, "sessions": sessions[: int(cap.get("sessions", 12))], "sessions_total": len(sessions),
        "letters": letters[:10], "tasks": tasks[:10], "folder": folder, "path": f"{folder}/{day}-<topic-slug>.md",
        "today": next((p.relative_to(root).as_posix() for p in earlier if day in p.name), ""),
        "previous": [p.relative_to(root).as_posix() for p in earlier if day not in p.name][:3],
    }


def pack(facts: dict[str, Any]) -> str:
    """The context pack as the markdown list inserted into the prompt: git state, commits, sessions with where they ended, changed
    letters and tasks, earlier handoffs.
    """
    out = [f"- Project: `{facts['name']}` at `{facts['root']}`; collected {facts['now']}; window: since {facts['since']}."]
    out.append(f"- Git: branch `{facts['branch']}` at `{facts['head'] or '?'}`; ahead {facts['ahead']} / behind {facts['behind']} of its upstream (`?` = no upstream); "
               f"{facts['dirty_total']} uncommitted change(s).")
    out += [f"  - `{line}`" for line in facts["dirty"]]
    if facts["dirty_total"] > len(facts["dirty"]):
        out.append(f"  - ... and {facts['dirty_total'] - len(facts['dirty'])} more")
    total, shown = facts["commits_total"], len(facts["commits"])
    out.append("- Commits in the window: " + ("none" if not total else f"{total}" + (f", newest {shown} shown" if total > shown else "")))
    out += [f"  - `{line}`" for line in facts["commits"]]
    total_s = facts["sessions_total"]
    out.append("- Sessions in the window: " + ("none logged" if not total_s else f"{total_s}" + (f", newest {len(facts['sessions'])} shown" if total_s > len(facts["sessions"]) else "")))
    for s in facts["sessions"]:
        out.append(f"  - {s['seen']} {AGENT_LABEL.get(s['agent'], s['agent'])} `{s['id']}` {s['turns']} turns, {s['tool_calls']} tool calls: {s['title']}")
        out.append(f"    history: `{s['history']}`" + (f"; ended with: {s['ended_with']}" if s["ended_with"] else ""))
    if facts["letters"]:
        out.append("- Post-mortem letters written in the window: " + ", ".join(f"`{p}`" for p in facts["letters"]))
    if facts["tasks"]:
        out.append("- Task files changed in the window: " + ", ".join(f"`{p}`" for p in facts["tasks"]))
    out.append("- Earlier handoffs: " + (", ".join(f"`{p}`" for p in facts["previous"]) if facts["previous"] else "none"))
    return "\n".join(out)


# --- the prompt ----------------------------------------------------------------------------------------------------

RULES = """\
1. **Evidence before claims.** Everything you state about the state of the repository comes from a command you ran or a file you read in this task. What you can only remember from the conversation is marked `(unverified)`. A handoff that sounds sure and is wrong costs the next session more than a short one.
2. **Read-only, except for the handoff file and the letters of step 4.** Do not edit, delete, move or commit anything else (the new files stay uncommitted), do not push, do not start servers, deploys or migrations. Backfill's own logs (`.claude-logs/`, `.codex-logs/`) must never be edited, deleted, moved or committed: read them with your file-reading tool, quote little, never paste them wholesale.
3. **Never copy secrets**: tokens, passwords, keys, cookies, URLs with credentials. Write where a secret is kept ("in the keychain item X", "in `.env`, not committed"), never its value.
4. **Exact and absolute**: dates as `YYYY-MM-DD`, full paths, copy-pasteable commands, short commit hashes. No "recently", "above" or "as discussed". A path or file that does not exist (yet or any more) gets `(to create)`, `(missing)` or `(removed)` on the same line.
5. **Owner and agent are different voices.** Quote the owner's own words briefly where an instruction matters; mark what you decided yourself as `(agent decision)`; label what you only suggest as `(suggestion)`. Do not invent next steps.
6. **Short beats complete**: 60 to 150 lines. Details live in linked files (documents, tasks, letters); link, do not copy, and do not restate what README.md or AGENTS.md already say.
7. **Run only read-only checks yourself** (status commands, linters, tests) and only if each takes under two minutes and cannot change state; otherwise write `not run` with the command."""

STEPS = """\
1. **Check the context pack against reality.** Run `git status --short`, `git log --since="{since}" --date=short --format="%h %ad %s"` and `git log @{{u}}..HEAD --oneline` (unpushed), and open the changed task or plan files that matter. Correct the pack where it is wrong; it is a list of leads.
2. **Read the end of the most recent sessions' histories** (the paths above): decisions, open questions and the owner's last instructions are at the end. `backfill recap --since {window}` gives an overview. Sessions about unrelated topics are not part of this handoff; leave them out.
3. **Decide the focus**: what the owner was trying to achieve in this window, in one to three goals. Everything in the document serves them.
4. **Look for lessons.** For each mistake that cost real time, run `backfill letters search WORDS` first; when no letter covers it, write one with `backfill letters new TITLE --keywords a,b,c` and fill it in completely. Link it from the gotchas.
5. **Write the document** in the structure below, to the path above (update in place when a handoff for today exists).
6. **Check it.** Run `backfill handoff --check {path}`: it verifies the sections, that every path and commit hash you mention exists, and that no placeholder or secret is left. Also run `backfill mine --check-secrets {path}`. Fix everything reported and run both again until both are clean.
7. **Final answer to the owner**, in this order: the file path; five lines of summary; the `(unverified)` items; what needs the owner. Last line: "Resume with: attach `{path}` to a new session and say 'continue from this handoff'." Do not continue the work itself."""

STRUCTURE = """\
Start with `# Handoff YYYY-MM-DD: <topic in six words>`, then a quote block with `Updated:`, `Branch/HEAD:`, `Window:` and `Status:` (say what it continues or supersedes). Then these sections, in this order; leave a section out only when it would be empty (the three marked * are required):

- `## State in one paragraph` *: what works now, what is live or deployed, what is broken. If several environments exist, add a small table (environment, where, state). A cold reader should know after this paragraph whether to worry.
- `## Standing rules`: only rules that bit us or that the owner restated this window; link AGENTS.md for the rest.
- `## What changed, in order` *: by area, oldest first. Each bullet: what, why, and the commit hash or file, plus how it was verified (ran, tested, read back, unverified).
- `## Decisions and why`: decision, the alternatives rejected, who decided (owner, or `(agent decision)`), date.
- `## Open items for the owner`: what needs a human (a decision, a credential, an approval), in order, with the exact question to answer.
- `## In progress`: half-done work, uncommitted files and why, unpushed commits, branches, running processes, temporary files to clean up.
- `## Gotchas that cost time`: symptom, cause, fix; link the letters.
- `## Verification status` *: an honest table (check, command, result, when). What was tested, what was only reasoned about, what was not run.
- `## Corrections`: anything in an earlier handoff or in something you told the owner that turned out wrong or is now done.
- `## First steps next session` *: numbered, with exact commands. Step 1 is a read-only check that the state still matches this document."""


def render(facts: dict[str, Any], window: str = DEFAULT_WINDOW) -> str:
    """The complete handoff prompt for the facts of ``collect``; ``window`` is only named in the text. Tells the agent to update
    today's handoff when one exists and to continue from the newest earlier one.
    """
    path = facts["path"]
    if facts["today"]:
        placement = (f"A handoff for today already exists: `{facts['today']}`. Update it in place (keep what is still true, correct what is not, add an "
                     f"`## Update HH:MM` section for the newer work). Do not create a second file for today.")
        path = facts["today"]
    else:
        placement = (f"Save it as `{facts['path']}` (replace `<topic-slug>` with a short kebab-case topic; create the folder if it is missing). "
                     "Use that real file name wherever `<topic-slug>` appears below. If a handoff for today turns up there under another name, update that one instead.")
    if facts["previous"]:
        placement += (f" Read the newest earlier handoff first (`{facts['previous'][0]}`): continue from it, link it in the header, and list in `## Corrections` what "
                      "in it turned out wrong or is done.")
    return "\n".join([
        f"# Write the handoff for recent work in `{facts['name']}` (backfill handoff prompt, version {VERSION})",
        "",
        "Write ONE handoff document that lets a fresh session with no memory of this work continue it without asking anything, and save it into the project's "
        "knowledge folder. " + placement,
        "",
        "## Rules (read first)",
        "",
        RULES,
        "",
        "## Context pack (collected by backfill; leads to verify, not facts)",
        "",
        pack(facts),
        "",
        "## Steps",
        "",
        STEPS.format(since=facts["since"], window=window, path=path),
        "",
        "## Structure of the document",
        "",
        STRUCTURE,
        "",
    ])


# --- the check -----------------------------------------------------------------------------------------------------


def sections(text: str) -> list[str]:
    """The lower-cased titles of the ``##`` sections of a markdown document, in order."""
    return [m.group(1).strip().lower() for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", text)]


def inline_code(text: str) -> list[tuple[int, str]]:
    """Backticked spans outside fenced blocks, with their 1-based line numbers."""
    out, fenced = [], False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced and not SKIP_LINE.search(line):
            out += [(number, span) for span in re.findall(r"`([^`\n]+)`", line)]
    return out


def check(root: Path, path: Path) -> list[dict[str, str]]:
    """Problems found in a handoff: ``{"level": "error"|"warning", "message": ...}``. Errors fail ``backfill handoff --check``."""
    problems: list[dict[str, str]] = []

    def add(level: str, message: str) -> None:
        problems.append({"level": level, "message": message})

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [{"level": "error", "message": f"cannot read {path}: {exc}"}]
    if not re.search(r"(?m)^#\s+Handoff\b.*\d{4}-\d{2}-\d{2}", text):
        add("error", "the first heading should read `# Handoff YYYY-MM-DD: <topic>`")
    found = sections(text)
    for name, required in SECTIONS:
        if required and not any(h.startswith(name) for h in found):
            add("error", f"missing the required section `## {name.title()}`")
    lines = text.count("\n") + 1
    if lines > 300:
        add("warning", f"{lines} lines: a handoff should be short (60 to 150); move detail into linked files")
    for number, line in enumerate(text.splitlines(), 1):
        if PLACEHOLDER.search(line) and not SKIP_LINE.search(line):
            add("error", f"line {number}: placeholder left in: {PLACEHOLDER.search(line).group(0)}")  # type: ignore[union-attr]
    base = root.resolve()
    git_ok = bool(git(root, "rev-parse", "--git-dir"))
    seen: set[str] = set()
    for number, span in inline_code(text):
        for token in span.split():
            token = token.lstrip("(\"'").rstrip(",;:.)\"'")  # not a plain strip: a leading dot belongs to folders such as .claude-letters/
            if token in seen or token.startswith("-") or any(c in token for c in "*<>$~{}|") or "://" in token or ".." in token:
                continue
            seen.add(token)
            if PATHISH.match(token) and not token.startswith("/") and "@" not in token:
                if not (base / token.rstrip("/")).exists():
                    add("error", f"line {number}: `{token}` does not exist (mark it `(to create)`, `(missing)` or `(removed)` if that is intended)")
            elif HASH.match(token) and git_ok:
                if not git(root, "cat-file", "-t", token + "^{commit}"):
                    add("error", f"line {number}: `{token}` is not a commit of this repository")
    if mine.redactor().text(text) != text:
        add("error", "something that looks like a secret is in the document; replace it with where it is kept")
    return problems
