# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill loggers``: finding older logger setups, turning them off with copy, backup and note, and archiving their scripts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from backfill import cli, connections, core, legacy, loggers
from backfill.agents import codex
from backfill.config import load_config
from backfill.layout import Layout
from backfill.util import write_json

COMMAND_LOGGER = '''#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0

    event_type = argv[1]
    extra: dict[str, Any] = {}
    log_dir = Path(__file__).resolve().parent.parent / "_codex_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    with (log_dir / "commands.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event": event_type, **extra}) + "\\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
'''


def kinds(root, ctx):
    return sorted(f["kind"] for f in loggers.scan(root, ctx))


def run_cli(world, *args):
    ctx = world["ctx"]
    return cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root), *args])


def backups(world):
    return sorted((world["ctx"].shared_root / "backups" / "legacy-loggers").glob("*"))


def notes(root):
    path = root / ".agents" / "legacy-loggers.md"
    return path.read_text() if path.exists() else ""


def hook(command):
    return {"hooks": [{"type": "command", "command": command}]}


def test_a_clean_project_has_nothing_to_report(world, capsys):
    assert loggers.scan(world["project"], world["ctx"]) == []
    assert run_cli(world, "loggers", "--project", str(world["project"])) == 0
    assert "no older logger setups found" in capsys.readouterr().out


def test_a_notify_that_runs_an_old_logger_is_turned_off_backed_up_and_noted(world):
    ctx, root = world["ctx"], world["project"]
    config = root / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('notify = ["python", "scripts/codex_log_turn.py"]\n\n[history]\npersistence = "save-all"\n')
    (root / "scripts").mkdir()
    (root / "scripts" / "codex_log_turn.py").write_text("print('old logger')\n")
    assert kinds(root, ctx) == ["codex-project-notify"]
    report = loggers.fix(root, ctx)
    assert [(a["kind"], a["path"]) for a in report["actions"]] == [("codex-project-notify", ".codex/config.toml")]
    assert codex.parse_notify(config.read_text()) == (None, None)  # the notify line is dropped: the global backfill notify applies, no machine path stays in the file
    assert config.read_text().startswith("[history]") and 'persistence = "save-all"' in config.read_text() and "codex_log_turn" not in config.read_text()
    # the setup is backed up first: the config and the script it ran, with a manifest
    (backup,) = backups(world)
    assert (backup / ".codex" / "config.toml").read_text().startswith('notify = ["python", "scripts/codex_log_turn.py"]')
    assert (backup / "scripts" / "codex_log_turn.py").read_text() == "print('old logger')\n"
    assert json.loads((backup / "manifest.json").read_text())["files"] == [".codex/config.toml", "scripts/codex_log_turn.py"]
    assert not list(config.parent.glob("*.bak*"))
    # noted in the project, with the way back; the script itself is untouched
    note = notes(root)
    assert "older loggers turned off by backfill" in note and str(backup) in note and 'cp "' in note and ".codex/config.toml" in note
    assert (root / "scripts" / "codex_log_turn.py").exists()
    assert kinds(root, ctx) == [] and loggers.fix(root, ctx)["actions"] == [] and len(backups(world)) == 1  # repeating changes nothing


def test_a_known_old_router_is_dropped_from_the_project_config(world):
    ctx, root = world["ctx"], world["project"]
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text('notify = ["bash", "tools/codex_repo_logger/codex_notify.sh"]\n')
    assert loggers.fix(root, ctx)["actions"][0]["result"].startswith("logger removed")
    assert codex.parse_notify((root / ".codex" / "config.toml").read_text()) == (None, None)


def test_a_notify_that_is_not_a_logger_is_kept_and_chained_behind_backfill(world):
    ctx, root = world["ctx"], world["project"]
    config = root / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text('notify = ["python", "scripts/ping.py"]\n')
    assert kinds(root, ctx) == ["codex-project-notify-other"]
    loggers.fix(root, ctx)
    command, _ = codex.parse_notify(config.read_text())
    assert codex.is_backfill_notify(command) and codex.parse_previous(command) == ["python", "scripts/ping.py"]
    assert kinds(root, ctx) == []


def test_older_claude_hooks_are_removed_by_default_and_other_hooks_stay(world):
    ctx, root = world["ctx"], world["project"]
    path = root / ".claude" / "settings.json"
    path.parent.mkdir()
    (root / "scripts" / "ops").mkdir(parents=True)
    (root / "scripts" / "ops" / "claude_log_turn.py").write_text("print('old')\n")
    write_json(path, {"theme": "dark", "hooks": {
        "Stop": [hook('python3 "$CLAUDE_PROJECT_DIR/scripts/ops/claude_log_turn.py"')],
        "SessionStart": [hook('python3 "$CLAUDE_PROJECT_DIR/scripts/ops/claude_log_turn.py"')],
        "UserPromptSubmit": [hook("node .agent-kit/trigger.cjs claude")],
    }})
    assert kinds(root, ctx) == ["claude-project-hook"]
    dry = loggers.fix(root, ctx, dry_run=True)
    assert dry["actions"][0]["result"] == "would turn off" and "claude_log_turn" in path.read_text() and not backups(world) and not notes(root)
    assert loggers.fix(root, ctx)["actions"][0]["result"] == "removed 2 hook command(s)"
    settings = json.loads(path.read_text())
    assert settings["theme"] == "dark" and list(settings["hooks"]) == ["UserPromptSubmit"]  # the other hook and setting are kept
    (backup,) = backups(world)
    assert "claude_log_turn" in (backup / ".claude" / "settings.json").read_text() and (backup / "scripts" / "ops" / "claude_log_turn.py").exists()
    assert kinds(root, ctx) == [] and "claude-project-hook" in notes(root)


def test_a_hooks_file_with_only_older_loggers_loses_the_hooks_key(world):
    root = world["project"]
    path = root / ".claude" / "settings.local.json"
    path.parent.mkdir()
    write_json(path, {"permissions": {"deny": ["Edit(/x/**)"]}, "hooks": {"Stop": [hook("python3 .claude/hooks/save-transcript.py")]}})
    loggers.fix(root, world["ctx"])
    assert json.loads(path.read_text()) == {"permissions": {"deny": ["Edit(/x/**)"]}}


def test_a_command_logger_is_switched_off_for_both_agents_and_kept(world):
    ctx, root = world["ctx"], world["project"]
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text(COMMAND_LOGGER)
    assert kinds(root, ctx) == ["command-logger"]
    loggers.fix(root, ctx)
    text = script.read_text()
    compile(text, str(script), "exec")
    assert "turned off by `backfill loggers --fix`" in text and "return 0\n\n    event_type" in text and script.exists()
    assert kinds(root, ctx) == [] and loggers.fix(root, ctx)["actions"] == [] and text.count("turned off by") == 1
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    for extra in ({"CLAUDECODE": "1"}, {}):  # inside Claude and outside it: nothing is written, not even the folder
        subprocess.run([sys.executable, str(script), "command-finished"], env={**env, **extra}, check=True)
    assert not (root / "_codex_logs").exists()
    (backup,) = backups(world)
    assert (backup / "scripts" / "codex_log_command.py").read_text() == COMMAND_LOGGER  # the original is in the backup


def test_the_off_block_fits_a_command_logger_without_a_blank_line_after_its_early_return(world):
    ctx, root = world["ctx"], world["project"]
    script = root / "scripts" / "codex" / "codex_log_command.py"
    script.parent.mkdir(parents=True)
    script.write_text('import os\nfrom pathlib import Path\n\n\ndef main(argv):\n    if len(argv) < 2:\n        return 0\n    extra = {}\n    return Path("_codex_logs")\n')
    loggers.fix(root, ctx)
    text = script.read_text()
    compile(text, str(script), "exec")
    assert text.count("turned off by") == 1 and "return 0\n\n    # turned off" in text and "    return 0\n\n    extra = {}" in text


def test_a_command_logger_with_another_layout_is_reported_not_edited(world):
    ctx, root = world["ctx"], world["project"]
    script = root / "tools" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text('import os\nLOG = "_codex_logs"\n\ndef main():\n    pass\n')
    found = loggers.scan(root, ctx)
    assert found[0]["kind"] == "command-logger" and found[0]["fix"] is None and "by hand" in found[0]["hint"]
    assert loggers.fix(root, ctx)["actions"] == [] and "turned off" not in script.read_text() and not backups(world) and not notes(root)


def test_an_old_log_folder_is_flagged_only_while_it_is_still_written(world):
    ctx, root = world["ctx"], world["project"]
    folder = root / "_codex_logs"
    folder.mkdir()
    (folder / "turns.jsonl").write_text("{}\n")
    assert kinds(root, ctx) == ["legacy-folder-active"]
    old = time.time() - 30 * 86400
    os.utime(folder / "turns.jsonl", (old, old))
    os.utime(folder, (old, old))
    assert kinds(root, ctx) == []


def test_the_older_logs_are_copied_into_backfill_before_anything_is_switched_off(world):
    ctx, root = world["ctx"], world["project"]
    old = root / "_codex_logs"
    old.mkdir()
    (old / "commands-2026-12-01.jsonl").write_text('{"event": "command-finished", "note": "kept"}\n')
    (old / "turns-2026-12-01.jsonl").write_text('{"session_id": "s1", "timestamp_utc": "2026-12-01T10:00:00Z", "prompt": "hi", "assistant": "hello"}\n')
    (old / "scratch.txt").write_text("not logger data\n")
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text(COMMAND_LOGGER)
    report = loggers.fix(root, ctx)
    log_dir = Layout(root, "codex", load_config(ctx, root)).log_dir
    assert (log_dir / "commands-2026-12-01.jsonl").exists() and report["data"]["journals_copied"] >= 2
    assert (old / "commands-2026-12-01.jsonl").exists() and (old / "scratch.txt").exists()  # the old folder is only read
    assert report["data"]["left_in_place"] == {"_codex_logs": ["scratch.txt"]}
    note = notes(root)
    assert "were copied into backfill's log folders" in note and "scratch.txt" in note and "Nothing was deleted" in note


def test_when_the_logs_cannot_be_copied_nothing_is_switched_off(world, monkeypatch):
    ctx, root = world["ctx"], world["project"]
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text(COMMAND_LOGGER)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(legacy, "migrate", boom)
    report = loggers.fix(root, ctx)
    assert report["actions"][0]["result"].startswith("not touched") and "disk full" in report["actions"][0]["result"]
    assert script.read_text() == COMMAND_LOGGER and not backups(world) and not notes(root)


def test_a_second_fix_adds_a_second_entry_and_its_own_backup(world):
    ctx, root = world["ctx"], world["project"]
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text(COMMAND_LOGGER)
    loggers.fix(root, ctx)
    path = root / ".claude" / "settings.json"
    path.parent.mkdir()
    write_json(path, {"hooks": {"Stop": [hook("python3 scripts/claude_log_turn.py")]}})
    loggers.fix(root, ctx)
    assert len(backups(world)) == 2 and notes(root).count("older loggers turned off by backfill") == 2
    assert notes(root).startswith("# Older loggers in this repository")


def test_doctor_points_at_the_command_and_the_map_remembers_it_was_fixed(world, capsys):
    ctx, root = world["ctx"], world["project"]
    (root / ".codex").mkdir()
    (root / ".codex" / "config.toml").write_text('notify = ["python", "scripts/codex_log_turn.py"]\n')
    from backfill import status
    check = next(c for c in status.doctor(ctx, root)["checks"] if c["name"] == "project: no older logger in the way")
    assert check["status"] == "warn" and "backfill loggers" in check["fix"]
    write_json(core.registry_path(ctx), {"projects": {str(root): {}, str(world["tmp"] / "gone"): {}}})
    assert run_cli(world, "loggers", "--all") == 0
    out = capsys.readouterr().out
    assert str(root) in out and "codex-project-notify" in out and "gone" not in out and "turn them off" in out
    assert run_cli(world, "loggers", "--all", "--fix", "--dry-run") == 0 and "codex_log_turn" in (root / ".codex" / "config.toml").read_text()
    assert run_cli(world, "loggers", "--project", str(root), "--fix") == 0
    out = capsys.readouterr().out
    assert "notify" not in (root / ".codex" / "config.toml").read_text() and "setup backup:" in out and "noted in:" in out
    older = next(r for r in connections.project(ctx, root) if r["label"] == "older loggers")
    assert older["state"] == "ok" and "turned off earlier" in older["value"] and ".agents/legacy-loggers.md" in older["value"]


def test_fix_exits_1_only_when_something_fixable_is_left(world):
    root = world["project"]
    script = root / "tools" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text('import os\nLOG = "_codex_logs"\n')  # cannot be fixed automatically: that is a report, not a failure
    assert run_cli(world, "loggers", "--project", str(root), "--fix") == 0


def test_files_with_crlf_line_endings_keep_them(world):
    ctx, root = world["ctx"], world["project"]
    (root / ".codex").mkdir()
    config = root / ".codex" / "config.toml"
    config.write_bytes(b'notify = ["python", "scripts/ping.py"]\r\n\r\n[history]\r\npersistence = "save-all"\r\n')
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_bytes(COMMAND_LOGGER.replace("\n", "\r\n").encode())
    hooks = root / ".claude" / "settings.json"
    hooks.parent.mkdir()
    hooks.write_bytes(json.dumps({"hooks": {"Stop": [hook("python3 scripts/claude_log_turn.py")]}, "theme": "dark"}, indent=2).replace("\n", "\r\n").encode())
    assert kinds(root, ctx) == ["claude-project-hook", "codex-project-notify-other", "command-logger"]
    loggers.fix(root, ctx)
    for path in (config, script, hooks):
        raw = path.read_bytes()
        assert raw.count(b"\r\n") == raw.count(b"\n") > 0, path.name  # every line ending is still CRLF, none was turned into LF
    assert b"run.py" in config.read_bytes() and b"turned off by" in script.read_bytes() and b"claude_log_turn" not in hooks.read_bytes()
    assert kinds(root, ctx) == []


def test_a_script_that_is_not_utf8_is_skipped_not_fatal(world):
    ctx, root = world["ctx"], world["project"]
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_bytes(b"# \xff\xfe not utf-8 _codex_logs\n")
    assert loggers.scan(root, ctx) == [] and loggers.fix(root, ctx)["actions"] == []


def test_the_note_is_a_setup_file_for_backfill_commit(world):
    from backfill import managed
    root = world["project"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    script = root / "scripts" / "codex_log_command.py"
    script.parent.mkdir()
    script.write_text(COMMAND_LOGGER)
    loggers.fix(root, world["ctx"])
    assert ".agents/legacy-loggers.md" in managed.classify(root)["groups"]["setup"]
    assert "scripts/codex_log_command.py" not in managed.classify(root)["groups"].get("setup", [])  # the edited script is the repository's, not backfill's


def make_logger_scripts(root):
    for name, text in {"scripts/ops/codex_log_turn.py": "print('turn')\n", "tools/old_logger/a.sh": "#!/bin/sh\necho a\n",
                       "tools/old_logger/sub/b.py": "print('b')\n", "keep/me.txt": "keep\n"}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / "tools" / "old_logger" / "a.sh").chmod(0o755)


def test_archive_copies_verifies_removes_and_notes(world):
    ctx, root = world["ctx"], world["project"]
    make_logger_scripts(root)
    report = loggers.archive(root, ctx, ["scripts/ops/codex_log_turn.py", "tools/old_logger"])
    assert sorted(report["files"]) == ["scripts/ops/codex_log_turn.py", "tools/old_logger/a.sh", "tools/old_logger/sub/b.py"] and report["removed"] == 3
    assert not (root / "scripts/ops/codex_log_turn.py").exists() and not (root / "tools" / "old_logger").exists()  # files and the emptied folder are gone
    assert (root / "keep" / "me.txt").read_text() == "keep\n" and (root / "scripts" / "ops").is_dir() is True  # nothing else is touched
    archive = ctx.shared_root / "backups" / "legacy-loggers"
    (folder,) = list(archive.glob("*"))
    assert (folder / "archive" / "tools/old_logger/sub/b.py").read_text() == "print('b')\n"
    assert os.access(folder / "archive" / "tools/old_logger/a.sh", os.X_OK)  # the mode is kept
    manifest = json.loads((folder / "manifest.json").read_text())
    assert sorted(e["path"] for e in manifest["archived"]) == report["files"] and all(len(e["sha256"]) == 64 for e in manifest["archived"])
    note = notes(root)
    assert "older logger scripts archived by backfill" in note and "tools/old_logger/a.sh" in note and "To put them back" in note and str(folder / "archive") in note
    subprocess.run(["cp", "-R", f"{folder / 'archive'}/.", f"{root}/"], check=True)  # the note's restore command really restores
    assert (root / "tools/old_logger/sub/b.py").read_text() == "print('b')\n" and (root / "scripts/ops/codex_log_turn.py").exists()


def test_archive_dry_run_and_refusals_change_nothing(world):
    ctx, root = world["ctx"], world["project"]
    make_logger_scripts(root)
    (root / ".claude-logs").mkdir()
    (root / ".claude-logs" / "x.jsonl").write_text("{}\n")
    dry = loggers.archive(root, ctx, ["tools/old_logger"], dry_run=True)
    assert len(dry["files"]) == 2 and (root / "tools/old_logger/a.sh").exists() and not backups(world) and not notes(root)
    refused = loggers.archive(root, ctx, ["../elsewhere", ".claude-logs", ".git", "nope.sh", "."])
    assert refused["files"] == [] and {r["path"] for r in refused["refused"]} == {"../elsewhere", ".claude-logs", ".git", "nope.sh", "."}
    assert (root / ".claude-logs" / "x.jsonl").exists() and not backups(world)
    again = loggers.archive(root, ctx, ["tools/old_logger"])
    assert again["removed"] == 2 and loggers.archive(root, ctx, ["tools/old_logger"])["files"] == []  # a second run finds nothing


def test_archive_removes_nothing_when_a_copy_does_not_match(world, monkeypatch):
    ctx, root = world["ctx"], world["project"]
    make_logger_scripts(root)
    real = loggers.sha256
    monkeypatch.setattr(loggers, "sha256", lambda path: "bad" if "archive" in path.parts else real(path))
    with pytest.raises(OSError, match="differs from the original"):
        loggers.archive(root, ctx, ["tools/old_logger"])
    assert (root / "tools/old_logger/a.sh").exists() and (root / "tools/old_logger/sub/b.py").exists() and not notes(root)


def test_archive_from_the_command_line(world, capsys):
    root = world["project"]
    make_logger_scripts(root)
    assert run_cli(world, "loggers", "--project", str(root), "--archive", "tools/old_logger", "--dry-run") == 0
    assert "would archive: tools/old_logger/a.sh" in capsys.readouterr().out and (root / "tools/old_logger/a.sh").exists()
    assert run_cli(world, "loggers", "--project", str(root), "--archive", "tools/old_logger") == 0
    out = capsys.readouterr().out
    assert "archived and removed: tools/old_logger/a.sh" in out and "2 file(s) copied and verified" in out and not (root / "tools/old_logger").exists()
    assert run_cli(world, "loggers", "--project", str(root), "--archive", "../x") == 1


def test_archive_skips_caches_and_deletes_them_only_with_a_retired_folder(world):
    ctx, root = world["ctx"], world["project"]
    make_logger_scripts(root)
    cache = root / "tools" / "old_logger" / "__pycache__"
    cache.mkdir()
    (cache / "a.cpython-313.pyc").write_bytes(b"\x00")
    (root / "tools" / "old_logger" / ".DS_Store").write_bytes(b"x")
    (root / "scripts" / "ops" / "__pycache__").mkdir()
    (root / "scripts" / "ops" / "__pycache__" / "keep.pyc").write_bytes(b"\x00")
    dry = loggers.archive(root, ctx, ["tools/old_logger", "scripts/ops/codex_log_turn.py"], dry_run=True)
    assert sorted(dry["files"]) == ["scripts/ops/codex_log_turn.py", "tools/old_logger/a.sh", "tools/old_logger/sub/b.py"]  # no cache is listed
    report = loggers.archive(root, ctx, ["tools/old_logger", "scripts/ops/codex_log_turn.py"])
    assert report["removed"] == 3 and report["caches_removed"] == 2 and not (root / "tools" / "old_logger").exists()
    assert (root / "scripts" / "ops" / "__pycache__" / "keep.pyc").exists()  # a cache beside a retired single file is not ours to delete
    (folder,) = list((ctx.shared_root / "backups" / "legacy-loggers").glob("*"))
    assert not list((folder / "archive").rglob("*.pyc")) and not list((folder / "archive").rglob(".DS_Store"))


def chained(world, *inner):
    """backfill's notify with the given foreign commands nested behind it (what an earlier `loggers --fix` wrote)."""
    previous = None
    for command in reversed(inner):
        previous = codex.with_previous(command, previous)
    return codex.notify_command(world["ctx"], sys.executable, previous)


def test_an_old_logger_chained_behind_backfill_is_found_and_dropped(world):
    ctx, root = world["ctx"], world["project"]
    config = root / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text(f"notify = {json.dumps(chained(world, ['python', 'scripts/codex_log_turn.py']))}\n\n[history]\npersistence = \"save-all\"\n")
    assert kinds(root, ctx) == ["codex-project-notify"]  # backfill is in the chain, and so is the logger
    loggers.fix(root, ctx)
    assert codex.parse_notify(config.read_text()) == (None, None) and "[history]" in config.read_text() and kinds(root, ctx) == []


def test_a_wrapper_around_an_old_logger_stays_behind_backfill(world):
    ctx, root = world["ctx"], world["project"]
    config = root / ".codex" / "config.toml"
    config.parent.mkdir()
    wrapper = ["/opt/computer-use", "turn-ended"]
    config.write_text(f"notify = {json.dumps(chained(world, wrapper, ['python', 'scripts/codex_log_turn.py']))}\n")
    assert kinds(root, ctx) == ["codex-project-notify"]
    loggers.fix(root, ctx)
    command, _ = codex.parse_notify(config.read_text())
    assert codex.is_backfill_notify(command) and codex.parse_previous(command) == wrapper  # the wrapper is kept, the logger inside it is not
    assert "codex_log_turn" not in config.read_text() and kinds(root, ctx) == []
