"""Settings: built-in defaults, then the machine config, then the project's own ``.agents/backfill.toml``.

A project config is data from a repository you may have just cloned, so it is validated and can only change
how *that project* is logged: it cannot point logs outside the project or touch the machine install.
"""

from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path
from typing import Any

from backfill.util import Context

# First existing file wins. ``.agents/`` is the shared convention for agent-tool config; the others are fallbacks.
PROJECT_CONFIG_NAMES = (
    ".agents/backfill.toml",
    ".agents/backfill/config.toml",
    ".backfill.toml",
    ".backfill/config.toml",
)
AGENTS = ("claude", "codex")
CODEX_PROFILES = ("minimal", "standard", "full")
TRANSCRIPT_MODES = ("raw", "redacted", "off")
SCRATCHPAD_MODES = ("off", "manifest", "copy")
LAYOUTS = ("flat", "monthly")

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "agents": list(AGENTS),
    "logs": {"claude_dir": ".claude-logs", "codex_dir": ".codex-logs", "layout": "flat"},  # layout: flat | monthly
    "capture": {
        "preset": "standard",  # minimal | standard | everything; the keys below override what the preset sets
        "transcripts": "raw",  # raw | redacted | off
        "codex_profile": "standard",  # minimal | standard | full (which Codex lifecycle hooks are installed)
        "journal_events": True,
        "copy_artifacts": True,
        "scratchpad": "manifest",  # off | manifest | copy: scratchpad files (Claude) and generated images (Codex)
        "scratchpad_max_mb": 5,  # largest single file `copy` keeps
        "exclude_tools": [],  # tool names whose output is left out of the history and journal, e.g. ["Read", "Glob"]
        "session_max_mb": 0,  # 0 = no cap; otherwise the readable history of a session stops growing at this size
        "event_value_limit": 20000,
        "markdown_text_limit": 20000,
        "markdown_tool_input_limit": 2000,
        "markdown_tool_output_limit": 4000,
    },
    "redact": {"enabled": True, "extra_patterns": []},
    "retention": {"days": 0},  # 0 = keep everything; `backfill retain` applies it
    "context": {"announce": True, "resume": False, "notes": ""},
}

# What each preset sets in [capture]. Keys written in a config file always win over the preset.
PRESETS: dict[str, dict[str, Any]] = {
    "minimal": {
        "journal_events": False,
        "copy_artifacts": False,
        "scratchpad": "off",
        "codex_profile": "minimal",
        "event_value_limit": 4000,
        "markdown_text_limit": 8000,
        "markdown_tool_input_limit": 500,
        "markdown_tool_output_limit": 1000,
    },
    "standard": {},
    "everything": {
        "journal_events": True,
        "copy_artifacts": True,
        "scratchpad": "copy",
        "codex_profile": "full",
        "event_value_limit": 100000,
        "markdown_text_limit": 100000,
        "markdown_tool_input_limit": 20000,
        "markdown_tool_output_limit": 50000,
    },
}

# Only these top-level keys are accepted from the machine config; the rest of the file is ignored.
MACHINE_ONLY = {"mode"}  # "all" (default): log every project; "opt-in": only projects that have a project config

TEMPLATE = """# backfill project config - committed with the repo, read by every session started inside it.
# Docs: run `backfill config` to see the settings in effect.

enabled = true                   # false = log nothing for this project
agents = ["claude", "codex"]     # which agents to log here

[logs]
claude_dir = ".claude-logs"      # relative to this project; the folder ignores itself in git
codex_dir  = ".codex-logs"
layout = "flat"                  # flat | monthly (monthly: journals, histories and transcripts go into YYYY-MM/ folders)

[capture]
preset = "standard"              # minimal | standard | everything; keys below override the preset
transcripts = "raw"              # raw | redacted | off   (redacted: secrets removed from the transcript copy too)
# codex_profile = "standard"     # minimal | standard | full
# scratchpad = "manifest"        # off | manifest | copy   (Claude scratchpad files, Codex generated images)
# exclude_tools = ["Read"]       # leave the output of these tools out of the history and journal
# session_max_mb = 0             # cap on one session's readable history; 0 = no cap

[redact]
enabled = true                   # strip API keys, tokens, private keys and passwords from logs
extra_patterns = []              # extra regexes, e.g. ["ACME-[0-9]{8}"]

[retention]
days = 0                         # `backfill retain` removes journals older than this; 0 keeps everything

[context]
announce = true                  # tell the agent at session start where earlier sessions are kept
resume = false                   # also hand it a short digest of the previous session
notes = ""                       # extra line(s) added to the session-start context
"""


def find_project_config(root: Path) -> Path | None:
    for name in PROJECT_CONFIG_NAMES:
        candidate = root / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> None:
    """Merge ``extra`` into ``base`` for known keys of the same type only (a typo never breaks logging)."""
    for key, default in base.items():
        if key not in extra:
            continue
        value = extra[key]
        if isinstance(default, dict):
            if isinstance(value, dict):
                _merge(default, value)
        elif isinstance(default, bool):
            if isinstance(value, bool):
                base[key] = value
        elif isinstance(default, int):
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                base[key] = value
        elif isinstance(default, str):
            if isinstance(value, str):
                base[key] = value
        elif isinstance(default, list):
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                base[key] = list(value)


def _safe_dir_name(value: str, fallback: str) -> str:
    """A log folder is one relative name inside the project: no absolute paths, no ``..``, no separators."""
    value = value.strip()
    if not value or value in {".", ".."} or re.search(r"[\\/:\x00]", value) or value.startswith("~"):
        return fallback
    return value


def _normalise(config: dict[str, Any]) -> dict[str, Any]:
    config["agents"] = [a for a in config["agents"] if a in AGENTS] or []
    logs = config["logs"]
    logs["claude_dir"] = _safe_dir_name(logs["claude_dir"], DEFAULTS["logs"]["claude_dir"])
    logs["codex_dir"] = _safe_dir_name(logs["codex_dir"], DEFAULTS["logs"]["codex_dir"])
    if logs["layout"] not in LAYOUTS:
        logs["layout"] = "flat"
    capture = config["capture"]
    if capture["preset"] not in PRESETS:
        capture["preset"] = "standard"
    if capture["scratchpad"] not in SCRATCHPAD_MODES:
        capture["scratchpad"] = "manifest"
    capture["exclude_tools"] = [name.strip() for name in capture["exclude_tools"] if name.strip()]
    if capture["transcripts"] not in TRANSCRIPT_MODES:
        capture["transcripts"] = "raw"
    if capture["codex_profile"] not in CODEX_PROFILES:
        capture["codex_profile"] = "standard"
    capture["event_value_limit"] = capture["event_value_limit"] or DEFAULTS["capture"]["event_value_limit"]
    if config["redact"]["enabled"] is False and capture["transcripts"] == "redacted":
        capture["transcripts"] = "raw"
    return config


def _preset_of(data: dict[str, Any]) -> str | None:
    capture = data.get("capture")
    name = capture.get("preset") if isinstance(capture, dict) else None
    return name if isinstance(name, str) and name in PRESETS else None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            value = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}
    return value


def machine_config_path(ctx: Context) -> Path:
    return ctx.shared_root / "config.toml"


def machine_mode(ctx: Context) -> str:
    mode = _read_toml(machine_config_path(ctx)).get("mode")
    return mode if mode in {"all", "opt-in"} else "all"


def load_config(ctx: Context, root: Path | None = None) -> dict[str, Any]:
    """Effective settings for ``root`` (or for the machine alone when ``root`` is None)."""
    config = copy.deepcopy(DEFAULTS)
    machine = {k: v for k, v in _read_toml(machine_config_path(ctx)).items() if k not in MACHINE_ONLY}
    source = find_project_config(root) if root is not None else None
    project = _read_toml(source) if source is not None else {}
    preset = _preset_of(project) or _preset_of(machine) or "standard"
    config["capture"].update(PRESETS[preset])  # the preset first, so that explicit keys below win
    config["capture"]["preset"] = preset
    _merge(config, machine)
    _merge(config, project)
    config = _normalise(config)
    config["_project_config"] = str(source) if source else None
    config["_mode"] = machine_mode(ctx)
    return config


def config_problems(path: Path) -> list[str]:
    """Human-readable problems in a project config (used by ``doctor``); an empty list means it is fine."""
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        return [f"{path.name} is not valid TOML: {exc}"]
    except OSError as exc:
        return [f"{path.name} cannot be read: {exc}"]
    problems: list[str] = []
    for key in data:
        if key not in DEFAULTS:
            problems.append(f"unknown setting '{key}'")
    for section, default in DEFAULTS.items():
        if isinstance(default, dict) and isinstance(data.get(section), dict):
            for key in data[section]:
                if key not in default:
                    problems.append(f"unknown setting '{section}.{key}'")
    effective = copy.deepcopy(DEFAULTS)
    _merge(effective, data)
    for key in ("claude_dir", "codex_dir"):
        given = (data.get("logs") or {}).get(key) if isinstance(data.get("logs"), dict) else None
        if isinstance(given, str) and _safe_dir_name(given, "") == "":
            problems.append(f"logs.{key} must be a single folder name inside the project (got '{given}')")
    for section, key, allowed in (("logs", "layout", LAYOUTS), ("capture", "preset", tuple(PRESETS)), ("capture", "scratchpad", SCRATCHPAD_MODES),
                                  ("capture", "transcripts", TRANSCRIPT_MODES), ("capture", "codex_profile", CODEX_PROFILES)):
        given = (data.get(section) or {}).get(key) if isinstance(data.get(section), dict) else None
        if given is not None and given not in allowed:
            problems.append(f"{section}.{key} must be one of {', '.join(allowed)} (got '{given}')")
    for pattern in effective["redact"]["extra_patterns"]:
        try:
            re.compile(pattern)
        except re.error as exc:
            problems.append(f"redact.extra_patterns: '{pattern}' is not a valid regex ({exc})")
    return problems


def set_project_enabled(root: Path, enabled: bool) -> Path:
    """Switch logging on/off for one project, creating ``.agents/backfill.toml`` when needed."""
    path = find_project_config(root)
    if path is None:
        path = root / PROJECT_CONFIG_NAMES[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(TEMPLATE, encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    line = f"enabled = {'true' if enabled else 'false'}"
    if re.search(r"(?m)^enabled\s*=", text):
        text = re.sub(r"(?m)^enabled\s*=\s*\w+", line, text, count=1)
    else:
        text = line + "\n" + text
    path.write_text(text, encoding="utf-8")
    return path
