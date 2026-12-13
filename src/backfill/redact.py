# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Removing secrets from anything written to a log.

Best effort and deliberately conservative: it catches well-known credential formats and ``password=...`` style
assignments. It is not a guarantee, so logs must still be treated as sensitive.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

PATTERNS: tuple[tuple[str, str], ...] = (
    ("private-key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"),
    ("anthropic-key", r"\bsk-ant-[A-Za-z0-9_\-]{20,}"),
    ("openai-key", r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}"),
    ("github-token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,})"),
    ("aws-access-key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("google-api-key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    ("slack-token", r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    ("stripe-key", r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("npm-token", r"\bnpm_[A-Za-z0-9]{36}\b"),
    ("pypi-token", r"\bpypi-[A-Za-z0-9_\-]{50,}"),
    ("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    ("bearer", r"(?i)\bBearer\s+[A-Za-z0-9._~+/\-]{20,}=*"),
    ("cf-access-secret", r"(?i)\bCF-Access-Client-Secret\s*[:=]\s*[\"']?[A-Za-z0-9._\-]{8,}"),
    ("sudo-password", r"(?i)\becho\s+(?:-n\s+)?(?:'[^'\n]+'|\"[^\"\n]+\"|[^\s|]+)\s*\|\s*sudo\s+-S\b"),
    ("url-credentials", r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s/:@\"'\\]+):(?!\[REDACTED)[^\s/@\"'\\]{3,}@"),
)
ASSIGNMENT = re.compile(
    r"""(?ix)
    (\b[\w.\-]*(?:passw(?:or)?d|passphrase|secret|api[_\-]?key|access[_\-]?key|private[_\-]?key|auth[_\-]?token|authorization|(?<![A-Za-z0-9])token)
     [\w.\-]*\s*\\?["']?\s*[:=]\s*\\?["']?)
    (?!\d+\b)([^\s"'\\,;&]{6,})
    """
)
SENSITIVE_KEY = re.compile(r"(?i)(pass(?:word|wd)?|secret|api[_\-]?key|access[_\-]?key|private[_\-]?key|authorization|auth[_\-]?token|^token$)")


class Redactor:
    """Removes secrets from text and nested data. Matches of the built-in patterns (private keys, API keys and tokens, URL credentials
    and more) and of the project's extra patterns are replaced by ``[REDACTED:name]``; a disabled redactor returns its input
    unchanged.
    """
    def __init__(self, enabled: bool = True, extra_patterns: Iterable[str] = ()) -> None:
        self.enabled = enabled
        self._compiled: list[tuple[str, re.Pattern[str]]] = []
        for name, pattern in PATTERNS:
            self._compiled.append((name, re.compile(pattern, re.DOTALL)))
        for index, pattern in enumerate(extra_patterns):
            try:
                self._compiled.append((f"custom-{index + 1}", re.compile(pattern)))
            except re.error:
                continue  # `doctor` reports invalid patterns; logging must not fail because of one

    def text(self, value: str) -> str:
        """``value`` with every secret pattern replaced by ``[REDACTED:name]``, URL credentials masked in place, and the value of an
        assignment like ``API_TOKEN=...`` replaced by ``[REDACTED:secret]``.
        """
        if not self.enabled or not value:
            return value
        for name, pattern in self._compiled:
            if name == "url-credentials":
                value = pattern.sub(r"\1:[REDACTED:url-credentials]@", value)
            else:
                value = pattern.sub(f"[REDACTED:{name}]", value)
        return ASSIGNMENT.sub(lambda m: f"{m.group(1)}[REDACTED:secret]", value)

    def obj(self, value: Any, key: str = "") -> Any:
        """Redact every string inside nested dicts/lists; the value of a secret-looking key is replaced entirely."""
        if not self.enabled:
            return value
        if isinstance(value, str):
            if key and SENSITIVE_KEY.search(key) and len(value) >= 6:
                return "[REDACTED:secret]"
            return self.text(value)
        if isinstance(value, list):
            return [self.obj(item) for item in value]
        if isinstance(value, dict):
            return {k: self.obj(v, str(k)) for k, v in value.items()}
        return value

    def count(self, value: str) -> dict[str, int]:
        """How many secrets of each kind ``value`` contains (for ``backfill audit``)."""
        found: dict[str, int] = {}
        for name, pattern in self._compiled:
            hits = len(pattern.findall(value))
            if hits:
                found[name] = hits
        hits = sum(1 for m in ASSIGNMENT.finditer(value) if "[REDACTED" not in m.group(2))
        if hits:
            found["secret-assignment"] = hits
        return found


def redactor_for(config: dict[str, Any]) -> Redactor:
    """The redactor for a configuration: ``[redact] enabled`` (default on) and ``extra_patterns``."""
    section = config.get("redact", {})
    return Redactor(bool(section.get("enabled", True)), section.get("extra_patterns", []))
