# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``mine --digest``, ``schedule`` and ``init --knowledge``: the digest file and its watermark, the job definitions and the knowledge skeleton."""

from __future__ import annotations

import plistlib

from test_mine import history

from backfill import cli, digest, scaffold


def base(world):
    ctx = world["ctx"]
    return ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]


def seeded(world):
    a = world["project"]
    history(a / ".claude-logs" / "history" / "aaaa1111.md", [
        ("2026-12-01T09:00:00Z", "take all the intelligence from this session and write it down, key sk-ant-api03-abcdefghijklmnopqrstuvwxyz"),
    ])
    (a / ".claude-letters").mkdir()
    (a / ".claude-letters" / "x-2026-12-01.md").write_text("# T\n\n- Date: 2026-12-01\n- Keywords: alpha, beta\n", encoding="utf-8")
    return a


def test_digest_writes_once_redacted_and_then_says_nothing_new(world):
    a, ctx = seeded(world), world["ctx"]
    first = digest.write_digest(ctx, a)
    path = a / "docs" / "knowledge" / "inbox"
    (file,) = list(path.glob("*.md"))
    text = file.read_text()
    assert first["wrote"] == str(file) and "take all the intelligence" in text and "alpha, beta" in text
    assert "sk-ant-api03" not in text and "backfill mine --decide" in text
    assert digest.write_digest(ctx, a) == {"wrote": None, "items": 0, "result": "nothing new"}
    assert digest.last_result(ctx, a)["result"] == "nothing new"
    assert file.read_text() == text  # nothing new: the file is left alone


def test_digest_appends_to_todays_file_and_refuses_an_unsafe_inbox(world):
    a, ctx = seeded(world), world["ctx"]
    digest.write_digest(ctx, a, "../../outside")  # unsafe: falls back to the default inbox inside the project
    assert not (world["tmp"] / "outside").exists() and list((a / "docs" / "knowledge" / "inbox").glob("*.md"))
    (a / ".claude-letters" / "y-2026-12-02.md").write_text("# U\n\n- Keywords: gamma\n", encoding="utf-8")
    again = digest.write_digest(ctx, a)
    assert again["items"] == 1
    (file,) = list((a / "docs" / "knowledge" / "inbox").glob("*.md"))
    assert file.read_text().count("## Run ") == 2 and "gamma" in file.read_text()


def test_cli_digest_quiet_and_status_line(world, capsys):
    a = seeded(world)
    assert cli.main([*base(world), "mine", "--digest", "--quiet", "--project", str(a)]) == 0
    assert capsys.readouterr().out == ""
    assert cli.main([*base(world), "mine", "--digest", "--project", str(a)]) == 0
    assert "nothing new" in capsys.readouterr().out


def test_macos_schedule_is_idempotent_and_leaves_nothing_behind(world):
    a, ctx = world["project"], world["ctx"]
    ctx.launcher.parent.mkdir(parents=True, exist_ok=True)
    ctx.launcher.write_text("# launcher")
    calls = []
    for _ in range(2):
        item = digest.install(ctx, a, "weekly", system="macos", runner=lambda argv: calls.append(argv) or 0)
    plist = plistlib.loads(open(item["file"], "rb").read())
    assert plist["ProgramArguments"][2:5] == ["mine", "--digest", "--quiet"] and plist["WorkingDirectory"] == str(a)
    assert plist["StartCalendarInterval"] == {"Hour": 9, "Minute": 30, "Weekday": 1}
    assert len(list((ctx.home / "Library" / "LaunchAgents").iterdir())) == 1
    assert digest.status(ctx, a)["every"] == "weekly"
    gone = digest.uninstall(ctx, a, system="macos", runner=lambda argv: calls.append(argv) or 0)
    assert gone["was_installed"] and list((ctx.home / "Library" / "LaunchAgents").iterdir()) == [] and digest.status(ctx, a) is None
    assert digest.uninstall(ctx, a, system="macos", runner=lambda argv: 0)["was_installed"] is False
    assert any(c[:2] == ["launchctl", "bootstrap"] for c in calls)


def test_dry_run_and_other_systems(world):
    a, ctx = world["project"], world["ctx"]
    item = digest.install(ctx, a, "daily", system="macos", apply=False)
    assert "plist" in item and not (ctx.home / "Library").exists() and digest.status(ctx, a) is None
    win = digest.plan(ctx, a, "weekly", system="windows")
    assert win["create"][:3] == ["schtasks", "/Create", "/F"] and "WEEKLY" in win["create"] and "MON" in win["create"] and win["delete"][1] == "/Delete"
    assert "unsupported" in digest.plan(ctx, a, "daily", system="other")


def test_install_needs_the_hook_runtime(world):
    import pytest

    with pytest.raises(RuntimeError, match="backfill install"):
        digest.install(world["ctx"], world["project"], "daily", system="macos", runner=lambda argv: 0)


def test_cli_schedule_dry_run_prints_the_job(world, capsys):
    assert cli.main([*base(world), "schedule", "install", "--dry-run", "--project", str(world["project"])]) in (0, 1)
    out = capsys.readouterr()
    assert out.out or out.err  # other systems explain; macOS and Windows print the job
    assert cli.main([*base(world), "schedule", "status", "--project", str(world["project"])]) == 0
    assert "no digest schedule" in capsys.readouterr().out


def test_init_knowledge_creates_exactly_the_listed_files_and_never_overwrites(world):
    a = world["project"]
    first = scaffold.create(a)
    assert sorted(first["created"]) == [".claude-letters/README.md", ".codex-letters/README.md", "docs/knowledge/inbox/README.md"] and first["skipped"] == []
    second = scaffold.create(a)
    assert second["created"] == [] and sorted(second["skipped"]) == sorted(first["created"])  # a second run changes nothing
    (a / ".codex-letters" / "README.md").write_text("mine", encoding="utf-8")
    scaffold.create(a)
    assert (a / ".codex-letters" / "README.md").read_text() == "mine"


def test_cli_init_knowledge_prints_the_snippet_and_leaves_agents_md_alone(world, capsys):
    a = world["project"]
    (a / "AGENTS.md").write_text("keep me\n", encoding="utf-8")
    assert cli.main([*base(world), "init", "--knowledge", "--project", str(a)]) == 0
    out = capsys.readouterr().out
    assert "backfill letters search" in out and (a / "AGENTS.md").read_text() == "keep me\n"
    assert cli.main([*base(world), "init", "--knowledge", "--project", str(a)]) == 0
    assert "nothing to create" in capsys.readouterr().out


def test_a_file_stamped_after_the_run_started_is_not_reported_twice(world):
    import os
    import time

    a, ctx = seeded(world), world["ctx"]
    letter = a / ".claude-letters" / "x-2026-12-01.md"
    ahead = time.time() + 5  # a coarse clock can stamp "now" before a file written just before it
    os.utime(letter, (ahead, ahead))
    assert digest.write_digest(ctx, a)["items"] >= 1
    assert digest.write_digest(ctx, a)["result"] == "nothing new"
