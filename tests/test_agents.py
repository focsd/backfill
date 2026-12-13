# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The Claude Code and Codex adapters: hook handling, incremental logging, redaction, install and uninstall round trips, notify chains and the backfill of existing history."""

from __future__ import annotations

import json

from conftest import read_lines, write_lines

from backfill import cli
from backfill.agents import claude, codex


def c_entry(role: str, content, **extra) -> dict:
    return {"type": role, "timestamp": "2026-10-11T08:00:00Z", "message": {"role": role, "content": content}, **extra}


CLAUDE_CONVO = [
    c_entry("user", "Plan the schema, my key is sk-ant-api03-abcdefghijklmnopqrstuvwxyz"),
    c_entry("assistant", [{"type": "text", "text": "Here is the plan."}, {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file": "a.py"}}],
            ),
    c_entry("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "file body"}]),
]


def fire(world, name, transcript=None, **extra):
    payload = {"hook_event_name": name, "session_id": "sess-1", "cwd": str(world["project"]),
               "transcript_path": str(transcript) if transcript else "", **extra}
    return claude.handle_event(payload, world["ctx"])


def test_claude_session_is_logged_and_redacted(world):
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    out = fire(world, "SessionStart", transcript)
    assert "Session logging is active" in out["hookSpecificOutput"]["additionalContext"]
    fire(world, "PostToolUse", tool_name="Read", tool_input={"password": "hunter2hunter2"})
    fire(world, "Stop", transcript)
    logs = world["project"] / ".claude-logs"
    history = (logs / "history" / "sess-1.md").read_text()
    assert "Plan the schema" in history and "sk-ant-api03" not in history and "[REDACTED:anthropic-key]" in history
    assert (logs / "transcripts" / "sess-1.jsonl").read_bytes() == transcript.read_bytes()  # raw copy is exact
    events = [json.dumps(e) for f in logs.glob("events-*.jsonl") for e in read_lines(f)]
    assert not any("hunter2hunter2" in e for e in events)
    turn = read_lines(next(logs.glob("turns-*.jsonl")))[0]
    assert turn["turn_number"] == 1 and turn["agent"] == "claude"
    assert (logs / ".gitignore").read_text() == "*\n"
    assert "sess-1"[:8] in (logs / "INDEX.md").read_text()


def test_claude_incremental_append_only_processes_new_lines(world):
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO[:1])
    fire(world, "Stop", transcript)
    write_lines(transcript, [c_entry("assistant", [{"type": "text", "text": "second answer"}])], mode="a")
    fire(world, "Stop", transcript)
    history = (world["project"] / ".claude-logs" / "history" / "sess-1.md").read_text()
    assert history.count("Plan the schema") == 1 and "second answer" in history


def test_redacted_transcript_mode(world):
    (world["project"] / ".agents").mkdir()
    (world["project"] / ".agents" / "backfill.toml").write_text('[capture]\ntranscripts = "redacted"\n')
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "Stop", transcript)
    copy = (world["project"] / ".claude-logs" / "transcripts" / "sess-1.jsonl").read_text()
    assert "sk-ant-api03" not in copy and "Plan the schema" in copy
    write_lines(transcript, [c_entry("assistant", [{"type": "text", "text": "more"}])], mode="a")
    fire(world, "Stop", transcript)
    assert len((world["project"] / ".claude-logs" / "transcripts" / "sess-1.jsonl").read_text().splitlines()) == 4


def test_project_config_controls_logging(world):
    cfg = world["project"] / ".agents" / "backfill.toml"
    cfg.parent.mkdir()
    cfg.write_text('agents = ["codex"]\n')
    assert fire(world, "SessionStart") is None
    assert not (world["project"] / ".claude-logs").exists()
    cfg.write_text('enabled = false\n')
    assert fire(world, "Stop") is None
    cfg.write_text('[logs]\nclaude_dir = "../escape"\n')  # traversal is rejected, default folder is used
    fire(world, "SessionStart")
    assert (world["project"] / ".claude-logs").is_dir() and not (world["tmp"] / "work" / "escape").exists()


def test_opt_in_mode_needs_project_config(world):
    ctx = world["ctx"]
    ctx.shared_root.mkdir(parents=True)
    (ctx.shared_root / "config.toml").write_text('mode = "opt-in"\n')
    fire(world, "SessionStart")
    assert not (world["project"] / ".claude-logs").exists()
    (world["project"] / ".agents").mkdir()
    (world["project"] / ".agents" / "backfill.toml").write_text("enabled = true\n")
    fire(world, "SessionStart")
    assert (world["project"] / ".claude-logs").is_dir()


def test_home_directory_is_never_logged(world):
    payload = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(world["home"])}
    assert claude.handle_event(payload, world["ctx"]) is None
    assert not (world["home"] / ".claude-logs").exists()


def test_resume_digest_in_session_context(world):
    (world["project"] / ".agents").mkdir()
    (world["project"] / ".agents" / "backfill.toml").write_text("[context]\nresume = true\nnotes = 'Use tabs.'\n")
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    fire(world, "Stop", transcript)
    payload = {"hook_event_name": "SessionStart", "session_id": "sess-2", "cwd": str(world["project"])}
    text = claude.handle_event(payload, world["ctx"])["hookSpecificOutput"]["additionalContext"]
    assert "Where the previous session stopped" in text and "Plan the schema" in text and "Use tabs." in text


def test_claude_backfill_from_existing_history(world):
    ctx, project = world["ctx"], world["project"]
    source = ctx.claude_home / "projects" / claude.project_dir_name(project)
    write_lines(source / "abc.jsonl", [{**e, "cwd": str(project)} for e in CLAUDE_CONVO])
    layout_report = claude.backfill(project, ctx)
    assert layout_report["sessions"][0]["session_id"] == "abc"
    assert json.loads((project / ".claude-logs" / "session_state" / "abc.json").read_text())["turn_count"] == 1
    assert "Plan the schema" in (project / ".claude-logs" / "history" / "abc.md").read_text()
    again = claude.backfill(project, ctx)  # idempotent
    assert len(again["sessions"]) == 1


def test_claude_install_roundtrip_and_legacy_migration(world):
    ctx = world["ctx"]
    settings = ctx.claude_home / "settings.json"
    legacy = {"hooks": {"Stop": [{"matcher": "", "hooks": [{"type": "command", "command": '"py" "/h/.claude-repo-logger/claude_logger_launcher.py" hook'}]}],
                        "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine.sh"}]}]},
              "model": "sonnet"}
    settings.write_text(json.dumps(legacy))
    ctx.claude_home.joinpath("CLAUDE.md").write_text("# mine\n\n<!-- claude-repo-logger:start -->\nold\n<!-- claude-repo-logger:end -->\n")
    report = claude.install(ctx, python_exe="/usr/bin/python3", retain_days=3650)
    assert report["replaced_legacy_logger"]
    data = json.loads(settings.read_text())
    assert data["cleanupPeriodDays"] == 3650 and data["model"] == "sonnet"
    assert claude.installation(ctx)["all_hooks_registered"] and not claude.installation(ctx)["legacy_hooks"]
    assert any(h["hooks"][0]["command"] == "mine.sh" for h in data["hooks"]["PostToolUse"])  # user's own hook survives
    memory = ctx.claude_home.joinpath("CLAUDE.md").read_text()
    assert "claude-repo-logger" not in memory and memory.count("<!-- backfill:start -->") == 1 and "# mine" in memory
    claude.install(ctx, python_exe="/usr/bin/python3")  # idempotent
    assert sum(len(v) for v in json.loads(settings.read_text())["hooks"].values()) == 9
    claude.uninstall(ctx)
    after = json.loads(settings.read_text())
    assert "cleanupPeriodDays" not in after and list(after["hooks"]) == ["PostToolUse"]
    assert "backfill" not in ctx.claude_home.joinpath("CLAUDE.md").read_text()


def test_invalid_settings_json_stops_install(world):
    (world["ctx"].claude_home / "settings.json").write_text("{not json")
    try:
        claude.install(world["ctx"], python_exe="py")
    except ValueError:
        pass
    else:
        raise AssertionError("install must refuse to overwrite an unreadable settings.json")
    assert (world["ctx"].claude_home / "settings.json").read_text() == "{not json"


# --- codex -----------------------------------------------------------------------------------------------------


def rollout(cwd: str, session_id: str = "019e0000-aaaa") -> list[dict]:
    return [
        {"timestamp": "t0", "type": "session_meta", "payload": {"id": session_id, "cwd": cwd}},
        {"timestamp": "t1", "type": "turn_context", "payload": {"model": "gpt-x", "cwd": cwd}},
        {"timestamp": "t2", "type": "response_item", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "sys"}]}},
        {"timestamp": "t3", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "add a test, token=abcdef123456"}]}},
        {"timestamp": "t4", "type": "response_item", "payload": {"type": "function_call", "name": "exec", "arguments": "{\"cmd\":\"ls\"}", "call_id": "c1"}},
        {"timestamp": "t5", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "a.py"}},
        {"timestamp": "t6", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Done."}]}},
        {"timestamp": "t7", "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 7}}}},
    ]


def test_codex_notify_finds_rollout_and_logs_turn(world):
    ctx, project = world["ctx"], world["project"]
    write_lines(ctx.codex_home / "sessions" / "2026" / "10" / "11" / "rollout-2026-10-11T08-00-00-019e0000-aaaa.jsonl", rollout(str(project)))
    payload = {"type": "agent-turn-complete", "thread-id": "019e0000-aaaa", "turn-id": "t1", "cwd": str(project),
               "input-messages": ["add a test"], "last-assistant-message": "Done."}
    codex.handle_payload(payload, ctx, source="notify")
    logs = project / ".codex-logs"
    history = (logs / "history" / "019e0000-aaaa.md").read_text()
    assert "add a test" in history and "abcdef123456" not in history and "**Tool call:** `exec`" in history and "sys" not in history.split("## User")[0]
    turn = read_lines(next(logs.glob("turns-*.jsonl")))[0]
    assert turn["turn_number"] == 1 and turn["last_assistant_message"] == "Done."
    state = json.loads((logs / "session_state" / "019e0000-aaaa.json").read_text())
    assert (state["input_tokens"], state["cache_read_tokens"], state["output_tokens"], state["model"]) == (60, 40, 7, "gpt-x")


def test_codex_backfill_groups_by_project(world):
    ctx, project = world["ctx"], world["project"]
    write_lines(ctx.codex_home / "sessions" / "r" / "rollout-1-019e0000-aaaa.jsonl", rollout(str(project)))
    other = world["tmp"] / "work" / "other"
    (other / ".git").mkdir(parents=True)
    write_lines(ctx.codex_home / "sessions" / "r" / "rollout-2-019e0000-bbbb.jsonl", rollout(str(other), "019e0000-bbbb"))
    report = codex.backfill(project, ctx)
    assert [s["session_id"] for s in report["sessions"]] == ["019e0000-aaaa"]
    assert not (other / ".codex-logs").exists()
    everything = codex.backfill_all(ctx)
    assert len(everything["projects"]) == 2 and (other / ".codex-logs" / "history" / "019e0000-bbbb.md").exists()


def test_codex_install_chains_foreign_notify_and_restores_on_uninstall(world):
    ctx = world["ctx"]
    config = ctx.codex_home / "config.toml"
    config.write_text('notify = ["bash", "/x/other.sh"]\n\n[projects]\nfoo = 1\n')
    codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])
    text = config.read_text()
    assert text.startswith("notify = [") and "--previous-notify" in text and "[projects]" in text and "\n\n[projects]" in text
    assert codex.installation(ctx)["homes"][0]["notify"] == "backfill"
    assert len(codex.installation(ctx)["homes"][0]["hooks_registered"]) == 8
    second = codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])
    assert second["homes"][0]["notify"] == "already-configured" and second["homes"][0]["lifecycle_hooks"] == "already-configured"
    codex.uninstall(ctx)
    assert config.read_text().startswith('notify = ["bash", "/x/other.sh"]') and "[projects]" in config.read_text()
    assert not (ctx.codex_home / "hooks.json").read_text().count("run.py")


def test_codex_replaces_old_logger_notify(world):
    ctx = world["ctx"]
    (ctx.codex_home / "config.toml").write_text('notify = ["bash", "/Users/x/.codex-repo-logger/codex_notify.sh"]\n')
    report = codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])
    assert report["homes"][0]["notify"] == "replaced-old-logger" and report["homes"][0]["chained_command"] is None


def test_cli_end_to_end(world, monkeypatch, capsys):
    monkeypatch.chdir(world["project"])
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT"):
        monkeypatch.delenv(key, raising=False)
    base = ["--claude-home", str(world["ctx"].claude_home), "--codex-home", str(world["ctx"].codex_home), "--shared-root", str(world["ctx"].shared_root)]
    assert cli.main([*base, "install", "--python", "/usr/bin/python3"]) == 0
    assert cli.main([*base, "init"]) == 0 and (world["project"] / ".agents" / "backfill.toml").exists()
    assert cli.main([*base, "status", "--json"]) == 0
    assert '"installation"' in capsys.readouterr().out
    assert cli.main([*base, "off"]) == 0
    assert fire(world, "SessionStart") is None
    assert cli.main([*base, "on"]) == 0
    assert fire(world, "SessionStart") is not None
    assert cli.main([*base, "audit"]) == 0
    assert cli.main([*base, "uninstall"]) == 0


# --- real-world configs (Windows machine backup, Nov 2026) ----------------------------------------------------

CU = r"C:\Users\user\AppData\Local\OpenAI\Codex\runtimes\cua_node\1fb7137c46617d50\bin\node_modules\@oai\sky\bin\windows\codex-computer-use.exe"


def wrapper_line(inner: list[str] | None) -> str:
    command = [CU, "turn-ended"]
    if inner:
        command += ["--previous-notify", json.dumps(inner, separators=(",", ":"))]
    return f"notify = {json.dumps(command)}\n"


def read_notify(path):
    return codex.parse_notify(path.read_text())[0]


def test_codex_logger_nested_inside_computer_use_wrapper_is_replaced_in_place(world):
    ctx = world["ctx"]
    config = ctx.codex_home / "config.toml"
    old = [r"C:\Windows\py.exe", "-3", r"C:\Users\user\AppData\Local\OpenAI\CodexRepoLogger\codex_repo_router.py"]
    config.write_text(wrapper_line(old) + "\n[desktop]\nx = 1\n")
    report = codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])
    assert report["homes"][0]["notify"] == "replaced-old-logger"
    command = read_notify(config)
    assert command[:2] == [CU, "turn-ended"]  # the wrapper stays outermost
    inner = codex.parse_previous(command)
    assert codex.is_backfill_notify(inner) and "codex_repo_router.py" not in config.read_text()
    assert codex.installation(ctx)["homes"][0]["notify"] == "backfill"
    again = codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])
    assert again["homes"][0]["notify"] == "already-configured"
    codex.uninstall(ctx)
    assert read_notify(config) == [CU, "turn-ended"] and "[desktop]" in config.read_text()  # the pre-logging form


def test_codex_wrapper_without_logger_gets_backfill_chained_behind_it(world):
    ctx = world["ctx"]
    config = ctx.codex_home / "config.toml"
    config.write_text(wrapper_line(None))
    assert codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])["homes"][0]["notify"] == "chained-after-existing"
    outer = read_notify(config)
    assert codex.is_backfill_notify(outer) and codex.parse_previous(outer) == [CU, "turn-ended"]
    codex.uninstall(ctx)
    assert read_notify(config) == [CU, "turn-ended"]


def test_codex_old_fanout_and_router_loggers_are_recognised(world):
    for name in ("codex_notify_fanout.py", "codex_notify_router.py"):
        ctx = world["ctx"]
        (ctx.codex_home / "config.toml").write_text(wrapper_line([r"C:\Windows\py.exe", "-3", rf"D:\classroom-manager\scripts\{name}"]))
        assert codex.install(ctx, python_exe="/usr/bin/python3", homes=[ctx.codex_home])["homes"][0]["notify"] == "replaced-old-logger"


def test_read_only_project_is_skipped_without_error(world):
    import os
    import sys

    import pytest

    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("needs POSIX permissions and a non-root user")
    project = world["project"]
    project.chmod(0o500)
    try:
        assert fire(world, "SessionStart") is None
        assert not world["ctx"].errors_log.exists()
    finally:
        project.chmod(0o700)


def test_memory_sync_uses_project_store_for_both_agents(world):
    ctx, project = world["ctx"], world["project"]
    system = ctx.claude_home / "projects" / claude.project_dir_name(project) / "memory"
    system.mkdir(parents=True)
    (system / "MEMORY.md").write_text("- [A](a.md)\n")
    (system / "a.md").write_text("fact a\n")
    project.joinpath("AGENTS.md").write_text("# mine\n")
    project.joinpath(".claude").mkdir()
    project.joinpath(".claude", "settings.local.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))

    report = cli.do_sync(project, ctx, None)
    mem = next(item for item in report if item["agent"] == "memory")
    store = project / ".agents" / "memory"
    assert sorted(mem["imported"]) == ["MEMORY.md", "a.md"] and (store / "a.md").read_text() == "fact a\n"
    assert (store / ".gitignore").read_text() == "*\n"
    local = json.loads((project / ".claude" / "settings.local.json").read_text())
    assert local["autoMemoryDirectory"] == str(store.resolve()) and local["permissions"]["allow"] == ["Bash(ls)"]
    agents_md = project.joinpath("AGENTS.md").read_text()
    assert agents_md.startswith("# mine") and agents_md.count("backfill-memory:start") == 1 and ".agents/memory/" in agents_md
    assert not any(p.is_symlink() for p in store.rglob("*"))

    (store / "a.md").write_text("edited in the repo\n")  # the repo copy is newer: the system file is not imported again
    again = next(item for item in cli.do_sync(project, ctx, None) if item["agent"] == "memory")
    assert again["imported"] == [] and again["claude"]["changed"] is False and again["codex"]["changed"] is False
    assert (store / "a.md").read_text() == "edited in the repo\n"
    assert agents_md == project.joinpath("AGENTS.md").read_text()


def test_memory_dir_cannot_leave_the_project(world):
    from backfill.config import load_config

    project = world["project"]
    project.joinpath(".agents").mkdir()
    project.joinpath(".agents", "backfill.toml").write_text('[memory]\ndir = "../outside"\n')
    assert load_config(world["ctx"], project)["memory"]["dir"] == ".agents/memory"


def test_global_memory_is_mirrored_without_overwriting_local_edits(world):
    from backfill import memory

    ctx, project = world["ctx"], world["project"]
    glob = memory.global_dir(ctx)
    glob.mkdir(parents=True)
    (glob / "me.md").write_text("---\nname: me\ndescription: who I am\n---\nv1\n")
    store = project / ".agents" / "memory"
    cli.do_sync(project, ctx, None)
    assert (store / "global" / "me.md").read_text().endswith("v1\n")
    assert "[me](global/me.md) - who I am" in (store / "MEMORY.md").read_text()

    (glob / "me.md").write_text("---\nname: me\ndescription: who I am\n---\nv2\n")  # global changes: the project follows
    cli.do_sync(project, ctx, None)
    assert (store / "global" / "me.md").read_text().endswith("v2\n")

    (store / "global" / "me.md").write_text("local edit\n")  # an edit in the project is kept and can be published
    assert memory.pull_global(ctx, store)["local_edits"] == ["me.md"]
    assert (store / "global" / "me.md").read_text() == "local edit\n"
    (glob / "me.md").write_text("v3\n")
    assert memory.pull_global(ctx, store)["conflicts"] == ["me.md"]
    memory.promote(ctx, store, store / "global" / "me.md")
    assert (glob / "me.md").read_text() == "local edit\n" and memory.pull_global(ctx, store)["unchanged"] == ["me.md"]

    (store / "mine.md").write_text("project fact\n")  # a project fact becomes global; nothing is deleted
    memory.promote(ctx, store, store / "mine.md")
    assert (glob / "mine.md").exists() and (store / "mine.md").exists()
    assert cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root),
                     "memory", "status", "--project", str(project)]) == 0


def test_logs_are_protected_by_deny_rules_and_doctor_reports_memory(world):
    from backfill import guard, status

    ctx, project = world["ctx"], world["project"]
    project.joinpath(".claude").mkdir()
    project.joinpath(".claude", "settings.local.json").write_text(json.dumps({"permissions": {"deny": ["Bash(rm -rf *)"], "allow": ["Bash(ls)"]}}))
    (ctx.codex_home / "config.toml").write_text("[features]\nmemories = true\n")
    cli.do_sync(project, ctx, None)
    local = json.loads((project / ".claude" / "settings.local.json").read_text())
    assert local["permissions"]["deny"] == ["Bash(rm -rf *)", "Edit(/.claude-logs/**)", "Edit(/.codex-logs/**)"]
    assert local["permissions"]["allow"] == ["Bash(ls)"]
    cli.do_sync(project, ctx, None)  # idempotent
    assert json.loads((project / ".claude" / "settings.local.json").read_text()) == local
    assert not list(project.rglob("*.bak-*")) and list((ctx.shared_root / "backups").glob("settings.local.json.bak-*"))  # no litter in the project

    checks = {c["name"]: c for c in status.doctor(ctx, project)["checks"]}
    assert checks["memory: claude uses the project store"]["status"] == "ok"
    assert checks["memory: log folders protected from edits"]["status"] == "ok"
    assert checks["memory: codex built-in memories off"]["status"] == "warn"
    assert guard.deny_rules({"logs": {"claude_dir": "a", "codex_dir": "b"}}) == ["Edit(/a/**)", "Edit(/b/**)"]

    project.joinpath(".claude", "settings.local.json").write_text("{not json")
    assert "was left alone" in guard.protect_logs(project, ctx, status.load_config(ctx, project))["problem"]


def nudge_config(world, body="enabled = true\nturns = 2\ntool_calls = 0\n"):
    (world["project"] / ".agents").mkdir(exist_ok=True)
    (world["project"] / ".agents" / "backfill.toml").write_text(f"[nudge]\n{body}")


def nudges_file(world):
    path = world["ctx"].shared_root / "nudges.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_nudge_written_once_after_the_threshold_and_shown_by_status(world, capsys):
    nudge_config(world)
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO[:1])
    fire(world, "Stop", transcript)
    assert nudges_file(world) == {}  # one turn: below the threshold
    write_lines(transcript, [c_entry("assistant", [{"type": "text", "text": "more"}])], mode="a")
    fire(world, "Stop", transcript)
    ((root, items),) = nudges_file(world).items()
    assert root == str(world["project"]) and list(items) == ["sess-1"] and items["sess-1"]["turns"] == 2
    stamp = items["sess-1"]["at"]
    fire(world, "Stop", transcript)
    fire(world, "SessionEnd", transcript)
    assert nudges_file(world)[root]["sess-1"]["at"] == stamp  # once per session
    base = ["--claude-home", str(world["ctx"].claude_home), "--codex-home", str(world["ctx"].codex_home), "--shared-root", str(world["ctx"].shared_root)]
    assert cli.main([*base, "status", "--project", str(world["project"])]) == 0
    assert "Capture reminders" in capsys.readouterr().out


def test_nudge_off_by_default_writes_nothing(world):
    transcript = write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO)
    for _ in range(40):
        fire(world, "Stop", transcript)
    assert nudges_file(world) == {}
    nudge_config(world, "enabled = false\nturns = 1\n")
    fire(world, "Stop", transcript)
    assert nudges_file(world) == {}


def test_no_nudge_when_the_session_already_asked_for_a_capture(world):
    nudge_config(world, "enabled = true\nturns = 1\ntool_calls = 0\n")
    convo = [c_entry("user", "take all the intelligence from this session and write it down"), *CLAUDE_CONVO[1:2]]
    fire(world, "Stop", write_lines(world["tmp"] / "t.jsonl", convo))
    assert nudges_file(world) == {}


def test_nudge_failure_never_breaks_logging(world, monkeypatch):
    from backfill import nudge

    nudge_config(world, "enabled = true\nturns = 1\ntool_calls = 0\n")
    monkeypatch.setattr(nudge, "_save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    fire(world, "Stop", write_lines(world["tmp"] / "t.jsonl", CLAUDE_CONVO))
    assert (world["project"] / ".claude-logs" / "history" / "sess-1.md").exists()
    assert "disk full" in (world["ctx"].shared_root / "hook-errors.log").read_text()


def test_codex_turn_nudges_too(world):
    nudge_config(world, "enabled = true\nturns = 1\ntool_calls = 0\n")
    codex.handle_payload({"type": "agent-turn-complete", "thread-id": "thr-1", "turn-id": "t1", "cwd": str(world["project"]),
                          "input-messages": ["hello there"], "last-assistant-message": "hi"}, world["ctx"])
    assert [v["agent"] for v in nudges_file(world)[str(world["project"])].values()] == ["codex"]
