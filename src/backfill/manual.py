# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The manual, generated: man pages, markdown, shell completions and a machine-readable description of the command line.

Everything here is derived from two sources: the live argument parser (``cli.build_parser``), which gives every command, option, choice
and default, and the prose in ``manual_text``. Nothing is copied by hand, so a new option appears in every format the next time the pages
are built, and a test fails when a command has no prose or a committed page differs from what is generated now.

``backfill man`` prints a roff page, ``backfill completion`` a shell script; ``scripts/build_docs.py`` writes the committed copies in
``man/``, ``manual/`` and ``completions/`` and the HTML pages built from the same model.
"""

from __future__ import annotations

import argparse
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backfill import __version__
from backfill import manual_text as prose
from backfill.config import DEFAULTS, MACHINE_ONLY

SETTINGS_PAGE = "backfill.toml"
SHELLS = ("bash", "zsh", "fish")


@dataclass(frozen=True)
class Option:
    """One option or positional argument of a command, as the parser defines it."""

    flags: tuple[str, ...]
    dest: str
    metavar: str = ""
    help: str = ""
    choices: tuple[str, ...] = ()
    default: str = ""
    repeatable: bool = False
    required: bool = False
    positional: bool = False
    nargs: str = ""
    takes_value: bool = False
    path: bool = False

    @property
    def name(self) -> str:
        """The name shown for the option: its longest flag, or the argument's own name."""
        return max(self.flags, key=len) if self.flags else self.dest

    @property
    def value(self) -> str:
        """How its value is shown in a usage line: the choices as ``{a|b}``, else the metavar, else a name derived from its type."""
        if self.choices:
            return "{" + "|".join(self.choices) + "}"
        return self.metavar or self.dest.upper()

    def usage(self) -> str:
        """The option as it appears in a synopsis: brackets for optional, ``...`` for repeatable or several values."""
        if self.positional:
            shown = self.value if self.choices else (self.metavar or self.dest)
            return {"?": f"[{shown}]", "*": f"[{shown} ...]", "+": f"{shown} ..."}.get(self.nargs, shown)
        flag = self.name
        if not self.takes_value:
            body = flag
        elif self.nargs == "?":
            body = f"{flag} [{self.value}]"
        elif self.nargs == "*":
            body = f"{flag} [{self.value} ...]"
        elif self.nargs == "+":
            body = f"{flag} {self.value} ..."
        else:
            body = f"{flag} {self.value}"
        if self.repeatable:
            body += " ..."
        return body if self.required else f"[{body}]"


@dataclass(frozen=True)
class Command:
    """One command: what the parser knows (summary, options, arguments) and what ``manual_text`` adds (description, examples, files)."""

    name: str
    summary: str
    group: str
    group_title: str
    options: tuple[Option, ...] = ()
    arguments: tuple[Option, ...] = ()
    description: str = ""
    examples: tuple[tuple[str, str], ...] = ()
    files: tuple[str, ...] = ()
    see: tuple[str, ...] = ()

    @property
    def internal(self) -> bool:
        """Whether the agents call it, not people."""
        return self.group == "internal"

    def synopsis(self) -> str:
        """The usage line of the command on one line, ``backfill NAME [options] arguments``."""
        parts = ["backfill", self.name, *(o.usage() for o in self.options), *(a.usage() for a in self.arguments)]
        return " ".join(parts)

    def synopsis_lines(self, width: int = 78) -> str:
        """The usage line wrapped between options (never inside one) at ``width`` columns, continuation lines indented."""
        items = [f"backfill {self.name}", *(o.usage() for o in self.options), *(a.usage() for a in self.arguments)]
        lines, line = [], ""
        for item in items:
            if line and len(line) + 1 + len(item) > width:
                lines.append(line)
                line = "    " + item
            else:
                line = f"{line} {item}" if line else item
        lines.append(line)
        return "\n".join(lines)


@dataclass(frozen=True)
class Manual:
    """The whole command line: the global options and every command, in the order of the manual."""

    version: str
    global_options: tuple[Option, ...]
    commands: dict[str, Command] = field(default_factory=dict)

    def page_names(self) -> list[str]:
        """Every manual page: the main page, each command, and the settings file."""
        return ["backfill", *self.commands, SETTINGS_PAGE]


def _switch(action: argparse.Action) -> bool:
    return isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction))


def _default_text(action: argparse.Action) -> str:
    value = action.default
    if _switch(action) or value in (None, "", [], argparse.SUPPRESS) or isinstance(action, argparse._AppendAction):
        return ""
    return str(value)


def _option(action: argparse.Action) -> Option:
    flags = tuple(action.option_strings)
    meta = action.metavar
    metavar = " ".join(meta) if isinstance(meta, tuple) else (meta or "")
    if not metavar and flags and not _switch(action) and not action.choices:
        metavar = "PATH" if action.type is Path else "N" if action.type is int else action.dest.upper().replace("_", "-")
    if action.nargs == 2 and not metavar:
        metavar = "A B"
    path = action.type is Path or metavar in ("FILE", "DIR", "PATH")
    return Option(
        flags=flags,
        dest=action.dest,
        metavar=metavar,
        help=action.help or "",
        choices=tuple(str(c) for c in action.choices) if action.choices else (),
        default=_default_text(action),
        repeatable=isinstance(action, argparse._AppendAction),
        required=bool(action.required) and bool(flags),
        positional=not flags,
        nargs=str(action.nargs) if action.nargs not in (None, 1) else "",
        takes_value=bool(flags) and not _switch(action),
        path=path,
    )


def _options_of(parser: argparse.ArgumentParser) -> tuple[list[Option], list[Option]]:
    options, arguments = [], []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue
        (arguments if not action.option_strings else options).append(_option(action))
    return options, arguments


def introspect(parser: argparse.ArgumentParser | None = None) -> Manual:
    """Read the command line from the live parser and join it with the prose, in the order of ``manual_text.GROUPS``."""
    if parser is None:
        from backfill.cli import build_parser

        parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    summaries = {a.dest: a.help or "" for a in sub._choices_actions}
    group_of = {name: (key, title) for key, title, names in prose.GROUPS for name in names}
    commands: dict[str, Command] = {}
    for key, _title, names in prose.GROUPS:
        for name in names:
            if name not in sub.choices:
                continue
            options, arguments = _options_of(sub.choices[name])
            text = prose.COMMANDS.get(name, {})
            commands[name] = Command(
                name=name,
                summary=summaries.get(name, ""),
                group=key,
                group_title=group_of[name][1],
                options=tuple(options),
                arguments=tuple(arguments),
                description=text.get("description", ""),
                examples=tuple(text.get("examples", ())),
                files=tuple(text.get("files", ())),
                see=tuple(text.get("see", ())),
            )
    for name in sub.choices:  # a command missing from the groups is still listed; the tests fail until it is placed
        if name not in commands:
            options, arguments = _options_of(sub.choices[name])
            commands[name] = Command(name, summaries.get(name, ""), "other", "Other", tuple(options), tuple(arguments))
    global_options, _ = _options_of(parser)
    return Manual(__version__, tuple(global_options), commands)


# --- the small markup of manual_text -------------------------------------------------------------------------------------


def parse_blocks(text: str) -> list[tuple[str, Any]]:
    """Split prose into blocks: ``("p", text)``, ``("ul", [items])`` and ``("pre", text)``; single newlines inside a block are wrapping."""
    blocks: list[tuple[str, Any]] = []
    lines = text.strip("\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
        elif line.startswith("```"):
            index += 1
            body = []
            while index < len(lines) and not lines[index].startswith("```"):
                body.append(lines[index])
                index += 1
            index += 1
            blocks.append(("pre", "\n".join(body)))
        elif line.startswith("- "):
            items: list[str] = []
            while index < len(lines) and lines[index].strip() and not lines[index].startswith("```"):
                if lines[index].startswith("- "):
                    items.append(lines[index][2:].strip())
                else:
                    items[-1] += " " + lines[index].strip()
                index += 1
            blocks.append(("ul", items))
        else:
            paragraph = []
            while index < len(lines) and lines[index].strip() and not lines[index].startswith(("```", "- ")):
                paragraph.append(lines[index].strip())
                index += 1
            blocks.append(("p", " ".join(paragraph)))
    return blocks


def sentence(text: str) -> str:
    """An option's help as a sentence: first letter capitalised, a full stop at the end."""
    text = text.strip()
    if not text:
        return text
    if not re.match(r"[a-z][a-z\-]*: ", text):  # "auto: those found" names a choice; it is not the start of a sentence
        text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?", ":")) else text + "."


# --- roff ----------------------------------------------------------------------------------------------------------------


def roff_escape(text: str) -> str:
    """Escape text for roff: backslashes, and hyphens as minus signs so that options can be copied from the page."""
    return text.replace("\\", "\\\\").replace("-", "\\-")


def roff_inline(text: str) -> str:
    """Text with `code` spans as bold, escaped for roff."""
    parts = text.split("`")
    out = []
    for position, part in enumerate(parts):
        out.append(f"\\fB{roff_escape(part)}\\fR" if position % 2 and part else roff_escape(part))
    return "".join(out)


def _safe(line: str) -> str:
    return "\\&" + line if line.startswith((".", "'")) else line


def roff_blocks(text: str) -> list[str]:
    """Prose as roff lines: paragraphs, bullet lists and preformatted blocks."""
    out: list[str] = []
    for kind, payload in parse_blocks(text):
        if kind == "p":
            out += [".PP", _safe(roff_inline(payload))]
        elif kind == "ul":
            for item in payload:
                out += [".IP \\(bu 2", _safe(roff_inline(item))]
        else:
            out += [".PP", ".RS 4", ".nf"]
            out += [_safe(roff_escape(line)) for line in payload.split("\n")]
            out += [".fi", ".RE"]
    return out


def _wrap(lines: list[str], width: int = 78) -> list[str]:
    """Wrap the running text of a roff page at ``width`` columns. Macro lines, preformatted blocks, the line after ``.TP`` (the tag)
    and the NAME line stay as they are; a continuation line never starts with a dot or an apostrophe."""
    out: list[str] = []
    literal = False
    previous = ""
    for line in lines:
        if line == ".nf":
            literal = True
        elif line == ".fi":
            literal = False
        if line == ".PP" and previous.startswith((".SH", ".SS")):  # a paragraph macro right after a heading is redundant (mandoc warns)
            continue
        keep = literal or line.startswith(".") or previous in (".TP", ".SH NAME") or len(line) <= width
        if keep:
            out.append(line)
        else:
            out += [_safe(part) for part in textwrap.wrap(line, width, break_long_words=False, break_on_hyphens=False)]
        previous = line
    return out


def _th(title: str, section: int) -> list[str]:
    return [".\\\" Generated by `backfill man`; do not edit.", f'.TH "{title.upper()}" {section} "{prose.DATE}" "backfill {__version__}" "backfill Manual"']


def _option_lines(option: Option) -> list[str]:
    head = ", ".join(f"\\fB{roff_escape(f)}\\fR" for f in sorted(option.flags, key=len)) if option.flags else f"\\fI{roff_escape(option.dest)}\\fR"
    if option.positional and option.choices:
        head = f"\\fI{roff_escape(option.value)}\\fR"
    if option.takes_value:
        value = f"[{option.value}]" if option.nargs == "?" else option.value
        head += f" \\fI{roff_escape(value)}\\fR"
    body = sentence(option.help) if option.help else ""
    if option.default and "default" not in option.help.lower():
        body += f" Default: {option.default}."
    return [".TP", head, _safe(roff_inline(body.strip()))]


def _example_lines(examples: tuple[tuple[str, str], ...]) -> list[str]:
    out: list[str] = []
    for command, meaning in examples:
        out += [".TP", _safe(f"\\fB{roff_escape(command)}\\fR"), _safe(roff_inline(meaning))]
    return out


def roff_command(manual: Manual, name: str) -> str:
    """The manual page ``backfill-NAME(1)`` of one command."""
    cmd = manual.commands[name]
    page = f"backfill-{name}"
    out = _th(page, 1)
    out += [".SH NAME", f"{roff_escape(page)} \\- {roff_escape(cmd.summary)}"]
    out += [".SH SYNOPSIS", f"\\fBbackfill {roff_escape(name)}\\fR " + roff_escape(" ".join(p for p in [*(o.usage() for o in cmd.options), *(a.usage() for a in cmd.arguments)]))]
    out += [".SH DESCRIPTION"] + roff_blocks(cmd.description or sentence(cmd.summary))
    if cmd.arguments:
        out += [".SH ARGUMENTS"]
        for argument in cmd.arguments:
            out += _option_lines(argument)
    if cmd.options:
        out += [".SH OPTIONS"]
        for option in cmd.options:
            out += _option_lines(option)
    out += [".SH EXIT STATUS"] + roff_blocks(prose.EXIT_STATUS)
    if cmd.files:
        out += [".SH FILES"]
        for item in cmd.files:
            out += [".IP \\(bu 2", _safe(roff_inline(item))]
    if cmd.examples:
        out += [".SH EXAMPLES"] + _example_lines(cmd.examples)
    related = [f"\\fBbackfill\\-{roff_escape(s)}\\fR(1)" if s != SETTINGS_PAGE else "\\fBbackfill.toml\\fR(5)" for s in cmd.see]
    out += [".SH SEE ALSO", ", ".join(["\\fBbackfill\\fR(1)", *related])]
    return "\n".join(_wrap(out)) + "\n"


def roff_main(manual: Manual) -> str:
    """The main manual page ``backfill(1)``: overview, every command by group, global options, environment, files."""
    out = _th("backfill", 1)
    out += [".SH NAME", f"backfill \\- {roff_escape(prose.SUMMARY[0].lower() + prose.SUMMARY[1:].rstrip('.'))}"]
    glob = " ".join(o.usage() for o in manual.global_options)
    out += [".SH SYNOPSIS", f"\\fBbackfill\\fR {roff_escape(glob)} \\fIcommand\\fR [\\fIoptions\\fR]"]
    out += [".SH DESCRIPTION"] + roff_blocks(prose.OVERVIEW)
    out += [".SH COMMANDS"]
    for _key, title, names in prose.GROUPS:
        present = [n for n in names if n in manual.commands]
        if not present:
            continue
        out += [f".SS {roff_escape(title)}"]
        for name in present:
            out += [".TP", f"\\fBbackfill\\-{roff_escape(name)}\\fR(1)", _safe(roff_inline(sentence(manual.commands[name].summary)))]
    out += [".SH OPTIONS"] + roff_blocks(prose.COMMON_OPTIONS)
    for option in manual.global_options:
        out += _option_lines(option)
    out += [".SH EXIT STATUS"] + roff_blocks(prose.EXIT_STATUS)
    out += [".SH ENVIRONMENT"]
    for variable, meaning in prose.ENVIRONMENT:
        out += [".TP", f"\\fB{roff_escape(variable)}\\fR", _safe(roff_inline(meaning))]
    out += [".SH FILES"]
    for path, meaning in prose.FILES:
        out += [".TP", roff_inline(path), _safe(roff_inline(meaning))]
    out += [".SH REPORTING BUGS", "Open an issue with the output of \\fBbackfill version\\fR, your operating system and the output of \\fBbackfill doctor\\fR."]
    out += [".SH COPYRIGHT", roff_escape(prose.COPYRIGHT) + ". Released under the " + roff_escape(prose.LICENSE) + " license."]
    out += [".SH SEE ALSO", "\\fBbackfill.toml\\fR(5), " + ", ".join(f"\\fBbackfill\\-{roff_escape(n)}\\fR(1)" for n in ("install", "doctor", "sync", "mine", "handoff"))]
    return "\n".join(_wrap(out)) + "\n"


def toml_value(value: Any) -> str:
    """A default value as it is written in a TOML file."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    return str(value)


def settings_rows() -> list[tuple[str, str, str, str]]:
    """Every setting as ``(section, key, default as TOML, description)``; keys at the top of the file have an empty section."""
    rows: list[tuple[str, str, str, str]] = []
    for key, value in DEFAULTS.items():
        if isinstance(value, dict):
            for inner, default in value.items():
                rows.append((key, inner, toml_value(default), prose.CONFIG.get(f"{key}.{inner}", "")))
        else:
            rows.append(("", key, toml_value(value), prose.CONFIG.get(key, "")))
    return rows


def roff_settings(manual: Manual) -> str:
    """The manual page ``backfill.toml(5)``: where settings come from, every key with its default, the presets and an example."""
    out = _th(SETTINGS_PAGE, 5)
    out += [".SH NAME", "backfill.toml \\- settings of backfill for a project or a machine"]
    out += [".SH DESCRIPTION"] + roff_blocks(prose.SETTINGS_FILE["description"])
    out += [".SH SETTINGS"]
    section = None
    for sect, key, default, meaning in settings_rows():
        if sect != section:
            out += [f".SS {roff_escape('[' + sect + ']') if sect else 'Top level'}"]
            section = sect
        out += [".TP", f"\\fB{roff_escape(key)}\\fR = \\fI{roff_escape(default)}\\fR", _safe(roff_inline(meaning))]
    out += [".SS Machine config only", ".TP", "\\fBmode\\fR = \\fI\"all\"\\fR", "\\fBall\\fR logs every project; \\fBopt\\-in\\fR logs only projects that have a project file."]
    out += [".SH PRESETS"] + roff_blocks(prose.SETTINGS_FILE["presets"])
    out += [".SH EXAMPLES"] + roff_blocks(prose.SETTINGS_FILE["example"])
    out += [".SH FILES", ".IP \\(bu 2", "\\fB.agents/backfill.toml\\fR", ".IP \\(bu 2", "\\fB~/.backfill/config.toml\\fR"]
    out += [".SH SEE ALSO", "\\fBbackfill\\fR(1), \\fBbackfill\\-init\\fR(1), \\fBbackfill\\-config\\fR(1)"]
    return "\n".join(_wrap(out)) + "\n"


def roff_page(manual: Manual, name: str) -> str:
    """The roff source of a page by name: ``backfill``, a command, or ``backfill.toml``."""
    if name == "backfill":
        return roff_main(manual)
    if name == SETTINGS_PAGE:
        return roff_settings(manual)
    if name not in manual.commands:
        raise ValueError(f"no manual page '{name}' (see `backfill man --list`)")
    return roff_command(manual, name)


def page_file(name: str) -> str:
    """The path of a page below ``man/``."""
    if name == "backfill":
        return "man1/backfill.1"
    if name == SETTINGS_PAGE:
        return "man5/backfill.toml.5"
    return f"man1/backfill-{name}.1"


# --- markdown --------------------------------------------------------------------------------------------------------------


def markdown_blocks(text: str) -> list[str]:
    """Prose as markdown lines (the markup of ``manual_text`` already is markdown)."""
    out: list[str] = []
    for kind, payload in parse_blocks(text):
        if kind == "p":
            out += [payload, ""]
        elif kind == "ul":
            out += [f"- {item}" for item in payload] + [""]
        else:
            out += ["```text", payload, "```", ""]
    return out


def _option_markdown(option: Option) -> list[str]:
    heads = ", ".join(f"`{f}`" for f in sorted(option.flags, key=len)) if option.flags else f"`{option.value if option.choices else option.dest}`"
    if option.takes_value:
        heads += f" `{'[' + option.value + ']' if option.nargs == '?' else option.value}`"
    body = sentence(option.help)
    if option.default and "default" not in option.help.lower():
        body += f" Default: `{option.default}`."
    return [f"- {heads}: {body}".rstrip()]


def markdown_command(manual: Manual, name: str) -> str:
    """The reference page of one command in markdown."""
    cmd = manual.commands[name]
    out = [f"# backfill {name}", "", sentence(cmd.summary), "", "## Synopsis", "", "```text", cmd.synopsis_lines(), "```", "", "## Description", ""]
    out += markdown_blocks(cmd.description or sentence(cmd.summary))
    if cmd.arguments:
        out += ["## Arguments", ""]
        for argument in cmd.arguments:
            out += _option_markdown(argument)
        out.append("")
    if cmd.options:
        out += ["## Options", ""]
        for option in cmd.options:
            out += _option_markdown(option)
        out.append("")
    out += ["## Exit status", ""] + markdown_blocks(prose.EXIT_STATUS)
    if cmd.files:
        out += ["## Files", ""] + [f"- {item}" for item in cmd.files] + [""]
    if cmd.examples:
        out += ["## Examples", ""]
        for command, meaning in cmd.examples:
            out += ["```sh", command, "```", "", sentence(meaning), ""]
    related = [f"[backfill {s}]({s}.md)" if s != SETTINGS_PAGE else "[backfill.toml](../configuration.md)" for s in cmd.see]
    out += ["## See also", "", ", ".join(["[the command index](../index.md)", *related]), ""]
    return "\n".join(out)


def markdown_index(manual: Manual) -> str:
    """The front page in markdown: overview, the commands by group, and links to the settings and the environment."""
    out = ["# backfill manual", "", f"Version {manual.version}. {prose.SUMMARY}", ""] + markdown_blocks(prose.OVERVIEW)
    out += ["## Commands", ""]
    for _key, title, names in prose.GROUPS:
        present = [n for n in names if n in manual.commands]
        if present:
            out += [f"### {title}", ""] + [f"- [`backfill {n}`](commands/{n}.md): {sentence(manual.commands[n].summary)}" for n in present] + [""]
    out += ["## Global options", ""] + markdown_blocks(prose.COMMON_OPTIONS)
    for option in manual.global_options:
        out += _option_markdown(option)
    out += ["", "## Exit status", ""] + markdown_blocks(prose.EXIT_STATUS)
    out += ["## More", "", "- [Settings (`backfill.toml`)](configuration.md)", "- [Environment variables](environment.md)", "- [Files](environment.md#files)", ""]
    return "\n".join(out)


def markdown_configuration(manual: Manual) -> str:
    """The settings reference in markdown: where they come from, every key with its default, the presets and an example."""
    out = ["# Settings: backfill.toml", ""] + markdown_blocks(prose.SETTINGS_FILE["description"])
    section = None
    for sect, key, default, meaning in settings_rows():
        if sect != section:
            out += ["", f"## {'[' + sect + ']' if sect else 'Top level'}", "", "| Key | Default | Meaning |", "|---|---|---|"]
            section = sect
        out.append(f"| `{key}` | `{default}` | {meaning} |")
    out += ["", "## Machine config only", "", "| Key | Default | Meaning |", "|---|---|---|",
            "| `mode` | `\"all\"` | `all` logs every project; `opt-in` logs only projects that have a project file. |", "", "## Presets", ""]
    out += markdown_blocks(prose.SETTINGS_FILE["presets"]) + ["## Example", ""] + markdown_blocks(prose.SETTINGS_FILE["example"])
    return "\n".join(out)


def markdown_environment(manual: Manual) -> str:
    """The environment variables and files in markdown."""
    out = ["# Environment and files", "", "## Environment variables", "", "| Variable | Effect |", "|---|---|"]
    out += [f"| `{name}` | {meaning} |" for name, meaning in prose.ENVIRONMENT]
    out += ["", "## Files", "", "| Path | What it is |", "|---|---|"] + [f"| {path} | {meaning} |" for path, meaning in prose.FILES] + [""]
    return "\n".join(out)


# --- machine-readable ------------------------------------------------------------------------------------------------------


def _option_dict(option: Option) -> dict[str, Any]:
    return {
        "name": option.name,
        "flags": list(option.flags),
        "positional": option.positional,
        "value": option.value if (option.takes_value or option.positional) else None,
        "choices": list(option.choices),
        "default": option.default or None,
        "repeatable": option.repeatable,
        "required": option.required,
        "path": option.path,
        "help": sentence(option.help),
    }


def to_dict(manual: Manual) -> dict[str, Any]:
    """The command line as plain data: what an agent needs to call every command correctly, with its options, choices, defaults and examples."""
    return {
        "name": "backfill",
        "version": manual.version,
        "summary": prose.SUMMARY,
        "license": prose.LICENSE,
        "global_options": [_option_dict(o) for o in manual.global_options],
        "exit_status": {"0": "success", "1": "the command ran but found a problem", "2": "invalid command line or input"},
        "commands": [
            {
                "name": c.name,
                "summary": sentence(c.summary),
                "group": c.group,
                "internal": c.internal,
                "synopsis": c.synopsis(),
                "description": [{"type": kind, "content": payload} for kind, payload in parse_blocks(c.description)],
                "options": [_option_dict(o) for o in c.options],
                "arguments": [_option_dict(a) for a in c.arguments],
                "examples": [{"command": command, "meaning": sentence(meaning)} for command, meaning in c.examples],
                "files": list(c.files),
                "see_also": list(c.see),
            }
            for c in manual.commands.values()
        ],
        "settings": [{"section": s, "key": k, "default": d, "description": m} for s, k, d, m in settings_rows()]
        + [{"section": "", "key": "mode", "default": '"all"', "description": "Machine config only: all or opt-in."}],
        "machine_only_keys": sorted(MACHINE_ONLY),
        "environment": [{"name": n, "description": m} for n, m in prose.ENVIRONMENT],
    }


# --- shell completion --------------------------------------------------------------------------------------------------------


def _words(cmd: Command) -> str:
    flags = [f for o in cmd.options for f in sorted(o.flags, key=len)]
    return " ".join(flags)


def completion_bash(manual: Manual) -> str:
    """A bash completion script: commands, each command's options, fixed choices, and file names after path options."""
    names = " ".join(manual.commands)
    glob = " ".join(f for o in manual.global_options for f in o.flags)
    lines = [
        "# bash completion for backfill. Generated by `backfill completion bash`; do not edit.",
        "_backfill() {",
        "    local cur prev cmd i",
        "    COMPREPLY=()",
        '    cur="${COMP_WORDS[COMP_CWORD]}"',
        '    prev="${COMP_WORDS[COMP_CWORD-1]}"',
        '    cmd=""',
        '    for ((i = 1; i < COMP_CWORD; i++)); do',
        '        case "${COMP_WORDS[i]}" in',
        f"            {'|'.join(manual.commands)}) cmd=\"${{COMP_WORDS[i]}}\"; break ;;",
        "        esac",
        "    done",
        '    if [[ -z "$cmd" ]]; then',
        f'        COMPREPLY=($(compgen -W "{names} {glob}" -- "$cur"))',
        "        return",
        "    fi",
        '    case "$cmd:$prev" in',
    ]
    for cmd in manual.commands.values():
        for option in cmd.options:
            if not option.takes_value:
                continue
            pattern = "|".join(f"{cmd.name}:{f}" for f in option.flags)
            if option.choices:
                lines.append(f'        {pattern}) COMPREPLY=($(compgen -W "{" ".join(option.choices)}" -- "$cur")); return ;;')
            elif option.path:
                lines.append(f'        {pattern}) COMPREPLY=($(compgen -f -- "$cur")); return ;;')
    lines += [
        '        *:--claude-home|*:--codex-home|*:--shared-root) COMPREPLY=($(compgen -d -- "$cur")); return ;;',
        "    esac",
        '    case "$cmd" in',
    ]
    for cmd in manual.commands.values():
        extra = " ".join(c for a in cmd.arguments for c in a.choices)
        lines.append(f'        {cmd.name}) COMPREPLY=($(compgen -W "{_words(cmd)} {extra}" -- "$cur")) ;;'.replace("  ", " "))
    lines += ["    esac", "}", "complete -F _backfill backfill", ""]
    return "\n".join(lines)


def _zsh(text: str) -> str:
    return text.replace("'", "'\\''").replace("[", "\\[").replace("]", "\\]").replace(":", "\\:").replace("`", "")


def completion_zsh(manual: Manual) -> str:
    """A zsh completion script (``_backfill``) with descriptions for every command and option."""
    lines = [
        "#compdef backfill",
        "# zsh completion for backfill. Generated by `backfill completion zsh`; do not edit.",
        "_backfill() {",
        "  local context state state_descr line",
        "  typeset -A opt_args",
        "  local -a commands",
        "  commands=(",
    ]
    lines += [f"    '{c.name}:{_zsh(sentence(c.summary))}'" for c in manual.commands.values()]
    lines += [
        "  )",
        "  _arguments -C \\",
        "    '--claude-home=[Claude config directory]:directory:_files -/' \\",
        "    '--codex-home=[Codex home]:directory:_files -/' \\",
        "    '--shared-root=[backfill data directory]:directory:_files -/' \\",
        "    '1: :->command' \\",
        "    '*:: :->args'",
        "  case $state in",
        "    command) _describe -t commands 'backfill command' commands ;;",
        "    args)",
        "      case $words[1] in",
    ]
    for cmd in manual.commands.values():
        specs: list[str] = []
        for option in cmd.options:
            helptext = _zsh(sentence(option.help))
            for flag in option.flags:
                if not option.takes_value:
                    specs.append(f"'{flag}[{helptext}]'")
                elif option.choices:
                    specs.append(f"'{flag}=[{helptext}]:value:({' '.join(option.choices)})'")
                elif option.path:
                    specs.append(f"'{flag}=[{helptext}]:path:_files'")
                else:
                    specs.append(f"'{flag}=[{helptext}]:value:'")
        for position, argument in enumerate(cmd.arguments, 1):
            if argument.choices:
                specs.append(f"'{position}:{argument.dest}:({' '.join(argument.choices)})'")
            elif argument.path:
                specs.append(f"'{position}:{argument.dest}:_files'")
        if specs:
            lines.append(f"        {cmd.name}) _arguments \\")
            lines += [f"          {spec} \\" for spec in specs[:-1]] + [f"          {specs[-1]} ;;"]
        else:
            lines.append(f"        {cmd.name}) ;;")
    lines += ["      esac ;;", "  esac", "}", '_backfill "$@"', ""]
    return "\n".join(lines)


def _fish(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'").replace("`", "")


def completion_fish(manual: Manual) -> str:
    """A fish completion script with descriptions for every command and option."""
    lines = [
        "# fish completion for backfill. Generated by `backfill completion fish`; do not edit.",
        "complete -c backfill -f",
        "complete -c backfill -l claude-home -r -F -d 'Claude config directory'",
        "complete -c backfill -l codex-home -r -F -d 'Codex home'",
        "complete -c backfill -l shared-root -r -F -d 'backfill data directory'",
    ]
    for cmd in manual.commands.values():
        lines.append(f"complete -c backfill -n __fish_use_subcommand -a {cmd.name} -d '{_fish(sentence(cmd.summary))}'")
    for cmd in manual.commands.values():
        condition = f"-n '__fish_seen_subcommand_from {cmd.name}'"
        for argument in cmd.arguments:
            if argument.choices:
                lines.append(f"complete -c backfill {condition} -a '{' '.join(argument.choices)}'")
        for option in cmd.options:
            parts = [f"complete -c backfill {condition}"]
            for flag in option.flags:
                parts.append(f"-l {flag[2:]}" if flag.startswith("--") else f"-s {flag[1:]}")
            if option.takes_value:
                parts.append("-r")
                if option.choices:
                    parts.append(f"-x -a '{' '.join(option.choices)}'")
                elif option.path:
                    parts.append("-F")
            parts.append(f"-d '{_fish(sentence(option.help))}'")
            lines.append(" ".join(parts))
    lines.append("")
    return "\n".join(lines)


def completion(manual: Manual, shell: str) -> str:
    """The completion script for ``bash``, ``zsh`` or ``fish``; raises ``ValueError`` for another shell."""
    if shell == "bash":
        return completion_bash(manual)
    if shell == "zsh":
        return completion_zsh(manual)
    if shell == "fish":
        return completion_fish(manual)
    raise ValueError(f"unknown shell '{shell}' (choose from {', '.join(SHELLS)})")


def page_names_for(manual: Manual) -> list[str]:
    """The names of the pages ``backfill man`` can print, in the order of the manual."""
    return manual.page_names()


def command_names() -> list[str]:
    """The names a ``backfill man`` page can have: the main page, every command, and the settings file."""
    return ["backfill", *(n for _k, _t, names in prose.GROUPS for n in names), SETTINGS_PAGE]


def slug(text: str) -> str:
    """An anchor-safe name for a heading or option."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
