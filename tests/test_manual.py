# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The manual: the prose covers every command, setting and environment variable the code has, every example runs through the real
parser, the generated pages are valid and current, and ``backfill man`` and ``backfill completion`` work."""

from __future__ import annotations

import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from backfill import cli, manual
from backfill import manual_text as prose
from backfill.config import DEFAULTS

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def model():
    return manual.introspect()


@pytest.fixture(scope="module")
def builder():
    spec = importlib.util.spec_from_file_location("build_docs", ROOT / "scripts" / "build_docs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_docs"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def built(model, builder):
    return builder.build(model)


def parser_commands():
    sub = next(a for a in cli.build_parser()._actions if a.__class__.__name__ == "_SubParsersAction")
    return list(sub.choices)


def test_every_command_is_grouped_and_has_prose(model):
    grouped = [name for _key, _title, names in prose.GROUPS for name in names]
    assert sorted(grouped) == sorted(parser_commands()), "every command must sit in exactly one group of manual_text.GROUPS"
    assert set(prose.COMMANDS) == set(parser_commands()), "manual_text.COMMANDS must describe every command and nothing else"
    for name, text in prose.COMMANDS.items():
        assert text["description"].strip(), name
        assert text["examples"], f"{name} needs an example"
        for target in text.get("see", ()):
            assert target in model.commands or target == manual.SETTINGS_PAGE, f"{name}: see-also '{target}' is not a page"


def test_every_example_runs_through_the_real_parser():
    for name, text in prose.COMMANDS.items():
        for command, meaning in text["examples"]:
            assert command.startswith("backfill "), (name, command)
            assert meaning.strip(), (name, command)
            argv = shlex.split(re.split(r" [|>] ", command)[0])[1:]
            cli.parse(argv)  # raises SystemExit on a command line the parser rejects


def test_every_option_appears_in_every_format(model, built):
    for cmd in model.commands.values():
        roff = built[f"man/man1/backfill-{cmd.name}.1"]
        markdown = built[f"manual/commands/{cmd.name}.md"]
        page = built[f"manual/commands/{cmd.name}.html"]
        for option in [*cmd.options, *cmd.arguments]:
            for flag in option.flags:
                assert manual.roff_escape(flag) in roff, (cmd.name, flag)
                assert flag in markdown and flag in page, (cmd.name, flag)
            assert option.help.split()[0].strip("`") != "" if option.help else True


def test_every_setting_is_described_and_no_description_is_stale():
    keys = {f"{section}.{key}" if section else key for section, key, _default, _text in manual.settings_rows()}
    assert set(prose.CONFIG) == keys, f"settings without text: {sorted(keys - set(prose.CONFIG))}; text without a setting: {sorted(set(prose.CONFIG) - keys)}"
    assert {k for k in DEFAULTS if not isinstance(DEFAULTS[k], dict)} | {f"{s}.{k}" for s, v in DEFAULTS.items() if isinstance(v, dict) for k in v} == keys


def test_every_environment_variable_the_source_reads_is_documented():
    documented = {name for name, _meaning in prose.ENVIRONMENT}
    used: set[str] = set()
    for path in (ROOT / "src" / "backfill").rglob("*.py"):
        if path.name in ("manual.py", "manual_text.py"):
            continue
        used |= set(re.findall(r"""["']((?:BACKFILL|CLAUDE|CODEX)_[A-Z_]+|CLAUDECODE)["']""", path.read_text(encoding="utf-8")))
    assert used - documented == set(), f"read by the code but not in manual_text.ENVIRONMENT: {sorted(used - documented)}"
    assert documented - used == set(), f"documented but not read by the code: {sorted(documented - used)}"


def test_generated_files_are_current(builder, built):
    stale = sorted(p for p, text in built.items() if not (ROOT / p).is_file() or (ROOT / p).read_text(encoding="utf-8") != text)
    leftover = sorted(builder.existing(ROOT) - set(built))
    assert not stale and not leftover, f"run `python scripts/build_docs.py`; stale: {stale[:5]}, no longer generated: {leftover[:5]}"


def test_man_pages_pass_the_linter(model, tmp_path):
    if not shutil.which("mandoc"):
        pytest.skip("mandoc is not installed")
    for name in model.page_names():
        page = tmp_path / Path(manual.page_file(name)).name
        page.write_text(manual.roff_page(model, name), encoding="utf-8")
        done = subprocess.run(["mandoc", "-Tlint", "-Wwarning", str(page)], capture_output=True, text=True, check=False)
        assert not done.stdout.strip() and not done.stderr.strip(), f"{name}: {done.stdout}{done.stderr}"


class Checker(HTMLParser):
    VOID = {"meta", "link", "br", "hr", "img", "input"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.ids: set[str] = set()
        self.links: list[str] = []
        self.problems: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            if attrs["id"] in self.ids:
                self.problems.append(f"duplicate id {attrs['id']}")
            self.ids.add(attrs["id"])
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.problems.append(f"unexpected </{tag}>")
        else:
            self.stack.pop()


def test_html_is_well_formed_and_every_link_and_anchor_resolves(built):
    pages = {}
    for path, text in built.items():
        if path.endswith(".html"):
            checker = Checker()
            checker.feed(text)
            checker.close()
            if checker.stack:
                checker.problems.append(f"unclosed {checker.stack}")
            assert not checker.problems, (path, checker.problems)
            assert text.startswith("<!doctype html>") and '<html lang="en">' in text and "<title>" in text and 'name="description"' in text, path
            pages[path] = checker
    assert len(pages) == len(parser_commands()) + 3
    for path, checker in pages.items():
        for href in checker.links:
            if re.match(r"(https?:|mailto:)", href):
                continue
            target, _, fragment = href.partition("#")
            resolved = (Path(path).parent / target).as_posix() if target else path
            resolved = str(Path(resolved)).replace("\\", "/")
            parts: list[str] = []
            for part in resolved.split("/"):
                if part == "..":
                    parts.pop()
                elif part != ".":
                    parts.append(part)
            resolved = "/".join(parts)
            assert resolved in built, (path, href)
            if fragment and resolved.endswith(".html"):
                assert fragment in pages[resolved].ids, (path, href)


def test_machine_readable_files(model, built):
    data = json.loads(built["manual/commands.json"])
    assert data["version"] == model.version and [c["name"] for c in data["commands"]] == list(model.commands)
    for command in data["commands"]:
        assert command["synopsis"].startswith(f"backfill {command['name']}") and command["examples"] and command["description"]
    install = next(c for c in data["commands"] if c["name"] == "install")
    agent = next(o for o in install["options"] if o["name"] == "--agent")
    assert agent["choices"] == ["auto", "all", "claude", "codex"] and agent["default"] == "auto"
    assert any(o["name"] == "--output" and o["required"] for o in next(c for c in data["commands"] if c["name"] == "export")["options"])
    llms = built["manual/llms.txt"]
    assert llms.startswith("# backfill\n\n> ") and all(f"(commands/{name}.md)" in llms for name in model.commands)
    full = built["manual/llms-full.txt"]
    assert all(f"# backfill {name}\n" in full for name in model.commands)


def test_completion_scripts_cover_every_command_and_pass_a_syntax_check(model, tmp_path):
    for shell, tool, flag in (("bash", "bash", "-n"), ("zsh", "zsh", "-n"), ("fish", "fish", "--no-execute")):
        script = manual.completion(model, shell)
        assert all(name in script for name in model.commands), shell
        assert "agent" in script and "claude-home" in script  # fish writes the long options as `-l agent`
        if shutil.which(tool) and sys.platform != "win32":  # a Windows runner's bash can be a stub that cannot read a script; the text checks above still run
            path = tmp_path / f"complete.{shell}"
            path.write_text(script, encoding="utf-8")
            done = subprocess.run([tool, flag, str(path)], capture_output=True, text=True, check=False)
            assert done.returncode == 0, f"{shell}: {done.stderr}"
    with pytest.raises(ValueError):
        manual.completion(model, "powershell")


def test_man_and_completion_commands(capsys):
    assert cli.main(["man", "install"]) == 0
    page = capsys.readouterr().out
    assert page.startswith(".\\\" Generated") and ".TH \"BACKFILL-INSTALL\" 1" in page and "\\-\\-dry\\-run" in page
    assert cli.main(["man", "--list"]) == 0
    listing = capsys.readouterr().out.split()
    assert listing[0] == "backfill" and "install" in listing and "backfill.toml" in listing
    assert cli.main(["man"]) == 0 and ".TH \"BACKFILL\" 1" in capsys.readouterr().out
    assert cli.main(["man", "backfill.toml"]) == 0 and ".TH \"BACKFILL.TOML\" 5" in capsys.readouterr().out
    assert cli.main(["completion", "bash"]) == 0 and "complete -F _backfill backfill" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.parse(["completion", "powershell"])
    with pytest.raises(SystemExit):
        cli.parse(["man", "no-such-page"])


def test_roff_text_is_escaped():
    assert manual.roff_escape("--dry-run a\\b") == "\\-\\-dry\\-run a\\\\b"
    assert manual.roff_inline("run `backfill sync` now") == "run \\fBbackfill sync\\fR now"
    roff = "\n".join(manual.roff_blocks(".dot start\n\n- item\n\n```\n.not a macro\n```"))
    assert roff.splitlines()[1].startswith("\\&.dot") and "\\&.not a macro" in roff


def test_markup_blocks_and_option_usage():
    blocks = manual.parse_blocks("one\ntwo\n\n- a\n  b\n- c\n\n```\ncode\n```")
    assert blocks == [("p", "one two"), ("ul", ["a b", "c"]), ("pre", "code")]
    assert manual.sentence("show what would change") == "Show what would change."
    assert manual.sentence("auto: those found") == "auto: those found."
    options = {o.name: o for o in manual.introspect().commands["mine"].options}
    assert options["--eval"].usage() == "[--eval [LABELS]]" and options["--decide"].usage() == "[--decide ID ACTION]"
    assert options["--check-secrets"].usage() == "[--check-secrets [FILE ...]]"
    lines = manual.introspect().commands["mine"].synopsis_lines().splitlines()
    assert len(lines) > 1 and all(len(line) <= 78 for line in lines) and lines[1].startswith("    ")
