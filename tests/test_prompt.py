# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The shipped knowledge-mining prompt: every command and flag it names exists, and its safety rules stay in."""

from __future__ import annotations

import re

import pytest

from backfill import cli, prompt


def subcommands():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    return {name: {opt for a in sub._actions for opt in a.option_strings} for name, sub in action.choices.items()}


def test_every_command_and_flag_in_the_prompt_exists():
    known = subcommands()
    found = re.findall(r"`(backfill [^`]+)`", prompt.TEXT)
    assert len(found) >= 6
    for command in found:
        words = command.split()
        assert words[1] in known, command
        for word in words[2:]:
            if word.startswith("--"):
                assert word in known[words[1]], f"{word} is not a flag of `backfill {words[1]}` (prompt line: {command})"


def test_prompt_keeps_its_safety_rules():
    text = prompt.render("DIGEST")
    assert "must never be edited" in text and "deleted, moved or committed" in text  # logs are read-only
    assert "Never copy secrets" in text
    assert "Push only if PUSH is yes" in text and "PUSH: no" in text
    assert "Do not edit any existing document in DIGEST mode" in text
    assert "Never delete anything" in text


def test_printed_prompt_has_no_unfilled_placeholder():
    for mode in prompt.MODES:
        text = prompt.render(mode, "no", "knowledge/inbox")
        assert "{{" not in text and f"MODE: {mode}" in text and "knowledge/inbox/YYYY-MM-DD.md" in text
        assert f"prompt version {prompt.VERSION}" in text


def test_digest_never_pushes_and_bad_values_are_refused():
    assert "PUSH: yes" in prompt.render("CAPTURE", "yes")
    for bad in (("DIGEST", "yes"), ("NOPE", "no"), ("DIGEST", "maybe")):
        with pytest.raises(ValueError):
            prompt.render(*bad)


def test_cli_prints_the_prompt_without_a_project(world, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # not inside any project
    base = ["--claude-home", str(world["ctx"].claude_home), "--codex-home", str(world["ctx"].codex_home), "--shared-root", str(world["ctx"].shared_root)]
    assert cli.main([*base, "mine", "--print-prompt", "--mode", "CAPTURE", "--push", "yes"]) == 0
    out = capsys.readouterr().out
    assert "MODE: CAPTURE" in out and "PUSH: yes" in out
    assert cli.main([*base, "mine", "--print-prompt", "--push", "yes"]) == 2  # DIGEST + push is refused
