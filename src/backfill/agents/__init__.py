# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Per-agent code: hook handling, installation into the agent's config, and importing existing history."""

from __future__ import annotations

from typing import Any

from backfill.layout import Layout


def session_context(layout: Layout, config: dict[str, Any]) -> str:
    """Text handed to the agent at session start (``[context]`` in the project config)."""
    section = config["context"]
    parts: list[str] = []
    if section["announce"]:
        parts.append(
            f"Session logging is active: this session is saved automatically by backfill to {layout.log_dir}, and "
            f"earlier sessions of this project are listed in {layout.log_dir / 'INDEX.md'} with readable histories under "
            f"{layout.log_dir} (history/ folders). Do not delete, edit or commit that folder (it ignores itself in git)."
        )
    if section["resume"]:
        from backfill.ops import resume_digest

        digest = resume_digest(layout)
        if digest:
            parts.append("Where the previous session stopped (from backfill):\n" + digest)
    if section["notes"].strip():
        parts.append(section["notes"].strip())
    return "\n\n".join(parts)
