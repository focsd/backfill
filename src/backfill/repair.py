# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Housekeeping when things go south: ``doctor --fix`` (deterministic), ``repair`` (a bundle and a prompt) and the local housekeeper.

* **Level 2, ``doctor --fix``**: each failing or warning check that has a known, safe repair is repaired by backfill itself (reinstall the
  hooks and runtime, re-run ``sync``, rebuild a broken index, restore the memory and log-protection settings). No model is involved.
  Nothing is deleted except a cache that can be rebuilt.
* **Level 1, ``repair``**: a diagnosis bundle (doctor report, redacted tail of ``hook-errors.log``, versions, state of the caches) wrapped in a
  prompt with a fixed scope, printed for you to paste into a Claude Code or Codex session. backfill starts no agent.
* **Local housekeeper, ``repair --ask``**: the same prompt goes to a model on this machine (Ollama, loopback only), which explains the problem
  and may suggest commands. Only commands from ``SAFE_COMMANDS`` are ever shown as runnable, and ``--apply`` asks before each one.
  Settings live in the machine config only (``[housekeeper]`` in ``~/.backfill/config.toml``): a project's own config cannot point the
  bundle at a URL.
"""

from __future__ import annotations

import json
import re
import shlex
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backfill import __version__, minedb, status
from backfill.config import load_config
from backfill.mine import redactor
from backfill.util import Context

LOG_TAIL_LINES = 40
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# What a model may propose and ``--apply`` may run: repairs and read-only checks, never anything that deletes or publishes.
SAFE_COMMANDS = {
    ("install",), ("sync",), ("doctor",), ("doctor", "--fix"), ("status",), ("memory", "pull"), ("memory", "status"),
    ("mine", "--reindex", "--rank"), ("letters", "check"), ("schedule", "status"),
}
FORBIDDEN_FLAGS = {"--purge", "--apply", "--include-sessions"}

FIXES = (  # (check name starts with, action id)
    ("runtime", "install"), ("hook interpreter", "install"), ("hook launcher", "install"), ("claude: hooks", "install"),
    ("claude: old", "install"), ("claude: instruction", "install"), ("codex", "install"),
    ("project:", "sync"), ("memory: claude uses", "memory"), ("memory: log folders", "memory"),
    ("mine index", "index"),
)
ACTION_TEXT = {
    "install": "reinstall the hooks and the runtime copy (`backfill install`)",
    "sync": "import the sessions that are behind (`backfill sync`)",
    "memory": "restore the project memory setting and the log-folder deny rules (`backfill sync`)",
    "index": "delete the local mine index; it is rebuilt on the next run",
}


def index_problem(ctx: Context) -> str | None:
    """None when the mine index is absent or readable, else why it is not."""
    path = ctx.shared_root / minedb.INDEX_NAME
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(path)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()
            conn.execute("SELECT COUNT(*) FROM prompts").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return str(exc)
    return None if result and result[0] == "ok" else f"integrity check: {result[0] if result else 'no answer'}"


def plan(report: dict[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """``(fixable, manual)``: the failing or warning checks with a known repair (one entry per action), and those without."""
    fixable: list[dict[str, str]] = []
    manual: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in report["checks"]:
        if item["status"] not in ("fail", "warn"):
            continue
        action = next((a for prefix, a in FIXES if item["name"].startswith(prefix)), None)
        if action is None:
            manual.append({"check": item["name"], "detail": item["detail"], "hint": item["fix"]})
        elif action not in seen:
            seen.add(action)
            fixable.append({"check": item["name"], "action": action, "what": ACTION_TEXT[action]})
    return fixable, manual


def run_action(action: str, ctx: Context, root: Path | None) -> str:
    """Run one known repair: ``install`` (the hooks, then a sync of ``root``), ``sync`` or ``memory`` (a sync of ``root``), or
    ``index`` (delete the mining index so it is rebuilt). Returns a short result; raises ``ValueError`` for an unknown action.
    """
    from backfill import cli

    if action == "install":
        # `install` alone syncs the project of the current directory; a repair is about `root`, wherever the shell happens to be
        parsed = cli.build_parser().parse_args(["install", "--no-sync"])
        report = cli.do_install(parsed, ctx)
        if root is not None:
            cli.do_sync(root, ctx, None)
        return "installed for " + (", ".join(report["agents"]) or "no agent found")
    if action in ("sync", "memory"):
        if root is None:
            return "skipped: no project here"
        done = cli.do_sync(root, ctx, None)
        return f"{len(done)} sync result(s)"
    if action == "index":
        for suffix in ("", "-wal", "-shm"):
            (ctx.shared_root / (minedb.INDEX_NAME + suffix)).unlink(missing_ok=True)
        return "index deleted"
    raise ValueError(f"unknown repair {action}")


def fix(ctx: Context, root: Path | None, *, dry_run: bool = False) -> dict[str, Any]:
    """Repair what has a known repair, then check again; ``dry_run`` only lists the repairs."""
    before = status.doctor(ctx, root)
    fixable, manual = plan(before)
    results = []
    for item in fixable:
        outcome = "would run" if dry_run else "ran"
        try:
            detail = "" if dry_run else run_action(item["action"], ctx, root)
        except Exception as exc:  # noqa: BLE001  one failing repair must not stop the others
            outcome, detail = "failed", str(exc)
        results.append({**item, "result": outcome, "detail": detail})
    after = before if dry_run or not fixable else status.doctor(ctx, root)
    return {"dry_run": dry_run, "repairs": results, "manual": manual, "ok_before": before["ok"], "ok_after": after["ok"],
            "remaining": [c for c in after["checks"] if c["status"] in ("fail", "warn")]}


# --- the bundle and the prompt ------------------------------------------------------------------------------------


def bundle(ctx: Context, root: Path | None) -> dict[str, Any]:
    """What an agent (or a person) needs to diagnose a problem; always passed through the redaction gate."""
    gate = redactor()
    info = status.installation(ctx)
    log = ctx.shared_root / "hook-errors.log"
    try:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-LOG_TAIL_LINES:]
    except OSError:
        tail = []
    report = status.doctor(ctx, root)
    config = {k: v for k, v in load_config(ctx, root).items() if not k.startswith("_")}
    caches = {"mine_index": index_problem(ctx) or ("ok" if (ctx.shared_root / minedb.INDEX_NAME).exists() else "absent")}
    for name in ("nudges.json", "digest-state.json", "schedules.json", "mine-state.json", "mine-decisions.json"):
        caches[name] = "present" if (ctx.shared_root / name).exists() else "absent"
    data = {
        "backfill_version": __version__, "runtime_version": info["runtime_version"], "shared_root": str(ctx.shared_root),
        "project": str(root) if root else None, "doctor": [c for c in report["checks"] if c["status"] in ("fail", "warn")],
        "hook_errors_tail": tail, "config": config, "caches": caches,
    }
    return json.loads(gate.text(json.dumps(data, ensure_ascii=False, default=str)))


PROMPT = """\
You are helping to repair the backfill installation on this machine. backfill keeps every Claude Code and Codex session of a project in
the project itself (`.claude-logs/`, `.codex-logs/`). Something is wrong; the diagnosis bundle is below (secrets already removed).

WHAT YOU MAY DO
- Explain what is wrong, from the bundle first, then by reading files you are pointed to.
- Run only these backfill commands: {commands}.
- Edit `.agents/backfill.toml` of the project, and the machine config `~/.backfill/config.toml`, when a setting is the cause.

WHAT YOU MUST NOT DO
- Never edit, delete, move or commit `.claude-logs/` or `.codex-logs/` (readable histories, transcripts, journals): read them with your file tool only.
- Never delete anything that cannot be rebuilt, never push, never touch other repositories, never run `backfill uninstall` or any `--purge` / `--apply` option.
- Never copy secrets into your answer. Do not guess: say what you could not verify.

HOW TO ANSWER
1. The cause in one or two sentences, and how you know. 2. The smallest repair. 3. The command(s) to run, one per line. 4. How to check it worked (`backfill doctor`).

DIAGNOSIS BUNDLE
```json
{bundle}
```
"""


def render_prompt(data: dict[str, Any]) -> str:
    """The prompt for the local housekeeper: the commands it may name, and the diagnostic data as JSON."""
    commands = ", ".join("`backfill " + " ".join(c) + "`" for c in sorted(SAFE_COMMANDS))
    return PROMPT.format(commands=commands, bundle=json.dumps(data, indent=1, ensure_ascii=False))


# --- the local housekeeper (Ollama) ---------------------------------------------------------------------------------


def settings(ctx: Context) -> dict[str, Any]:
    """Machine config only: a project's own config never reaches this."""
    return load_config(ctx)["housekeeper"]


def check_url(url: str) -> str | None:
    """None when ``url`` is an http(s) address on this machine, else why not."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or (parts.hostname or "") not in LOOPBACK:
        return f"the housekeeper only talks to this machine (localhost, 127.0.0.1 or ::1), not '{url}'"
    return None


def _call(url: str, path: str, payload: dict[str, Any] | None, timeout: int) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  loopback only, checked by check_url
        return json.loads(response.read().decode("utf-8"))


def pick_model(conf: dict[str, Any]) -> str:
    """The configured housekeeper model, else the first model Ollama offers that can chat (not an embedding model); raises
    ``RuntimeError`` when there is none.
    """
    if conf["model"]:
        return conf["model"]
    tags = _call(conf["url"], "/api/tags", None, 10).get("models", [])
    for item in tags:
        if "completion" in (item.get("capabilities") or ["completion"]) and "embed" not in str(item.get("name")):
            return str(item["name"])
    raise RuntimeError("Ollama has no model that can chat; set [housekeeper] model in ~/.backfill/config.toml")


def ask(ctx: Context, data: dict[str, Any]) -> dict[str, Any]:
    """Send the prompt to the local model; returns ``{"model", "answer", "commands"}`` with only safe commands in ``commands``."""
    conf = settings(ctx)
    if not conf["enabled"]:
        raise RuntimeError("the local housekeeper is off: set [housekeeper] enabled = true in ~/.backfill/config.toml")
    if (problem := check_url(conf["url"])) is not None:
        raise RuntimeError(problem)
    try:
        model = pick_model(conf)
        reply = _call(conf["url"], "/api/chat", {"model": model, "stream": False, "messages": [{"role": "user", "content": render_prompt(data)}]}, conf["timeout"])
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            raise RuntimeError(
                f"Ollama at {conf['url']} did not answer within {conf['timeout']} s (a large model may still be loading or busy with an earlier request): "
                "try again, or raise [housekeeper] timeout in ~/.backfill/config.toml") from exc
        raise RuntimeError(f"cannot reach Ollama at {conf['url']}: {exc}") from exc
    answer = redactor().text(str((reply.get("message") or {}).get("content") or "")).strip()
    return {"model": model, "answer": answer, "commands": safe_commands(answer)}


def safe_commands(text: str) -> list[list[str]]:
    """The ``backfill ...`` lines of an answer that are on the allowlist, without option values the allowlist does not name."""
    found: list[list[str]] = []
    for line in text.splitlines():
        line = line.strip().strip("`").lstrip("$ ").strip()
        if not line.startswith("backfill "):
            continue
        try:
            words = shlex.split(line)[1:]
        except ValueError:
            continue
        if any(w in FORBIDDEN_FLAGS or re.search(r"[;&|<>$`]", w) for w in words):
            continue
        if tuple(words) in SAFE_COMMANDS and words not in found:
            found.append(words)
    return found


def apply(commands: list[list[str]], run: Callable[[list[str]], int], confirm: Callable[[str], bool]) -> list[dict[str, Any]]:
    """Run the allowlisted commands you confirm one by one."""
    out = []
    for words in commands:
        text = "backfill " + " ".join(words)
        if tuple(words) not in SAFE_COMMANDS:
            out.append({"command": text, "result": "refused"})
        elif confirm(text):
            out.append({"command": text, "result": "ran", "exit": run(words)})
        else:
            out.append({"command": text, "result": "skipped"})
    return out
