# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Which project a session belongs to, and whether it may be logged."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from backfill.config import PROJECT_CONFIG_NAMES, find_project_config, load_config, machine_mode
from backfill.util import Context, env_paths, is_within, same_path, truthy

# Checked nearest-first inside each group; the first group with a hit decides the root.
GROUPS = (
    (".backfill-root",) + PROJECT_CONFIG_NAMES,  # an explicit "this is a project" marker, incl. the project config
    (".git",),
    (".idea",),
    ("package.json", "pyproject.toml", "Cargo.toml", "composer.json", "go.mod"),
)
DISABLE_VARS = ("BACKFILL_DISABLE", "CLAUDE_REPO_LOG_DISABLE", "CODEX_REPO_LOG_DISABLE")  # the last two: old loggers


def find_root(cwd: str | None, env: Mapping[str, str], home: Path | None = None, shared_root: Path | None = None) -> Path | None:
    """Project root for a session: BACKFILL_ROOT, then the nearest marker, then the working directory.

    ``shared_root`` is backfill's own data folder. Its ``config.toml`` has the same path as a project config written as ``.backfill/config.toml``,
    so a folder that merely holds the data folder (a home that is not the real one, such as a test's) is not taken for a project because of it.
    """
    home = (home or Path.home()).resolve()
    for key in ("BACKFILL_ROOT", "CLAUDE_REPO_ROOT", "CODEX_REPO_ROOT"):
        explicit = env.get(key, "").strip()
        if explicit:
            return Path(explicit).expanduser().resolve()
    project_dir = env.get("CLAUDE_PROJECT_DIR", "").strip()
    try:
        start = Path(cwd or project_dir or os.getcwd()).expanduser().resolve()
    except OSError:
        return None
    if start.is_file():
        start = start.parent

    folders: list[Path] = []
    for folder in (start, *start.parents):
        if same_path(folder, home) or folder.parent == folder:
            break  # never treat the home directory or a drive root as a project
        folders.append(folder)
    data = shared_root.resolve() if shared_root is not None else None

    def marked(folder: Path, markers: tuple[str, ...]) -> bool:
        """Whether ``folder`` carries one of ``markers``, not counting the machine config of backfill's data folder."""
        for name in markers:
            if data is not None and name.startswith(".backfill/") and same_path(folder / ".backfill", data):
                continue
            if (folder / name).exists():
                return True
        return False

    for markers in GROUPS:
        for folder in folders:
            if marked(folder, markers):
                return folder
    if project_dir:
        return Path(project_dir).expanduser().resolve()
    return start


def read_path_list(path: Path) -> list[Path]:
    """Read a list of folders, one per line (blank lines, ``#`` comments and surrounding quotes ignored, ``~`` expanded); empty when
    the file cannot be read.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [Path(line.strip().strip('"')).expanduser() for line in lines if line.strip() and not line.strip().startswith("#")]


def skip_reason(root: Path, ctx: Context, agent: str | None = None) -> str:
    """Why this root must not be logged ('' when it may be)."""
    if any(truthy(ctx.env.get(name)) for name in DISABLE_VARS):
        return "disabled by environment (BACKFILL_DISABLE)"
    if same_path(root, ctx.home):
        return "home directory"
    if root.parent == root:
        return "filesystem root"
    for name, protected in (("Claude", ctx.claude_home), ("Codex", ctx.codex_home), ("backfill", ctx.shared_root)):
        if same_path(root, protected) or is_within(root, protected):
            return f"inside the {name} home directory"
    denied_paths = [*env_paths(ctx.env, "BACKFILL_DENYLIST", "CODEX_REPO_LOG_DENYLIST"), *read_path_list(ctx.shared_root / "denylist.txt")]
    for denied in denied_paths:
        if same_path(root, denied) or is_within(root, denied):
            return f"denylisted ({denied})"
    allowed = [*env_paths(ctx.env, "BACKFILL_ALLOWLIST", "CODEX_REPO_LOG_ALLOWLIST"), *read_path_list(ctx.shared_root / "allowlist.txt")]
    if allowed and not any(same_path(root, item) or is_within(root, item) for item in allowed):
        return "not in allowlist.txt"
    config = load_config(ctx, root)
    if not config["enabled"]:
        return f"disabled by {Path(config['_project_config']).name if config['_project_config'] else 'config'}"
    if machine_mode(ctx) == "opt-in" and find_project_config(root) is None:
        return "opt-in mode and the project has no .agents/backfill.toml"
    if agent and agent not in config["agents"]:
        return f"'{agent}' is not enabled in the project config"
    return ""
