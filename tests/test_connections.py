# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill status --map``: the rows for the machine and for a project, and the compact map of many projects."""

from __future__ import annotations

import json
import subprocess

from backfill import cli, connections
from backfill.util import write_json


def run(world, *args):
    ctx = world["ctx"]
    return cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root), *args])


def rows(world, section="project"):
    report = connections.build(world["ctx"], world["project"])
    return {r["label"]: r for r in (report["machine"] if section == "machine" else report["project"]["rows"])}


def real_repo(world):
    subprocess.run(["git", "init", "-q"], cwd=world["project"], check=True)


def test_an_unconfigured_machine_is_shown_without_failing(world):
    machine = rows(world, "machine")
    assert machine["Claude Code hooks"]["state"] == "warn" and "not hooked" in machine["Claude Code hooks"]["value"]
    assert machine["hooks run this code"]["state"] == "warn"  # nothing installed yet
    assert rows(world)["Claude reads memory from"]["state"] == "warn"


def test_after_install_and_sync_every_connection_is_ok(world, monkeypatch):
    monkeypatch.chdir(world["project"])
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT", "BACKFILL_DISABLE"):
        monkeypatch.delenv(key, raising=False)
    real_repo(world)
    assert run(world, "install", "--python", "/usr/bin/python3") == 0
    assert run(world, "sync") == 0
    machine, project = rows(world, "machine"), rows(world)
    for label in ("Claude Code hooks", "Codex hooks", "hooks run this code", "hook errors"):
        assert machine[label]["state"] == "ok", (label, machine[label])
    for label in ("project memory", "Claude reads memory from", "Codex reads memory via", "log folders protected", "older loggers"):
        assert project[label]["state"] == "ok", (label, project[label])
    assert str(world["project"] / ".agents" / "memory") in project["Claude reads memory from"]["value"]
    assert "NOT ignored" not in project["project memory"]["value"]  # the folder ignores its own contents


def test_older_loggers_and_old_letter_folders_are_flagged(world):
    root = world["project"]
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text('notify = ["python", "scripts/codex_log_turn.py"]\n')
    (root / "_codex_letters").mkdir()
    project = rows(world)
    assert project["older loggers"]["state"] == "warn" and "backfill loggers --fix" in project["older loggers"]["value"]
    assert project["codex letters"]["state"] == "warn" and "letters migrate" in project["codex letters"]["value"]


def test_a_block_that_cannot_be_read_becomes_a_warning_not_a_crash(world, monkeypatch):
    def data_root(ctx):
        raise OSError("disk on fire")
    monkeypatch.setattr(connections, "data_root", data_root)
    machine = rows(world, "machine")
    assert machine["data root"]["state"] == "warn" and "disk on fire" in machine["data root"]["value"]
    assert "Claude Code hooks" in machine  # the other blocks are still there


def test_status_map_text_and_json(world, monkeypatch, capsys):
    monkeypatch.chdir(world["project"])
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT"):
        monkeypatch.delenv(key, raising=False)
    assert run(world, "status", "--map") == 0
    text = capsys.readouterr().out
    assert "This machine" in text and f"Project {world['project']}" in text and "item(s) to look at" in text
    assert run(world, "status", "--map", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"machine", "project"} and all({"label", "value", "state"} == set(r) for r in data["machine"])
    write_json(world["ctx"].shared_root / "mine-decisions.json", {"abc": {"decision": "reject"}})
    assert any(r["label"] == "review decisions" and r["value"].startswith("1 ") for r in connections.build(world["ctx"], None)["machine"])


def extra_repo(world, name):
    path = world["tmp"] / "work" / name
    (path / ".git").mkdir(parents=True)
    return path.resolve()


def test_the_all_view_shows_the_usual_map_once_and_only_the_differences(world):
    ctx = world["ctx"]
    a, b, c = world["project"], extra_repo(world, "two"), extra_repo(world, "three")
    (c / "_codex_letters").mkdir()  # only this one still has an old letter folder
    (b / ".agents").mkdir()
    text = connections.render_many(connections.build_many(ctx, [a, b, c]))
    assert text.count("The usual project map (3 repositories") == 1
    section = {name: text.split(f"] {name}")[1].split("\n[")[0] for name in ("demo", "two", "three")}
    assert "codex letters" in section["three"] and "letters migrate" in section["three"] and "something to look at" in text
    assert "codex letters" not in section["demo"] and "codex letters" not in section["two"]  # the usual value is not repeated
    assert "same as the usual map" in section["demo"]
    assert all("storage:" in s for s in section.values())
    assert "3 repositories; 3 with something to look at" in text  # the unsynced fixture repos all share the "memory not redirected" warning
    assert "[3/3] three  <- something to look at" in text  # only the repo that deviates is flagged
    assert text.count("<- something to look at") == 1


def test_the_all_view_never_hides_a_row_a_repository_lacks(world):
    ctx = world["ctx"]
    a, b, c = world["project"], extra_repo(world, "two"), extra_repo(world, "three")
    for repo in (a, b):
        (repo / "docs" / "knowledge" / "inbox").mkdir(parents=True)  # two repos have an inbox, the third does not
    text = connections.render_many(connections.build_many(ctx, [a, b, c]))
    assert "knowledge inbox: (not present here)" in text.split("] three")[1]


def test_status_map_all_covers_registered_projects(world, monkeypatch, capsys):
    from backfill import core
    ctx = world["ctx"]
    monkeypatch.chdir(world["project"])
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT"):
        monkeypatch.delenv(key, raising=False)
    other = extra_repo(world, "two")
    write_json(core.registry_path(ctx), {"projects": {str(world["project"]): {}, str(other): {}, str(world["tmp"] / "gone"): {}}})
    assert run(world, "status", "--map", "--all") == 0
    out = capsys.readouterr().out
    assert "2 repositories" in out and "gone" not in out
    assert run(world, "status", "--map", "--all", "--json") == 0
    assert len(json.loads(capsys.readouterr().out)["projects"]) == 2
