# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Presets, monthly layout, tool filters, history cap, scratchpads, clean, recap and the coverage list."""

from __future__ import annotations

import dataclasses
import json
import os
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import read_lines, write_lines
from test_agents import CLAUDE_CONVO, c_entry, fire

from backfill import clean, cli, ops, status
from backfill import config as cfg
from backfill.agents import claude


def project_config(world, text: str) -> None:
    (world["project"] / ".agents").mkdir(exist_ok=True)
    (world["project"] / ".agents" / "backfill.toml").write_text(text)


# --- presets ---------------------------------------------------------------------------------------------------


def test_presets_and_explicit_keys(world):
    ctx, project = world["ctx"], world["project"]
    assert cfg.load_config(ctx, project)["capture"]["preset"] == "standard"
    project_config(world, '[capture]\npreset = "minimal"\n')
    minimal = cfg.load_config(ctx, project)["capture"]
    assert minimal["journal_events"] is False and minimal["scratchpad"] == "off" and minimal["codex_profile"] == "minimal"
    project_config(world, '[capture]\npreset = "everything"\nscratchpad = "manifest"\n')
    everything = cfg.load_config(ctx, project)["capture"]
    assert everything["scratchpad"] == "manifest" and everything["codex_profile"] == "full" and everything["markdown_tool_output_limit"] == 50000
    project_config(world, '[capture]\npreset = "nonsense"\n[logs]\nlayout = "yearly"\n')
    loaded = cfg.load_config(ctx, project)
    assert loaded["capture"]["preset"] == "standard" and loaded["logs"]["layout"] == "flat"
    assert any("capture.preset" in p for p in cfg.config_problems(project / ".agents" / "backfill.toml"))


def test_minimal_preset_writes_no_journal(world):
    project_config(world, '[capture]\npreset = "minimal"\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "SessionStart", transcript)
    fire(world, "PostToolUse", tool_name="Read")
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    assert not list(logs.glob("events-*.jsonl")) and (logs / "history" / "sess-1.md").exists()


# --- monthly layout --------------------------------------------------------------------------------------------


def test_monthly_layout_and_switching(world):
    project_config(world, '[logs]\nlayout = "monthly"\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "SessionStart", transcript)
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    month = datetime.now().strftime("%Y-%m")
    assert (logs / month / "history" / "sess-1.md").is_file() and (logs / month / "transcripts" / "sess-1.jsonl").is_file()
    assert list((logs / month).glob("turns-*.jsonl")) and not (logs / "history").exists()
    assert (logs / "INDEX.md").is_file() and (logs / "session_state" / "sess-1.json").is_file()
    assert ops.search(world["project"], world["ctx"], "Plan the schema")  # search sees monthly folders
    # going back to flat does not lose or duplicate the session: it continues in the monthly file
    project_config(world, '[logs]\nlayout = "flat"\n')
    write_lines(transcript, [c_entry("assistant", [{"type": "text", "text": "later answer"}])], mode="a")
    fire(world, "Stop", transcript)
    assert "later answer" in (logs / month / "history" / "sess-1.md").read_text() and not (logs / "history" / "sess-1.md").exists()


def test_retention_removes_old_monthly_journals_and_empty_folders(world):
    project_config(world, '[logs]\nlayout = "monthly"\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    old = logs / "2020-01"
    old.mkdir()
    (old / "events-2020-01-05.jsonl").write_text("{}\n")
    doomed = ops.retention_candidates(world["project"], world["ctx"], 30)
    assert old / "events-2020-01-05.jsonl" in doomed
    ops.apply_retention(doomed, world["project"])
    assert not old.exists()


# --- tool filters and size cap ---------------------------------------------------------------------------------


def test_exclude_tools_leaves_output_out_of_history_and_journal(world):
    project_config(world, '[capture]\nexclude_tools = ["Read"]\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "PostToolUse", tool_name="Read", tool_input={"file": "a.py"}, tool_response={"content": "SECRET-BODY-123"})
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    history = (logs / "history" / "sess-1.md").read_text()
    assert "file body" not in history and "output omitted: exclude_tools" in history and "Tool call:** `Read`" in history
    journal = json.dumps([e for f in logs.glob("events-*.jsonl") for e in read_lines(f)])
    assert "SECRET-BODY-123" not in journal and "file" in journal


def test_session_max_mb_caps_the_history_not_the_transcript(world):
    project_config(world, "[capture]\nsession_max_mb = 1\n")
    entries = [c_entry("assistant", [{"type": "text", "text": f"{i:03d} " + "x" * 19000}]) for i in range(120)]
    transcript = write_lines(world["tmp"] / "t.jsonl", entries)
    fire(world, "Stop", transcript)
    write_lines(transcript, [c_entry("assistant", [{"type": "text", "text": "after the cap"}])], mode="a")
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    history = (logs / "history" / "sess-1.md").read_text()
    assert len(history.encode()) < 1.1 * 1024 * 1024 and "history capped at 1 MB" in history and "after the cap" not in history
    assert (logs / "transcripts" / "sess-1.jsonl").read_bytes() == transcript.read_bytes()


# --- scratchpads -----------------------------------------------------------------------------------------------


def with_tmp(world, tmp_base):
    env = {**world["ctx"].env, "BACKFILL_TMP_DIRS": str(tmp_base)}
    return {**world, "ctx": dataclasses.replace(world["ctx"], env=env)}


def make_scratch(base, session="sess-1"):
    folder = base / "claude" / "-proj" / session / "scratchpad"
    folder.mkdir(parents=True)
    (folder / "notes.md").write_text("token sk-ant-api03-abcdefghijklmnopqrstuvwxyz\n")
    (folder / "big.bin").write_bytes(b"0" * 6 * 1024 * 1024)
    return folder


@pytest.mark.parametrize("mode", ["off", "manifest", "copy"])
def test_scratchpad_modes(world, tmp_path, mode):
    base = tmp_path / "tmpbase"
    make_scratch(base)
    world = with_tmp(world, base)
    project_config(world, f'[capture]\nscratchpad = "{mode}"\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "Stop", transcript)
    artifacts = world["project"] / ".claude-logs" / "artifacts" / "sess-1"
    manifest = artifacts / "scratchpad-manifest.json"
    if mode == "off":
        assert not manifest.exists()
        return
    files = {f["path"]: f for f in json.loads(manifest.read_text())["files"]}
    assert set(files) == {"notes.md", "big.bin"} and "sha256" in files["notes.md"] and "sha256" not in files["big.bin"]  # too big to hash
    copied = artifacts / "scratchpad" / "notes.md"
    if mode == "manifest":
        assert not copied.exists()
    else:
        assert copied.is_file() and "sk-ant-api03" not in copied.read_text() and not (artifacts / "scratchpad" / "big.bin").exists()


# --- clean -----------------------------------------------------------------------------------------------------


def old_file(path, days=60):
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))


def claude_projects_file(world, session):
    path = world["ctx"].claude_home / "projects" / "-proj" / f"{session}.jsonl"
    return write_lines(path, CLAUDE_CONVO)


def test_clean_only_prunes_saved_old_transcripts_and_trash_roundtrips(world):
    ctx = world["ctx"]
    saved = claude_projects_file(world, "sess-1")
    unsaved = claude_projects_file(world, "sess-2")
    recent = claude_projects_file(world, "sess-3")
    fire(world, "Stop", saved)
    fire(world, "SessionStart", recent)  # registers the project; sess-3 stays unsaved but recent
    for path in (saved, unsaved):
        old_file(path)
    report = clean.scan(ctx, older_than_days=30)
    by_label = {item.label: item for item in report.items}
    assert by_label["claude -proj/sess-1.jsonl"].prune is True
    assert by_label["claude -proj/sess-2.jsonl"].prune is False and "not saved" in by_label["claude -proj/sess-2.jsonl"].note
    assert by_label["claude -proj/sess-3.jsonl"].prune is False
    # a transcript that grew after it was saved is no longer fully saved
    write_lines(saved, [c_entry("assistant", [{"type": "text", "text": "more"}])], mode="a")
    old_file(saved)
    assert {i.label: i for i in clean.scan(ctx, older_than_days=30).items}["claude -proj/sess-1.jsonl"].prune is False
    fire(world, "Stop", saved)
    old_file(saved)
    report = clean.scan(ctx, older_than_days=30)
    result = clean.apply(report, ctx)
    assert result["removed"] == 1 and not saved.exists() and unsaved.exists() and recent.exists()
    assert (world["project"] / ".claude-logs" / "transcripts" / "sess-1.jsonl").exists()  # the project copy is untouched
    batch = os.path.basename(result["trash"])
    assert clean.restore(ctx, batch) == 1 and saved.exists()
    assert clean.apply(clean.scan(ctx, older_than_days=30), ctx, delete=True)["removed"] == 1 and not saved.exists()
    assert clean.empty_trash(ctx)["bytes"] >= 0


def test_clean_scratchpads_caches_and_guard(world, tmp_path):
    base = tmp_path / "tmpbase"
    scratch = make_scratch(base, "sess-9")
    ctx = dataclasses.replace(world["ctx"], env={**world["ctx"].env, "BACKFILL_TMP_DIRS": str(base)})
    for item in scratch.rglob("*"):
        old_file(item)
    old_file(scratch)
    old_file(scratch.parent)
    snapshots = ctx.claude_home / "shell-snapshots"
    snapshots.mkdir()
    (snapshots / "a.sh").write_text("x")
    old_file(snapshots / "a.sh")
    (ctx.claude_home / "settings.json").write_text("{}")
    report = clean.scan(ctx, older_than_days=30)
    labels = {i.label: i for i in report.items}
    assert next(item for label, item in labels.items() if label.startswith("scratchpad")).prune
    assert labels["claude shell-snapshots/a.sh"].prune and not any("settings.json" in i.label for i in report.items)
    escaped = clean.Item("caches", "x", world["home"] / "elsewhere.txt", 1, 1, 0.0, True)
    escaped.path.write_text("keep me")
    with pytest.raises(ValueError):
        clean._guard(escaped, ctx)
    result = clean.apply(report, ctx, only=("scratchpads", "caches"))
    assert result["errors"] == 0 and not scratch.parent.exists() and not (snapshots / "a.sh").exists() and (ctx.claude_home / "settings.json").exists()


def test_clean_cli_dry_run_changes_nothing(world, capsys):
    saved = claude_projects_file(world, "sess-1")
    fire(world, "Stop", saved)
    old_file(saved)
    base = ["--claude-home", str(world["ctx"].claude_home), "--codex-home", str(world["ctx"].codex_home), "--shared-root", str(world["ctx"].shared_root)]
    assert cli.main([*base, "clean"]) == 0
    out = capsys.readouterr().out
    assert "Would free" in out and saved.exists()
    assert cli.main([*base, "clean", "--only", "bogus"]) == 2


# --- recap and coverage ----------------------------------------------------------------------------------------


def test_parse_since():
    now = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    assert ops.parse_since("today", now) == datetime(2026, 12, 1, tzinfo=UTC)
    assert ops.parse_since("yesterday", now) == datetime(2026, 11, 30, tzinfo=UTC)
    assert ops.parse_since("36h", now) == now - timedelta(hours=36)
    assert ops.parse_since("2w", now) == now - timedelta(weeks=2)
    assert ops.parse_since("2026-11-01", now) == datetime(2026, 11, 1, tzinfo=UTC)
    with pytest.raises(ValueError):
        ops.parse_since("soon", now)


def test_recap_lists_recent_sessions(world):
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "SessionStart", transcript)
    fire(world, "Stop", transcript)
    text = ops.recap(world["ctx"], [world["project"]], datetime(2026, 10, 10, tzinfo=UTC))  # the conversation is time-stamped 2026-10-11
    assert "demo" in text and "claude" in text and "1 session(s)" in text
    assert "Nothing logged" in ops.recap(world["ctx"], [world["project"]], ops.parse_since("1d"))  # saved just now, but the work was not done today
    assert "Nothing logged" in ops.recap(world["ctx"], [world["project"]], datetime.now(UTC) + timedelta(days=1))


def test_doctor_lists_coverage_without_failing(world):
    project_config(world, '[capture]\npreset = "minimal"\n')
    report = status.doctor(world["ctx"], world["project"])
    covers = {c["name"]: c for c in report["checks"] if c["status"] == "info"}
    assert covers["covers: event journal"]["detail"] == "NOT kept" and "covers: not captured at all" in covers
    assert "info" in status.render_doctor(report)


def test_init_preset_and_layout_flags(world, monkeypatch):
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(world["project"])
    base = ["--claude-home", str(world["ctx"].claude_home), "--codex-home", str(world["ctx"].codex_home), "--shared-root", str(world["ctx"].shared_root)]
    assert cli.main([*base, "init", "--preset", "everything", "--layout", "monthly"]) == 0
    loaded = cfg.load_config(world["ctx"], world["project"])
    assert loaded["capture"]["preset"] == "everything" and loaded["logs"]["layout"] == "monthly"
    assert not cfg.config_problems(world["project"] / ".agents" / "backfill.toml")


def test_claude_adapter_signature_stays_in_protocol():
    assert claude.ADAPTER.sync_artifacts.__code__.co_argcount == 7
