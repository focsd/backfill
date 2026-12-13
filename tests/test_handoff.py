# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill handoff`` and ``backfill agent``: the prompt, the context pack, the handoff check and the commands."""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from backfill import agent, cli, handoff, ops
from backfill.config import load_config
from backfill.layout import Layout
from backfill.util import write_json

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
GOOD = """\
# Handoff 2026-12-13: loggers turned off

> Updated: 2026-12-13
> Status: handoff

## State in one paragraph

All good.

## What changed, in order

- Added `src/app.py` and fixed it in `{commit}`.
- Planned `docs/new.md` (to create)

## Verification status

| check | result |
|---|---|
| tests | ran, pass |

## First steps next session

1. `git status --short`
"""


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = (tmp_path / "work" / "real").resolve()
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first commit")
    return root


def seed_session(world, root, sid, *, seen, title, history):
    config = load_config(world["ctx"], root)
    layout = Layout(root, "claude", config)
    layout.ensure()
    write_json(layout.state_path(sid), {"session_id": sid, "last_seen_at": seen.strftime("%Y-%m-%dT%H:%M:%SZ"), "turn_count": 7, "tool_calls": 21, "first_prompt": title})
    layout.history_path(sid).parent.mkdir(parents=True, exist_ok=True)
    layout.history_path(sid).write_text(history)


def run(world, *args):
    ctx = world["ctx"]
    return cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root), *args])


def subcommands():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    return {name: {opt for a in sub._actions for opt in a.option_strings} for name, sub in action.choices.items()}


def facts_for(world, root, since=None):
    config = load_config(world["ctx"], root)
    return handoff.collect(world["ctx"], root, config, since or datetime.now(UTC) - timedelta(days=1)), config


# --- the prompt ------------------------------------------------------------------------------------------------


def test_every_backfill_command_and_flag_the_prompts_name_exists(world, repo):
    known = subcommands()
    facts, _ = facts_for(world, repo)
    for text in (handoff.render(facts), agent.letter_prompt("demo")):
        found = re.findall(r"`(backfill [^`]+)`", text)
        assert len(found) >= 4
        for command in found:
            words = command.split()
            assert words[1] in known, command
            for word in words[2:]:
                if word.startswith("--"):
                    assert word in known[words[1]], f"{word} is not a flag of `backfill {words[1]}` (in: {command})"


def test_the_handoff_prompt_keeps_its_safety_rules_and_structure(world, repo):
    text = handoff.render(facts_for(world, repo)[0])
    assert "Read-only, except for the handoff file and the letters of step 4" in text and "do not push" in text and "must never be edited, deleted, moved or committed" in text
    assert "Never copy secrets" in text and "`(unverified)`" in text and "`(agent decision)`" in text
    for heading in ("State in one paragraph", "What changed, in order", "Verification status", "First steps next session", "Open items for the owner", "Gotchas that cost time"):
        assert f"`## {heading}`" in text
    assert "{{" not in text and "{path}" not in text and "{since}" not in text and f"version {handoff.VERSION}" in text
    assert "Resume with: attach" in text


def test_the_prompt_says_where_to_save_and_what_to_do_with_earlier_handoffs(world, repo):
    config = load_config(world["ctx"], repo)
    assert handoff.handoff_dir(repo, config) == "docs/knowledge/handoffs"
    (repo / "knowledge").mkdir()
    assert handoff.handoff_dir(repo, config) == "knowledge/handoffs"  # a private knowledge folder, and no docs/knowledge: next to it
    (repo / "docs" / "knowledge").mkdir(parents=True)
    assert handoff.handoff_dir(repo, config) == "docs/knowledge/handoffs"
    folder = repo / "docs" / "knowledge" / "handoffs"
    folder.mkdir()
    (folder / "2026-12-01-old-topic.md").write_text("# Handoff 2026-12-01: old\n")
    text = handoff.render(facts_for(world, repo)[0])
    assert "`docs/knowledge/handoffs/2026-12-01-old-topic.md`" in text and "Read the newest earlier handoff first" in text and "`<topic-slug>`" in text
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    (folder / f"{today}-this.md").write_text("# Handoff\n")
    again = handoff.render(facts_for(world, repo)[0])
    assert f"A handoff for today already exists: `docs/knowledge/handoffs/{today}-this.md`" in again and "Do not create a second file for today" in again
    assert "Use that real file name" not in again


def test_earlier_handoffs_are_found_wherever_the_project_keeps_them(world, repo):
    tasks = repo / "tasks"
    tasks.mkdir()
    old = tasks / "handoff-2026-11-06-topic.md"
    old.write_text("# Handoff 2026-11-06: topic\n")
    (tasks / "HANDOFF.template.md").write_text("# template\n")
    (repo / "README.md").write_text("# readme\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "docs")
    newer = repo / "docs" / "knowledge" / "handoffs" / "2026-12-02-newer.md"  # untracked, in the knowledge folder
    newer.parent.mkdir(parents=True)
    newer.write_text("# Handoff 2026-12-02: newer\n")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_800_000_000, 1_800_000_000))
    facts, config = facts_for(world, repo)
    assert facts["previous"] == ["docs/knowledge/handoffs/2026-12-02-newer.md", "tasks/handoff-2026-11-06-topic.md"]  # newest first; the template is not a handoff
    assert handoff.latest(repo, config) == newer and handoff.discover(repo, config) == [newer, old]
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    elsewhere = tasks / f"handoff-{today}-launch.md"
    elsewhere.write_text(f"# Handoff {today}: launch\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "today")
    facts, _ = facts_for(world, repo)
    assert facts["today"] == f"tasks/handoff-{today}-launch.md" and all(today not in p for p in facts["previous"])
    assert f"A handoff for today already exists: `tasks/handoff-{today}-launch.md`" in handoff.render(facts)  # update it, do not write a second one


# --- the context pack --------------------------------------------------------------------------------------------


def test_the_context_pack_holds_git_state_and_only_the_sessions_of_the_window(world, repo):
    (repo / "src" / "app.py").write_text("x = 2\n")
    (repo / "notes.txt").write_text("n\n")
    now = datetime.now(UTC)
    seed_session(world, repo, "aaaa1111-recent", seen=now - timedelta(hours=1), title="fix the thing [plan](file:///Users/x/gone.md) with key sk-ant-api03-" + "a" * 40,
                 history="## User  _(t)_\n\nhello\n\n## Assistant  _(t)_\n\nEarlier words.\n\n## Assistant  _(t)_\n\n**Tool call:** `Bash`\n\n```\n{\"command\": \"rm -rf x\"}\n```\n\nDone: it works now.\n")
    seed_session(world, repo, "bbbb2222-old", seen=now - timedelta(days=9), title="ancient", history="## User\n\nold\n")
    facts, _ = facts_for(world, repo)
    assert facts["branch"] == "main" and facts["head"] and facts["dirty_total"] == 2 and facts["commits_total"] == 1
    assert [s["id"] for s in facts["sessions"]] == ["aaaa1111"] and facts["sessions_total"] == 1
    session = facts["sessions"][0]
    assert session["ended_with"] == "Done: it works now." and "rm -rf" not in session["ended_with"]  # words only, never tool input
    assert session["title"].startswith("fix the thing plan with key") and "file:///" not in session["title"] and "sk-ant" not in session["title"]  # dead link flattened to its text, secret redacted
    assert session["history"].endswith("aaaa1111-recent.md") and not session["history"].startswith("/")
    text = handoff.pack(facts)
    assert "2 uncommitted change(s)" in text and "Commits in the window: 1" in text and "aaaa1111" in text and "bbbb2222" not in text


def test_a_session_saved_again_today_is_dated_by_its_real_last_activity(world, repo):
    now = datetime.now(UTC)

    def stamp(moment):
        return moment.strftime("%Y-%m-%dT%H:%M:%S.123Z")

    old = f"## User  _({stamp(now - timedelta(days=12))})_\n\nhi\n\n## Assistant  _({stamp(now - timedelta(days=12))})_\n\nok\n"
    fresh = f"## User  _({stamp(now - timedelta(hours=2))})_\n\nhi\n"
    seed_session(world, repo, "cccc3333-resaved", seen=now, title="saved again today", history=old)  # sync or install saved it just now
    seed_session(world, repo, "dddd4444-fresh", seen=now, title="worked on today", history=fresh)
    seed_session(world, repo, "eeee5555-nostamp", seen=now - timedelta(hours=5), title="no time stamps", history="## User\n\nhello\n")
    facts, config = facts_for(world, repo)
    assert [s["id"] for s in facts["sessions"]] == ["dddd4444", "eeee5555"]  # the 12-day-old one is out; one without stamps keeps the saved time
    states = {s["session_id"][:8]: s for s in ops.session_states(Layout(repo, "claude", config))}
    assert states["cccc3333"]["last_seen_at"] == (now - timedelta(days=12)).strftime("%Y-%m-%dT%H:%M:%SZ") and states["cccc3333"]["saved_at"]
    assert "saved_at" not in states["eeee5555"]


def test_a_long_commit_list_says_how_many_there_really_are(world, repo):
    for number in range(5):
        (repo / f"f{number}.txt").write_text("x")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"commit {number}")
    config = load_config(world["ctx"], repo)
    config["handoff"]["commits"] = 3
    facts = handoff.collect(world["ctx"], repo, config, datetime.now(UTC) - timedelta(days=1))
    assert facts["commits_total"] == 6 and len(facts["commits"]) == 3
    assert "Commits in the window: 6, newest 3 shown" in handoff.pack(facts)


def test_a_folder_that_is_not_a_repository_still_gives_a_pack(world):
    facts, _ = facts_for(world, world["project"])
    assert facts["branch"] == "(not a git repository)" and facts["commits"] == [] and "none" in handoff.pack(facts)


# --- the check ---------------------------------------------------------------------------------------------------


def write_doc(root, text, name="2026-12-13-topic.md"):
    path = root / "docs" / "knowledge" / "handoffs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def messages(problems, level="error"):
    return [p["message"] for p in problems if p["level"] == level]


def test_a_good_handoff_passes_the_check(repo):
    commit = git(repo, "rev-parse", "--short", "HEAD")
    assert handoff.check(repo, write_doc(repo, GOOD.format(commit=commit))) == []


def test_the_check_finds_what_a_machine_can_find(repo):
    commit = git(repo, "rev-parse", "--short", "HEAD")
    bad = GOOD.format(commit="deadbee1").replace("## Verification status", "## Notes").replace("All good.", "TODO write this <fill in> and see `src/gone.py` and `docs/knowledge/`")
    errors = "\n".join(messages(handoff.check(repo, write_doc(repo, bad))))
    assert "missing the required section `## Verification Status`" in errors
    assert "placeholder left in: TODO" in errors
    assert "`src/gone.py` does not exist" in errors and "`deadbee1` is not a commit" in errors
    assert "`src/app.py`" not in errors and "docs/new.md" not in errors  # real paths pass; "(to create)" lines are skipped
    assert "`docs/knowledge/`" not in errors  # a folder that exists passes
    assert commit not in errors
    wrong_title = write_doc(repo, GOOD.format(commit=commit).replace("# Handoff 2026-12-13: loggers turned off", "# Notes"), "x.md")
    assert any("first heading" in m for m in messages(handoff.check(repo, wrong_title)))


def test_the_check_keeps_the_leading_dot_of_hidden_folders(repo):
    (repo / ".claude-letters").mkdir()
    (repo / ".claude-letters" / "a-lesson.md").write_text("x")
    commit = git(repo, "rev-parse", "--short", "HEAD")
    text = GOOD.format(commit=commit) + "\nSee `.claude-letters/a-lesson.md`, (`.claude-letters/`) and `.claude-letters/gone.md`.\n"
    errors = "\n".join(messages(handoff.check(repo, write_doc(repo, text))))
    assert "`.claude-letters/gone.md` does not exist" in errors  # the dot is kept, so the missing one is named with it
    assert "a-lesson" not in errors and errors.count("does not exist") == 1  # the existing file and the folder in parentheses pass


def test_the_check_catches_a_secret_and_ignores_fenced_blocks(repo):
    commit = git(repo, "rev-parse", "--short", "HEAD")
    leaky = GOOD.format(commit=commit) + "\nKey: sk-ant-api03-" + "a" * 40 + "\n"
    assert any("looks like a secret" in m for m in messages(handoff.check(repo, write_doc(repo, leaky))))
    fenced = GOOD.format(commit=commit) + "\n```\nrun src/not-there.py and `src/not-there.py`\n```\n"
    assert handoff.check(repo, write_doc(repo, fenced)) == []  # examples inside a code block are not claims about the repository


def test_a_very_long_handoff_is_a_warning_not_an_error(repo):
    commit = git(repo, "rev-parse", "--short", "HEAD")
    long_doc = GOOD.format(commit=commit) + "\n".join(f"- line {n}" for n in range(320))
    problems = handoff.check(repo, write_doc(repo, long_doc))
    assert messages(problems) == [] and any("lines" in m for m in messages(problems, "warning"))


def test_an_unreadable_file_is_reported(repo):
    assert "cannot read" in messages(handoff.check(repo, repo / "nope.md"))[0]


# --- the commands ------------------------------------------------------------------------------------------------


def test_backfill_handoff_prints_the_prompt_and_checks_the_result(world, capsys):
    project = world["project"]
    assert run(world, "handoff", "--project", str(project), "--since", "7d") == 0
    out = capsys.readouterr().out
    assert out.startswith("# Write the handoff for recent work in `demo`") and "## Context pack" in out and "docs/knowledge/handoffs/" in out
    assert run(world, "handoff", "--project", str(project), "--latest") == 1  # nothing written yet
    assert "no handoff yet" in capsys.readouterr().err
    path = write_doc(project, "# Notes\n")
    assert run(world, "handoff", "--project", str(project), "--check", str(path)) == 1
    out = capsys.readouterr().out
    assert "error: " in out and "error(s)" in out
    path.write_text(GOOD.replace("`src/app.py` and fixed it in `{commit}`", "the thing"))
    assert run(world, "handoff", "--project", str(project), "--check", str(path)) == 0 and "ok" in capsys.readouterr().out
    assert run(world, "handoff", "--project", str(project), "--latest") == 0 and capsys.readouterr().out.strip().endswith("2026-12-13-topic.md")


def test_handoff_options_are_validated(world, capsys):
    project = world["project"]
    assert run(world, "handoff", "--project", str(project), "--dir", "../outside") == 2 and "not a folder inside the project" in capsys.readouterr().err
    assert run(world, "handoff", "--project", str(project), "--dir", "notes/handoffs") == 0 and "notes/handoffs/" in capsys.readouterr().out
    assert run(world, "handoff", "--project", str(project), "--since", "banana") == 2 and "cannot read 'banana'" in capsys.readouterr().err


def test_handoff_json_is_the_context_pack(world, capsys):
    assert run(world, "handoff", "--project", str(world["project"]), "--json") == 0
    facts = json.loads(capsys.readouterr().out)
    assert facts["name"] == "demo" and facts["folder"] == "docs/knowledge/handoffs" and "sessions" in facts


def test_agent_lists_its_tasks_and_prints_each_prompt(world, capsys, monkeypatch):
    project = world["project"]
    for name in ("BACKFILL_ROOT", "CLAUDE_REPO_ROOT", "CODEX_REPO_ROOT", "CLAUDE_PROJECT_DIR"):
        monkeypatch.delenv(name, raising=False)  # an agent session sets some of these; the test must not depend on where it runs
    monkeypatch.setenv("HOME", str(world["home"]))
    monkeypatch.setenv("USERPROFILE", str(world["home"]))  # Windows asks for this one
    monkeypatch.chdir(world["home"])  # the home directory is never a project: only the tasks that do not need one work
    assert run(world, "agent") == 0
    listing = capsys.readouterr().out
    assert all(name in listing for name in agent.TASKS) and "backfill agent handoff" in listing
    assert run(world, "agent", "capture", "--push", "yes") == 0 and "MODE: CAPTURE" in capsys.readouterr().out
    assert run(world, "agent", "digest") == 0 and "MODE: DIGEST" in capsys.readouterr().out
    assert run(world, "agent", "repair") == 0 and capsys.readouterr().out.strip()
    assert run(world, "agent", "handoff") == 2 and "not a project folder" in capsys.readouterr().err  # this one needs a project
    assert run(world, "agent", "letter") == 2
    capsys.readouterr()
    assert run(world, "agent", "letter", "--project", str(project)) == 0 and "post-mortem letter" in capsys.readouterr().out
    assert run(world, "agent", "handoff", "--project", str(project), "--since", "3d") == 0
    via_agent = capsys.readouterr().out
    assert run(world, "handoff", "--project", str(project), "--since", "3d") == 0
    assert capsys.readouterr().out == via_agent  # `backfill handoff` is the shortcut for `backfill agent handoff`
    with pytest.raises(SystemExit):
        run(world, "agent", "nonsense")


def test_the_handoff_settings_are_validated(world):
    from backfill.config import _normalise

    config = load_config(world["ctx"], world["project"])
    config["handoff"].update({"dir": "../x", "window": "banana", "commits": 0, "sessions": True})
    _normalise(config)
    assert config["handoff"] == {"dir": "", "window": "last-handoff", "commits": 30, "sessions": 12}
    config["handoff"].update({"dir": "notes/handoffs", "window": "2W", "commits": 10, "sessions": 5})
    _normalise(config)
    assert config["handoff"] == {"dir": "notes/handoffs", "window": "2W", "commits": 10, "sessions": 5}


def test_the_default_window_starts_at_the_newest_handoff_and_falls_back_to_a_week(world, repo):
    config = load_config(world["ctx"], world["project"])
    assert config["handoff"]["window"] == "last-handoff"
    now = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)
    since, label = handoff.resolve_window(repo, config, "last-handoff", now)
    assert since == now - timedelta(days=7) and label == "2026-12-06"  # no handoff yet: seven days
    folder = repo / "docs" / "knowledge" / "handoffs"
    folder.mkdir(parents=True)
    (folder / "2026-12-03-first.md").write_text("old\n")
    (folder / "2026-12-09-second.md").write_text("newer\n")
    since, label = handoff.resolve_window(repo, config, "last-handoff", now)
    assert since == datetime(2026, 12, 9, tzinfo=UTC) and label == "2026-12-09"  # the newest by the date in its name
    (folder / "2026-12-13-today.md").write_text("today\n")
    since, label = handoff.resolve_window(repo, config, "last-handoff", now)
    assert since == now - timedelta(days=1) and label == "2026-12-12"  # a handoff from today still leaves a day to look at
    assert handoff.resolve_window(repo, config, "36h", now) == (now - timedelta(hours=36), "36h")  # an explicit window wins
    assert handoff.resolve_window(repo, config, "2026-12-01", now)[0] == datetime(2026, 12, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        handoff.resolve_window(repo, config, "banana", now)


def test_a_handoff_without_a_date_in_its_name_is_dated_by_the_file(world, repo):
    config = load_config(world["ctx"], world["project"])
    folder = repo / "docs" / "knowledge" / "handoffs"
    folder.mkdir(parents=True)
    note = folder / "release-notes.md"
    note.write_text("x\n")
    stamp = (datetime.now(UTC) - timedelta(days=4)).timestamp()
    os.utime(note, (stamp, stamp))
    since, _ = handoff.resolve_window(repo, config, "last-handoff")
    assert abs((datetime.now(UTC) - since).total_seconds() - 4 * 86400) < 120


def test_handoff_since_the_last_handoff_reaches_the_command_line(world, repo, capsys):
    folder = repo / "knowledge" / "handoffs"
    folder.mkdir(parents=True)
    stamp = (datetime.now(UTC) - timedelta(days=3)).strftime("%Y-%m-%d")
    (folder / f"{stamp}-last.md").write_text("old\n")
    assert run(world, "handoff", "--project", str(repo), "--json") == 0
    facts = json.loads(capsys.readouterr().out)
    assert facts["since"] <= datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    assert run(world, "handoff", "--project", str(repo)) == 0
    assert f"backfill recap --since {stamp}" in capsys.readouterr().out
