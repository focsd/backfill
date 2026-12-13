# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The machine-level runtime: a copy of this package under the shared root plus a launcher the hooks call.

Hooks must keep working after a package manager moves, upgrades or removes its own copy of backfill, so every
install copies the package to ``<shared_root>/runtime`` and the agents are pointed at ``<shared_root>/run.py``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from backfill.util import Context, same_path

LAUNCHER_NAME = "run.py"
INSTRUCTION_START = "<!-- backfill:start -->"
INSTRUCTION_END = "<!-- backfill:end -->"
LEGACY_INSTRUCTION_MARKERS = (("<!-- claude-repo-logger:start -->", "<!-- claude-repo-logger:end -->"),)

INSTRUCTIONS = f"""{INSTRUCTION_START}
## Session logging (automatic)

backfill saves every session of a project into that project's own log folder (`.claude-logs/` for Claude Code,
`.codex-logs/` for Codex, unless the project's `.agents/backfill.toml` says otherwise): the raw transcript, a readable
history (`history/*.md`) with every prompt, answer and tool call, an event journal and one summary per turn. It starts
by itself with each session. Do not delete, edit or commit those folders (they ignore themselves in git) and do not
paste their contents into replies. When asked what was done in an earlier session of the project, read `INDEX.md`
and `history/` in the log folder first.
{INSTRUCTION_END}
"""

LAUNCHER_TEXT = '''#!/usr/bin/env python3
"""Written by `backfill install`. Agents run this file for every hook event; it must never fail a session."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOKISH = len(sys.argv) > 1 and sys.argv[1] in ("hook", "notify")
sys.path.insert(0, str(HERE / "runtime"))
try:
    from backfill.cli import main
    code = main(sys.argv[1:])
except SystemExit as stop:
    code = stop.code if isinstance(stop.code, int) else 0
except Exception as exc:  # noqa: BLE001
    try:
        with (HERE / "hook-errors.log").open("a", encoding="utf-8") as handle:
            handle.write("launcher: %s: %s\\n" % (type(exc).__name__, exc))
    except OSError:
        pass
    code = 1
sys.exit(0 if HOOKISH else code)
'''


def package_source() -> Path:
    """The folder of the package that is running."""
    return Path(__file__).resolve().parent


def package_differences(source: Path, target: Path) -> list[str]:
    """Python files that differ between two copies of the package (missing, extra or changed), by name; empty when they are identical."""
    def files(base: Path) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" not in path.parts:
                try:
                    out[path.relative_to(base).as_posix()] = path.read_bytes()
                except OSError:
                    continue
        return out

    here, there = files(source), files(target)
    return sorted(name for name in here.keys() | there.keys() if here.get(name) != there.get(name))


def system_python() -> str:
    """Interpreter for the hooks: the base interpreter (not a project's virtualenv), via a stable path where possible."""
    if os.name == "nt":
        candidate = Path(sys.base_prefix) / "python.exe"
        return str(candidate if candidate.exists() else Path(sys.executable))
    base = Path(sys.base_prefix) / "bin" / "python3"
    on_path = shutil.which("python3")
    try:
        if on_path and base.exists() and same_path(Path(on_path).resolve(), base.resolve()):
            return on_path  # e.g. /opt/homebrew/bin/python3 survives a Python upgrade; the Cellar path does not
    except OSError:
        pass
    return str(base if base.exists() else Path(sys.executable))


def command_line(parts: list[str], *, bash_style: bool = False) -> str:
    """One shell-ready command string.

    POSIX quoting on macOS/Linux. On Windows: ``cmd``-style quoting, or with ``bash_style`` (Claude Code runs hooks
    through a bash-like shell there) double-quoted paths with forward slashes, which survive both shells.
    """
    if os.name == "nt":
        if bash_style:
            return " ".join(f'"{Path(p).as_posix()}"' if ("\\" in p or "/" in p or " " in p) else p for p in parts)
        return subprocess.list2cmdline(parts)
    import shlex

    return shlex.join(parts)


def hook_parts(ctx: Context, python_exe: str, *args: str) -> list[str]:
    """The command line of a hook: the Python, the launcher and the given arguments."""
    return [python_exe, str(ctx.launcher), *args]


def install_runtime(ctx: Context) -> None:
    """Copy the running package into the data folder, where the hooks run it from; does nothing when this already is that copy."""
    source = package_source()
    target = ctx.runtime_dir / "backfill"
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    if not same_path(source, target):
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    ctx.launcher.write_text(LAUNCHER_TEXT, encoding="utf-8")
    for name in ("allowlist.txt", "denylist.txt"):
        (ctx.shared_root / name).touch(exist_ok=True)
    config = ctx.shared_root / "config.toml"
    if not config.exists():
        config.write_text(
            '# Machine-wide backfill settings. Per-project settings live in <project>/.agents/backfill.toml.\n'
            '# mode = "all"      # log every project (default)\n'
            '# mode = "opt-in"   # log only projects that have a .agents/backfill.toml\n'
            'mode = "all"\n',
            encoding="utf-8",
        )


def with_instruction_block(text: str) -> str:
    """``text`` with backfill's managed instruction block added at the end, replacing any earlier copy of it."""
    block = INSTRUCTIONS.strip() + "\n"
    text = without_instruction_block(text, keep_trailing=True)
    separator = "" if not text.strip() else ("\n" if text.endswith("\n") else "\n\n")
    return text + separator + ("\n" if text.strip() else "") + block


def without_instruction_block(text: str, *, keep_trailing: bool = False) -> str:
    """``text`` with backfill's managed instruction block removed, including blocks from older versions; ``keep_trailing`` leaves the
    text's final newline alone.
    """
    changed = False
    for start, end in ((INSTRUCTION_START, INSTRUCTION_END), *LEGACY_INSTRUCTION_MARKERS):
        while start in text and end in text:
            before, _, rest = text.partition(start)
            _, _, after = rest.partition(end)
            text = before.rstrip("\n") + ("\n" if before.strip() else "") + after.lstrip("\n")
            changed = True
    if not changed:
        return text
    return text if keep_trailing else (text.strip("\n") + "\n" if text.strip() else "")
