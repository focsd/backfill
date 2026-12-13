# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Reading Claude Code transcripts (JSON lines) and turning them into summaries and readable markdown."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

TEXT_LIMIT = 2000
PREVIEW_LIMIT = 300
TOOL_NAME_MEMORY = 300  # tool_use ids remembered between hook runs so that results can be labelled


# --- reading ---------------------------------------------------------------------------------------------------


def read_entries(path: Path, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    """Parsed transcript lines that start at byte ``offset``, and the offset to continue from.

    A trailing line that is not finished yet (no newline and not valid JSON) is left for the next call. A file
    that became smaller than ``offset`` is read from the start.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            if handle.tell() < offset:
                offset = 0
            handle.seek(offset)
            data = handle.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1
    complete, tail = data[:end], data[end:]
    consumed = end
    chunks = [line for line in complete.split(b"\n") if line.strip()]
    if tail.strip():
        try:
            json.loads(tail)
        except ValueError:
            pass
        else:
            chunks.append(tail)
            consumed = len(data)
    entries: list[dict[str, Any]] = []
    for raw in chunks:
        try:
            value = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(value, dict):
            entries.append(value)
    return entries, offset + consumed


def offset_after_lines(path: Path, lines: int) -> int:
    """Byte offset just after the first ``lines`` raw lines (used to migrate version 1 bookkeeping)."""
    offset = 0
    try:
        with path.open("rb") as handle:
            for index, raw in enumerate(handle):
                if index >= lines:
                    break
                offset += len(raw)
    except OSError:
        return 0
    return offset


# --- blocks ----------------------------------------------------------------------------------------------------


def message_blocks(entry: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """The role and content blocks of a transcript entry; a plain string becomes one text block, and an entry without a message gives
    ``('', [])``.
    """
    message = entry.get("message")
    if not isinstance(message, dict):
        return "", []
    role = str(message.get("role") or entry.get("type") or "")
    content = message.get("content")
    if isinstance(content, str):
        return role, [{"type": "text", "text": content}]
    if isinstance(content, list):
        return role, [block for block in content if isinstance(block, dict)]
    return role, []


def preview(value: Any, limit: int = PREVIEW_LIMIT) -> str:
    """A short text for a value: strings as they are, anything else as JSON, cut to ``limit`` characters with ``...``."""
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "..."


def result_text(block: Mapping[str, Any]) -> str:
    """Text of a ``tool_result`` block (a string, or a list of text/image parts)."""
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                parts.append(str(part.get("text") or ""))
            else:
                parts.append(f"[{part.get('type', 'content')}]")
        return "\n".join(parts)
    return "" if content is None else str(content)


def is_real_user_text(entry: Mapping[str, Any], text: str) -> bool:
    """A prompt typed by the user (not a tool result, command caveat or other injected meta message)."""
    return not entry.get("isMeta") and not text.lstrip().startswith("<")


# --- summaries -------------------------------------------------------------------------------------------------


def summarize_entries(entries: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Reduce transcript entries to the facts kept about a session: entry count, title, the user and assistant messages with their
    counts, the models used, the tool calls with previews of their input, tool results and errors, and the amount of thinking.
    """
    user_messages: list[str] = []
    assistant_messages: list[str] = []
    tool_calls: list[dict[str, str]] = []
    tool_results = tool_errors = entry_count = thinking_blocks = thinking_chars = 0
    models: set[str] = set()
    usage: dict[str, int] = {}
    title = ""
    for entry in entries:
        entry_count += 1
        if entry.get("type") == "ai-title" and entry.get("aiTitle"):
            title = str(entry["aiTitle"])
        role, blocks = message_blocks(entry)
        message = entry.get("message")
        if role == "assistant" and isinstance(message, dict):
            if message.get("model"):
                models.add(str(message["model"]))
            if isinstance(message.get("usage"), dict):
                for key, value in message["usage"].items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        usage[key] = usage.get(key, 0) + value
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                text = str(block.get("text") or "")
                if text and role == "user" and is_real_user_text(entry, text):
                    user_messages.append(text[:TEXT_LIMIT])
                elif text and role == "assistant":
                    assistant_messages.append(text[:TEXT_LIMIT])
            elif kind == "thinking":
                thinking_blocks += 1
                thinking_chars += len(str(block.get("thinking") or ""))
            elif kind == "tool_use":
                tool_calls.append({"tool_name": str(block.get("name") or ""), "input_preview": preview(block.get("input"))})
            elif kind == "tool_result":
                tool_results += 1
                if block.get("is_error"):
                    tool_errors += 1
    return {
        "entry_count": entry_count,
        "title": title,
        "user_message_count": len(user_messages),
        "assistant_message_count": len(assistant_messages),
        "user_messages": user_messages,
        "assistant_messages": assistant_messages,
        "models": sorted(models),
        "usage": usage,
        "thinking_blocks": thinking_blocks,
        "thinking_chars": thinking_chars,
        "tools_used": sorted({call["tool_name"] for call in tool_calls if call["tool_name"]}),
        "tool_calls": tool_calls,
        "tool_result_count": tool_results,
        "tool_error_count": tool_errors,
    }


# --- markdown --------------------------------------------------------------------------------------------------


def cut(text: str, limit: int) -> str:
    """``text`` limited to ``limit`` characters; a longer text gets a note saying how much was cut and that the full text is in
    ``transcripts/``.
    """
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[... {len(text) - limit} more characters; the full text is in transcripts/]"


def fenced(text: str, language: str = "") -> str:
    """``text`` in a markdown code fence, with a fence longer than any run of backticks inside it."""
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text}\n{fence}"


def render_markdown(
    entries: Iterable[Mapping[str, Any]], state: dict[str, Any] | None = None, limits: Mapping[str, int] | None = None
) -> str:
    """Readable conversation: prompts, answers, reasoning, and every tool call with its (capped) input and output.

    ``state`` carries ``role`` (last heading written) and ``tool_names`` across calls so that an incremental
    rendering continues seamlessly; it is updated in place.
    """
    state = state if state is not None else {}
    limits = limits or {}
    text_limit = int(limits.get("markdown_text_limit", 20000))
    input_limit = int(limits.get("markdown_tool_input_limit", 2000))
    output_limit = int(limits.get("markdown_tool_output_limit", 4000))
    excluded = set(limits.get("exclude_tools") or [])
    tool_names: dict[str, str] = state.setdefault("tool_names", {})
    parts: list[str] = []

    def heading(role: str, entry: Mapping[str, Any], extra: str = "") -> None:
        if state.get("role") == role:
            return
        state["role"] = role
        stamp = str(entry.get("timestamp") or "")
        label = {"user": "User", "assistant": "Assistant"}[role]
        side = " (subagent)" if entry.get("isSidechain") else ""
        parts.append(f"## {label}{side}{f'  _({stamp})_' if stamp else ''}{extra}\n")

    for entry in entries:
        role, blocks = message_blocks(entry)
        if role not in {"user", "assistant"} or not blocks:
            continue
        if entry.get("isSidechain") and state.get("role") != role:
            state["role"] = None  # a subagent switch always opens a new heading
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                text = str(block.get("text") or "").strip()
                if not text:
                    continue
                if role == "user" and not is_real_user_text(entry, text):
                    heading("user", entry)
                    parts.append(f"_(injected message)_\n\n{fenced(cut(text, 1500))}\n")
                    continue
                heading(role, entry, f"  · {message['model']}" if role == "assistant" and message.get("model") else "")
                parts.append(cut(text, text_limit) + "\n")
            elif kind == "thinking":
                thinking = str(block.get("thinking") or "").strip()
                heading("assistant", entry)
                if thinking:
                    parts.append(f"<details><summary>Reasoning</summary>\n\n{cut(thinking, text_limit)}\n\n</details>\n")
                else:
                    parts.append("_(reasoning block: Claude Code did not store its text)_\n")
            elif kind == "redacted_thinking":
                heading("assistant", entry)
                parts.append("_(reasoning block: redacted)_\n")
            elif kind == "tool_use":
                heading("assistant", entry)
                name = str(block.get("name") or "tool")
                identifier = str(block.get("id") or "")
                if identifier:
                    tool_names[identifier] = name
                    while len(tool_names) > TOOL_NAME_MEMORY:
                        tool_names.pop(next(iter(tool_names)))
                payload = block.get("input")
                body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2, default=str)
                parts.append(f"**Tool call:** `{name}`\n\n{fenced(cut(body, input_limit), 'json')}\n")
            elif kind == "tool_result":
                name = tool_names.get(str(block.get("tool_use_id") or ""), "tool")
                status = "error" if block.get("is_error") else "ok"
                output = result_text(block).strip()
                parts.append(f"**Tool result:** `{name}` ({status})\n")
                if name in excluded:
                    parts.append("_(output omitted: exclude_tools)_\n")
                elif output:
                    parts.append(fenced(cut(output, output_limit)) + "\n")
            elif kind == "image":
                parts.append("_(image)_\n")
    return "\n".join(parts)
