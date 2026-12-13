# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Command line: ``backfill <command>``."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from backfill import (
    __version__,
    clean,
    connections,
    core,
    digest,
    guard,
    handoff,
    legacy,
    letters,
    loggers,
    managed,
    manual,
    memory,
    mine,
    minedb,
    minereview,
    ops,
    prompt,
    repair,
    scaffold,
)
from backfill import agent as agent_tasks
from backfill import status as status_mod
from backfill.agents import claude, codex
from backfill.config import (
    AGENTS,
    CODEX_PROFILES,
    PROJECT_CONFIG_NAMES,
    TEMPLATE,
    _safe_rel_dir,
    find_project_config,
    load_config,
    set_project_enabled,
)
from backfill.core import registered_projects
from backfill.roots import find_root
from backfill.runtime import install_runtime, system_python
from backfill.util import Context, record_error, same_path


def build_parser() -> argparse.ArgumentParser:
    """The argument parser of the whole command line: the global options (``--claude-home``, ``--codex-home``, ``--shared-root``) and
    one sub-command per feature.
    """
    parser = argparse.ArgumentParser(
        prog="backfill",
        description="Keeps every Claude Code and Codex session of a project in the project itself (.claude-logs / .codex-logs).",
    )
    parser.add_argument("--claude-home", type=Path, help="Claude config directory (default ~/.claude)")
    parser.add_argument("--codex-home", type=Path, help="Codex home (default ~/.codex)")
    parser.add_argument("--shared-root", type=Path, help="backfill data directory (default ~/.backfill)")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, help_text: str, *, project: bool = False, as_json: bool = False) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text, description=help_text)
        if project:
            sub.add_argument("--project", type=Path, help="project folder (default: the current directory's project)")
        if as_json:
            sub.add_argument("--json", action="store_true", dest="as_json", help="machine-readable output")
        return sub

    hook = commands.add_parser("hook", help="handle one agent hook event from stdin (used by the installed hooks)")
    hook.add_argument("agent", choices=AGENTS)
    notify = commands.add_parser("notify", help="Codex notify entry point (used by the installed config)")
    notify.add_argument("--previous-notify", default=None, help="JSON array: command to hand the payload on to")
    notify.add_argument("payload", nargs="?")
    commands.add_parser("version", help="print the version")
    man = commands.add_parser("man", help="print a manual page as roff source (pipe it to `man -l -`)", description="print a manual page as roff source")
    man.add_argument("page", nargs="?", choices=manual.command_names(), default="backfill", help="the page: a command, `backfill.toml`, or `backfill` for the main page (default)")
    man.add_argument("--list", action="store_true", dest="list_pages", help="name every page instead of printing one")
    shell = commands.add_parser("completion", help="print a tab-completion script for bash, zsh or fish", description="print a tab-completion script")
    shell.add_argument("shell", choices=manual.SHELLS)

    install = add("install", "install the hooks for Claude Code and Codex on this machine (every project, automatically)")
    install.add_argument("--agent", choices=("auto", "all", *AGENTS), default="auto", help="auto: those found on this machine")
    install.add_argument("--no-instructions", action="store_true", help="do not add the instruction block to ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md")
    install.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
    install.add_argument("--python", help="interpreter for the hooks (default: the base interpreter)")
    install.add_argument("--retain-days", type=int, help="also set Claude Code's cleanupPeriodDays so it keeps its own transcripts that long")
    install.add_argument("--codex-profile", choices=CODEX_PROFILES, help="Codex lifecycle coverage (default: standard)")
    install.add_argument("--codex-home-extra", type=Path, action="append", default=[], help="another Codex home to hook (repeatable)")
    install.add_argument("--no-sync", action="store_true", help="do not import this project's existing history")

    uninstall = add("uninstall", "remove the hooks (logs are never touched)")
    uninstall.add_argument("--purge", action="store_true", help="also delete the backfill data directory")

    status = add("status", "installation state and what is logged for the project", project=True, as_json=True)
    status.add_argument("--map", action="store_true", dest="show_map", help="show how everything is connected: hooks, runtime, memory, letters, digests, loggers")
    status.add_argument("--all", action="store_true", dest="all_projects", help="every project logged on this machine")
    doctor = add("doctor", "check that logging will really happen (exit status 1 when a check fails)", project=True, as_json=True)
    doctor.add_argument("--fix", action="store_true", help="repair what has a known, safe repair (reinstall hooks, sync, rebuild a broken index), then check again")
    doctor.add_argument("--dry-run", action="store_true", help="with --fix: only list the repairs")
    fixer = add("repair", "diagnosis bundle and a ready prompt for an agent session; --ask lets the local Ollama model explain it", project=True, as_json=True)
    fixer.add_argument("--ask", action="store_true", help="send the prompt to the local housekeeper model ([housekeeper] in ~/.backfill/config.toml) and show its answer")
    fixer.add_argument("--apply", action="store_true", help="with --ask: run the safe commands it suggests, asking before each one")
    fixer.add_argument("--show", action="store_true", help="print the diagnosis bundle only (what would be sent), not the prompt")

    init = add("init", "create .agents/backfill.toml for this project", project=True)
    init.add_argument("--force", action="store_true", help="overwrite an existing config")
    init.add_argument("--preset", choices=("minimal", "standard", "everything"), help="how much to capture (default: standard)")
    init.add_argument("--knowledge", action="store_true", help="also create the folders knowledge mining uses (letters, digest inbox); existing files are never touched")
    init.add_argument("--layout", choices=("flat", "monthly"), help="monthly: journals, histories and transcripts in YYYY-MM folders")
    add("on", "turn logging on for this project", project=True)
    add("off", "turn logging off for this project", project=True)
    add("config", "show the settings in effect for this project", project=True)

    sync = add("sync", "save the history agents already have for this project (safe to repeat)", project=True, as_json=True)
    sync.add_argument("--all", action="store_true", dest="all_projects", help="every project the agents know")
    sync.add_argument("--agent", choices=AGENTS)

    mem = add("memory", "machine-wide memory shared with every project: status, pull, promote", project=True, as_json=True)
    mem.add_argument("action", nargs="?", choices=("status", "pull", "promote"), default="status")
    mem.add_argument("file", nargs="?", type=Path, help="promote: the memory file of this project to publish")
    mem.add_argument("--force", action="store_true", help="promote: replace a global file of the same name")

    miner = add("mine", "find knowledge-mining material (prompts, letters, artifacts) in the saved histories; read-only", project=True)
    miner.add_argument("--all", action="store_true", dest="all_projects", help="every project logged on this machine")
    miner.add_argument("--since", metavar="WHEN", help="start at today, yesterday, 36h, 7d, 2w or YYYY-MM-DD (default: since the last run)")
    miner.add_argument("--format", choices=("md", "json"), default="md", help="output format")
    miner.add_argument("--max-prompt", type=int, default=300, metavar="N", help="characters of each prompt shown (default 300)")
    miner.add_argument("--dry-run", action="store_true", help="do not move the last-run mark")
    miner.add_argument("--check-secrets", nargs="*", type=Path, metavar="FILE", help="instead of mining: exit 1 if these files hold secrets")
    miner.add_argument("--staged", action="store_true", help="with --check-secrets: also check the staged git changes of the project")
    miner.add_argument("--rank", action="store_true", help="rank candidates by signals (words, corrections, repeats across projects, sessions that wrote docs) using the local index")
    miner.add_argument("--explain", action="store_true", help="with --rank: show the reasons behind each score")
    miner.add_argument("--limit", type=int, default=20, help="with --rank/--review: how many candidates (default 20)")
    miner.add_argument("--review", action="store_true", help="go through pending candidates: accept (project memory), promote (global memory), reject, skip")
    miner.add_argument("--decide", nargs=2, metavar=("ID", "ACTION"), help="decide one candidate without prompting: accept | promote | reject")
    miner.add_argument("--eval", nargs="?", const="", metavar="LABELS", help="precision of the ranking against your review decisions, and against a JSON file of labels if you pass one ({\"labels\": {\"<session>@<UTC minute>\": \"relevant|noise\"}})")
    miner.add_argument("--digest", action="store_true", help="write today's digest (candidates, letters, artifacts since the last digest) to the inbox of this project; no agent involved")
    miner.add_argument("--quiet", action="store_true", help="with --digest: print nothing (for scheduled runs)")
    miner.add_argument("--print-prompt", action="store_true", help="print the knowledge-mining prompt (the one to paste into a session or a scheduled job)")
    miner.add_argument("--mode", choices=("DIGEST", "CAPTURE"), default="DIGEST", help="with --print-prompt: DIGEST writes one dated inbox file, CAPTURE updates the curated docs")
    miner.add_argument("--push", choices=("yes", "no"), default="no", help="with --print-prompt: may the run push (CAPTURE only; default no)")
    miner.add_argument("--inbox", default=digest.DEFAULT_INBOX, metavar="DIR", help="where a digest is written, relative to the project (--print-prompt, --digest)")
    miner.add_argument("--reindex", action="store_true", help="delete the local index first and rebuild it")

    let = add("letters", "post-mortem letters: search before a task, create from the template, check the format, migrate the older folder names", project=True, as_json=True)
    let.add_argument("action", choices=("search", "new", "check", "migrate"))
    let.add_argument("words", nargs="*", help="search: the task words; new: the title")
    let.add_argument("--keywords", help="new: comma-separated keywords (the file name starts with the first three)")
    let.add_argument("--agent", choices=AGENTS, help="new: which agent's folder (default: the agent in use now, detected from the environment)")
    let.add_argument("--all", action="store_true", dest="all_projects", help="search/check: every project logged on this machine")
    let.add_argument("--limit", type=int, default=8, help="search: how many letters (default 8)")

    sched = add("schedule", "run `mine --digest` for this project daily or weekly (launchd on macOS, Task Scheduler on Windows; no agent is started)", project=True, as_json=True)
    sched.add_argument("action", choices=("install", "uninstall", "status"))
    sched.add_argument("--every", choices=digest.EVERY, default="daily")
    sched.add_argument("--inbox", default=digest.DEFAULT_INBOX, metavar="DIR")
    sched.add_argument("--dry-run", action="store_true", help="install: print what would be installed and change nothing")

    add("list", "projects logged on this machine", as_json=True)
    summary = add("summary", "sessions, turns, tool calls and tokens of this project", project=True, as_json=True)
    summary.add_argument("--days", type=int, default=14)
    search = add("search", "find text in the readable histories", project=True, as_json=True)
    search.add_argument("query")
    search.add_argument("--agent", choices=AGENTS)
    search.add_argument("--limit", type=int, default=30)
    show = add("show", "print a session's readable history (latest by default)", project=True)
    show.add_argument("session", nargs="?", help="session id or its first characters")
    show.add_argument("--path", action="store_true", help="print only the file path")
    handoff = add("digest", "markdown hand-off of the latest sessions (paste it into a new session)", project=True)
    handoff.add_argument("--sessions", type=int, default=3)
    export = add("export", "zip this project's logs", project=True)
    export.add_argument("--output", type=Path, required=True)
    retain = add("retain", "delete old journals (dry run unless --apply)", project=True)
    retain.add_argument("--days", type=int, help="default: [retention] days from the project config")
    retain.add_argument("--include-sessions", action="store_true", help="also remove whole old sessions (history, transcript, state)")
    retain.add_argument("--apply", action="store_true")
    recap = add("recap", "what happened since a time, across projects (markdown)", project=True)
    recap.add_argument("--since", default="1d", metavar="WHEN", help="start at today, yesterday, 36h, 7d, 2w or YYYY-MM-DD (default 1d)")
    recap.add_argument("--all", action="store_true", dest="all_projects", help="every project logged on this machine")
    cleaner = add("clean", "map what the agents keep on this machine and prune it safely (dry run unless --apply)", as_json=True)
    cleaner.add_argument("--older-than", type=int, default=30, metavar="DAYS", help="only things older than this (default 30)")
    cleaner.add_argument("--only", help="comma list of: " + ", ".join(clean.CATEGORIES) + " (default: all)")
    cleaner.add_argument("--scan", type=Path, action="append", default=[], metavar="DIR", help="also look for project log folders under DIR (repeatable)")
    cleaner.add_argument("--apply", action="store_true", help="move the candidates to the trash folder inside the backfill data directory")
    cleaner.add_argument("--delete", action="store_true", help="with --apply: delete for good instead of moving to the trash")
    cleaner.add_argument("--empty-trash", action="store_true", help="delete what earlier runs moved to the trash")
    cleaner.add_argument("--restore", metavar="BATCH", help="move a trash batch (folder name under the trash) back")
    loggers_cmd = add("loggers", "find older logger setups in the project (project hooks, notify, command loggers, old log folders) and, with --fix, turn them off", project=True, as_json=True)
    loggers_cmd.add_argument("--all", action="store_true", dest="all_projects", help="every registered project")
    loggers_cmd.add_argument("--archive", nargs="+", metavar="PATH", help="retire older logger scripts: copy each file or folder to the backup, verify the copy byte for byte, remove it from the working tree and note it (--dry-run lists what would go)")
    loggers_cmd.add_argument("--fix", action="store_true", help="turn the older loggers off: copy their logs into backfill, back up their setup, switch them off, write a note")
    hand = add("handoff", "print the prompt that makes an agent write the handoff for recent work into the knowledge folder (--check verifies the result)", project=True, as_json=True)
    hand.add_argument("--since", metavar="WHEN", help="how far back the context pack looks: last-handoff, today, yesterday, 36h, 7d, 2w or YYYY-MM-DD (default: [handoff] window, last-handoff)")
    hand.add_argument("--dir", metavar="DIR", help="knowledge folder for the handoff, relative to the project (default: [handoff] dir, else knowledge/handoffs or docs/knowledge/handoffs)")
    hand.add_argument("--check", metavar="FILE", help="verify a written handoff: sections, that every path and commit it names exists, no placeholder, no secret (exit 1 on errors)")
    hand.add_argument("--latest", action="store_true", help="print the path of the newest handoff in the knowledge folder (to resume from it)")
    agent_cmd = add("agent", "print the prompt for an agent task (handoff, capture, digest, repair, letter); without a task, list them", project=True, as_json=True)
    agent_cmd.add_argument("task", nargs="?", choices=sorted(agent_tasks.TASKS), help="the task")
    agent_cmd.add_argument("--since", metavar="WHEN", help="handoff: how far back the context pack looks (default: since the latest handoff, 7d back when there is none)")
    agent_cmd.add_argument("--dir", metavar="DIR", help="handoff: knowledge folder, relative to the project")
    agent_cmd.add_argument("--push", choices=("yes", "no"), default="no", help="capture: may the run push (default no)")
    agent_cmd.add_argument("--inbox", default=digest.DEFAULT_INBOX, metavar="DIR", help="capture and digest: where digests are written, relative to the project")
    loggers_cmd.add_argument("--dry-run", action="store_true", help="with --fix: show what would change")
    add("files", "the files backfill put into this repository, and their git state", project=True, as_json=True)
    commit = add("commit", "commit only backfill's own files (migration, setup, digests), each group on its own; never pushes", project=True, as_json=True)
    commit.add_argument("--only", choices=managed.GROUPS, action="append", help="only this group (repeatable)")
    commit.add_argument("--dry-run", action="store_true", help="show what would be committed")
    audit = add("audit", "look for secrets in the logs", project=True, as_json=True)
    audit.add_argument("--fix", action="store_true", help="redact them in journals and histories")
    audit.add_argument("--strict", action="store_true", help="exit 1 when secrets remain (after --fix, if given), so it can gate a commit")
    audit.add_argument("--include-transcripts", action="store_true", help="with --fix: also edit the raw transcript copies")
    return parser


def project_root(project: Path | None, ctx: Context) -> Path | None:
    """The project folder for ``--project`` (or the working directory), found the way the hooks find it."""
    return find_root(str((project or Path.cwd()).resolve()), ctx.env, ctx.home, ctx.shared_root)


def emit(report: Any) -> None:
    """Print a report as indented JSON, the output of every ``--json`` option."""
    print(json.dumps(report, indent=2, ensure_ascii=False))


def run_hook(agent: str, ctx: Context) -> None:
    """Handle one agent hook event: read the JSON payload from standard input, pass it to the agent's adapter and print its reply, if
    any. Any error goes to the hook error log; a hook never raises, so it cannot break a session.
    """
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace") or "{}")
        if not isinstance(payload, dict):
            return
        output = claude.handle_event(payload, ctx) if agent == "claude" else codex.handle_payload(payload, ctx, source="hook")
    except Exception as exc:  # noqa: BLE001 - a logger must never break a session
        record_error(ctx, exc)
        return
    if output:
        sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")


def run_notify(args: argparse.Namespace, ctx: Context) -> None:
    """Handle a Codex ``notify`` call: log the payload, then run the command chained behind backfill (``--previous-notify``) with the
    same payload. Errors are recorded and never raised.
    """
    try:
        payload = json.loads(args.payload) if args.payload else None
        if isinstance(payload, dict):
            codex.handle_payload(payload, ctx, source="notify")
    except Exception as exc:  # noqa: BLE001
        record_error(ctx, exc)
    if args.previous_notify and args.payload:
        try:
            previous = json.loads(args.previous_notify)
            if isinstance(previous, list) and all(isinstance(v, str) for v in previous):
                codex.run_previous_notify(previous, args.payload)
        except ValueError:
            pass


def agents_to_install(ctx: Context, choice: str) -> list[str]:
    """The agents to install for: the one named, both for ``all``, or (``auto``) those found on this machine by their home folder or
    command.
    """
    if choice in AGENTS:
        return [choice]
    if choice == "all":
        return list(AGENTS)
    found = []
    if ctx.claude_home.is_dir() or shutil.which("claude"):
        found.append("claude")
    if ctx.codex_home.is_dir() or shutil.which("codex") or codex.discover_homes(ctx)[1:]:
        found.append("codex")
    return found


def do_install(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    """``backfill install``: check both agents' settings with a dry run so a broken file stops the install before anything is written,
    then copy the runtime, register the hooks and, unless ``--no-sync``, save the current project's earlier sessions. Returns the
    report.
    """
    chosen = agents_to_install(ctx, args.agent)
    report: dict[str, Any] = {
        "version": __version__, "shared_root": str(ctx.shared_root), "dry_run": args.dry_run,
        "agents": {}, "skipped": [a for a in AGENTS if a not in chosen],
    }
    if not chosen:
        report["note"] = "neither Claude Code nor Codex was found; use --agent claude|codex to install anyway"
        return report
    python_exe = args.python or system_python()
    # Validate everything before writing anything, so a broken config stops the install without half a result.
    if "claude" in chosen:
        claude.install(ctx, python_exe=python_exe, instructions=not args.no_instructions, retain_days=args.retain_days, dry_run=True)
    if "codex" in chosen:
        codex.install(ctx, python_exe=python_exe, instructions=not args.no_instructions, profile=args.codex_profile or "standard",
                      homes=codex.discover_homes(ctx, extra=args.codex_home_extra), dry_run=True)
    if not args.dry_run:
        install_runtime(ctx)
    if "claude" in chosen:
        report["agents"]["claude"] = claude.install(
            ctx, python_exe=python_exe, instructions=not args.no_instructions, retain_days=args.retain_days, dry_run=args.dry_run)
    if "codex" in chosen:
        report["agents"]["codex"] = codex.install(
            ctx, python_exe=python_exe, instructions=not args.no_instructions, profile=args.codex_profile or "standard",
            homes=codex.discover_homes(ctx, extra=args.codex_home_extra), dry_run=args.dry_run)
    if not args.dry_run and not args.no_sync:
        root = project_root(None, ctx)
        if root is not None:
            report["synced"] = do_sync(root, ctx, None)
    return report


def do_sync(root: Path, ctx: Context, agent: str | None) -> list[dict[str, Any]]:
    """Save the earlier sessions of a project for one agent (both when ``agent`` is ``None``); a plain sync also sets up the project's
    memory and log protection and imports older logger logs. An agent the project skips is reported with the reason.
    """
    from backfill.roots import skip_reason

    out = []
    for name, module in (("claude", claude), ("codex", codex)):
        if agent and agent != name:
            continue
        reason = skip_reason(root, ctx, name)
        out.append({"agent": name, "root": str(root), "skipped": reason} if reason else module.backfill(root, ctx))
    config = load_config(ctx, root)
    if agent is None and not skip_reason(root, ctx):
        out.append(memory.sync(root, ctx, config))
        out[-1]["logs_protected"] = guard.protect_logs(root, ctx, config)
    out.extend({**item, "note": "legacy logs imported", "sessions": item.get("sessions", []), "log_dir": item.get("log_dir", "")} for item in legacy.migrate(root, ctx, agent) if not item.get("skipped"))
    return out


def sync_memory_everywhere(ctx: Context) -> list[dict[str, Any]]:
    """What a plain ``sync`` does beyond the session copy (memory store, log protection), for every registered project."""
    from backfill.roots import skip_reason

    out = []
    for root in core.registered_projects(ctx):
        if not root.is_dir() or skip_reason(root, ctx):
            continue
        config = load_config(ctx, root)
        item = memory.sync(root, ctx, config)
        item["logs_protected"] = guard.protect_logs(root, ctx, config)
        out.append(item)
    return out


def do_uninstall(ctx: Context, purge: bool) -> dict[str, Any]:
    """``backfill uninstall``: remove the hooks and instruction blocks of both agents; with ``purge`` also delete the data folder."""
    report = {"claude": claude.uninstall(ctx), "codex": codex.uninstall(ctx), "purged": False}
    if purge and ctx.shared_root.is_dir():
        shutil.rmtree(ctx.shared_root)
        report["purged"] = True
    return report


def parse(argv: list[str] | None) -> argparse.Namespace:
    """``parse_args``, except that words left over after an option still belong to a ``words`` positional.

    Python 3.11's argparse rejects ``letters search --json wpml`` (a ``nargs="*"`` positional after an option); 3.12 and later accept it.
    """
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra and isinstance(getattr(args, "words", None), list) and not any(item.startswith("-") for item in extra):
        args.words += extra
    elif extra:
        parser.error("unrecognized arguments: " + " ".join(extra))
    return args


def main(argv: list[str] | None = None) -> int:
    """The command-line entry point. Returns the exit status: 0 on success, 2 for invalid input, and what a command reports otherwise.
    Hooks and notify always return 0.
    """
    args = parse(argv)
    ctx = Context.from_environment(os.environ, claude_home=args.claude_home, codex_home=args.codex_home, shared_root=args.shared_root)
    command = args.command

    if command == "hook":
        run_hook(args.agent, ctx)
        return 0
    if command == "notify":
        run_notify(args, ctx)
        return 0
    if command == "version":
        print(__version__)
        return 0
    if command == "man":
        model = manual.introspect()
        if args.list_pages:
            print("\n".join(manual.page_names_for(model)))
        else:
            sys.stdout.write(manual.roff_page(model, args.page))
        return 0
    if command == "completion":
        sys.stdout.write(manual.completion(manual.introspect(), args.shell))
        return 0

    as_json = getattr(args, "as_json", False)
    try:
        return dispatch(command, args, ctx, as_json)
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 2


def dispatch(command: str, args: argparse.Namespace, ctx: Context, as_json: bool) -> int:
    """Run one (non-hook) sub-command and return its exit status."""
    if command == "install":
        report = do_install(args, ctx)
        emit(report) if as_json or args.dry_run else print_install(report)
        return 0
    if command == "uninstall":
        emit(do_uninstall(ctx, args.purge))
        return 0
    if command == "list":
        rows = [status_mod.project_report(p, ctx) for p in registered_projects(ctx) if p.is_dir()]
        if as_json:
            emit(rows)
        for row in rows if not as_json else []:
            parts = [f"{a}={i.get('sessions', 0)}" for a, i in row["agents"].items() if i["exists"]]
            print(f"{row['root']}  {' '.join(parts) or '-'}")
        return 0

    root = project_root(getattr(args, "project", None), ctx)
    needs_project = command not in {"status", "doctor", "repair", "sync", "clean"} or (command == "sync" and not args.all_projects)
    if command == "mine" and (args.all_projects or args.print_prompt or (args.check_secrets is not None and not args.staged)):
        needs_project = False
    if command == "letters" and args.all_projects and args.action not in ("new", "migrate"):
        needs_project = False
    if command == "recap" and args.all_projects:
        needs_project = False
    if command == "loggers" and args.all_projects:
        needs_project = False
    if command == "agent" and not agent_tasks.TASKS.get(args.task or "", ("", False))[1]:
        needs_project = False
    if root is None and needs_project:
        print("backfill: no project found here (run it inside a project folder, or pass --project)", file=sys.stderr)
        return 2

    if command == "status" and args.show_map and args.all_projects and args.project is None:
        report = connections.build_many(ctx, [p for p in registered_projects(ctx) if p.is_dir()])
        emit(report) if as_json else print(connections.render_many(report))
    elif command == "status" and args.show_map:
        report = connections.build(ctx, root)
        emit(report) if as_json else print(connections.render(report))
    elif command == "status":
        report = status_mod.status(ctx, None if args.all_projects and args.project is None else root, all_projects=args.all_projects)
        emit(report) if as_json else print(status_mod.render_status(report))
    elif command == "repair":
        return do_repair(args, ctx, root, as_json)
    elif command == "doctor" and args.fix:
        outcome = repair.fix(ctx, root, dry_run=args.dry_run)
        if as_json:
            emit(outcome)
        else:
            for item in outcome["repairs"]:
                print(f"[{item['result']}] {item['what']}  (because: {item['check']}){' -> ' + item['detail'] if item['detail'] else ''}")
            for item in outcome["manual"]:
                print(f"[needs you] {item['check']}: {item['detail']}{' -> ' + item['hint'] if item['hint'] else ''}")
            if not outcome["repairs"] and not outcome["manual"]:
                print("nothing to repair")
            print("\n" + ("all checks pass" if outcome["ok_after"] and not outcome["remaining"] else f"{len(outcome['remaining'])} check(s) still failing or warning (`backfill doctor`)") )
        return 0 if outcome["ok_after"] else 1
    elif command == "doctor":
        report = status_mod.doctor(ctx, root)
        emit(report) if as_json else print(status_mod.render_doctor(report))
        return 0 if report["ok"] else 1
    elif command == "init":
        if args.knowledge:
            made = scaffold.create(root)
            print("knowledge folders: " + (", ".join(made["created"]) or "nothing to create") + (f" (kept: {', '.join(made['skipped'])})" if made["skipped"] else ""))
            print("Paste this into AGENTS.md if you want the agents to follow it (backfill never edits that file):\n\n" + scaffold.AGENTS_SNIPPET)
        existing = find_project_config(root)
        if existing and not args.force:
            print(f"already configured: {existing}")
            return 0
        target = existing or root / PROJECT_CONFIG_NAMES[0]
        target.parent.mkdir(parents=True, exist_ok=True)
        text = TEMPLATE
        if args.preset:
            text = text.replace('preset = "standard"', f'preset = "{args.preset}"')
        if args.layout:
            text = text.replace('layout = "flat"', f'layout = "{args.layout}"')
        target.write_text(text, encoding="utf-8")
        print(f"created {target}\nCommit it to share the settings with your team; the log folders stay out of git by themselves.")
    elif command in ("on", "off"):
        path = set_project_enabled(root, command == "on")
        print(f"logging {'enabled' if command == 'on' else 'disabled'} for {root} ({path})")
    elif command == "config":
        config = load_config(ctx, root)
        emit(config)
    elif command == "mine":
        return do_mine(args, ctx, root)
    elif command == "letters":
        return do_letters(args, ctx, root, as_json)
    elif command == "schedule":
        return do_schedule(args, ctx, root, as_json)
    elif command == "memory":
        config = load_config(ctx, root)
        store = memory.store_dir(root, config)
        try:
            if args.action == "promote":
                if args.file is None:
                    print("backfill: promote needs the memory file to publish", file=sys.stderr)
                    return 2
                report = memory.promote(ctx, store, args.file, force=args.force)
            elif args.action == "pull":
                report = memory.pull_global(ctx, store)
            else:
                report = memory.global_status(ctx, store)
        except ValueError as exc:
            print(f"backfill: {exc}", file=sys.stderr)
            return 2
        emit(report)
    elif command == "sync":
        if args.all_projects:
            report = {a: m.backfill_all(ctx) for a, m in (("claude", claude), ("codex", codex)) if not args.agent or args.agent == a}
            if not args.agent:
                report["memory"] = {"projects": sync_memory_everywhere(ctx)}
        else:
            report = do_sync(root, ctx, args.agent)
        if as_json:
            emit(report)
        else:
            print_sync(report)
    elif command == "summary":
        report = ops.summary(root, ctx, args.days)
        emit(report) if as_json else print(render_summary(report))
    elif command == "search":
        hits = ops.search(root, ctx, args.query, limit=args.limit, agent=args.agent)
        if as_json:
            emit(hits)
        for hit in hits if not as_json else []:
            print(f"{hit['agent']}:{hit['session'][:8]}:{hit['line']}: {hit['text']}")
        if not hits and not as_json:
            print("no matches")
    elif command == "show":
        path = ops.find_history(root, ctx, args.session)
        if path is None:
            print("backfill: no such session", file=sys.stderr)
            return 2
        print(path if args.path else path.read_text(encoding="utf-8"))
    elif command == "digest":
        print(ops.digest(root, ctx, args.sessions))
    elif command == "export":
        emit(ops.export_project(root, ctx, args.output))
    elif command == "retain":
        if args.days is not None and args.days < 1:
            print("backfill: --days must be at least 1 (a retention of 0 days would remove everything)", file=sys.stderr)
            return 2
        days = args.days or load_config(ctx, root)["retention"]["days"]
        if not days:
            print("backfill: pass --days N or set [retention] days in .agents/backfill.toml", file=sys.stderr)
            return 2
        doomed = ops.retention_candidates(root, ctx, days, include_sessions=args.include_sessions)
        if args.apply:
            print(f"removed {ops.apply_retention(doomed, root)} item(s) older than {days} days")
        else:
            for path in doomed:
                print(f"would remove {path}")
            print(f"{len(doomed)} item(s) older than {days} days; run again with --apply to delete them")
    elif command == "recap":
        try:
            since = ops.parse_since(args.since)
        except ValueError as exc:
            print(f"backfill: {exc}", file=sys.stderr)
            return 2
        roots = [p for p in registered_projects(ctx) if p.is_dir()] if args.all_projects else [root]
        print(ops.recap(ctx, roots, since))
    elif command == "clean":
        return do_clean(args, ctx, as_json)
    elif command == "loggers":
        if args.archive:
            if root is None:
                print("backfill loggers --archive needs a project (run it inside the repository or pass --project)", file=sys.stderr)
                return 2
            result = loggers.archive(root, ctx, args.archive, dry_run=args.dry_run)
            if as_json:
                emit(result)
            else:
                print_archive(result, args.dry_run)
            return 1 if result["refused"] and not result["files"] else 0
        report = []
        for project in loggers.projects(ctx, root, args.all_projects):
            item: dict[str, Any] = {"project": str(project), "findings": loggers.scan(project, ctx)}
            if args.fix:
                item["fixed"] = loggers.fix(project, ctx, dry_run=args.dry_run)
                item["after"] = loggers.scan(project, ctx) if not args.dry_run else item["findings"]
            report.append(item)
        if as_json:
            emit(report)
        else:
            print_loggers(report, args.fix)
        return 1 if args.fix and not args.dry_run and any(f["fix"] for item in report for f in item["after"]) else 0
    elif command == "handoff":
        return do_handoff(args, ctx, root, as_json)
    elif command == "agent":
        return do_agent(args, ctx, root, as_json)
    elif command == "files":
        report = managed.classify(root)
        if as_json:
            emit(report)
        else:
            for group, paths in report["groups"].items():
                print(f"{group} ({len(paths)}):")
                for path in paths:
                    print(f"  {path}")
            if not report["groups"]:
                print("nothing of backfill's is waiting to be committed")
            for note in report["notes"]:
                print(f"note: {note}")
            if report["other"]:
                print(f"{report['other']} other changed file(s) are yours and are never touched")
    elif command == "commit":
        outcome = managed.commit(root, args.only, args.dry_run)
        if as_json:
            emit(outcome)
        else:
            for item in outcome:
                print(f"{item['group']}: {item['result']} ({len(item['files'])} file(s))")
            if not outcome:
                print("nothing of backfill's is waiting to be committed")
            elif not args.dry_run:
                print("Nothing was pushed.")
        return 1 if any(i["result"].startswith(("skipped", "refused")) for i in outcome) else 0
    elif command == "audit":
        report = ops.audit(root, ctx, fix=args.fix, include_transcripts=args.include_transcripts)
        if as_json:
            emit(report)
        else:
            print_audit(report, args.fix)
        if args.strict and any(not item["fixed"] for item in report["files"]):
            return 1
    return 0


def do_mine(args: argparse.Namespace, ctx: Context, root: Path | None) -> int:
    """``backfill mine``: write a digest, print the agent prompt, check files for secrets, scan for knowledge, or (with ``--rank``,
    ``--review``, ``--decide`` or ``--eval``) work on the ranked candidates. Returns the exit status.
    """
    if args.digest:
        outcome = digest.write_digest(ctx, root, args.inbox)
        if not args.quiet:
            print(outcome["result"])
        return 0
    if args.print_prompt:
        try:
            print(prompt.render(args.mode, args.push, args.inbox))
        except ValueError as exc:
            print(f"backfill: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.check_secrets is not None:
        problems = mine.check_secrets(args.check_secrets)
        if args.staged and root is not None:
            problems += mine.check_staged(root)
        for item in problems:
            print(f"{item['file']}:{item['line']}: {item['problem']}")
        print("no secrets found" if not problems else f"{len(problems)} problem(s)", file=sys.stderr)
        return 1 if problems else 0
    try:
        since = ops.parse_since(args.since) if args.since else None
    except ValueError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 2
    roots = [p for p in registered_projects(ctx) if p.is_dir()] if args.all_projects else [root]
    if args.rank or args.review or args.decide or args.eval is not None:
        return do_rank(args, ctx, roots, since)
    result = mine.mine(ctx, roots, since=since, use_state=since is None, max_prompt=args.max_prompt)
    if args.format == "json":
        emit(result)
    else:
        print(mine.render_markdown(result))
    if not args.dry_run and since is None:
        mine.remember_run(ctx)
    return 0


def handoff_facts(args: argparse.Namespace, ctx: Context, root: Path) -> tuple[dict[str, Any], str]:
    """Collect the facts for the handoff prompt: the window from ``--since`` or ``[handoff] window``, and the folder from ``--dir``
    (which must be inside the project). Returns the facts and the window text; raises ``ValueError`` for a bad folder.
    """
    config = load_config(ctx, root)
    window = (args.since or config["handoff"]["window"]).strip()
    if args.dir:
        config["handoff"]["dir"] = _safe_rel_dir(args.dir, "")
        if not config["handoff"]["dir"]:
            raise ValueError(f"'{args.dir}' is not a folder inside the project (use a relative path without '..')")
    since, window = handoff.resolve_window(root, config, window)
    return handoff.collect(ctx, root, config, since), window


def not_a_project(root: Path | None, ctx: Context) -> str:
    """Why a prompt that describes a project cannot be built here ('' when it can): the home directory and a drive root are never a project."""
    if root is None or same_path(root, ctx.home) or root.parent == root:
        return "this is not a project folder (run it inside one, or pass --project)"
    return ""


def do_handoff(args: argparse.Namespace, ctx: Context, root: Path | None, as_json: bool) -> int:
    """``backfill handoff``: check a handoff file, print the newest handoff's path, or print the prompt (or its facts with ``--json``).
    Exit 2 outside a project; 1 when the check finds errors or there is no handoff.
    """
    reason = not_a_project(root, ctx)
    if reason:
        print(f"backfill: {reason}", file=sys.stderr)
        return 2
    assert root is not None
    config = load_config(ctx, root)
    if args.check:
        problems = handoff.check(root, Path(args.check))
        if as_json:
            emit(problems)
        for item in problems if not as_json else []:
            print(f"{item['level']}: {item['message']}")
        errors = sum(item["level"] == "error" for item in problems)
        if not as_json:
            print(f"{args.check}: " + ("ok" if not problems else f"{errors} error(s), {len(problems) - errors} warning(s)"))
        return 1 if errors else 0
    if args.latest:
        found = handoff.latest(root, config)
        if not found:
            print(f"no handoff yet in {handoff.handoff_dir(root, config)}/ (`backfill handoff` prints the prompt for one)", file=sys.stderr)
            return 1
        print(found)
        return 0
    try:
        facts, window = handoff_facts(args, ctx, root)
    except ValueError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 2
    emit(facts) if as_json else print(handoff.render(facts, window))
    return 0


def do_agent(args: argparse.Namespace, ctx: Context, root: Path | None, as_json: bool) -> int:
    """``backfill agent``: list the tasks, or print the prompt for one of them."""
    if args.task is None:
        emit({name: summary for name, (summary, _) in agent_tasks.TASKS.items()}) if as_json else print(agent_tasks.listing())
        return 0
    if args.task == "handoff":
        return do_handoff(argparse.Namespace(**{**vars(args), "check": None, "latest": False}), ctx, root, as_json)  # type: ignore[arg-type]
    if args.task == "letter":
        reason = not_a_project(root, ctx)
        if reason:
            print(f"backfill: {reason}", file=sys.stderr)
            return 2
        assert root is not None
        print(agent_tasks.letter_prompt(root.name))
        return 0
    if args.task == "repair":
        print(repair.render_prompt(repair.bundle(ctx, root)))
        return 0
    try:
        print(prompt.render("CAPTURE" if args.task == "capture" else "DIGEST", args.push if args.task == "capture" else "no", args.inbox))
    except ValueError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 2
    return 0


def do_repair(args: argparse.Namespace, ctx: Context, root: Path | None, as_json: bool) -> int:
    """``backfill repair``: print the diagnostic data or the prompt, or ask the local housekeeper (``--ask``) and, with ``--apply``,
    run its allowlisted suggestions after asking before each.
    """
    data = repair.bundle(ctx, root)
    if args.show or (as_json and not args.ask):
        emit(data)
        return 0
    if not args.ask:
        print(repair.render_prompt(data))
        return 0
    try:
        reply = repair.ask(ctx, data)
    except RuntimeError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 1
    if as_json and not args.apply:
        emit(reply)
        return 0
    print(f"housekeeper ({reply['model']}):\n\n{reply['answer']}\n")
    if not reply["commands"]:
        print("no runnable suggestion (only the allowlisted backfill commands are ever offered)")
        return 0
    if not args.apply:
        print("Runnable suggestions (`backfill repair --ask --apply` runs them, asking first):\n" + "\n".join("  backfill " + " ".join(c) for c in reply["commands"]))
        return 0
    if not sys.stdin.isatty():
        print("backfill: --apply asks before each command and needs a terminal", file=sys.stderr)
        return 2
    carried = [part for flag, value in (("--claude-home", args.claude_home), ("--codex-home", args.codex_home), ("--shared-root", args.shared_root)) if value for part in (flag, str(value))]
    results = repair.apply(reply["commands"], lambda words: main([*carried, *words]), lambda text: input(f"run `{text}`? [y/N] ").strip().lower() == "y")
    for item in results:
        print(f"{item['result']}: {item['command']}" + (f" (exit {item['exit']})" if "exit" in item else ""))
    return 0


def do_schedule(args: argparse.Namespace, ctx: Context, root: Path, as_json: bool) -> int:
    """``backfill schedule``: show, install or remove the scheduled digest of a project."""
    if args.action == "status":
        found = digest.status(ctx, root)
        emit(found or {}) if as_json else print(f"digest every {found['every']}, last run {found.get('last_run', 'never')}: {found.get('result', '-')}" if found else "no digest schedule for this project")
        return 0
    if args.action == "uninstall":
        item = digest.uninstall(ctx, root)
        print("removed" if item["was_installed"] else "no schedule was installed", f"({item['label']})")
        return 0
    try:
        item = digest.install(ctx, root, args.every, inbox=args.inbox, apply=not args.dry_run)
    except RuntimeError as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 1
    if "unsupported" in item:
        print(f"backfill: {item['unsupported']}", file=sys.stderr)
        return 1
    if as_json or args.dry_run:
        emit({k: v for k, v in item.items() if k != "plist"} | ({"plist": item["plist"]} if "plist" in item else {}))
        return 0
    ok = item.get("loaded", item.get("created"))
    print(f"digest {args.every} for {root.name}: {'installed' if ok else 'files written, but the system refused the job (see `backfill schedule install --dry-run`)'} ({item['label']})")
    return 0 if ok else 1


def do_letters(args: argparse.Namespace, ctx: Context, root: Path | None, as_json: bool) -> int:
    """``backfill letters``: create, check, migrate or search post-mortem letters."""
    roots = [p for p in registered_projects(ctx) if p.is_dir()] if args.all_projects and args.action not in ("new", "migrate") else [root]
    if args.action == "new":
        title = " ".join(args.words)
        keywords = [k.strip() for k in (args.keywords or "").split(",") if k.strip()]
        try:
            path = letters.new(root, title, keywords, args.agent or letters.default_agent(root))
        except (ValueError, FileExistsError) as exc:
            print(f"backfill: {exc if isinstance(exc, ValueError) else f'{exc.filename} already exists, not replaced'}", file=sys.stderr)
            return 2 if isinstance(exc, ValueError) else 1
        print(f"created {path}\nFill in Trigger, Impact, Correction and Prevention, then run `backfill letters check`.")
        return 0
    if args.action == "migrate":
        done = letters.migrate(root)
        emit(done) if as_json else print("\n".join(["moved: " + m for m in done["moved"]] + ["kept: " + k for k in done["kept"]]) or "nothing to migrate")
        return 0
    if args.action == "check":
        problems = letters.check(roots)
        if as_json:
            emit(problems)
        for item in problems if not as_json else []:
            print(f"{item['file']}: {item['problem']}")
        print("letters ok" if not problems else f"{len(problems)} problem(s)", file=sys.stderr)
        return 1 if problems else 0
    conn = minedb.open_index(ctx)
    minedb.refresh_letters(conn, roots)
    rows = minedb.letter_rows(conn, roots)
    conn.close()
    if not rows:
        print("no letters found (folders .claude-letters/ and .codex-letters/)" + ("" if args.all_projects else "; --all searches every project"))
        return 0
    hits = letters.search(rows, args.words, current=root.name if root else "", limit=args.limit)
    if as_json:
        emit([{k: h[k] for k in ("project", "agent", "file", "title", "date", "keywords", "prevention", "score")} for h in hits])
        return 0
    if not hits:
        print(f"no letter matches {' '.join(args.words)!r} ({len(rows)} letters searched)")
    for hit in hits:
        prevention = (hit["prevention"] or "-")[:220]
        print(f"{hit['project']}/{hit['file']}  [{hit['agent']}, score {hit['score']:g}]\n  keywords: {hit['keywords'] or '-'}\n  prevention: {prevention}")
    return 0


def do_rank(args: argparse.Namespace, ctx: Context, roots: list[Path], since: Any) -> int:
    """The ranked side of ``backfill mine``: refresh the index, then record a decision, evaluate the ranking against labels, review
    candidates one by one in a terminal, or list the pending ones.
    """
    import json as _json

    if args.reindex:
        (ctx.shared_root / minedb.INDEX_NAME).unlink(missing_ok=True)
    conn = minedb.open_index(ctx)
    stats = minedb.refresh(conn, ctx, roots)
    extra = {k: v for k, v in (load_config(ctx).get("mine") or {}).items() if isinstance(v, list)}
    items = minedb.candidates(conn, mine.Words(extra), since=since)
    conn.close()
    if args.decide:
        found = next((i for i in items if i["fingerprint"].startswith(args.decide[0])), None)
        if found is None:
            print(f"backfill: no candidate '{args.decide[0]}' (list them with `backfill mine --rank`)", file=sys.stderr)
            return 2
        try:
            emit(minereview.apply(ctx, found, args.decide[1]))
        except ValueError as exc:
            print(f"backfill: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.eval is not None:
        path = Path(args.eval) if args.eval else None
        labels: dict[str, str] = {}
        if path is not None and path.is_file():
            labels.update({k: v for k, v in _json.loads(path.read_text(encoding="utf-8")).get("labels", {}).items() if v in ("relevant", "noise")})
        elif path is not None:
            print(f"backfill: cannot read {path}", file=sys.stderr)
            return 2
        labels.update(minereview.labels_from_decisions(ctx))
        emit({"index": stats, "labels_file": str(path) if path is not None and path.is_file() else None, **minedb.evaluate(items, labels)})
        return 0
    todo = minereview.pending(ctx, items)[: args.limit]
    if args.review and sys.stdin.isatty():
        for number, item in enumerate(todo, 1):
            print(f"\n[{number}/{len(todo)}] {item['fingerprint']}  score {item['score']}  {item['project']} ({item['tool']}, {item['session'][:8]}, {(item['ts'] or '')[:16]})")
            print("  " + " ".join(item["text"].split())[: args.max_prompt])
            print("  why: " + "; ".join(r["why"] for r in item["reasons"]))
            while True:
                answer = input("  [a]ccept to project memory, [p]romote to global, [r]eject, [s]kip, [q]uit > ").strip().lower()[:1]
                if answer in ("a", "p", "r"):
                    try:
                        print("  ->", minereview.apply(ctx, item, {"a": "accept", "p": "promote", "r": "reject"}[answer]).get("file", "rejected"))
                    except ValueError as exc:
                        print(f"  {exc}")
                        continue
                    break
                if answer in ("s", ""):
                    break
                if answer == "q":
                    return 0
        return 0
    if args.format == "json":
        emit({"index": stats, "pending": todo})
        return 0
    print(f"# Ranked candidates ({len(todo)} pending of {len(items)}; index: {stats['files_read']} file(s) read, {stats['files_unchanged']} unchanged)\n")
    for item in todo:
        print(f"- {item['fingerprint']}  {item['score']:>4}  {(item['ts'] or '')[:10]} {item['project']} ({item['tool']}): {' '.join(item['text'].split())[: args.max_prompt]}")
        if args.explain:
            for reason in item["reasons"]:
                print(f"    +{reason['points']}  {reason['signal']}: {reason['why']}")
    print("\nDecide with `backfill mine --decide ID accept|promote|reject` or interactively with `backfill mine --review`.")
    return 0


def do_clean(args: argparse.Namespace, ctx: Context, as_json: bool) -> int:
    """``backfill clean``: restore a trash batch, empty the trash, or scan what the agents keep and (``--apply``) move the candidates
    to the trash or delete them.
    """
    if args.restore:
        print(f"restored {clean.restore(ctx, args.restore)} item(s)")
        return 0
    if args.empty_trash:
        from backfill.util import human_bytes

        print(f"trash emptied, {human_bytes(clean.empty_trash(ctx)['bytes'])} freed")
        return 0
    only = tuple(part.strip() for part in args.only.split(",")) if args.only else clean.CATEGORIES
    unknown = [part for part in only if part not in clean.CATEGORIES]
    if unknown:
        print(f"backfill: unknown category {', '.join(unknown)} (choose from {', '.join(clean.CATEGORIES)})", file=sys.stderr)
        return 2
    report = clean.scan(ctx, older_than_days=max(args.older_than, 1), scan_roots=args.scan)
    if args.apply:
        result = clean.apply(report, ctx, only=only, delete=args.delete)
        if as_json:
            emit(result)
        else:
            from backfill.util import human_bytes

            where = "deleted" if result["deleted"] else f"moved to {result['trash']} (free the space with `backfill clean --empty-trash`)"
            print(f"{result['removed']} item(s), {human_bytes(result['bytes'])} {where}" + (f"; {result['errors']} could not be removed" if result["errors"] else ""))
        return 0
    emit(clean.to_json(report)) if as_json else print(clean.render(report, only=only))
    return 0


def print_install(report: dict[str, Any]) -> None:
    """Print the result of an install: what was registered for each agent, what was skipped, and what to do next."""
    if report.get("note"):
        print(report["note"])
        return
    print(f"backfill {report['version']} installed (data: {report['shared_root']})")
    for name, item in report["agents"].items():
        if name == "claude":
            print(f"  Claude Code: {len(item['events'])} hooks in {item['settings']}" + (" (replaced the old claude-logger hooks)" if item["replaced_legacy_logger"] else ""))
        else:
            for home in item["homes"]:
                chained = " (your existing notify command stays chained)" if home.get("chained_command") else ""
                print(f"  Codex {home['home']}: notify {home['notify']}{chained}, lifecycle hooks {home['lifecycle_hooks']}")
    for name in report["skipped"]:
        print(f"  {name}: not found on this machine, skipped")
    for item in report.get("synced", []):
        if item.get("sessions"):
            print(f"  saved {len(item['sessions'])} earlier {item['agent']} session(s) of this project")
    print("Restart running agent sessions; new sessions are logged automatically. Check anytime with `backfill status`.")
    if "codex" in report["agents"]:
        print("Codex may ask you to review the new lifecycle hooks: type /hooks in Codex.")


def print_sync(report: Any) -> None:
    """Print the result of a sync, one line per agent: sessions saved, skipped with the reason, or the memory store."""
    items = report if isinstance(report, list) else [p for part in report.values() for p in part["projects"]]
    for item in items:
        if item.get("skipped"):
            print(f"{item['agent']}: skipped ({item['skipped']})")
        elif item["agent"] == "memory":
            print(f"memory: {item['store']} ({len(item.get('imported', []))} file(s) imported from Claude)")
        elif item.get("note"):
            print(f"{item['agent']}: {item['note']}")
        else:
            print(f"{item['agent']}: {len(item['sessions'])} session(s) saved in {item['log_dir']}")


def render_summary(report: dict[str, Any]) -> str:
    """Format a project summary as text: per agent the sessions, turns, tool calls, tokens and size, then models and active days."""
    from backfill.util import human_bytes

    lines = [f"Project {report['root']}"]
    if not report["agents"]:
        return lines[0] + "\n  nothing logged yet"
    for agent, t in report["agents"].items():
        lines.append(
            f"  {agent}: {t['sessions']} sessions, {t['turns']} turns, {t['tool_calls']} tool calls, "
            f"tokens in/out/cached {t['input_tokens']:,}/{t['output_tokens']:,}/{t['cache_read_tokens']:,}, {human_bytes(t['size_bytes'])}"
        )
    if report["models"]:
        lines.append("  models: " + ", ".join(f"{m} ({n})" for m, n in report["models"].items()))
    if report["sessions_per_day"]:
        lines.append(f"  active days (last {report['days']}): " + ", ".join(f"{d} x{n}" for d, n in report["sessions_per_day"].items()))
    return "\n".join(lines)


def print_archive(result: dict[str, Any], dry_run: bool) -> None:
    """Print the result of ``loggers --archive``: each file, what was refused and why, and where the verified copy and the note are."""
    verb = "would archive" if dry_run else "archived and removed"
    for path in result["files"]:
        print(f"  {verb}: {path}")
    for item in result["refused"]:
        print(f"  skipped {item['path']}: {item['why']}")
    if result["archive"]:
        extra = f"; {result['caches_removed']} cache file(s) (`__pycache__`, `.DS_Store`) deleted with their folders" if result["caches_removed"] else ""
        print(f"{result['removed']} file(s) copied and verified in {result['archive']}/archive; noted in {result['note']}{extra}")
    elif not result["files"]:
        print("nothing to archive")
    elif dry_run:
        print(f"{len(result['files'])} file(s); run without --dry-run to archive them")


def print_loggers(report: list[dict[str, Any]], fixed: bool) -> None:
    """Print the result of ``backfill loggers`` per project: each finding with its hint (before a fix), then what a fix did: the
    actions taken, the logs copied into backfill, the setup backup and the note.
    """
    seen = 0
    for item in report:
        outcome = item.get("fixed") or {}
        if not item["findings"] and not outcome.get("actions"):
            continue
        seen += 1
        print(item["project"])
        for f in item["findings"]:
            print(f"  [{f['kind']}] {f['path']}: {f['detail']}")
            if f["hint"] and not fixed:
                print(f"      {f['hint']}")
        for r in outcome.get("actions", []):
            print(f"  -> {r['kind']} {r['path']}: {r['result']}")
        data = outcome.get("data")
        if data:
            print(f"  logs copied into backfill: {data['journals_copied']} journal file(s), {data['sessions']} session(s)"
                  + (f"; left in place (not logger data): {', '.join(data['left_in_place'])}" if data["left_in_place"] else ""))
        if outcome.get("backup"):
            print(f"  setup backup: {outcome['backup']}")
        if outcome.get("note"):
            print(f"  noted in: {outcome['note']}")
    if not seen:
        print("no older logger setups found")
    elif not fixed:
        print("\nRun `backfill loggers --fix` to turn them off (add `--dry-run` to preview). Their logs are copied into backfill and their setup is backed up first.")


def print_audit(report: dict[str, Any], fixed: bool) -> None:
    """Print the result of ``backfill audit``: each file with its findings by kind and whether it was redacted or left alone (a raw
    transcript), and the totals.
    """
    if not report["files_with_findings"]:
        print("no secrets found in the logs")
        return
    for item in report["files"]:
        kinds = ", ".join(f"{k} x{v}" for k, v in item["findings"].items())
        note = "redacted" if item["fixed"] else ("raw transcript, left alone" if item["raw_transcript"] and fixed else "")
        print(f"{item['file']}: {kinds}{' [' + note + ']' if note else ''}")
    print(f"{report['total']} finding(s) in {report['files_with_findings']} file(s)." + ("" if fixed else " Run `backfill audit --fix` to redact journals and histories."))



if __name__ == "__main__":
    raise SystemExit(main())
