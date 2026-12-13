# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Core behaviour: redaction, configuration precedence, the summary, search, export and audit operations, the legacy log importer and the per-session lock."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from conftest import write_lines

from backfill import config as cfg
from backfill import ops, status
from backfill.agents import claude
from backfill.redact import Redactor


@pytest.mark.parametrize(
    "text,gone",
    [
        ("password=hunter2xyz", "hunter2xyz"),
        ('{"api_key": "abcdef123456"}', "abcdef123456"),
        ("postgres://u:secretpw@host/db", "secretpw"),
        ("key sk-ant-api03-abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
        ("x " + "ghp_" + "a" * 36, "a" * 36),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ],
)
def test_redaction_removes_secrets(text, gone):
    assert gone not in Redactor().text(text)


@pytest.mark.parametrize("text", ["author: Jane Example", "max_tokens=100000", "def get_token(self): pass", "see README.md"])
def test_redaction_leaves_ordinary_text(text):
    assert Redactor().text(text) == text


def test_redacted_text_is_not_reported_again():
    r = Redactor()
    cleaned = r.text("postgres://u:secretpw@host/db and password=hunter2xyz")
    assert r.count(cleaned) == {} and r.text(cleaned) == cleaned


def test_redaction_nested_and_custom_patterns():
    r = Redactor(True, ["ACME-[0-9]{4}", "(broken"])  # invalid pattern is ignored, not fatal
    out = r.obj({"password": "abcdefgh", "note": ["ticket ACME-1234"], "n": 5})
    assert out == {"password": "[REDACTED:secret]", "note": ["ticket [REDACTED:custom-1]"], "n": 5}
    assert Redactor(False).text("password=hunter2xyz") == "password=hunter2xyz"


def test_config_precedence_and_validation(world):
    ctx, project = world["ctx"], world["project"]
    ctx.shared_root.mkdir(parents=True)
    (ctx.shared_root / "config.toml").write_text('[capture]\nevent_value_limit = 500\n[redact]\nenabled = false\n')
    assert cfg.load_config(ctx, project)["capture"]["event_value_limit"] == 500
    (project / ".backfill.toml").write_text('[redact]\nenabled = true\n[capture]\ntranscripts = "bogus"\n[logs]\ncodex_dir = "/abs"\nclaude_dir = "my-logs"\n')
    loaded = cfg.load_config(ctx, project)
    assert loaded["redact"]["enabled"] is True and loaded["capture"]["transcripts"] == "raw"
    assert loaded["logs"] == {"claude_dir": "my-logs", "codex_dir": ".codex-logs", "layout": "flat", "protect": True}
    assert any("codex_dir" in p for p in cfg.config_problems(project / ".backfill.toml"))
    (project / ".agents").mkdir()
    (project / ".agents" / "backfill.toml").write_text("enabled = false\n")  # .agents/ wins over .backfill.toml
    assert cfg.load_config(ctx, project)["enabled"] is False


def test_broken_project_config_never_breaks_logging(world):
    (world["project"] / ".agents").mkdir()
    (world["project"] / ".agents" / "backfill.toml").write_text("this is [not toml")
    assert cfg.load_config(world["ctx"], world["project"])["enabled"] is True
    assert cfg.config_problems(world["project"] / ".agents" / "backfill.toml")


def test_template_is_valid_config(tmp_path):
    path = tmp_path / "backfill.toml"
    path.write_text(cfg.TEMPLATE)
    assert cfg.config_problems(path) == []


def test_ops_summary_search_digest_export_retain_audit(world):
    ctx, project = world["ctx"], world["project"]
    convo = [
        {"type": "user", "timestamp": "2026-10-11T08:00:00Z", "message": {"role": "user", "content": "Refactor the parser"}},
        {"type": "assistant", "timestamp": "2026-10-11T08:00:01Z", "message": {"role": "assistant", "model": "m1", "usage": {"input_tokens": 10, "output_tokens": 5},
                                                                                "content": [{"type": "text", "text": "Parser refactored."}]}},
    ]
    transcript = write_lines(world["tmp"] / "t.jsonl", convo)
    claude.handle_event({"hook_event_name": "Stop", "session_id": "s1", "cwd": str(project), "transcript_path": str(transcript)}, ctx)
    summary = ops.summary(project, ctx)["agents"]["claude"]
    assert (summary["sessions"], summary["turns"], summary["input_tokens"], summary["output_tokens"]) == (1, 1, 10, 5)
    assert ops.search(project, ctx, "parser")[0]["session"] == "s1"
    assert "Refactor the parser" in ops.digest(project, ctx)
    assert ops.find_history(project, ctx, "s1").name == "s1.md"
    archive = ops.export_project(project, ctx, world["tmp"] / "out.zip")
    assert archive["files"] > 3 and any(n.endswith("history/s1.md") for n in zipfile.ZipFile(world["tmp"] / "out.zip").namelist())

    old = project / ".claude-logs" / "events-2020-01-01.jsonl"
    old.write_text("{}\n")
    assert old in ops.retention_candidates(project, ctx, 30)
    assert ops.apply_retention(ops.retention_candidates(project, ctx, 30), project) == 1 and not old.exists()

    history = project / ".claude-logs" / "history" / "s1.md"
    history.write_text(history.read_text() + "\nmy password=hunter2hunter2\n")
    found = ops.audit(project, ctx)
    assert found["files_with_findings"] == 1 and "hunter2hunter2" in history.read_text()
    ops.audit(project, ctx, fix=True)
    assert "hunter2hunter2" not in history.read_text() and ops.audit(project, ctx)["total"] == 0


def test_status_and_doctor_on_fresh_machine(world):
    ctx, project = world["ctx"], world["project"]
    report = status.doctor(ctx, project)
    assert not report["ok"] and any(c["name"] == "runtime installed" and c["status"] == "fail" for c in report["checks"])
    assert "backfill install" in status.render_doctor(report)
    assert "NOT INSTALLED" in status.render_status(status.status(ctx, project))
    json.dumps(report)  # fully serialisable for --json


# --- legacy logs, locking, metadata, env lists ------------------------------------------------------------------


def _legacy_codex_logs(project):
    d = project / "_codex_logs"
    d.mkdir()
    write_lines(d / "turns-2026-03-24.jsonl", [
        {"timestamp_utc": "2026-03-24T10:00:00Z", "event_type": "agent-turn-complete", "session_id": "S1", "thread_id": "S1", "cwd": str(project),
         "input_messages": ["fix the OCR step, key sk-ant-api03-abcdefghijklmnopqrstuvwxyz"], "last_assistant_message": "Fixed it."},
        {"timestamp_utc": "2026-03-24T11:00:00Z", "event_type": "agent-turn-complete", "session_id": "S1", "thread_id": "S1", "cwd": str(project),
         "input_messages": ["now add tests"], "last_assistant_message": "Added."},
    ])
    write_lines(d / "commands.jsonl", [{"timestamp_utc": "2026-03-24T09:00:00Z", "event_type": "command", "command": "pytest", "exit_code": "0"}])
    return d


def test_migrate_legacy_codex_logs(world):
    from backfill import legacy

    ctx, project = world["ctx"], world["project"]
    old = _legacy_codex_logs(project)
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    report = legacy.migrate(project, ctx)
    assert report[0]["agent"] == "codex" and report[0]["sessions"] == [{"session_id": "S1", "from": "turn records"}]
    logs = project / ".codex-logs"
    history = (logs / "history" / "S1.md").read_text()
    assert "fix the OCR step" in history and "Fixed it." in history and "sk-ant-api03" not in history
    assert (logs / "turns-2026-03-24.jsonl").exists() and (logs / "legacy" / "commands.jsonl").exists()
    assert "sk-ant-api03" not in (logs / "turns-2026-03-24.jsonl").read_text()
    assert json.loads((logs / "session_state" / "S1.json").read_text())["turn_count"] == 2 and "S1" in (logs / "INDEX.md").read_text()
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before  # the old folder is untouched
    again = legacy.migrate(project, ctx)
    assert again[0]["journals_copied"] == 0 and again[0]["sessions"] == []  # idempotent


def test_migrate_legacy_claude_transcripts_and_sync_runs_it(world, monkeypatch, capsys):
    from backfill import cli

    ctx, project = world["ctx"], world["project"]
    write_lines(project / ".claude" / "logs" / "transcripts" / "abc.jsonl", [
        {"type": "user", "timestamp": "t", "message": {"role": "user", "content": "legacy prompt"}}])
    monkeypatch.chdir(project)
    base = ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]
    assert cli.main([*base, "status"]) == 0 and ".claude/logs" in capsys.readouterr().out
    assert cli.main([*base, "sync"]) == 0
    assert "legacy prompt" in (project / ".claude-logs" / "history" / "abc.md").read_text()


def test_diverged_transcript_copy_is_kept(world):
    ctx, project = world["ctx"], world["project"]
    transcript = write_lines(world["tmp"] / "t.jsonl", [{"type": "user", "message": {"role": "user", "content": "first long version of the story"}}])
    ev = {"hook_event_name": "Stop", "session_id": "s", "cwd": str(project), "transcript_path": str(transcript)}
    claude.handle_event(ev, ctx)
    write_lines(transcript, [{"type": "user", "message": {"role": "user", "content": "x"}}])  # rewritten smaller
    claude.handle_event(ev, ctx)
    kept = list((project / ".claude-logs" / "transcripts").glob("s.prev-*.jsonl"))
    assert len(kept) == 1 and "first long version" in kept[0].read_text()


def _stop_in_process(args):
    ctx_args, transcript, cwd = args
    from backfill.util import Context

    ctx = Context.from_environment({}, **{k: Path(v) for k, v in ctx_args.items()})
    claude.handle_event({"hook_event_name": "Stop", "session_id": "race", "cwd": cwd, "transcript_path": transcript}, ctx)


def test_overlapping_hooks_do_not_duplicate_history(world):
    import multiprocessing

    ctx, project = world["ctx"], world["project"]
    transcript = write_lines(world["tmp"] / "t.jsonl", [{"type": "user", "message": {"role": "user", "content": f"unique prompt {i}"}} for i in range(40)])
    ctx_args = {"home": ctx.home, "claude_home": ctx.claude_home, "codex_home": ctx.codex_home, "shared_root": ctx.shared_root}
    jobs = [(ctx_args, str(transcript), str(project))] * 6
    with multiprocessing.get_context("spawn").Pool(6) as pool:
        pool.map(_stop_in_process, jobs)
    history = (project / ".claude-logs" / "history" / "race.md").read_text()
    assert all(history.count(f"unique prompt {i}\n") == 1 for i in range(40))


def test_advisory_lock_is_exclusive_and_releases(tmp_path):
    from backfill.util import advisory_lock

    lock = tmp_path / "x.lock"
    with advisory_lock(lock) as first:
        assert first is True
        with advisory_lock(lock, timeout_seconds=0.1) as second:  # same process, second handle: must not get it
            assert second is False
    with advisory_lock(lock, timeout_seconds=0.1) as third:
        assert third is True


def test_env_allow_and_deny_lists_and_metadata(world, monkeypatch):
    from backfill import core
    from backfill.roots import skip_reason
    from backfill.util import Context

    project = world["project"]
    kw = {"home": world["home"], "claude_home": world["ctx"].claude_home, "codex_home": world["ctx"].codex_home, "shared_root": world["ctx"].shared_root}
    assert "denylisted" in skip_reason(project, Context.from_environment({"BACKFILL_DENYLIST": str(project.parent)}, **kw))
    assert skip_reason(project, Context.from_environment({"CODEX_REPO_LOG_ALLOWLIST": str(world["tmp"] / "elsewhere")}, **kw)) == "not in allowlist.txt"
    assert skip_reason(project, Context.from_environment({"BACKFILL_ALLOWLIST": str(project)}, **kw)) == ""
    meta = core.metadata_snapshot({"BACKFILL_TAGS": "a, b", "TERM_PROGRAM": "iTerm.app", "USER": "me"}, project)
    assert meta["tags"] == ["a", "b"] and meta["ide"] == "iTerm.app" and meta["workspace"] == "demo"
