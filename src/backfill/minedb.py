# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Index and ranking behind ``backfill mine --rank``.

A local SQLite cache (``~/.backfill/mine-index.sqlite``, never inside a project; deleting it loses nothing) holds your
prompts, redacted when they are stored, and per-session facts from the turn journals. It is refreshed incrementally: a history or
journal file is read again only when its size or modification time changed.

Candidates are ranked by signals that each state their reason (``--explain`` shows them):

* ``words``: the plain scan of ``mine.py`` (strong 3.0, loose 1.0);
* ``correction``: you correct the agent or states a rule ("no, don't ...", "never ...", "always ...", +2.0);
* ``repeated``: the same prompt several times in one project (+0.5 each, at most +2.0); only on a prompt another signal already flagged;
* ``cross-project``: the same instruction in two or more projects, a missing global rule (+2.5);
* ``session``: a session of five or more turns that wrote documents or scripts and made a commit (a capture candidate, 1.5 to 2.5).

These weights are a starting hypothesis: ``evaluate`` measures them against labels (a JSON file of hand-labelled prompts
passed to ``--eval``, and your accept/reject decisions) and prints plain-word ranking next to the signal ranking.
Detecting "a tool error followed by a fix" is not done: the readable history has no reliable marker for it yet.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from backfill import letters, mine, ops
from backfill.util import Context, parse_time

INDEX_NAME = "mine-index.sqlite"
SCHEMA_VERSION = "1"
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, root TEXT, kind TEXT, mtime REAL, size INTEGER);
CREATE TABLE IF NOT EXISTS prompts(id INTEGER PRIMARY KEY, path TEXT, root TEXT, project TEXT, tool TEXT, session TEXT, ts TEXT, text TEXT, norm TEXT);
CREATE INDEX IF NOT EXISTS prompts_norm ON prompts(norm);
CREATE INDEX IF NOT EXISTS prompts_path ON prompts(path);
CREATE TABLE IF NOT EXISTS session_turns(path TEXT, root TEXT, project TEXT, tool TEXT, session TEXT, turns INTEGER, docs INTEGER, scripts INTEGER,
                                         commits INTEGER, files TEXT, last_ts TEXT);
CREATE INDEX IF NOT EXISTS session_turns_path ON session_turns(path);
CREATE TABLE IF NOT EXISTS letters(path TEXT PRIMARY KEY, root TEXT, project TEXT, agent TEXT, file TEXT, title TEXT, date TEXT, keywords TEXT,
                                   prevention TEXT, body TEXT, mtime REAL, size INTEGER);
"""
DOC_SUFFIXES = {".md", ".txt", ".rst"}
SCRIPT_SUFFIXES = {".sh", ".py", ".mjs", ".js", ".ts", ".ps1", ".bat", ".rb", ".pl"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch"}
CORRECTION = re.compile(
    r"^\s*(?:no\b[,.! ]|nope\b|don'?t\b|do not\b|stop\b|wrong\b|that'?s (?:not|wrong)\b|not what i\b|never\b|always\b|instead\b|actually[, ])", re.I
)
PATH_IN_CALL = re.compile(r'"(?:file_path|path|notebook_path)"\s*:\s*"([^"]+)"|\*\*\* (?:Add|Update) File: (\S+)')
MIN_NORM_WORDS = 4  # generic one-liners ("continue", "yes please") must not count as the same instruction
MIN_SESSION_TURNS = 5


def norm_text(text: str) -> str:
    """A comparison key for a prompt: lower case, letters and digits only, spaces collapsed, first 200 characters."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())[:200]


def fingerprint(*parts: str) -> str:
    """A short stable id (12 hex digits of a SHA-1) for the given parts, used to recognise the same candidate again."""
    return hashlib.sha1("\x00".join(parts).encode("utf-8")).hexdigest()[:12]


def open_index(ctx: Context) -> sqlite3.Connection:
    """Open the shared mining index (``mine-index.sqlite`` in the data folder), creating the schema when needed; rows are addressable
    by name.
    """
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ctx.shared_root / INDEX_NAME)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS prompts_fts USING fts5(text)")
    except sqlite3.OperationalError:
        pass  # this SQLite has no FTS5: ranking does not need it, only `search`
    stored = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    if stored is None:
        conn.execute("INSERT INTO meta VALUES('schema', ?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


def _has_fts(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name='prompts_fts'").fetchone() is not None


def _forget(conn: sqlite3.Connection, path: str) -> None:
    if _has_fts(conn):
        conn.execute("DELETE FROM prompts_fts WHERE rowid IN (SELECT id FROM prompts WHERE path=?)", (path,))
    conn.execute("DELETE FROM prompts WHERE path=?", (path,))
    conn.execute("DELETE FROM session_turns WHERE path=?", (path,))
    conn.execute("DELETE FROM files WHERE path=?", (path,))


def _index_history(conn: sqlite3.Connection, root: Path, tool: str, history: Path, gate: Any) -> None:
    try:
        text = history.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for stamp, prompt in mine.user_prompts(text):
        clean = gate.text(prompt)
        cursor = conn.execute(
            "INSERT INTO prompts(path, root, project, tool, session, ts, text, norm) VALUES(?,?,?,?,?,?,?,?)",
            (str(history), str(root), root.name, tool, history.stem, stamp, clean, norm_text(clean)),
        )
        if _has_fts(conn):
            conn.execute("INSERT INTO prompts_fts(rowid, text) VALUES(?, ?)", (cursor.lastrowid, clean))


def _index_turns(conn: sqlite3.Connection, root: Path, tool: str, journal: Path) -> None:
    per: dict[str, dict[str, Any]] = {}
    try:
        lines = journal.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or "turn" not in str(entry.get("event_type", "")) or not entry.get("session_id"):
            continue
        row = per.setdefault(str(entry["session_id"]), {"turns": set(), "docs": set(), "scripts": set(), "commits": 0, "last": ""})
        row["turns"].add(entry.get("turn_number"))
        row["last"] = max(row["last"], str(entry.get("timestamp_utc") or ""))
        summary = entry.get("message_summary")
        for call in (summary.get("tool_calls") or []) if isinstance(summary, dict) else []:
            name, preview = str(call.get("tool_name", "")), str(call.get("input_preview", ""))
            if name in WRITE_TOOLS:
                for match in PATH_IN_CALL.finditer(preview):
                    path = match.group(1) or match.group(2)
                    suffix = Path(path).suffix.lower()
                    if suffix in DOC_SUFFIXES:
                        row["docs"].add(path)
                    elif suffix in SCRIPT_SUFFIXES:
                        row["scripts"].add(path)
            elif "git commit" in preview:
                row["commits"] += 1
    for session, row in per.items():
        files = sorted(row["docs"] | row["scripts"])
        conn.execute(
            "INSERT INTO session_turns(path, root, project, tool, session, turns, docs, scripts, commits, files, last_ts) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (str(journal), str(root), root.name, tool, session, len(row["turns"]), len(row["docs"]), len(row["scripts"]), row["commits"],
             json.dumps(files[:20]), row["last"]),
        )


def refresh(conn: sqlite3.Connection, ctx: Context, roots: list[Path]) -> dict[str, int]:
    """Bring the index up to date for ``roots``; only changed files are read."""
    gate, read, skipped = mine.redactor(), 0, 0
    for root in roots:
        seen: set[str] = set()
        for layout in ops.layouts_for(root, ctx):
            tool = {"claude": "Claude Code", "codex": "Codex"}[layout.agent]
            sources = [(p, "history") for p in layout.history_files()] + [(p, "turns") for p in layout.journal_files() if p.name.startswith("turns-")]
            for path, kind in sources:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                seen.add(str(path))
                known = conn.execute("SELECT mtime, size FROM files WHERE path=?", (str(path),)).fetchone()
                if known and known["mtime"] == stat.st_mtime and known["size"] == stat.st_size:
                    skipped += 1
                    continue
                _forget(conn, str(path))
                (_index_history(conn, root, tool, path, gate) if kind == "history" else _index_turns(conn, root, tool, path))
                conn.execute("INSERT INTO files VALUES(?,?,?,?,?)", (str(path), str(root), kind, stat.st_mtime, stat.st_size))
                read += 1
        for row in conn.execute("SELECT path FROM files WHERE root=?", (str(root),)).fetchall():
            if row["path"] not in seen:
                _forget(conn, row["path"])
    conn.commit()
    return {"files_read": read, "files_unchanged": skipped}


def refresh_letters(conn: sqlite3.Connection, roots: list[Path]) -> dict[str, int]:
    """Index the post-mortem letters of ``roots`` (redacted when stored); a letter is read again only when its size or time changed."""
    gate, read = mine.redactor(), 0
    for root in roots:
        seen: set[str] = set()
        for path, agent in letters.letter_files(root):
            try:
                stat = path.stat()
            except OSError:
                continue
            seen.add(str(path))
            known = conn.execute("SELECT mtime, size FROM letters WHERE path=?", (str(path),)).fetchone()
            if known and known["mtime"] == stat.st_mtime and known["size"] == stat.st_size:
                continue
            try:
                text = gate.text(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            parsed = letters.parse(text, path.name)
            fields = parsed["fields"]
            conn.execute(
                "INSERT OR REPLACE INTO letters VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(path), str(root), root.name, agent, path.relative_to(root).as_posix(), parsed["title"], fields.get("Date", ""),
                 fields.get("Keywords", ""), fields.get("Prevention", ""), text, stat.st_mtime, stat.st_size),
            )
            read += 1
        for row in conn.execute("SELECT path FROM letters WHERE root=?", (str(root),)).fetchall():
            if row["path"] not in seen:
                conn.execute("DELETE FROM letters WHERE path=?", (row["path"],))
    conn.commit()
    return {"letters_read": read}


def letter_rows(conn: sqlite3.Connection, roots: list[Path]) -> list[dict[str, Any]]:
    """The indexed letters of the given projects as dicts."""
    marks = ",".join("?" * len(roots)) or "''"
    return [dict(r) for r in conn.execute(f"SELECT * FROM letters WHERE root IN ({marks})", [str(r) for r in roots]).fetchall()]


def search(conn: sqlite3.Connection, query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Full-text search over the indexed prompts."""
    if not _has_fts(conn):
        return []
    rows = conn.execute(
        "SELECT p.project, p.tool, p.session, p.ts, p.text FROM prompts_fts f JOIN prompts p ON p.id=f.rowid WHERE prompts_fts MATCH ? ORDER BY rank LIMIT ?",
        (query, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def _memory_type(reasons: list[dict[str, Any]], kind: str) -> str:
    names = {r["signal"] for r in reasons}
    if kind == "session":
        return "project"
    return "feedback" if names & {"correction", "cross-project"} else "reference"


def candidates(conn: sqlite3.Connection, words: mine.Words, *, since: datetime | None = None) -> list[dict[str, Any]]:
    """Every prompt and session worth a look, with a score and the reasons for it, best first."""
    cross = {r["norm"]: r["n"] for r in conn.execute(
        "SELECT norm, COUNT(DISTINCT project) AS n FROM prompts GROUP BY norm HAVING n >= 2") if len(r["norm"].split()) >= MIN_NORM_WORDS}
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in conn.execute("SELECT * FROM prompts ORDER BY ts"):
        moment = parse_time(row["ts"])
        if since and moment and moment < since:
            continue
        key = (row["root"], row["tool"], row["norm"])
        if key in grouped:
            grouped[key]["repeats"] += 1
            continue
        grouped[key] = {"kind": "prompt", "root": row["root"], "project": row["project"], "tool": row["tool"], "session": row["session"],
                        "ts": row["ts"], "text": row["text"], "norm": row["norm"], "repeats": 1, "log": row["path"]}
    out: list[dict[str, Any]] = []
    for item in grouped.values():
        reasons: list[dict[str, Any]] = []
        tier = words.classify(item["text"])
        if tier:
            reasons.append({"signal": "words", "points": 3.0 if tier == "strong" else 1.0, "why": f"{tier} word match (capture verb and knowledge word)" if tier == "strong" else "loose word match (knowledge or topic word)"})
        if len(item["text"]) >= 15 and CORRECTION.search(item["text"]):
            reasons.append({"signal": "correction", "points": 2.0, "why": "you correct the agent or state a rule"})
        if reasons and item["repeats"] > 1:  # a modifier: repetition alone ("continue", "yes") is not a candidate
            reasons.append({"signal": "repeated", "points": min(2.0, 0.5 * (item["repeats"] - 1)), "why": f"the same prompt {item['repeats']} times in this project"})
        if item["norm"] in cross:
            reasons.append({"signal": "cross-project", "points": 2.5, "why": f"the same instruction in {cross[item['norm']]} projects (a missing global rule?)"})
        if not reasons:
            continue
        item.update(tier=tier, reasons=reasons, score=round(sum(r["points"] for r in reasons), 2),
                    fingerprint=fingerprint("prompt", item["norm"], "" if item["norm"] in cross else item["root"]),
                    memory_type=_memory_type(reasons, "prompt"))
        out.append(item)
    for row in conn.execute(
        "SELECT root, project, tool, session, SUM(turns) AS turns, SUM(docs) AS docs, SUM(scripts) AS scripts, SUM(commits) AS commits, "
        "MAX(last_ts) AS last_ts, GROUP_CONCAT(files, '\x1f') AS files FROM session_turns GROUP BY root, tool, session"
    ):
        moment = parse_time(row["last_ts"])
        if since and moment and moment < since:
            continue
        written = (row["docs"] or 0) + (row["scripts"] or 0)
        if written < 1 or (row["commits"] or 0) < 1 or (row["turns"] or 0) < MIN_SESSION_TURNS:
            continue
        names: list[str] = []
        for part in (row["files"] or "").split("\x1f"):
            try:
                names += json.loads(part)
            except ValueError:
                continue
        shown = ", ".join(sorted({Path(n).name for n in names})[:5])
        reason = {"signal": "session", "points": round(1.5 + 0.2 * min(written, 5), 2),
                  "why": f"{row['turns']} turns, {written} document(s) or script(s) written, {row['commits']} `git commit` command(s): a capture candidate"}
        out.append({"kind": "session", "root": row["root"], "project": row["project"], "tool": row["tool"], "session": row["session"],
                    "ts": row["last_ts"], "text": f"{written} document(s) or script(s) written, {row['commits']} `git commit` command(s), in {row['turns']} turns: {shown}",
                    "repeats": 1, "log": "", "tier": None, "reasons": [reason], "score": reason["points"],
                    "fingerprint": fingerprint("session", row["root"], row["tool"], row["session"]), "memory_type": "project"})
    gate = mine.redactor()
    for item in out:
        item["text"] = gate.text(item["text"])
    out.sort(key=lambda c: (-c["score"], _negate(c["ts"] or "")))
    return out


def words_only_order(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The baseline: strong word matches first, then loose, newest first within a tier."""
    matched = [c for c in items if c.get("tier")]
    return sorted(matched, key=lambda c: (0 if c["tier"] == "strong" else 1, _negate(c["ts"] or "")))


def _negate(stamp: str) -> list[int]:
    return [-ord(ch) for ch in stamp]


def evaluate(items: list[dict[str, Any]], labels: dict[str, str], *, ks: tuple[int, ...] = (5, 10, 20)) -> dict[str, Any]:
    """Precision at k among the labelled prompts: plain word order against signal order. ``labels`` maps a key to relevant|noise."""
    def label_of(item: dict[str, Any]) -> str | None:
        return labels.get(item["fingerprint"]) or labels.get(f"{item['session']}@{(item['ts'] or '')[:16]}")

    labelled = [c for c in items if c["kind"] == "prompt" and label_of(c)]

    def precision(order: list[dict[str, Any]]) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for k in ks:
            top = order[:k]
            out[f"p@{k}"] = round(sum(label_of(c) == "relevant" for c in top) / len(top), 3) if top else None
        return out

    baseline = [c for c in words_only_order(items) if label_of(c)]
    signals = sorted(labelled, key=lambda c: (-c["score"], _negate(c["ts"] or "")))
    return {
        "labelled_found": len(labelled), "labels": len(labels), "relevant": sum(label_of(c) == "relevant" for c in labelled),
        "unlabelled_candidates": sum(1 for c in items if c["kind"] == "prompt" and not label_of(c)),
        "words_only": precision(baseline), "with_signals": precision(signals),
    }
