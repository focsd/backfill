# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""In-house knowledge digest and its schedule .

No agent is started: ``backfill mine --digest`` writes ``<inbox>/YYYY-MM-DD.md`` itself from the ranked candidates, letters and
knowledge artifacts of one project since its last digest (nothing is written when nothing is new). ``backfill schedule`` runs exactly
that command once a day or week with a per-user launchd agent (macOS) or Task Scheduler task (Windows), so an unattended run has no
model, no network, no permissions to scope and nothing to push. Judging the candidates by meaning stays a session task (the prompt of
``backfill mine --print-prompt``).
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from backfill import mine, minedb, minereview
from backfill.config import _safe_rel_dir, load_config
from backfill.core import registered_projects
from backfill.util import Context, iso_utc_now, parse_time, read_json, write_json, write_text_atomic

DEFAULT_INBOX = "docs/knowledge/inbox"
MAX_ITEMS = 30
STATE_FILE = "digest-state.json"
SCHEDULE_FILE = "schedules.json"
HOUR, MINUTE = 9, 30
EVERY = ("daily", "weekly")


def _state(ctx: Context) -> dict[str, Any]:
    return read_json(ctx.shared_root / STATE_FILE)


def last_result(ctx: Context, root: Path) -> dict[str, Any]:
    """The record of the last digest run of a project (what it wrote and when); empty before the first run."""
    return _state(ctx).get(str(root), {})


def write_digest(ctx: Context, root: Path, inbox: str = DEFAULT_INBOX, *, today: datetime | None = None) -> dict[str, Any]:
    """Write (or append to) today's digest of ``root``; returns ``{"wrote": path | None, "items": n, "result": text}``."""
    inbox = _safe_rel_dir(inbox, DEFAULT_INBOX)
    started = datetime.now(UTC).isoformat()  # full precision, taken before scanning: nothing written during the run is missed next time
    stamp = today or datetime.now().astimezone()
    state = _state(ctx)
    since = parse_time((state.get(str(root)) or {}).get("last_run"))
    extra = {k: v for k, v in (load_config(ctx).get("mine") or {}).items() if isinstance(k, str) and isinstance(v, list)}
    conn = minedb.open_index(ctx)
    minedb.refresh(conn, ctx, [p for p in registered_projects(ctx) if p.is_dir()] or [root])
    minedb.refresh_letters(conn, [root])
    ranked = minereview.pending(ctx, minedb.candidates(conn, mine.Words(extra), since=since))
    conn.close()
    mine_rows = [c for c in ranked if c["root"] == str(root)][:MAX_ITEMS]
    found = mine.scan_project(root, ctx, mine.Words(extra), since)
    gate = mine.redactor()
    result: dict[str, Any] = {"wrote": None, "items": len(mine_rows) + len(found["letters"]) + len(found["artifacts"])}
    if not result["items"]:
        result["result"] = "nothing new"
    else:
        lines = [f"## Run {stamp.strftime('%H:%M')} (since {since.isoformat() if since else 'the beginning'})", ""]
        if mine_rows:
            lines += [f"### Candidates ({len(mine_rows)}), best first", ""]
            for item in mine_rows:
                why = "; ".join(r["why"] for r in item["reasons"])
                quoted = "\n".join("> " + line for line in mine.plain_links(item["text"]).strip().splitlines())
                lines += [f"- score {item['score']:g}, {item['tool']} session {item['session'][:8]}, {str(item['ts'])[:16]}: {why}", "", quoted,
                          "", f"  decide: `backfill mine --decide {item['fingerprint'][:8]} accept|promote|reject`", ""]
        if found["letters"]:
            lines += [f"### Post-mortem letters ({len(found['letters'])})", ""]
            lines += [f"- {r['file']} [{gate.text(r['keywords'])}]" for r in found["letters"]] + [""]
        if found["artifacts"]:
            lines += [f"### Knowledge artifacts ({len(found['artifacts'])})", ""] + [f"- {r['file']}" for r in found["artifacts"]] + [""]
        path = root / inbox / f"{stamp.strftime('%Y-%m-%d')}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(lines)
        head = f"# Knowledge digest {stamp.strftime('%Y-%m-%d')}\n\nWritten by `backfill mine --digest`. Nothing here is verified: candidates are proposals to read and judge.\n\n"
        text = path.read_text(encoding="utf-8").rstrip() + "\n\n" + body if path.exists() else head + body
        write_text_atomic(path, gate.text(text) + "\n")
        result.update(wrote=str(path), result=f"wrote {result['items']} item(s) to {path.relative_to(root).as_posix()}")
    # never earlier than the newest file just read: a coarse clock (Windows with Python 3.11) can stamp "now" before a file written a moment ago
    seen = [parse_time(r.get("modified")) for r in found["letters"] + found["artifacts"]]
    mark = max([parse_time(started)] + [m for m in seen if m]) + timedelta(microseconds=1)
    state[str(root)] = {"last_run": mark.isoformat(), "result": result["result"]}
    write_json(ctx.shared_root / STATE_FILE, state)
    return result


# --- schedule ----------------------------------------------------------------------------------------------------


def label(root: Path) -> str:
    """The name of a project's scheduled job: ``backfill-digest-`` plus a short hash of the project path."""
    return "backfill-digest-" + hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:8]


def command(ctx: Context, root: Path, inbox: str = DEFAULT_INBOX) -> list[str]:
    """The command line a scheduled job runs: the hooks' Python and launcher with ``mine --digest --quiet`` for the project and inbox."""
    python = read_json(ctx.shared_root / "install.json").get("python") or sys.executable
    return [str(python), str(ctx.launcher), "mine", "--digest", "--quiet", "--project", str(root), "--inbox", inbox]


def plan(ctx: Context, root: Path, every: str, *, system: str | None = None, inbox: str = DEFAULT_INBOX) -> dict[str, Any]:
    """What would be installed, without touching anything."""
    system = system or ("windows" if os.name == "nt" else "macos" if sys.platform == "darwin" else "other")
    argv, name = command(ctx, root, inbox), label(root)
    if system == "macos":
        interval = {"Hour": HOUR, "Minute": MINUTE, **({"Weekday": 1} if every == "weekly" else {})}
        path = ctx.home / "Library" / "LaunchAgents" / f"com.{name}.plist"
        content = {"Label": f"com.{name}", "ProgramArguments": argv, "WorkingDirectory": str(root), "StartCalendarInterval": interval,
                   "StandardErrorPath": str(ctx.shared_root / "digest-errors.log"), "StandardOutPath": "/dev/null", "RunAtLoad": False}
        return {"system": system, "label": name, "file": str(path), "plist": content,
                "load": ["launchctl", "bootstrap", f"gui/{os.getuid() if hasattr(os, 'getuid') else 0}", str(path)],
                "unload": ["launchctl", "bootout", f"gui/{os.getuid() if hasattr(os, 'getuid') else 0}/com.{name}"]}
    if system == "windows":
        run = subprocess.list2cmdline(argv)
        create = ["schtasks", "/Create", "/F", "/TN", name, "/SC", "DAILY" if every == "daily" else "WEEKLY", "/ST", f"{HOUR:02d}:{MINUTE:02d}", "/TR", run]
        if every == "weekly":
            create[create.index("/ST"):create.index("/ST")] = ["/D", "MON"]
        return {"system": system, "label": name, "create": create, "delete": ["schtasks", "/Delete", "/F", "/TN", name]}
    return {"system": system, "label": name, "unsupported": "scheduling is built for macOS (launchd) and Windows (Task Scheduler); on Linux run `backfill mine --digest` from cron"}


Runner = Callable[[list[str]], int]


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, capture_output=True, timeout=60).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def install(ctx: Context, root: Path, every: str, *, system: str | None = None, inbox: str = DEFAULT_INBOX, runner: Runner = _run, apply: bool = True) -> dict[str, Any]:
    """Install (or replace) the schedule of ``root``; idempotent. With ``apply`` False only the plan is returned."""
    item = plan(ctx, root, every, system=system, inbox=_safe_rel_dir(inbox, DEFAULT_INBOX))
    if not apply or "unsupported" in item:
        return item
    if not ctx.launcher.is_file():
        raise RuntimeError("the hook runtime is not installed: run `backfill install` first (the job runs through it)")
    if item["system"] == "macos":
        path = Path(item["file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        runner(item["unload"])  # replace a loaded older definition; a failure just means it was not loaded
        path.write_bytes(plistlib.dumps(item["plist"]))
        item["loaded"] = runner(item["load"]) == 0
    else:
        item["created"] = runner(item["create"]) == 0
    record = read_json(ctx.shared_root / SCHEDULE_FILE)
    record[str(root)] = {"every": every, "label": item["label"], "installed_at": iso_utc_now()}
    write_json(ctx.shared_root / SCHEDULE_FILE, record)
    return item


def uninstall(ctx: Context, root: Path, *, system: str | None = None, runner: Runner = _run) -> dict[str, Any]:
    """Remove a project's scheduled job (launchd agent on macOS, Task Scheduler task on Windows) and its record; ``runner`` executes
    the system commands.
    """
    item = plan(ctx, root, "daily", system=system)
    if "unsupported" not in item:
        if item["system"] == "macos":
            runner(item["unload"])
            Path(item["file"]).unlink(missing_ok=True)
        else:
            runner(item["delete"])
    record = read_json(ctx.shared_root / SCHEDULE_FILE)
    item["was_installed"] = record.pop(str(root), None) is not None
    write_json(ctx.shared_root / SCHEDULE_FILE, record)
    return item


def status(ctx: Context, root: Path) -> dict[str, Any] | None:
    """A project's schedule (how often, when installed) together with its last result; ``None`` when none is installed."""
    entry = read_json(ctx.shared_root / SCHEDULE_FILE).get(str(root))
    return {**entry, **last_result(ctx, root)} if entry else None
