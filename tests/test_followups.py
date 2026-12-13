# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Fixes found while running backfill on 49 real repositories (audit gate, duplicate key kind, retain message, digest links,
block spacing, backups out of the agents' folders, `sync --all` doing the memory setup)."""
from __future__ import annotations

from conftest import write_lines

from backfill import cli, memory, mine
from backfill.agents import claude
from backfill.redact import Redactor


def base(world):
    ctx = world["ctx"]
    return ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]


def clean_env(monkeypatch, world):
    monkeypatch.chdir(world["project"])
    for key in ("BACKFILL_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "BACKFILL_ROOT", "BACKFILL_DISABLE"):
        monkeypatch.delenv(key, raising=False)


def log_a_session(world, secret=""):
    convo = [{"type": "user", "timestamp": "2026-10-11T08:00:00Z", "message": {"role": "user", "content": "hello " + secret}}]
    transcript = write_lines(world["tmp"] / "t.jsonl", convo)
    # a raw transcript copy holds the secret as written; the readable history is redacted at write time, so seed it afterwards
    claude.handle_event({"hook_event_name": "Stop", "session_id": "s1", "cwd": str(world["project"]), "transcript_path": str(transcript)}, world["ctx"])
    return world["project"] / ".claude-logs" / "history" / "s1.md"


def test_an_anthropic_key_is_counted_once():
    found = Redactor().count("key sk-ant-api03-" + "a" * 40)
    assert found == {"anthropic-key": 1}


def test_an_openai_key_is_still_found():
    assert Redactor().count("key sk-proj-" + "b" * 40) == {"openai-key": 1}


def test_audit_strict_exits_one_while_secrets_remain(world, monkeypatch):
    clean_env(monkeypatch, world)
    history = log_a_session(world)
    history.write_text(history.read_text() + "\nmy password=hunter2hunter2\n")
    args = base(world)
    assert cli.main([*args, "audit"]) == 0  # reporting alone never fails
    assert cli.main([*args, "audit", "--strict"]) == 1
    assert cli.main([*args, "audit", "--fix", "--strict"]) == 0  # fixed, nothing left
    assert cli.main([*args, "audit", "--strict"]) == 0


def test_retain_zero_days_says_what_is_wrong(world, monkeypatch, capsys):
    clean_env(monkeypatch, world)
    assert cli.main([*base(world), "retain", "--days", "0"]) == 2
    err = capsys.readouterr().err
    assert "at least 1" in err and "pass --days N" not in err


def test_quoted_prompts_drop_links_to_local_files():
    text = "what changed[@run.sh](file:///Users/x/repo/scripts/run.sh) and see [the docs](https://example.com/a) or [rel](docs/x.md)"
    out = mine.plain_links(text)
    assert "file://" not in out and "docs/x.md" not in out
    assert "@run.sh" in out and "[the docs](https://example.com/a)" in out


def test_the_memory_block_follows_one_blank_line():
    block = "<!-- backfill-memory:start -->\nx\n<!-- backfill-memory:end -->\n"
    for existing in ("# T\n", "# T\n\n", "# T\n\n\n", "# T"):
        out = memory.with_block(existing, block)
        assert out == "# T\n\n" + block, repr(existing)
    assert memory.with_block("", block) == block
    assert memory.with_block(out, block) == out  # repeating changes nothing


def test_agent_settings_backups_go_to_the_backfill_folder(world):
    ctx = world["ctx"]
    (ctx.claude_home / "settings.json").write_text('{"theme": "dark"}\n')
    claude.install(ctx, python_exe="/usr/bin/python3")
    claude.install(ctx, python_exe="/usr/bin/python3")
    assert not list(ctx.claude_home.glob("*.bak-*"))
    assert list((ctx.shared_root / "backups").glob("settings.json.bak-*"))


def test_sync_all_sets_up_memory_and_log_protection_in_every_project(world, monkeypatch):
    clean_env(monkeypatch, world)
    log_a_session(world)
    args = base(world)
    assert cli.main([*args, "sync", "--all"]) == 0
    project = world["project"]
    assert (project / ".agents" / "memory" / "README.md").exists()
    assert "Project memory" in (project / "AGENTS.md").read_text()
    settings = (project / ".claude" / "settings.local.json").read_text()
    assert "autoMemoryDirectory" in settings and ".claude-logs" in settings


def test_a_folder_that_holds_the_data_folder_is_not_taken_for_a_project(tmp_path, capsys):
    """A home that is not the real one (a test's, or BACKFILL_HOME elsewhere) has ``.backfill/config.toml``, which is also a project config name."""
    import subprocess

    from backfill.roots import find_root

    sandbox = tmp_path / "sandbox"
    project = sandbox / "proj"
    (sandbox / ".backfill").mkdir(parents=True)
    (sandbox / ".backfill" / "config.toml").write_text('mode = "all"\n', encoding="utf-8")
    project.mkdir()
    subprocess.run(["git", "-C", str(project), "init", "-q"], check=True)
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    assert find_root(str(project), {}, real_home, sandbox / ".backfill") == project.resolve()
    assert find_root(str(project), {}, real_home) == sandbox.resolve()  # without the data folder named, the machine config looks like a project config
    # a project that really has .backfill/config.toml of its own is still found
    own = tmp_path / "own"
    (own / ".backfill").mkdir(parents=True)
    (own / ".backfill" / "config.toml").write_text("enabled = true\n", encoding="utf-8")
    assert find_root(str(own / "src"), {}, real_home, sandbox / ".backfill") == own.resolve()
