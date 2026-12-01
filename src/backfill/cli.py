"""Command line: ``backfill <command>``."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from backfill import __version__, clean, legacy, ops
from backfill import status as status_mod
from backfill.agents import claude, codex
from backfill.config import AGENTS, CODEX_PROFILES, PROJECT_CONFIG_NAMES, TEMPLATE, find_project_config, load_config, set_project_enabled
from backfill.core import registered_projects
from backfill.roots import find_root
from backfill.runtime import install_runtime, system_python
from backfill.util import Context, record_error


def build_parser() -> argparse.ArgumentParser:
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
    status.add_argument("--all", action="store_true", dest="all_projects", help="every project logged on this machine")
    add("doctor", "check that logging will really happen (exit status 1 when a check fails)", project=True, as_json=True)

    init = add("init", "create .agents/backfill.toml for this project", project=True)
    init.add_argument("--force", action="store_true", help="overwrite an existing config")
    init.add_argument("--preset", choices=("minimal", "standard", "everything"), help="how much to capture (default: standard)")
    init.add_argument("--layout", choices=("flat", "monthly"), help="monthly: journals, histories and transcripts in YYYY-MM folders")
    add("on", "turn logging on for this project", project=True)
    add("off", "turn logging off for this project", project=True)
    add("config", "show the settings in effect for this project", project=True)

    sync = add("sync", "save the history agents already have for this project (safe to repeat)", project=True, as_json=True)
    sync.add_argument("--all", action="store_true", dest="all_projects", help="every project the agents know")
    sync.add_argument("--agent", choices=AGENTS)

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
    digest = add("digest", "markdown hand-off of the latest sessions (paste it into a new session)", project=True)
    digest.add_argument("--sessions", type=int, default=3)
    export = add("export", "zip this project's logs", project=True)
    export.add_argument("--output", type=Path, required=True)
    retain = add("retain", "delete old journals (dry run unless --apply)", project=True)
    retain.add_argument("--days", type=int, help="default: [retention] days from the project config")
    retain.add_argument("--include-sessions", action="store_true", help="also remove whole old sessions (history, transcript, state)")
    retain.add_argument("--apply", action="store_true")
    recap = add("recap", "what happened since a time, across projects (markdown)", project=True)
    recap.add_argument("--since", default="1d", help="today, yesterday, 36h, 7d, 2w or YYYY-MM-DD (default 1d)")
    recap.add_argument("--all", action="store_true", dest="all_projects", help="every project logged on this machine")
    cleaner = add("clean", "map what the agents keep on this machine and prune it safely (dry run unless --apply)", as_json=True)
    cleaner.add_argument("--older-than", type=int, default=30, metavar="DAYS", help="only things older than this (default 30)")
    cleaner.add_argument("--only", help="comma list of: " + ", ".join(clean.CATEGORIES) + " (default: all)")
    cleaner.add_argument("--scan", type=Path, action="append", default=[], metavar="DIR", help="also look for project log folders under DIR (repeatable)")
    cleaner.add_argument("--apply", action="store_true", help="move the candidates to the trash folder inside the backfill data directory")
    cleaner.add_argument("--delete", action="store_true", help="with --apply: delete for good instead of moving to the trash")
    cleaner.add_argument("--empty-trash", action="store_true", help="delete what earlier runs moved to the trash")
    cleaner.add_argument("--restore", metavar="BATCH", help="move a trash batch (folder name under the trash) back")
    audit = add("audit", "look for secrets in the logs", project=True, as_json=True)
    audit.add_argument("--fix", action="store_true", help="redact them in journals and histories")
    audit.add_argument("--include-transcripts", action="store_true", help="with --fix: also edit the raw transcript copies")
    return parser


def project_root(project: Path | None, ctx: Context) -> Path | None:
    return find_root(str((project or Path.cwd()).resolve()), ctx.env, ctx.home)


def emit(report: Any) -> None:
    print(json.dumps(report, indent=2, ensure_ascii=False))


def run_hook(agent: str, ctx: Context) -> None:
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
    from backfill.roots import skip_reason

    out = []
    for name, module in (("claude", claude), ("codex", codex)):
        if agent and agent != name:
            continue
        reason = skip_reason(root, ctx, name)
        out.append({"agent": name, "root": str(root), "skipped": reason} if reason else module.backfill(root, ctx))
    out.extend({**item, "note": "legacy logs imported", "sessions": item.get("sessions", []), "log_dir": item.get("log_dir", "")} for item in legacy.migrate(root, ctx, agent) if not item.get("skipped"))
    return out


def do_uninstall(ctx: Context, purge: bool) -> dict[str, Any]:
    report = {"claude": claude.uninstall(ctx), "codex": codex.uninstall(ctx), "purged": False}
    if purge and ctx.shared_root.is_dir():
        shutil.rmtree(ctx.shared_root)
        report["purged"] = True
    return report


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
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

    as_json = getattr(args, "as_json", False)
    try:
        return dispatch(command, args, ctx, as_json)
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        print(f"backfill: {exc}", file=sys.stderr)
        return 2


def dispatch(command: str, args: argparse.Namespace, ctx: Context, as_json: bool) -> int:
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
    needs_project = command not in {"status", "doctor", "sync", "clean"} or (command == "sync" and not args.all_projects)
    if command == "recap" and args.all_projects:
        needs_project = False
    if root is None and needs_project:
        print("backfill: no project found here (run it inside a project folder, or pass --project)", file=sys.stderr)
        return 2

    if command == "status":
        report = status_mod.status(ctx, None if args.all_projects and args.project is None else root, all_projects=args.all_projects)
        emit(report) if as_json else print(status_mod.render_status(report))
    elif command == "doctor":
        report = status_mod.doctor(ctx, root)
        emit(report) if as_json else print(status_mod.render_doctor(report))
        return 0 if report["ok"] else 1
    elif command == "init":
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
    elif command == "sync":
        if args.all_projects:
            report = {a: m.backfill_all(ctx) for a, m in (("claude", claude), ("codex", codex)) if not args.agent or args.agent == a}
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
    elif command == "audit":
        report = ops.audit(root, ctx, fix=args.fix, include_transcripts=args.include_transcripts)
        if as_json:
            emit(report)
        else:
            print_audit(report, args.fix)
    return 0


def do_clean(args: argparse.Namespace, ctx: Context, as_json: bool) -> int:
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
    items = report if isinstance(report, list) else [p for part in report.values() for p in part["projects"]]
    for item in items:
        if item.get("skipped"):
            print(f"{item['agent']}: skipped ({item['skipped']})")
        elif item.get("note"):
            print(f"{item['agent']}: {item['note']}")
        else:
            print(f"{item['agent']}: {len(item['sessions'])} session(s) saved in {item['log_dir']}")


def render_summary(report: dict[str, Any]) -> str:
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


def print_audit(report: dict[str, Any], fixed: bool) -> None:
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
