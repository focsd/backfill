# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The review queue of ``backfill mine --review`` : candidates become memory, or are rejected for good.

Decisions are kept in ``~/.backfill/mine-decisions.json`` by candidate fingerprint:

* ``accept``  writes a memory file into the project's store (``.agents/memory/mined-<id>.md``) and lists it in that store's ``MEMORY.md``;
* ``promote`` writes it into the machine-wide store (``~/.backfill/memory/``), so every project receives it on its next ``sync``;
* ``reject``  only remembers the fingerprint, so the same noise is not offered again.

Nothing is deleted or overwritten (an existing file is left alone) and nothing is written into a log. The text of a candidate is
already redacted when it enters the index. Accepted and promoted candidates count as ``relevant`` and rejected ones as ``noise`` when
``minedb.evaluate`` measures the ranking.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backfill import memory
from backfill.config import load_config
from backfill.util import Context, iso_utc_now, read_json, write_json, write_text_atomic

ACTIONS = ("accept", "promote", "reject")
DECISIONS_NAME = "mine-decisions.json"


def decisions_path(ctx: Context) -> Path:
    """The file holding the owner's review decisions (``mine-decisions.json`` in the data folder)."""
    return ctx.shared_root / DECISIONS_NAME


def load_decisions(ctx: Context) -> dict[str, dict[str, Any]]:
    """The recorded decisions as ``{fingerprint: decision}``; empty when there are none."""
    return {k: v for k, v in read_json(decisions_path(ctx)).items() if isinstance(v, dict)}


def pending(ctx: Context, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The candidates that have no decision yet, in their original order."""
    decided = load_decisions(ctx)
    return [item for item in items if item["fingerprint"] not in decided]


def labels_from_decisions(ctx: Context) -> dict[str, str]:
    """Turn decisions into labels for the evaluation: ``reject`` is ``noise``, ``accept`` and ``promote`` are ``relevant``."""
    return {fp: ("noise" if d.get("decision") == "reject" else "relevant") for fp, d in load_decisions(ctx).items()}


def memory_text(item: dict[str, Any]) -> str:
    """The memory file written when a candidate is accepted: a front matter header (name, description, type), the text, and Why and How
    to apply notes saying it still has to be reworded into a rule.
    """
    description = " ".join(item["text"].split())[:90].replace('"', "'")
    reasons = "; ".join(r["why"] for r in item["reasons"])
    return (
        f"---\nname: mined-{item['fingerprint']}\ndescription: {description}\nmetadata:\n  type: {item['memory_type']}\n---\n\n"
        f"{item['text'].strip()}\n\n"
        f"**Why:** found by `backfill mine` in {item['tool']} session {item['session'][:8]} of {item['project']} ({(item['ts'] or '')[:10]}): {reasons}.\n"
        "**How to apply:** these are your own words or a summary of a session, not yet a rule; reword this file into the fact or rule it stands for.\n"
    )


def _index_line(item: dict[str, Any]) -> str:
    description = " ".join(item["text"].split())[:90]
    return f"- [mined-{item['fingerprint']}](mined-{item['fingerprint']}.md) - {description}\n"


def _write_once(path: Path, text: str) -> bool:
    if path.exists():
        return False
    write_text_atomic(path, text)
    return True


def apply(ctx: Context, item: dict[str, Any], action: str) -> dict[str, Any]:
    """Record the decision on ``item`` and carry it out; returns what was written."""
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    result: dict[str, Any] = {"fingerprint": item["fingerprint"], "decision": action}
    if action == "accept":
        root = Path(item["root"])
        config = load_config(ctx, root)
        if not config["memory"]["enabled"]:
            raise ValueError(f"project memory is switched off for {root} ([memory] enabled = false)")
        store = memory.store_dir(root, config)
        target = store / f"mined-{item['fingerprint']}.md"
        result["written"] = _write_once(target, memory_text(item))
        index = store / "MEMORY.md"
        current = index.read_text(encoding="utf-8") if index.exists() else ""
        if f"(mined-{item['fingerprint']}.md)" not in current:
            write_text_atomic(index, current + ("" if not current or current.endswith("\n") else "\n") + _index_line(item))
        result["file"] = str(target)
    elif action == "promote":
        target = memory.global_dir(ctx) / f"mined-{item['fingerprint']}.md"
        result["written"] = _write_once(target, memory_text(item))
        result["file"] = str(target)
    decisions = load_decisions(ctx)
    decisions[item["fingerprint"]] = {"decision": action, "at": iso_utc_now(), "project": item["project"], "kind": item["kind"]}
    write_json(decisions_path(ctx), decisions)
    return result
