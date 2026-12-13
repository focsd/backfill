# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill mine``: find knowledge-mining material in the saved histories, read-only.

It lists

* your prompts that ask for knowledge to be captured, tiered ``strong`` (a capture verb and a knowledge word) and
  ``loose`` (a knowledge word, or a topic word with a capture verb). The match is by word, not by meaning: about half of the
  loose matches are noise, so the output is a list of candidates, not conclusions;
* post-mortem letters (``.claude-letters/``, ``.codex-letters/``; the older ``_claude_letters/``, ``_codex_letters/`` too) with their ``Keywords:`` line;
* knowledge artifacts (handoffs, decision registers, post-mortems, gotchas, lessons, work logs, retros).

A prompt is read whole (up to 1500 characters), so a keyword on a later line of a multi-line prompt is found too.

It only reads. Everything it prints passes the redaction gate (``Redactor``, always on and with the extra patterns of
``redact.PATTERNS``), because digests quote prompts verbatim and are copied into committed documents.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from backfill import ops
from backfill.config import load_config
from backfill.redact import Redactor
from backfill.util import Context, iso_utc_now, parse_time, read_json, write_json

CAPTURE_WORDS = (
    r"tak(?:e|ing)", r"gather(?:ing)?", r"combine", r"write (?:it )?down", r"save", r"put (?:it )?to", r"copy over",
    r"collect", r"extract", r"mine", r"harvest", r"distil+",
)
KNOWLEDGE_WORDS = (
    r"intell?igen\w*", r"knowledge", r"insights?", r"decisions?", r"desitions?", r"decitions?", r"handoff", r"hand-off",
    r"lessons?", r"post[- ]?mortem", r"letters?",
)
TOPIC_WORDS = (r"documentation", r"docs?", r"scripts?", r"usefull", r"useful", r"what am i missing", r"learn\w*")
SKIP_DIRS = {"node_modules", ".git", ".venv", ".build", "dist", "DerivedData", "vendor", "__pycache__", ".gradle", "build"}
ARTIFACT = re.compile(r"^(handoff.*|decision-register.*|.*post-?mortem.*|gotchas|lessons.*|retro.*|work-log.*)\.md$", re.I)
LETTER_DIR = re.compile(r"^[._](codex|claude)[-_]letters$")  # .codex-letters, .claude-letters; _codex_letters, _claude_letters (older)
USER_TURN = re.compile(
    r"^## User\s+_\((?P<ts>[^)]*)\)_[ \t]*\n(?P<body>.*?)(?=\n_\(injected|\n```|\n## |\Z)", re.S | re.M
)
SYSTEMISH = re.compile(r"SYSTEM NOTIFICATION|^<(?:system-reminder|command-name|local-command)", re.I)
MIN_CHARS, MAX_CHARS = 8, 1500
STATE_NAME = "mine-state.json"


def _alternation(words: Iterable[str], extra: Iterable[str] = ()) -> str:
    return "|".join([*words, *(re.escape(w.strip()) for w in extra if w.strip())])


class Words:
    """The three word lists as compiled patterns; extra words come from ``[mine]`` in the machine config."""

    def __init__(self, extra: dict[str, list[str]] | None = None) -> None:
        extra = extra or {}
        self.capture = re.compile(rf"\b(?:{_alternation(CAPTURE_WORDS, extra.get('capture_words', []))})\b", re.I)
        self.knowledge = re.compile(rf"(?:{_alternation(KNOWLEDGE_WORDS, extra.get('knowledge_words', []))})", re.I)
        self.topic = re.compile(rf"\b(?:{_alternation(TOPIC_WORDS, extra.get('topic_words', []))})\b", re.I)

    def classify(self, text: str) -> str | None:
        """Classify a prompt: ``strong`` when it asks for capture and names knowledge, ``loose`` when it names knowledge or a topic
        together with a capture word, else ``None``.
        """
        if self.capture.search(text) and self.knowledge.search(text):
            return "strong"
        if self.knowledge.search(text) or (self.topic.search(text) and self.capture.search(text)):
            return "loose"
        return None


def user_prompts(markdown: str) -> list[tuple[str, str]]:
    """(timestamp, text) of your prompts in a readable history; injected and system text is left out."""
    out = []
    for match in USER_TURN.finditer(markdown):
        text = match.group("body").strip()
        if MIN_CHARS <= len(text) <= MAX_CHARS and not SYSTEMISH.search(text):
            out.append((match.group("ts"), text))
    return out


def _walk(folder: Path, depth: int):
    """Every file and folder below ``folder`` (not the agents' own log folders or build output)."""
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.name in SKIP_DIRS or entry.name in (".claude-logs", ".codex-logs"):
            continue
        if entry.is_dir():
            yield entry, True
            if depth > 0 and not LETTER_DIR.match(entry.name):
                yield from _walk(entry, depth - 1)
        else:
            yield entry, False


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone()


def scan_project(root: Path, ctx: Context, words: Words, since: datetime | None) -> dict[str, list[dict[str, Any]]]:
    """Scan one project: its capture prompts (strong and loose, newer than ``since``), post-mortem letters and knowledge artifacts, all
    redacted. Returns the three lists.
    """
    out: dict[str, list[dict[str, Any]]] = {"prompts": [], "letters": [], "artifacts": []}
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for layout in ops.layouts_for(root, ctx):
        tool = {"claude": "Claude Code", "codex": "Codex"}[layout.agent]
        for history in sorted(layout.history_files()):
            try:
                text = history.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for stamp, prompt in user_prompts(text):
                moment = parse_time(stamp)
                if since and moment and moment < since:
                    continue
                tier = words.classify(prompt)
                if not tier:
                    continue
                key = (tool, prompt)
                if key in seen:
                    seen[key]["repeats"] += 1
                    continue
                row = {"project": root.name, "tool": tool, "session": history.stem, "ts": stamp, "tier": tier, "text": prompt,
                       "repeats": 1, "log": str(history)}
                seen[key] = row
                out["prompts"].append(row)
    for path, is_dir in _walk(root, 5):
        if is_dir and LETTER_DIR.match(path.name):
            for letter in sorted(path.glob("*.md")):
                if letter.name == "README.md" or (since and _mtime(letter) < since):
                    continue
                from backfill import letters  # here: letters imports this module

                keywords = letters.parse(letter.read_text(encoding="utf-8", errors="replace"), letter.name)["fields"].get("Keywords", "")
                out["letters"].append({"project": root.name, "agent": "Codex" if "codex" in path.name else "Claude",
                                       "file": letter.relative_to(root).as_posix(), "keywords": keywords,
                                       "modified": _mtime(letter).isoformat()})
        elif not is_dir and ARTIFACT.match(path.name) and not (since and _mtime(path) < since):
            out["artifacts"].append({"project": root.name, "file": path.relative_to(root).as_posix(), "modified": _mtime(path).isoformat()})
    out["prompts"].sort(key=lambda r: r["ts"])
    return out


def state_path(ctx: Context) -> Path:
    """The file that remembers when ``mine`` last ran (``mine-state.json`` in the data folder)."""
    return ctx.shared_root / STATE_NAME


def redactor() -> Redactor:
    """Always on, whatever the project says: output of ``mine`` is meant to be copied into documents."""
    return Redactor(True)


def mine(ctx: Context, roots: list[Path], *, since: datetime | None = None, use_state: bool = True, max_prompt: int = 300) -> dict[str, Any]:
    """Scan ``roots``. Without ``since`` the watermark of the last run is used (``use_state``)."""
    state = read_json(state_path(ctx))
    if since is None and use_state:
        since = parse_time(state.get("last_run"))
    extra = {k: v for k, v in (load_config(ctx).get("mine") or {}).items() if isinstance(v, list)}
    words, gate = Words(extra), redactor()
    result: dict[str, Any] = {"since": since.isoformat() if since else None, "projects": [str(r) for r in roots],
                              "prompts": [], "letters": [], "artifacts": []}
    for root in roots:
        found = scan_project(root, ctx, words, since)
        for row in found["prompts"]:
            row["text"] = gate.text(row["text"])
            row["excerpt"] = plain_links(" ".join(row["text"].split()))[:max_prompt]
        for kind in ("prompts", "letters", "artifacts"):
            result[kind].extend(found[kind])
    for row in result["letters"]:
        row["keywords"] = gate.text(row["keywords"])
    result["prompts"].sort(key=lambda r: r["ts"])
    return result


def remember_run(ctx: Context) -> None:
    """Record now as the last run, so the next scan starts there."""
    write_json(state_path(ctx), {"last_run": iso_utc_now()})


LOCAL_LINK = re.compile(r"\[([^\]\n]*)\]\((?!https?://|mailto:)[^)\s]*\)")


def plain_links(text: str) -> str:
    """``[name](file:///…/x.sh)`` becomes ``name``: a quoted prompt must not carry links to paths that may no longer exist
    (repositories check their documents for dead script paths)."""
    return LOCAL_LINK.sub(lambda m: m.group(1), text)


def render_markdown(result: dict[str, Any]) -> str:
    """Format a scan result as markdown: strong and loose prompts, letters and artifacts, each with where it came from."""
    lines = ["# Knowledge mining scan", "", f"Projects: {', '.join(Path(p).name for p in result['projects']) or '-'}"
             + (f", since {result['since']}" if result["since"] else ""), ""]
    for tier in ("strong", "loose"):
        rows = [r for r in result["prompts"] if r["tier"] == tier]
        lines += [f"## {tier} prompt matches ({len(rows)})", ""]
        for r in rows:
            repeat = f" x{r['repeats']}" if r["repeats"] > 1 else ""
            lines.append(f"- {r['ts'][:16]} {r['project']} ({r['tool']}, {r['session'][:8]}){repeat}: {r['excerpt']}")
        lines.append("")
    lines += [f"## letters ({len(result['letters'])})", ""]
    lines += [f"- {r['project']}/{r['file']} [{r['keywords']}]" for r in result["letters"]]
    lines += ["", f"## knowledge artifacts ({len(result['artifacts'])})", ""]
    lines += [f"- {r['project']}/{r['file']}" for r in result["artifacts"]]
    lines.append("")
    return "\n".join(lines)


def check_secrets(paths: Iterable[Path]) -> list[dict[str, Any]]:
    """Files (or a staged diff written to a file) that still hold something the redaction gate would remove."""
    gate = redactor()
    problems = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            problems.append({"file": str(path), "line": 0, "problem": f"cannot be read: {exc}"})
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if gate.text(line) != line:
                problems.append({"file": str(path), "line": number, "problem": "looks like a secret (shown redacted): " + gate.text(line).strip()[:120]})
    return problems


def check_staged(root: Path) -> list[dict[str, Any]]:
    """Secrets in the lines a ``git commit`` would add (``git diff --cached``)."""
    try:
        diff = subprocess.run(["git", "-C", str(root), "diff", "--cached", "-U0", "--no-color"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return [{"file": "(git)", "line": 0, "problem": f"cannot read the staged changes: {exc}"}]
    gate, problems, current = redactor(), [], ""
    for line in diff.stdout.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and gate.text(line) != line:
            problems.append({"file": current, "line": 0, "problem": "looks like a secret (shown redacted): " + gate.text(line[1:]).strip()[:120]})
    return problems
