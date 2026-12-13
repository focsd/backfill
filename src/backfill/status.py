# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Looking at the installation and at each project's log folders: ``status`` and ``doctor``."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from backfill import __version__, digest, nudge, runtime
from backfill.agents import claude, codex
from backfill.config import AGENTS, config_problems, load_config
from backfill.core import registered_projects
from backfill.layout import Layout
from backfill.legacy import legacy_dirs
from backfill.roots import skip_reason
from backfill.util import Context, folder_size, read_json, same_path

RUNTIME_VERSION_FILE = "__init__.py"


def runtime_version(ctx: Context) -> str | None:
    """The version of the package copy the hooks run, read from the runtime folder; ``None`` when it is not installed."""
    init = ctx.runtime_dir / "backfill" / RUNTIME_VERSION_FILE
    if init.is_file():
        for line in init.read_text(encoding="utf-8").splitlines():
            if line.startswith("__version__"):
                return line.split("=", 1)[1].strip().strip("\"'")
    return None


def installation(ctx: Context) -> dict[str, Any]:
    """The installation as a dict: this version, the data folder, the hook runtime and its version, whether the launcher exists, the
    Python the hooks use, the state of the Claude and Codex hooks, the agent commands found on PATH and the hook error log when it
    holds anything.
    """
    manifest = read_json(ctx.shared_root / "install.json")
    errors = ctx.errors_log
    python = manifest.get("python")
    return {
        "version": __version__,
        "shared_root": str(ctx.shared_root),
        "runtime_version": runtime_version(ctx),
        "launcher_present": ctx.launcher.is_file(),
        "python": python,
        "python_exists": bool(python) and Path(python).exists(),
        "claude": claude.installation(ctx),
        "codex": codex.installation(ctx),
        "agent_commands": {"claude": shutil.which("claude"), "codex": shutil.which("codex")},
        "errors_log": str(errors) if errors.exists() and errors.stat().st_size else None,
    }


def project_report(root: Path, ctx: Context) -> dict[str, Any]:
    """What is logged for one project: the config file in effect and its problems, the digest schedule and, per agent, the log folder,
    why it is skipped (if so), how many earlier sessions are waiting to be imported, older logger folders, and session, turn and
    size counts.
    """
    config = load_config(ctx, root)
    report: dict[str, Any] = {
        "root": str(root),
        "config": config["_project_config"],
        "config_problems": config_problems(Path(config["_project_config"])) if config["_project_config"] else [],
        "agents": {},
    }
    report["digest_schedule"] = digest.status(ctx, root)
    for agent in AGENTS:
        reason = skip_reason(root, ctx, agent)
        layout = Layout(root, agent, config)
        module = claude if agent == "claude" else codex
        item: dict[str, Any] = {"log_dir": str(layout.log_dir), "exists": layout.log_dir.is_dir(), "skipped": reason or None}
        item["available_to_backfill"] = len(module.unlogged_sessions(layout, ctx))
        item["legacy_dirs"] = [p.relative_to(root).as_posix() for p in legacy_dirs(root, agent)]
        if layout.log_dir.is_dir():
            states = [read_json(p) for p in layout.state.glob("*.json")] if layout.state.is_dir() else []
            states = [s for s in states if s.get("session_id")]
            behind = []
            for state in states:
                source, sid = state.get("transcript_path"), str(state["session_id"])
                copy = layout.transcript_path(sid)
                try:
                    if source and Path(source).is_file() and (not copy.exists() or Path(source).stat().st_size > copy.stat().st_size):
                        behind.append(sid)
                except OSError:
                    continue
            item.update(
                {
                    "sessions": len(states),
                    "turns": sum(int(s.get("turn_count") or 0) for s in states),
                    "last_activity": max((str(s.get("last_seen_at") or "") for s in states), default="") or None,
                    "size_bytes": folder_size(layout.log_dir),
                    "sessions_behind_agent_copy": behind if config["capture"]["transcripts"] == "raw" else [],
                }
            )
        report["agents"][agent] = item
    return report


def status(ctx: Context, root: Path | None = None, *, all_projects: bool = False) -> dict[str, Any]:
    """The report behind ``backfill status``: the installation, plus this project and, with ``all_projects``, every registered project."""
    report: dict[str, Any] = {"installation": installation(ctx)}
    if root is not None:
        report["project"] = project_report(root, ctx)
    if all_projects:
        report["projects"] = [project_report(p, ctx) for p in registered_projects(ctx) if p.is_dir()]
    nudges = nudge.pending(ctx, None if all_projects and root is None else root)
    if nudges:
        report["nudges"] = nudges
    return report


def doctor(ctx: Context, root: Path | None = None) -> dict[str, Any]:
    """Checks that logging will really happen; ``ok`` is False when any check fails."""
    info = installation(ctx)
    checks: list[dict[str, str]] = []

    def check(name: str, ok: bool, detail: str, *, warn: bool = False, fix: str = "") -> None:
        checks.append({"name": name, "status": "ok" if ok else ("warn" if warn else "fail"), "detail": detail, "fix": "" if ok else fix})

    check("runtime installed", info["launcher_present"] and info["runtime_version"] is not None, str(ctx.shared_root), fix="run `backfill install`")
    check(
        "runtime is current", info["runtime_version"] == __version__,
        f"installed {info['runtime_version']}, this is {__version__}", warn=True, fix="run `backfill install` to update the hooks' copy",
    )
    if info["launcher_present"]:
        target = ctx.runtime_dir / "backfill"
        differing = runtime.package_differences(runtime.package_source(), target) if target.is_dir() and not same_path(runtime.package_source(), target) else []
        check(
            "runtime copy matches this backfill", not differing,
            "identical" if not differing else f"{len(differing)} file(s) differ from the copy the hooks run: {', '.join(differing[:6])}{', ...' if len(differing) > 6 else ''}",
            warn=True, fix="run `backfill install` (the hooks run their own copy; new commands and fixes only reach them after that)",
        )
    check("hook interpreter exists", info["python_exists"], str(info["python"]), fix="run `backfill install` (the Python it used was moved or removed)")
    if info["launcher_present"] and info["python_exists"]:
        try:
            result = subprocess.run([info["python"], str(ctx.launcher), "version"], capture_output=True, timeout=20, text=True)
            check("hook launcher runs", result.returncode == 0, result.stdout.strip() or result.stderr.strip()[:200], fix="see hook-errors.log; try `backfill install`")
        except (OSError, subprocess.SubprocessError) as exc:
            check("hook launcher runs", False, str(exc), fix="run `backfill install`")
    from backfill import repair

    problem = repair.index_problem(ctx)
    if problem or (ctx.shared_root / "mine-index.sqlite").exists():
        check("mine index readable", problem is None, problem or "ok", warn=True, fix="`backfill doctor --fix` deletes it; it is rebuilt on the next `mine --rank`")
    check("no hook errors recorded", info["errors_log"] is None, info["errors_log"] or "clean", warn=True, fix="read the log, then delete it once handled")

    claude_info = info["claude"]
    if claude_info["home_exists"] or info["agent_commands"]["claude"]:
        check("claude: settings.json readable", claude_info["settings_error"] is None, claude_info["settings_error"] or str(ctx.claude_home / "settings.json"))
        check("claude: hooks registered", claude_info["all_hooks_registered"], ", ".join(claude_info["hooks_registered"]) or "none", fix="run `backfill install`")
        check("claude: old claude-logger hooks gone", not claude_info["legacy_hooks"], "none left" if not claude_info["legacy_hooks"] else "old hooks still present", warn=True, fix="run `backfill install` (replaces them)")
        check("claude: instruction block", claude_info["instructions_present"], str(ctx.claude_home / "CLAUDE.md"), warn=True, fix="run `backfill install`")
        cleanup = claude_info["cleanup_period_days"]
        check(
            "claude: keeps its own transcripts long", isinstance(cleanup, int) and cleanup >= 365,
            f"cleanupPeriodDays = {cleanup}; copies in .claude-logs are unaffected", warn=True,
            fix="optional: `backfill install --retain-days 3650`",
        )
    else:
        checks.append({"name": "claude", "status": "skip", "detail": "Claude Code not found on this machine", "fix": ""})

    codex_homes = [h for h in info["codex"]["homes"] if h["exists"]]
    if codex_homes or info["agent_commands"]["codex"]:
        for home in codex_homes:
            label = f"codex ({Path(home['home']).name}): "
            check(label + "notify hook", home["notify"] == "backfill", home["notify"], fix="run `backfill install`")
            check(label + "lifecycle hooks", bool(home["hooks_registered"]), ", ".join(home["hooks_registered"]) or "none", warn=True, fix="run `backfill install`; then review with /hooks in Codex")
            if home["error"]:
                check(label + "config readable", False, home["error"])
    else:
        checks.append({"name": "codex", "status": "skip", "detail": "Codex not found on this machine", "fix": ""})

    if root is not None:
        report = project_report(root, ctx)
        if report["config"]:
            check("project config valid", not report["config_problems"], "; ".join(report["config_problems"]) or report["config"], fix="edit .agents/backfill.toml")
        for agent, item in report["agents"].items():
            if item["skipped"] and "not enabled" not in item["skipped"]:
                checks.append({"name": f"project: {agent}", "status": "skip", "detail": f"not logged here: {item['skipped']}", "fix": ""})
            elif item.get("sessions_behind_agent_copy"):
                check(f"project: {agent} copies current", False, f"{len(item['sessions_behind_agent_copy'])} session(s) behind", warn=True, fix="run `backfill sync`")
    if root is not None:
        from backfill import guard

        for item in guard.diagnose(root, ctx, load_config(ctx, root)):
            check(item["name"], item["ok"], item["detail"], warn=True, fix=item["fix"])
        from backfill import loggers

        older = [f for f in loggers.scan(root, ctx) if f["kind"] != "legacy-folder-active"]
        check("project: no older logger in the way", not older, "; ".join(f"{f['kind']} {f['path']}" for f in older), warn=True, fix="run `backfill loggers` (then `--fix`)")
        checks += [{"name": f"covers: {name}", "status": "info", "detail": detail, "fix": hint} for name, detail, hint in coverage(ctx, root)]
    return {"ok": all(c["status"] != "fail" for c in checks), "checks": checks}


def coverage(ctx: Context, root: Path) -> list[tuple[str, str, str]]:
    """(what, how it is handled, how to change it) for the things an agent produces, per the project's effective config."""
    config = load_config(ctx, root)
    capture = config["capture"]
    scratch = capture["scratchpad"]
    rows = [
        ("transcripts", {"raw": "kept byte for byte", "redacted": "kept, secrets removed", "off": "NOT kept"}[capture["transcripts"]], "capture.transcripts"),
        ("readable history", f"kept (output of {', '.join(capture['exclude_tools'])} left out)" if capture["exclude_tools"] else "kept, every tool call included", "capture.exclude_tools, capture.session_max_mb"),
        ("event journal", "kept" if capture["journal_events"] else "NOT kept", "capture.journal_events"),
        ("edit backups, todos, subagents (Claude)", "copied" if capture["copy_artifacts"] else "NOT copied", "capture.copy_artifacts"),
        ("scratchpad files (Claude) and generated images (Codex)", {"off": "NOT recorded", "manifest": "listed with sizes and hashes", "copy": "listed and copied"}[scratch], "capture.scratchpad"),
        ("layout", f"{config['logs']['layout']} ({'YYYY-MM folders' if config['logs']['layout'] == 'monthly' else 'one folder'})", "logs.layout"),
        ("Codex hook coverage", f"profile {capture['codex_profile']} (set at install time)", "backfill install --codex-profile"),
        ("not captured at all", "agent databases (Codex *.sqlite), memories, pasted images", "see `backfill clean` for their size"),
    ]
    return rows


# --- plain-text rendering --------------------------------------------------------------------------------------

MARK = {"ok": "ok  ", "warn": "warn", "fail": "FAIL", "skip": "skip", "info": "info"}


def render_doctor(report: dict[str, Any]) -> str:
    """Format a doctor report as text: one ``[ok]``, ``[warn]``, ``[FAIL]`` or ``[info]`` line per check, each with its fix hint, and a
    summary line.
    """
    lines = []
    for item in report["checks"]:
        lines.append(f"[{MARK[item['status']]}] {item['name']}: {item['detail']}")
        if item["fix"]:
            lines.append(f"       {'setting' if item['status'] == 'info' else '->'}: {item['fix']}" if item["status"] == "info" else f"       -> {item['fix']}")
    failed = sum(1 for c in report["checks"] if c["status"] == "fail")
    warned = sum(1 for c in report["checks"] if c["status"] == "warn")
    lines.append("")
    lines.append("Everything needed for logging is in place." if report["ok"] and not warned else (
        f"{failed} failing, {warned} warning(s)." if failed or warned else "ok"))
    return "\n".join(lines)


def render_status(report: dict[str, Any]) -> str:
    """Format a status report as text for the terminal."""
    from backfill.util import human_bytes

    inst = report["installation"]
    lines = [f"backfill {inst['version']}   runtime: {inst['runtime_version'] or 'NOT INSTALLED'}   data: {inst['shared_root']}"]
    claude_info, codex_info = inst["claude"], inst["codex"]
    lines.append(
        f"  Claude Code: {'hooks ' + str(len(claude_info['hooks_registered'])) + '/8' if claude_info['hooks_registered'] else 'not hooked'}"
        f"{'' if claude_info['home_exists'] else ' (not found)'}"
    )
    for home in codex_info["homes"]:
        if home["exists"]:
            lines.append(f"  Codex ({home['home']}): notify={home['notify']}, lifecycle hooks={len(home['hooks_registered'])}")
    if not any(h["exists"] for h in codex_info["homes"]):
        lines.append("  Codex: not found")
    projects = [report["project"]] if "project" in report else []
    projects += report.get("projects", [])
    for project in projects:
        lines += ["", f"Project {project['root']}", f"  config: {project['config'] or 'none (defaults; run `backfill init`)'}"]
        for problem in project["config_problems"]:
            lines.append(f"  config problem: {problem}")
        plan = project.get("digest_schedule")
        if plan:
            lines.append(f"  knowledge digest: every {plan['every']}, last run {plan.get('last_run', 'never')}: {plan.get('result', '-')}")
        for agent, item in project["agents"].items():
            if item["skipped"]:
                lines.append(f"  {agent}: not logged ({item['skipped']})")
                continue
            if not item["exists"]:
                extra = f", {item['available_to_backfill']} earlier session(s) can be imported (`backfill sync`)" if item["available_to_backfill"] else ""
                extra += f", older logs in {', '.join(item['legacy_dirs'])} (`backfill sync` imports them)" if item.get("legacy_dirs") else ""
                lines.append(f"  {agent}: no logs yet{extra}")
                continue
            behind = f", {len(item['sessions_behind_agent_copy'])} behind" if item["sessions_behind_agent_copy"] else ""
            waiting = f", {item['available_to_backfill']} waiting for `backfill sync`" if item["available_to_backfill"] else ""
            waiting += f", older logs in {', '.join(item['legacy_dirs'])} (`backfill sync` imports them)" if item.get("legacy_dirs") else ""
            lines.append(
                f"  {agent}: {item['sessions']} sessions, {item['turns']} turns, {human_bytes(item['size_bytes'])}, "
                f"last {str(item['last_activity'] or '-')[:16].replace('T', ' ')}{behind}{waiting}"
            )
    shown = report.get("nudges") or []
    if shown:
        lines += ["", "Capture reminders"] + [f"  {Path(n['root']).name}: {n['message']} [{n['agent']} {n['session'][:8]}]" for n in shown]
    if inst["errors_log"]:
        lines += ["", f"Hook errors were recorded: {inst['errors_log']}"]
    return "\n".join(lines)

