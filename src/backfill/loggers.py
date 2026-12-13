# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill loggers``: find older logger setups inside a project and, with ``--fix``, turn them off.

Seen in practice, and handled here:

* ``codex-project-notify``: ``.codex/config.toml`` has its own ``notify`` that runs an older logger. Whether a project ``notify`` replaces the
  global one is not documented, so the finding says "may". The logger link is taken out of the chain; a wrapper around it stays.
  (``codex-project-notify-other`` is a ``notify`` that is not a logger: it is kept and chained behind backfill.)
* ``claude-project-hook``: ``.claude/settings*.json`` runs an older logger next to backfill's own hooks, writing a second copy of every
  session. The hook is removed; other hooks and settings stay.
* ``command-logger``: a script such as ``scripts/codex_log_command.py`` that appends every wrapped command to ``_codex_logs/`` (or backfill's
  own ``.codex-logs/``) whichever agent runs it. The script is kept (the repository's wrapper still calls it) but returns at once.
* ``legacy-folder-active``: ``_codex_logs`` / ``_claude_logs`` changed in the last week, i.e. something still writes there. Information only.

What ``--fix`` does, in this order, and stops at the first step that fails:

1. the older logs are copied into backfill's own log folder (the ordinary legacy import: redacted, nothing in the old folder is changed);
2. the setup that is about to change (config, settings, scripts the hooks and notify run) is copied to
   ``<shared_root>/backups/legacy-loggers/<repo>-<time>/`` with a manifest;
3. the loggers are turned off;
4. a note is appended to ``<repo>/.agents/legacy-loggers.md``: what was found, what was done, where the data and the backup are, how to restore.

Nothing is deleted: the old scripts and log folders stay where they are. Repeating a fix changes nothing.

``--archive PATH...`` is for retiring the old logger's scripts for good: each file or folder is copied to
``<backup>/archive/<path>``, verified byte for byte (sha256), and only then removed from the working tree; the manifest lists every file
with its hash and the note says how to put them back. Git history still has tracked files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from backfill import core, legacy
from backfill.agents import codex
from backfill.util import Context, read_json, write_text_atomic

OLD_HOOK = re.compile(r"(?i)(?:claude|codex)[_-]?(?:repo[_-]?)?log|save[-_]transcript|_claude_logs|_codex_logs|claude[_-]logger|codex[_-]repo[_-]logger")
COMMAND_LOGGER = re.compile(r"(?i)codex[_-]log[_-]command\.py")
GUARD_ANCHOR = "    if len(argv) < 2:\n        return 0\n"
OFF_MARK = "# turned off by `backfill loggers --fix`"
OFF_BLOCK = (
    f"    {OFF_MARK}: backfill records the commands of both agents in its own log folders\n"
    "    # (see .agents/legacy-loggers.md). Delete this block to switch the logger back on.\n"
    "    return 0\n"
)
OLD_FOLDERS = ("_codex_logs", "_claude_logs")
ACTIVE_DAYS = 7
CLAUDE_SETTINGS = (".claude/settings.json", ".claude/settings.local.json")
NOTE = ".agents/legacy-loggers.md"
BACKUP_FOLDER = "legacy-loggers"


def finding(kind: str, path: Path, root: Path, detail: str, fix: str | None, hint: str = "", files: list[Path] | None = None) -> dict[str, Any]:
    """One finding of the scan: its ``kind``, the file it concerns (relative to the project), what was found, the fix (or ``None`` when
    it is information only), a hint, and every file the fix touches.
    """
    relative = path.relative_to(root).as_posix()
    return {"kind": kind, "path": relative, "detail": detail, "fix": fix, "hint": hint,
            "files": sorted({relative, *(f.relative_to(root).as_posix() for f in files or [])})}


def referenced_files(root: Path, command: str) -> list[Path]:
    """Files inside ``root`` that a hook or notify command line names (``$CLAUDE_PROJECT_DIR/tools/x.py``, ``scripts/y.sh`` ...)."""
    found = []
    for token in re.split(r"[\s\"']+", command.replace("$CLAUDE_PROJECT_DIR", ".").replace("${CLAUDE_PROJECT_DIR}", ".")):
        if token and not token.startswith("-"):
            candidate = root / token if not os.path.isabs(token) else Path(token)
            try:
                if candidate.is_file():
                    found.append(root / candidate.resolve().relative_to(root.resolve()))  # in the repository (ValueError otherwise), spelled as root is
            except (OSError, ValueError):
                continue
    return found


def own_text(link: list[str]) -> str:
    """A notify link without the command nested behind ``--previous-notify`` (that one is judged as a link of its own)."""
    return " ".join(link[: link.index("--previous-notify")] if "--previous-notify" in link else link)


def is_logger_link(link: list[str]) -> bool:
    """Whether one link of a notify chain is an older logger: not backfill's own, and either named like a logger or recognised as a
    legacy notify script.
    """
    return not codex.is_backfill_notify(link) and (bool(OLD_HOOK.search(own_text(link))) or codex.is_legacy_notify(link))


def hook_commands(settings: dict[str, Any]) -> list[tuple[str, str]]:
    """The ``(event, command)`` pairs of every hook handler in a Claude settings dict; tolerant of malformed settings."""
    out = []
    hooks = settings.get("hooks")
    for event, groups in (hooks.items() if isinstance(hooks, dict) else []):
        for group in groups if isinstance(groups, list) else []:
            for handler in (group.get("hooks") if isinstance(group, dict) else None) or []:
                if isinstance(handler, dict) and isinstance(handler.get("command"), str):
                    out.append((event, handler["command"]))
    return out


def read_text(path: Path) -> tuple[str, str]:
    """The file's text with ``\\n`` line ends, and the line ending it really uses (a CRLF file must stay CRLF)."""
    raw = path.read_bytes().decode("utf-8")
    return raw.replace("\r\n", "\n"), "\r\n" if "\r\n" in raw else "\n"


def write_text(path: Path, text: str, eol: str) -> None:
    """Write ``text`` atomically with the file's own line ending ``eol`` (``\n`` or ``\r\n``)."""
    write_text_atomic(path, text.replace("\n", eol) if eol != "\n" else text)


def scan(root: Path, ctx: Context) -> list[dict[str, Any]]:
    """Find older logger setups in a project: a project ``notify`` that runs one, older logger hooks in ``.claude/settings*.json``,
    repository command loggers and older log folders that are still being written. Read-only.
    """
    found: list[dict[str, Any]] = []
    config = root / ".codex" / "config.toml"
    if config.is_file():
        try:
            existing, _ = codex.parse_notify(read_text(config)[0])
        except (OSError, ValueError):
            existing = None
        links = codex.chain_links(existing) if existing else []
        loggers_in_chain = [link for link in links if is_logger_link(link)]
        shown = "notify = " + " ".join(existing or [])[:110]
        if loggers_in_chain:
            files = [f for link in loggers_in_chain for f in referenced_files(root, own_text(link))]
            found.append(finding("codex-project-notify", config, root, shown, "off",
                                 "runs an older logger on every Codex turn; `--fix` takes it out (a project notify may also replace backfill's global one; not documented)", files))
        elif links and not any(codex.is_backfill_notify(link) for link in links):
            found.append(finding("codex-project-notify-other", config, root, shown, "chain",
                                 "not a logger, but it may replace backfill's global notify here; `--fix` keeps it and chains it behind backfill"))
    for relative in CLAUDE_SETTINGS:
        path = root / relative
        if not path.is_file():
            continue
        try:
            old = sorted({command for _, command in hook_commands(read_json(path)) if OLD_HOOK.search(command)})
        except (OSError, ValueError):
            continue
        if old:
            files = [f for command in old for f in referenced_files(root, command)]
            found.append(finding("claude-project-hook", path, root, f"{len(old)} older logger hook command(s): " + "; ".join(c[:70] for c in old[:2]), "off",
                                 "runs next to backfill's hooks and writes a second copy of every session; `--fix` removes the hook", files))
    for base in ("scripts", "tools"):
        for path in sorted((root / base).glob("**/*.py")) if (root / base).is_dir() else []:
            if len(path.relative_to(root).parts) > 4 or not COMMAND_LOGGER.fullmatch(path.name):
                continue
            try:
                text = read_text(path)[0]
            except (OSError, ValueError):  # unreadable or not UTF-8: not something to patch, and never a reason for doctor to fail
                continue
            if ("_codex_logs" in text or ".codex-logs" in text) and OFF_MARK not in text:
                fixable = GUARD_ANCHOR in text
                found.append(finding("command-logger", path, root, "appends every wrapped command to the Codex log folder whichever agent runs it",
                                     "off" if fixable else None,
                                     "`--fix` makes it return at once" if fixable else "layout not recognised: add an early return by hand"))
    now = time.time()
    for name in OLD_FOLDERS:
        folder = root / name
        if folder.is_dir():
            newest = max((entry.stat().st_mtime for entry in os.scandir(folder)), default=0.0)
            if now - newest < ACTIVE_DAYS * 86400:
                days = int((now - newest) // 86400)
                found.append(finding("legacy-folder-active", folder, root, f"changed {'today' if days == 0 else f'{days} day(s) ago'}", None,
                                     "something still writes here; see the other findings"))
    return found


def python_for(ctx: Context) -> str:
    """The Python that backfill's own hooks use (from the Codex notify entry), else the running interpreter; used when a fix has to
    write a notify command.
    """
    try:
        command, _ = codex.parse_notify((ctx.codex_home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        command = None
    return command[0] if command and codex.is_backfill_notify(command) else sys.executable


def with_off_block(text: str) -> str:
    """``text`` with the unconditional return placed right after the early return every known variant starts ``main`` with."""
    head, anchor, rest = text.partition(GUARD_ANCHOR)
    return head + anchor + "\n" + OFF_BLOCK + ("" if rest.startswith("\n") else "\n") + rest


def notify_without_loggers(content: str, ctx: Context) -> tuple[str, str]:
    """``config.toml`` text without the logger links of ``notify``, and a status word.

    Other commands of the chain (a wrapper such as Codex's own Computer Use) stay, behind backfill. When nothing else is left the whole
    ``notify`` line goes: the global backfill notify then applies, and a tracked config carries no machine-specific path.
    """
    existing, match = codex.parse_notify(content)
    if existing is None or match is None:
        return content, "no notify"
    kept = [codex.with_previous(link, None) for link in codex.chain_links(existing) if not codex.is_backfill_notify(link) and not is_logger_link(link)]
    if kept:
        desired = codex.notify_command(ctx, python_for(ctx), codex.rebuild_chain(kept))
        return content[: match.start()] + f"notify = {json.dumps(desired)}" + content[match.end():], "logger removed, other commands kept behind backfill"
    before, after = content[: match.start()], content[match.end():].lstrip("\n") if not content[: match.start()].strip() else content[match.end():]
    return before + after, "logger removed, notify line dropped (the global backfill notify applies)"


def drop_old_hooks(settings: dict[str, Any]) -> int:
    """Remove hook handlers that run an older logger; other handlers, empty groups and empty events are tidied. Returns the count."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    removed = 0
    for event in list(hooks):
        groups = hooks[event] if isinstance(hooks[event], list) else []
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if isinstance(handlers, list):
                keep = [h for h in handlers if not (isinstance(h, dict) and OLD_HOOK.search(str(h.get("command", ""))))]
                removed += len(handlers) - len(keep)
                group["hooks"] = keep
        hooks[event] = [g for g in groups if not (isinstance(g, dict) and g.get("hooks") == [])]
        if not hooks[event]:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return removed


def import_data(root: Path, ctx: Context) -> dict[str, Any]:
    """Step 1: copy the older loggers' logs into backfill's folders (the ordinary legacy import) and say what stays behind."""
    imported = legacy.migrate(root, ctx)
    leftovers: dict[str, list[str]] = {}
    for agent in legacy.LEGACY_DIRS:
        for folder in legacy.legacy_dirs(root, agent):
            names = sorted(e.name for e in folder.iterdir() if not (legacy.DATED.match(e.name) or legacy.UNDATED.match(e.name) or e.name == "transcripts"))
            if names:
                leftovers[folder.relative_to(root).as_posix()] = names
    return {"journals_copied": sum(int(i.get("journals_copied") or 0) for i in imported if not i.get("skipped")),
            "sessions": sum(len(i.get("sessions") or []) for i in imported if not i.get("skipped")),
            "folders": [s for i in imported for s in i.get("sources", [])], "left_in_place": leftovers,
            "skipped": [i["skipped"] for i in imported if i.get("skipped")]}


def backup_folder(root: Path, ctx: Context, stamp: str) -> Path:
    """The folder for one fix's backup, ``<data>/backups/legacy-loggers/<project>-<stamp>``, made unique when two runs share a second."""
    base = ctx.shared_root / "backups" / BACKUP_FOLDER
    target, count = base / f"{root.name}-{stamp}", 1
    while target.exists():  # two runs in the same second must not share a folder
        count += 1
        target = base / f"{root.name}-{stamp}-{count}"
    return target


def back_up(root: Path, ctx: Context, findings: list[dict[str, Any]], stamp: str) -> Path:
    """Step 2: copy every file that is about to change, or that a removed hook or notify ran, with its relative path, plus a manifest."""
    target = backup_folder(root, ctx, stamp)
    names = sorted({name for f in findings if f["fix"] for name in f["files"]})
    for name in names:
        source = root / name
        if source.is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)
    write_text_atomic(target / "manifest.json", json.dumps({"root": str(root), "time": stamp, "files": names,
                                                          "findings": [{k: f[k] for k in ("kind", "path", "detail")} for f in findings if f["fix"]]}, indent=2) + "\n")
    return target


def turn_off(root: Path, ctx: Context, item: dict[str, Any]) -> str:
    """Step 3, one finding."""
    path = root / item["path"]
    if item["fix"] == "off" and item["kind"] == "codex-project-notify":
        text, eol = read_text(path)
        updated, status = notify_without_loggers(text, ctx)
        write_text(path, updated, eol)
        return status
    if item["fix"] == "chain":
        text, eol = read_text(path)
        updated, status, _ = codex.merge_notify(text, ctx, python_for(ctx))
        if updated != text:
            write_text(path, updated, eol)
        return status
    if item["kind"] == "claude-project-hook":
        _, eol = read_text(path)
        settings = read_json(path)
        removed = drop_old_hooks(settings)
        write_text(path, json.dumps(settings, ensure_ascii=False, indent=2, default=str) + "\n", eol)
        return f"removed {removed} hook command(s)"
    text, eol = read_text(path)
    write_text(path, with_off_block(text), eol)
    return "returns at once now"


def write_note(root: Path, results: list[dict[str, Any]], data: dict[str, Any], backup: Path, stamp: str) -> Path:
    """Step 4: append what was found and done to the project's own note (created when missing)."""
    note = root / NOTE
    rows = "\n".join(f"- `{r['path']}` ({r['kind']}): {r['detail']} -> **{r['result']}**" for r in results)
    copied = (f"{data['journals_copied']} journal file(s) and {data['sessions']} session(s) from {', '.join(f'`{f}`' for f in data['folders'])} were copied into backfill's log folders (redacted)."
              if data["folders"] else "There were no older log folders to copy.")
    left = "".join(f"\n  - `{folder}`: {', '.join(names[:8])}{' ...' if len(names) > 8 else ''}" for folder, names in data["left_in_place"].items())
    restore = "\n".join(f"  cp \"{backup / name}\" \"{root / name}\"" for name in sorted({n for r in results for n in r["files"]}) if (backup / name).is_file())
    text = (f"\n## {datetime.strptime(stamp, '%Y%m%d-%H%M%S').strftime('%Y-%m-%d %H:%M')}: older loggers turned off by backfill\n\n"
            f"Backfill (`backfill loggers --fix`) found older logging setups in this repository and turned them off, because backfill already saves the sessions of "
            f"both agents (`.claude-logs/`, `.codex-logs/`).\n\n{rows}\n\n"
            f"**Their logs:** {copied}" + (f" Left where they are, because they are not logger data:{left}" if left else "") + "\n\n"
            f"**Their setup (backup):** `{backup}` (`manifest.json` lists the files). Git history also has every tracked file.\n\n"
            f"**Nothing was deleted:** the old scripts and log folders are still here; they just no longer run or grow. To switch one back on, copy it back:\n\n```\n{restore}\n```\n")
    existing = note.read_text(encoding="utf-8") if note.exists() else "# Older loggers in this repository\n\nWritten by `backfill loggers --fix`; newest entry last.\n"
    write_text_atomic(note, existing.rstrip("\n") + "\n" + text)
    return note


def fix(root: Path, ctx: Context, *, dry_run: bool = False) -> dict[str, Any]:
    """Turn the older loggers of ``root`` off (see the module text for the four steps). Returns ``actions``, ``data``, ``backup`` and ``note``."""
    todo = [f for f in scan(root, ctx) if f["fix"]]
    report: dict[str, Any] = {"actions": [], "data": None, "backup": None, "note": None}
    if not todo:
        return report
    if dry_run:
        report["actions"] = [{"kind": f["kind"], "path": f["path"], "files": f["files"], "result": "would turn off" if f["fix"] == "off" else "would chain behind backfill"} for f in todo]
        return report
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        data = import_data(root, ctx)
    except (OSError, ValueError, KeyError) as exc:
        report["actions"] = [{"kind": f["kind"], "path": f["path"], "files": f["files"], "result": f"not touched: the older logs could not be copied first ({exc})"} for f in todo]
        return report
    backup = back_up(root, ctx, todo, stamp)
    done = []
    for item in todo:
        entry = {"kind": item["kind"], "path": item["path"], "files": item["files"], "detail": item["detail"], "result": ""}
        try:
            entry["result"] = turn_off(root, ctx, item)
            done.append(entry)
        except (OSError, ValueError) as exc:
            entry["result"] = f"failed: {exc}"
        report["actions"].append(entry)
    report["data"], report["backup"] = data, str(backup)
    if done:
        report["note"] = str(write_note(root, done, data, backup, stamp))
    return report


def projects(ctx: Context, root: Path | None, everywhere: bool) -> list[Path]:
    """The projects to work on: the current one, or every registered project that still exists."""
    if not everywhere:
        return [root] if root else []
    return [path for path in core.registered_projects(ctx) if path.is_dir()]


PROTECTED = (".git", ".claude-logs", ".codex-logs", ".agents/memory")
DISPOSABLE_DIRS = ("__pycache__",)
DISPOSABLE_FILES = (".DS_Store", "Thumbs.db")


def disposable(path: Path) -> bool:
    """Caches that are not worth keeping: they are not archived, and they are deleted only inside a folder that is being retired."""
    return path.name in DISPOSABLE_FILES or path.suffix == ".pyc" or any(part in DISPOSABLE_DIRS for part in path.parts)


def sha256(path: Path) -> str:
    """The SHA-256 of a file, read in 1 MiB chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_candidates(root: Path, paths: list[str]) -> tuple[list[Path], list[dict[str, str]]]:
    """The files under ``paths`` (relative to ``root``) and what was refused: outside the repository, backfill's own folders, missing."""
    files: list[Path] = []
    refused: list[dict[str, str]] = []
    base = root.resolve()
    for name in paths:
        target = (root / name)
        try:
            relative = target.resolve().relative_to(base)
        except ValueError:
            refused.append({"path": name, "why": "outside the repository"})
            continue
        spelled = relative.as_posix()
        if spelled in ("", ".") or any(spelled == p or spelled.startswith(p + "/") for p in PROTECTED):
            refused.append({"path": name, "why": "the repository itself or one of backfill's own folders"})
        elif target.is_symlink() or not target.exists():
            refused.append({"path": name, "why": "not there (already archived?)" if not target.is_symlink() else "a symbolic link"})
        elif target.is_file():
            files.append(root / relative)
        else:
            files += [root / f.resolve().relative_to(base) for f in sorted(target.rglob("*"))
                      if f.is_file() and not f.is_symlink() and ".git" not in f.relative_to(target).parts and not disposable(f.relative_to(target))]
    return files, refused


def archive(root: Path, ctx: Context, paths: list[str], *, dry_run: bool = False) -> dict[str, Any]:
    """Retire scripts: copy, verify, remove from the working tree, note. Returns ``files``, ``refused``, ``archive`` and ``note``."""
    files, refused = archive_candidates(root, paths)
    report: dict[str, Any] = {"files": [f.relative_to(root).as_posix() for f in files], "refused": refused, "archive": None, "note": None, "removed": 0, "caches_removed": 0}
    if not files or dry_run:
        return report
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_folder(root, ctx, stamp)
    entries = []
    for source in files:
        relative = source.relative_to(root).as_posix()
        copy = target / "archive" / relative
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, copy)
        if sha256(copy) != sha256(source):  # nothing is removed unless every copy is identical
            raise OSError(f"copy of {relative} differs from the original; nothing was removed")
        entries.append({"path": relative, "sha256": sha256(copy), "bytes": copy.stat().st_size})
    write_text_atomic(target / "manifest.json", json.dumps({"root": str(root), "time": stamp, "archived": entries}, indent=2) + "\n")
    for source in files:
        source.unlink()
    for name in paths:  # caches inside a retired folder go with it; folders left empty by the removal go too
        folder = root / name
        if folder.is_dir():
            for junk in [f for f in folder.rglob("*") if f.is_file() and not f.is_symlink() and disposable(f.relative_to(folder))]:
                junk.unlink()
                report["caches_removed"] += 1
            for directory in sorted((d for d in folder.rglob("*") if d.is_dir()), reverse=True) + [folder]:
                try:
                    directory.rmdir()
                except OSError:
                    pass
    report.update(archive=str(target), removed=len(files))
    report["note"] = str(write_archive_note(root, entries, target, stamp))
    return report


def write_archive_note(root: Path, entries: list[dict[str, Any]], target: Path, stamp: str) -> Path:
    """Append to the project's note ``.agents/legacy-loggers.md`` what was archived, where the verified copy is and how to restore it."""
    note = root / NOTE
    listing = "\n".join(f"- `{e['path']}`" for e in entries)
    restore = f'  cp -R "{target / "archive"}/." "{root}/"'
    text = (f"\n## {datetime.strptime(stamp, '%Y%m%d-%H%M%S').strftime('%Y-%m-%d %H:%M')}: older logger scripts archived by backfill\n\n"
            f"`backfill loggers --archive` copied these {len(entries)} file(s) to `{target / 'archive'}`, checked every copy byte for byte "
            f"(`manifest.json` has the sha256 of each) and then removed them from the working tree:\n\n{listing}\n\n"
            f"**To put them back:**\n\n```\n{restore}\n```\n\nTracked files are also in git history.\n")
    existing = note.read_text(encoding="utf-8") if note.exists() else "# Older loggers in this repository\n\nWritten by `backfill loggers --fix`; newest entry last.\n"
    write_text_atomic(note, existing.rstrip("\n") + "\n" + text)
    return note
