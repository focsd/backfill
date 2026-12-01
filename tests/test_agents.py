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
