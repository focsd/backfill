# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Protection and diagnostics for the files backfill adds to a project.

* ``protect_logs`` adds Claude Code ``permissions.deny`` rules for the log folders to the project's untracked
  ``.claude/settings.local.json``, so the instruction "do not edit the logs" is enforced and not only requested.
  Reading stays allowed on purpose: agents are told to read ``INDEX.md`` and ``history/``.
* ``diagnose`` returns the checks ``backfill doctor`` shows for project memory.

Sources (checked 2026-12-13; see references/agent-settings.md for the quotes):
  Claude Code permissions: https://code.claude.com/docs/en/permissions.md
  Claude Code settings merge: https://code.claude.com/docs/en/settings.md
  Claude Code memory: https://code.claude.com/docs/en/memory.md
  Codex memories: https://learn.chatgpt.com/docs/customization/memories?surface=app
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from backfill import memory
from backfill.agents import claude
from backfill.util import Context, backup_to, write_json


def deny_rules(config: dict[str, Any]) -> list[str]:
    """Anchored (leading slash = relative to the project) so a same-named folder deeper down is not caught."""
    return [f"Edit(/{config['logs'][key]}/**)" for key in ("claude_dir", "codex_dir")]


def protect_logs(root: Path, ctx: Context, config: dict[str, Any]) -> dict[str, Any]:
    """Add Claude Code deny rules for editing the project's log folders to ``.claude/settings.local.json``, backing the file up first.
    Returns what was done, or why it was skipped or left alone (protection off, Claude not enabled, damaged settings).
    """
    if "claude" not in config["agents"] or not config["logs"]["protect"]:
        return {"skipped": "log protection is off or Claude is not enabled for this project"}
    path = root / ".claude" / "settings.local.json"
    try:
        settings = claude.load_settings(path)
    except (OSError, ValueError) as exc:
        return {"problem": f"{path} was left alone: {exc}"}
    permissions = settings.get("permissions", {})
    deny = permissions.get("deny", []) if isinstance(permissions, dict) else None
    if not isinstance(permissions, dict) or not isinstance(deny, list):
        return {"problem": f"{path} was left alone: 'permissions.deny' is not a list"}
    missing = [rule for rule in deny_rules(config) if rule not in deny]
    if not missing:
        return {"settings": str(path), "rules": deny_rules(config), "changed": False}
    backup_to(path, ctx.shared_root / "backups")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {**settings, "permissions": {**permissions, "deny": [*deny, *missing]}})
    return {"settings": str(path), "rules": deny_rules(config), "changed": True}


def _codex_memories_on(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    features = data.get("features")
    return isinstance(features, dict) and features.get("memories") is True


def diagnose(root: Path, ctx: Context, config: dict[str, Any]) -> list[dict[str, Any]]:
    """Doctor checks for the project's memory and log protection: ``name``, ``ok``, ``detail``, ``fix``."""
    out: list[dict[str, Any]] = []
    if not config["enabled"] or not config["memory"]["enabled"]:
        return out
    store = memory.store_dir(root, config)
    local = root / ".claude" / "settings.local.json"
    try:
        settings = claude.load_settings(local)
    except (OSError, ValueError):
        settings = {}
    if "claude" in config["agents"]:
        out.append({"name": "memory: claude uses the project store", "ok": settings.get(memory.SETTING) == str(store.resolve()),
                    "detail": f"{memory.SETTING} in {local.name}", "fix": "run `backfill sync`"})
        if config["logs"]["protect"]:
            deny = (settings.get("permissions") or {}).get("deny", []) if isinstance(settings.get("permissions"), dict) else []
            out.append({"name": "memory: log folders protected from edits", "ok": all(rule in deny for rule in deny_rules(config)),
                        "detail": ", ".join(deny_rules(config)), "fix": "run `backfill sync`"})
        if ctx.env.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY") == "1":
            out.append({"name": "memory: claude auto memory is disabled", "ok": False,
                        "detail": "CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 is set, so Claude will not read or write the project store",
                        "fix": "unset it if you want Claude to use project memory"})
    if "codex" in config["agents"]:
        homes = [ctx.codex_home / "config.toml", root / ".codex" / "config.toml"]
        on = [str(p) for p in homes if _codex_memories_on(p)]
        out.append({"name": "memory: codex built-in memories off", "ok": not on,
                    "detail": ("[features] memories = true in " + ", ".join(on)) if on else "off (Codex default)",
                    "fix": "Codex then keeps a second store in $CODEX_HOME/memories; set `memories = false` if you want only the project store"})
    return out
