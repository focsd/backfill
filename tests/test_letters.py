# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Post-mortem letters: ``letters search``, ``new``, ``check`` and ``migrate``, and the agent-named folders."""

from __future__ import annotations

import json
from datetime import date

import pytest

from backfill import cli, letters, minedb

BULLET = """# Staging push without the setup flag

- Date: 2026-12-10
- Keywords: wpml, staging, drafts
- Trigger: pushed without -SetupWpml.
- Impact: 66 draft pages without a language.
- Correction: re-ran with the flags.
- Prevention: read the script header example before the first push to a new target.
"""
SECTIONS = """# Agent logger capability parity — 2026-10-11

## What happened

The logger copied files between agents.

## Why it happened

No capability matrix.

## Correction

Reuse portable capabilities.

## Prevention rule

Compare capabilities before copying files.

## Keywords

Codex logger, lifecycle hooks, parity
"""


def base(world):
    ctx = world["ctx"]
    return ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]


def with_letters(world):
    a = world["project"]
    (a / ".claude-letters").mkdir()
    (a / ".claude-letters" / "wpml-staging-drafts-2026-12-10.md").write_text(BULLET, encoding="utf-8")
    other = world["tmp"] / "work" / "other"
    (other / ".git").mkdir(parents=True)
    (other / "_codex_letters").mkdir()
    (other / "_codex_letters" / "agent-logger-parity-2026-10-11.md").write_text(SECTIONS, encoding="utf-8")
    (other / "_codex_letters" / "README.md").write_text("# Codex Letters\n", encoding="utf-8")
    return a, other


def test_both_shapes_parse_and_check():
    assert letters.check_text(BULLET, "wpml-staging-drafts-2026-12-10.md") == []
    assert letters.check_text(SECTIONS, "agent-logger-parity-2026-10-11.md") == []
    parsed = letters.parse(SECTIONS, "x-2026-10-11.md")
    assert parsed["fields"]["Keywords"] == "Codex logger, lifecycle hooks, parity"
    assert parsed["fields"]["Prevention"] == "Compare capabilities before copying files."


def test_check_names_each_problem():
    broken = BULLET.replace("- Prevention: read the script header example before the first push to a new target.\n", "").replace("2026-12-10\n", "x\n", 1)
    problems = letters.check_text(broken, "wpml-staging.md")
    assert "file name does not end with -YYYY-MM-DD.md" in problems
    assert "missing Prevention" in problems


def test_search_ranks_keywords_over_body_and_finds_the_other_projects_folder(world):
    a, other = with_letters(world)
    conn = minedb.open_index(world["ctx"])
    assert minedb.refresh_letters(conn, [a, other]) == {"letters_read": 2}
    assert minedb.refresh_letters(conn, [a, other]) == {"letters_read": 0}  # incremental
    rows = minedb.letter_rows(conn, [a, other])
    hits = letters.search(rows, ["staging", "lifecycle"], current=a.name)
    assert [h["file"].split("/")[0] for h in hits] == [".claude-letters", "_codex_letters"]
    keyword, body_only = letters.search(rows, ["wpml"])[0], letters.search(rows, ["pages"])[0]
    assert keyword["score"] == 3.0 + 1.0 * ("wpml" in keyword["body"].lower()) + 2.0 * ("wpml" in keyword["title"].lower())
    assert body_only["score"] == 1.0  # a body-only hit ranks below a keyword hit
    assert letters.search(rows, ["nothing-matches-this"]) == []


def test_new_uses_the_template_and_refuses_to_overwrite(world):
    a = world["project"]
    path = letters.new(a, "Forgot the flag", ["wpml", "Set Up"], "codex", today=date(2026, 12, 13))
    assert path.name == "wpml-set-up-2026-12-13.md" and path.parent.name == ".codex-letters"
    assert (path.parent / "README.md").exists()
    assert letters.parse(path.read_text(), path.name)["fields"]["Keywords"] == "wpml, Set Up"
    assert any("TODO placeholder" in p for p in letters.check_text(path.read_text(), path.name))
    with pytest.raises(FileExistsError):
        letters.new(a, "Forgot the flag", ["wpml", "Set Up"], "codex", today=date(2026, 12, 13))
    with pytest.raises(ValueError):
        letters.new(a, "No keywords", [], "claude")


def test_cli_search_new_check(world, capsys):
    a, other = with_letters(world)
    args = [*base(world), "letters"]
    assert cli.main([*args, "search", "staging", "--project", str(a)]) == 0
    out = capsys.readouterr().out
    assert "wpml-staging-drafts-2026-12-10.md" in out and "read the script header" in out
    assert cli.main([*args, "search", "xyzzy", "--project", str(a)]) == 0  # no match: still exit 0
    capsys.readouterr()
    assert cli.main([*args, "search", "--json", "wpml", "--project", str(a)]) == 0
    found = json.loads(capsys.readouterr().out)
    assert [h["agent"] for h in found] == ["claude"] and found[0]["keywords"] == "wpml, staging, drafts"
    assert cli.main([*args, "check", "--project", str(a)]) == 0
    assert cli.main([*args, "new", "Second letter", "--keywords", "a,b", "--project", str(a)]) == 0
    assert cli.main([*args, "new", "Second letter", "--keywords", "a,b", "--project", str(a)]) == 1  # refuses to overwrite
    capsys.readouterr()
    assert cli.main([*args, "check", "--project", str(a)]) == 1  # the new letter still holds TODO
    assert "TODO placeholder" in capsys.readouterr().out


def test_no_letters_folder_exits_zero(world, capsys):
    assert cli.main([*base(world), "letters", "search", "anything", "--project", str(world["project"])]) == 0
    assert "no letters found" in capsys.readouterr().out


def test_new_goes_to_the_folder_of_the_agent_in_use(world, monkeypatch):
    a = world["project"]
    assert letters.detect_agent({"CLAUDECODE": "1"}) == "claude"
    assert letters.detect_agent({"CODEX_CI": "1"}) == "codex" and letters.detect_agent({"CODEX_THREAD_ID": "t"}) == "codex"
    assert letters.detect_agent({"CLAUDECODE": "1", "CODEX_CI": "1"}) is None and letters.detect_agent({}) is None
    assert letters.default_agent(a, {"CODEX_CI": "1"}) == "codex" and letters.default_agent(a, {"CLAUDECODE": "1"}) == "claude"
    assert letters.default_agent(a, {}) == "claude"  # neither folder, nothing detected
    (a / "_codex_letters").mkdir()  # an older folder counts as "the folder the project has"
    assert letters.default_agent(a, {}) == "codex"
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setenv("CODEX_CI", "1")
    args = [*base(world), "letters", "new", "Under codex", "--keywords", "x,y", "--project", str(a)]
    assert cli.main(args) == 0 and (a / ".codex-letters").is_dir() and not (a / ".claude-letters").exists()


def test_migrate_renames_the_older_folders_without_replacing_anything(world, capsys):
    a = world["project"]
    (a / "_claude_letters").mkdir()
    (a / "_claude_letters" / "one-2026-01-01.md").write_text("old one", encoding="utf-8")
    (a / "_codex_letters").mkdir()
    (a / "_codex_letters" / "two-2026-01-02.md").write_text("old two", encoding="utf-8")
    (a / ".codex-letters").mkdir()
    (a / ".codex-letters" / "two-2026-01-02.md").write_text("new two", encoding="utf-8")
    (a / "_codex_letters" / "three-2026-01-03.md").write_text("old three", encoding="utf-8")
    done = letters.migrate(a)
    assert (a / ".claude-letters" / "one-2026-01-01.md").read_text() == "old one" and not (a / "_claude_letters").exists()
    assert (a / ".codex-letters" / "three-2026-01-03.md").read_text() == "old three"
    assert (a / ".codex-letters" / "two-2026-01-02.md").read_text() == "new two"  # a clash is kept, not replaced
    assert (a / "_codex_letters" / "two-2026-01-02.md").read_text() == "old two" and len(done["kept"]) == 1
    assert letters.migrate(world["tmp"]) == {"moved": [], "kept": []}
    assert cli.main([*base(world), "letters", "migrate", "--project", str(a)]) == 0
    assert "kept:" in capsys.readouterr().out
