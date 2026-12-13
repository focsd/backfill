# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill status --map``: how everything is connected, machine first, then the project.

Every row is ``{"label", "value", "state"}`` with state ``ok`` (connected as intended), ``warn`` (something is off, ``doctor`` says what to run)
or ``info`` (a fact, nothing to fix). Rows are read from the same places ``doctor`` uses, so the two cannot disagree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from backfill import __version__, digest, guard, letters, loggers, managed, memory, nudge, runtime, storage
from backfill.agents import claude, codex
from backfill.config import load_config
from backfill.layout import Layout
from backfill.minereview import decisions_path, load_decisions
from backfill.util import Context, folder_size, human_bytes, read_json


def row(label: str, value: str, state: str = "info") -> dict[str, str]:
    """One row of the map: a label, its value and a state (``ok``, ``warn``, ``info``)."""
    return {"label": label, "value": value, "state": state}


def count_lines(path: Path) -> int:
    """The number of lines of a text file; 0 when it cannot be read."""
    try:
        return sum(1 for _ in path.open(encoding="utf-8", errors="replace"))
    except OSError:
        return 0


def guarded(blocks: list[Any], *args: Any) -> list[dict[str, str]]:
    """Run each block; one that fails becomes a warning row instead of taking the whole map down."""
    rows: list[dict[str, str]] = []
    for block in blocks:
        try:
            rows += block(*args)
        except Exception as exc:  # noqa: BLE001 - this view exists for when things are broken
            rows.append(row(block.__name__.replace("_", " "), f"could not be read: {type(exc).__name__}: {exc}", "warn"))
    return rows


def hooks(ctx: Context) -> list[dict[str, str]]:
    """Rows for the agents' hooks: how many Claude Code hooks are registered, the Codex notify chain and lifecycle hooks, and the
    launcher they call.
    """
    rows: list[dict[str, str]] = []
    claude_info = claude.installation(ctx)
    hooked = len(claude_info["hooks_registered"])
    rows.append(row("Claude Code hooks", f"{claude_info['home']}/settings.json: {hooked} events -> {ctx.launcher}" if hooked else f"{claude_info['home']}: not hooked",
                    "ok" if claude_info["all_hooks_registered"] and ctx.launcher.is_file() else "warn"))
    for home in codex.installation(ctx)["homes"]:
        if not home["exists"]:
            continue
        chain = ""
        try:
            command, _ = codex.parse_notify((Path(home["home"]) / "config.toml").read_text(encoding="utf-8"))
            links = codex.chain_links(command) if command else []
            chain = "".join(f" -> then {' '.join(link)[:60]}" for link in links[1:])
        except (OSError, ValueError):
            pass
        rows.append(row("Codex hooks", f"{home['home']}: notify={home['notify']}{chain}, {len(home['hooks_registered'])} lifecycle hooks -> {ctx.launcher}",
                        "ok" if home["notify"] in ("backfill", "chained-after-existing") or "backfill" in str(home["notify"]) else "warn"))
    return rows


def runtime_copy(ctx: Context) -> list[dict[str, str]]:
    """Rows for the copy of the package the hooks run: not installed, equal to this version file by file, or the files that differ."""
    rows: list[dict[str, str]] = []
    copy = ctx.runtime_dir / "backfill"
    differs = runtime.package_differences(Path(__file__).resolve().parent, copy) if copy.is_dir() else ["not installed"]
    rows.append(row("hooks run this code", f"{copy} (this is {__version__})" + ("" if not differs else f", {len(differs)} file(s) differ: `backfill install`"), "ok" if not differs else "warn"))
    return rows


def data_root(ctx: Context) -> list[dict[str, str]]:
    """Rows for backfill's data folder: global memory, the mining index, review decisions, capture reminders, digest schedules, backups
    and the hook error log.
    """
    rows: list[dict[str, str]] = []
    glob = memory.global_dir(ctx)
    global_files = [p for p in glob.glob("*.md")] if glob.is_dir() else []
    rows.append(row("global memory", f"{glob}: {len(global_files)} file(s), mirrored into each project by `sync`", "info"))
    index = ctx.shared_root / "mine-index.sqlite"
    rows.append(row("mining index", f"{index} ({human_bytes(index.stat().st_size)})" if index.is_file() else "not built yet (`backfill mine --rank`)", "info"))
    rows.append(row("review decisions", f"{len(load_decisions(ctx))} in {decisions_path(ctx)}", "info"))
    pending = nudge.pending(ctx, None)
    rows.append(row("capture reminders", f"{len(pending)} waiting" if pending else "none", "info"))
    schedules = read_json(ctx.shared_root / digest.SCHEDULE_FILE)
    rows.append(row("digest schedules", f"{len(schedules)} project(s)" if schedules else "none installed", "info"))
    backups = ctx.shared_root / "backups"
    rows.append(row("backups of edited files", f"{len(list(backups.iterdir()))} in {backups}" if backups.is_dir() else "none", "info"))
    errors = ctx.errors_log
    lines = count_lines(errors) if errors.exists() else 0
    rows.append(row("hook errors", f"{lines} line(s) in {errors}" if lines else "none", "warn" if lines else "ok"))
    return rows


def housekeeper(ctx: Context) -> list[dict[str, str]]:
    """A row for the local housekeeper setting (off, or provider, URL and model)."""
    rows: list[dict[str, str]] = []
    keeper = load_config(ctx, None)["housekeeper"]
    rows.append(row("local housekeeper", f"{keeper['provider']} {keeper['url']} model {keeper['model'] or '-'}" if keeper["enabled"] else "off (`repair --ask` needs [housekeeper] enabled)", "info"))
    return rows


def machine(ctx: Context) -> list[dict[str, str]]:
    """All rows about this machine (hooks, runtime copy, data folder, housekeeper); a block that fails becomes a warning row."""
    return guarded([hooks, runtime_copy, data_root, housekeeper], ctx)


def ignored(root: Path, folder: Path) -> bool:
    """Whether git ignores what is *inside* ``folder`` (a folder that ignores itself with its own ``.gitignore`` is not an ignored path)."""
    probe = folder / ".backfill-ignore-probe"
    return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", str(probe)], capture_output=True).returncode == 0


def project(ctx: Context, root: Path) -> list[dict[str, str]]:
    """All rows about one project: config, agents logged, log folders and sessions, memory and the Claude redirect, the ``AGENTS.md``
    block, log protection, letters, digest inbox and schedule, capture reminder, older loggers and the storage line.
    """
    config = load_config(ctx, root)
    rows = [row("config", config["_project_config"] or "none: defaults (`backfill init`)", "ok" if config["_project_config"] else "info"),
            row("agents logged", ", ".join(config["agents"]) if config["enabled"] else "logging is off", "ok" if config["enabled"] else "warn")]
    for agent in config["agents"]:
        layout = Layout(root, agent, config)
        sessions = len(list(layout.state.glob("*.json"))) if layout.state.is_dir() else 0
        rows.append(row(f"{agent} logs", f"{layout.log_dir}: {sessions} session(s)" + ("" if not layout.log_dir.is_dir() or ignored(root, layout.log_dir) else ", NOT ignored by git"),
                        "ok" if layout.log_dir.is_dir() and ignored(root, layout.log_dir) else "info"))
    store = memory.store_dir(root, config)
    files = [p for p in store.glob("*.md") if p.name not in ("MEMORY.md", "README.md")] if store.is_dir() else []
    mirrored = [p for p in (store / "global").glob("*.md")] if (store / "global").is_dir() else []
    rows.append(row("project memory", f"{store}: {len(files)} file(s)" + ("" if not store.is_dir() or ignored(root, store) else ", NOT ignored by git"), "ok" if store.is_dir() else "warn"))
    try:
        settings = claude.load_settings(root / ".claude" / "settings.local.json")
    except (OSError, ValueError):
        settings = {}
    target = settings.get(memory.SETTING)
    rows.append(row("Claude reads memory from", target or "its own folder under ~/.claude (not redirected: `backfill sync`)", "ok" if target == str(store.resolve()) else "warn"))
    instructions = next((p for p in root.iterdir() if p.name.lower() == "agents.md"), None) if root.is_dir() else None
    has_block = bool(instructions and memory.START in instructions.read_text(encoding="utf-8", errors="replace"))
    rows.append(row("Codex reads memory via", f"{instructions.name} managed block" if has_block and instructions else "no managed block in AGENTS.md (`backfill sync`)", "ok" if has_block else "warn"))
    rows.append(row("global memory mirrored", f"{len(mirrored)} file(s) in {store / 'global'}" if mirrored else "nothing mirrored", "info"))
    for item in guard.diagnose(root, ctx, config):
        if item["name"].startswith("memory: log folders"):
            rows.append(row("log folders protected", item["detail"] if item["ok"] else "deny rules missing (`backfill sync`)", "ok" if item["ok"] else "warn"))
    for agent, folder in letters.FOLDERS.items():
        path = root / folder
        count = len([p for p in path.glob("*.md") if p.name != "README.md"]) if path.is_dir() else 0
        old = root / letters.LEGACY_FOLDERS[agent]
        rows.append(row(f"{agent} letters", f"{folder}/: {count} letter(s)" if path.is_dir() else "no folder (`backfill init --knowledge`)" + (f"; OLD {old.name}/ still here (`backfill letters migrate`)" if old.is_dir() else ""),
                        "warn" if old.is_dir() else "info"))
    inbox = next((root / p for p in managed.INBOXES if (root / p).is_dir()), None)
    if inbox:
        digests = sorted(p.name for p in inbox.glob("*.md") if p.name != "README.md")
        rows.append(row("knowledge inbox", f"{inbox.relative_to(root)}/: {len(digests)} digest(s)" + (f", latest {digests[-1]}" if digests else ""), "info"))
    plan = digest.status(ctx, root)
    rows.append(row("digest schedule", f"every {plan['every']}, last run {plan.get('last_run', 'never')}" if plan else "not scheduled", "info"))
    rows.append(row("capture reminder", f"after {config['nudge']['turns']} turns or {config['nudge']['tool_calls']} tool calls" if config["nudge"]["enabled"] else "off ([nudge] enabled)", "info"))
    older = [f for f in loggers.scan(root, ctx) if f["kind"] != "legacy-folder-active"]
    noted = (root / loggers.NOTE).is_file()
    rows.append(row("older loggers", "; ".join(f"{f['kind']} {f['path']}" for f in older) + " (`backfill loggers --fix` turns them off)" if older
                    else "none in the way" + (f" (turned off earlier, see {loggers.NOTE})" if noted else ""), "warn" if older else "ok"))
    size = sum(folder_size(Layout(root, a, config).log_dir) for a in config["agents"]) if config["enabled"] else 0
    rows.append(row("log size", human_bytes(size), "info"))
    return rows


def build(ctx: Context, root: Path | None, scanned: list[tuple[Path, str, str]] | None = None) -> dict[str, Any]:
    """The map as a dict: the ``machine`` rows and, for a project, its root, rows and storage figures (an error note when they cannot
    be measured). ``scanned`` is the Codex rollouts scanned once, so many projects can share one scan.
    """
    out: dict[str, Any] = {"machine": machine(ctx)}
    if root is not None:
        out["project"] = {"root": str(root), "rows": project(ctx, root)}
        try:
            out["project"]["storage"] = storage.footprint(ctx, root, load_config(ctx, root), scanned)
        except Exception as exc:  # noqa: BLE001 - the rest of the map is still worth showing
            out["project"]["storage"] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


def build_many(ctx: Context, roots: list[Path]) -> dict[str, Any]:
    """The machine once and the project map of every root (the Codex rollouts are scanned once for all of them)."""
    scanned = codex.scan_rollouts(ctx)
    projects = []
    for root in roots:
        item = build(ctx, root, scanned)
        projects.append(item["project"])
    return {"machine": machine(ctx), "projects": projects}


MARK = {"ok": "[ok]  ", "warn": "[warn]", "info": "      "}


def render(report: dict[str, Any]) -> str:
    """Format a map as text: the machine rows, the project rows, the storage section and a closing line saying how many rows need a look."""
    lines = ["This machine"]
    lines += [f"  {MARK[r['state']]} {r['label']}: {r['value']}" for r in report["machine"]]
    if "project" in report:
        lines += ["", f"Project {report['project']['root']}"]
        lines += [f"  {MARK[r['state']]} {r['label']}: {r['value']}" for r in report["project"]["rows"]]
    data = report.get("project", {}).get("storage")
    if data and "error" in data:
        lines += ["", f"Storage could not be measured: {data['error']}"]
    elif data:
        lines += ["", *storage.render(data)]
    warns = sum(r["state"] == "warn" for r in report["machine"] + report.get("project", {}).get("rows", []))
    lines += ["", f"{warns} item(s) to look at (`backfill doctor` explains each)" if warns else "everything is connected as intended"]
    return "\n".join(lines)


def normalised(project: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """label -> (state, value) with the repository's own path replaced, so repositories can be compared row by row."""
    root = project["root"]
    return {r["label"]: (r["state"], r["value"].replace(root, "<repo>")) for r in project["rows"]}


def storage_line(project: dict[str, Any]) -> str:
    """One line for a project's storage: the total and its split between the Claude home, the Codex home and the repository; ``storage:
    not measured`` when it is missing or failed.
    """
    data = project.get("storage")
    if not data or "error" in data:
        return "storage: not measured"
    totals = data["totals"]
    return f"storage: {human_bytes(totals['all'])} (Claude home {human_bytes(totals['claude'])}, Codex home {human_bytes(totals['codex'])}, repository {human_bytes(totals['repo'])})"


def render_many(report: dict[str, Any]) -> str:
    """The machine once, the map most repositories share once (the baseline), then per repository only the rows that differ from it."""
    projects = report["projects"]
    maps = [normalised(p) for p in projects]
    baseline: dict[str, tuple[str, str]] = {}
    labels = list(dict.fromkeys(label for m in maps for label in m))
    for label in labels:
        counts: dict[tuple[str, str], int] = {}
        for m in maps:
            if label in m:
                counts[m[label]] = counts.get(m[label], 0) + 1
        baseline[label] = max(counts, key=lambda k: counts[k])
    lines = ["This machine"] + [f"  {MARK[r['state']]} {r['label']}: {r['value']}" for r in report["machine"]]
    lines += ["", f"The usual project map ({len(projects)} repositories; a row is only repeated below when a repository differs)"]
    lines += [f"  {MARK[baseline[label][0]]} {label}: {baseline[label][1]}" for label in labels]
    lines.append("")
    for number, (project, rows) in enumerate(zip(projects, maps, strict=True), 1):
        different = [(label, rows[label]) for label in labels if label in rows and rows[label] != baseline[label]]
        missing = [label for label in labels if label not in rows]
        flag = "  <- something to look at" if any(state == "warn" for _, (state, _) in different) else ""
        lines.append(f"[{number}/{len(projects)}] {Path(project['root']).name}{flag}")
        lines.append(f"      {storage_line(project)}")
        lines += [f"  {MARK[state]} {label}: {value}" for label, (state, value) in different]
        lines += [f"        {label}: (not present here)" for label in missing]
        if not different and not missing:
            lines.append("        same as the usual map")
    warned = sum(any(r["state"] == "warn" for r in p["rows"]) for p in projects)
    lines += ["", f"{len(projects)} repositories; {warned} with something to look at; machine: " + ("all connected" if all(r["state"] != "warn" for r in report["machine"]) else "something to look at")]
    return "\n".join(lines)
