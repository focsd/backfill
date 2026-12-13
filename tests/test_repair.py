# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``doctor --fix``, ``repair`` and the local housekeeper, including the allowlist of runnable suggestions."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backfill import cli, minedb, repair


def base(world):
    ctx = world["ctx"]
    return ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]


class Fake(BaseHTTPRequestHandler):
    answer = "The hooks are missing.\n```\nbackfill install\nbackfill uninstall --purge\nbackfill sync; rm -rf /\nbackfill doctor --fix\n```"
    seen: list[dict] = []

    def do_GET(self):  # noqa: N802
        body = json.dumps({"models": [{"name": "nomic-embed", "capabilities": ["embedding"]}, {"name": "chatty:1b", "capabilities": ["completion"]}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append(payload)
        body = json.dumps({"message": {"content": Fake.answer}}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D401
        pass


@pytest.fixture
def ollama():
    Fake.seen = []
    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def enable(world, url, extra=""):
    (world["ctx"].shared_root).mkdir(parents=True, exist_ok=True)
    (world["ctx"].shared_root / "config.toml").write_text(f'[housekeeper]\nenabled = true\nurl = "{url}"\n{extra}', encoding="utf-8")


def test_fix_dry_run_lists_repairs_and_changes_nothing(world):
    out = repair.fix(world["ctx"], world["project"], dry_run=True)
    assert out["dry_run"] and any(r["action"] == "install" and r["result"] == "would run" for r in out["repairs"])
    assert not world["ctx"].launcher.exists()


def test_fix_installs_hooks_and_a_broken_index_is_rebuilt(world):
    ctx = world["ctx"]
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    (ctx.shared_root / minedb.INDEX_NAME).write_bytes(b"this is not a sqlite database at all" * 40)
    assert repair.index_problem(ctx)
    out = repair.fix(ctx, world["project"])
    assert {r["action"] for r in out["repairs"]} >= {"install", "index"} and all(r["result"] == "ran" for r in out["repairs"])
    assert ctx.launcher.exists() and repair.index_problem(ctx) is None
    assert not any(c["name"] == "mine index readable" for c in out["remaining"])


def test_fix_never_touches_the_project_of_the_current_directory(world, monkeypatch):
    """`doctor --fix --project X` typed inside another project Y repaired and wrote into Y (found when an end-to-end run, started
    inside a real repository, filled that repository's memory folder with the sandbox's global memory)."""
    ctx, project = world["ctx"], world["project"]
    elsewhere = world["tmp"] / "work" / "elsewhere"
    (elsewhere / ".git").mkdir(parents=True)
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    (ctx.shared_root / "memory").mkdir()
    (ctx.shared_root / "memory" / "global-fact.md").write_text("---\nname: global-fact\ndescription: d\nmetadata:\n  type: user\n---\n\nbody\n", encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    out = repair.fix(ctx, project)
    assert any(r["action"] == "install" and r["result"] == "ran" for r in out["repairs"])
    assert sorted(p.name for p in elsewhere.iterdir()) == [".git"], "the repair wrote into the directory it was started from"
    assert (project / ".agents" / "memory" / "global" / "global-fact.md").is_file()  # it did repair the project it was asked about


def test_cli_doctor_fix_json_and_exit_status(world, capsys):
    assert cli.main([*base(world), "doctor", "--fix", "--dry-run", "--json", "--project", str(world["project"])]) in (0, 1)
    assert "repairs" in json.loads(capsys.readouterr().out)


def test_bundle_is_redacted_and_the_prompt_sets_the_scope(world):
    ctx = world["ctx"]
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    (ctx.shared_root / "hook-errors.log").write_text("boom with sk-ant-api03-abcdefghijklmnopqrstuvwxyz\n" * 3, encoding="utf-8")
    data = repair.bundle(ctx, world["project"])
    text = repair.render_prompt(data)
    assert "sk-ant-api03" not in json.dumps(data) and "boom" in text
    assert "Never edit, delete, move or commit `.claude-logs/`" in text and "never push" in text
    assert "`backfill install`" in text and "backfill uninstall" in text.split("WHAT YOU MUST NOT DO")[1]


def test_safe_commands_only(world):
    found = repair.safe_commands(Fake.answer + "\n$ backfill clean --apply\nbackfill sync --all")
    assert found == [["install"], ["doctor", "--fix"]]
    assert repair.apply([["sync"], ["uninstall"]], lambda w: 0, lambda t: True) == [
        {"command": "backfill sync", "result": "ran", "exit": 0}, {"command": "backfill uninstall", "result": "refused"}]


def test_ask_needs_enabling_and_stays_on_this_machine(world, ollama):
    with pytest.raises(RuntimeError, match="is off"):
        repair.ask(world["ctx"], {})
    enable(world, "http://example.com:11434")
    with pytest.raises(RuntimeError, match="only talks to this machine"):
        repair.ask(world["ctx"], {})


def test_a_project_config_cannot_switch_the_housekeeper_on_or_redirect_it(world, ollama):
    (world["project"] / ".agents").mkdir()
    (world["project"] / ".agents" / "backfill.toml").write_text('[housekeeper]\nenabled = true\nurl = "http://example.com"\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="is off"):  # the machine config says nothing: still off
        repair.ask(world["ctx"], {})
    enable(world, ollama)
    assert repair.settings(world["ctx"])["url"] == ollama
    assert repair.ask(world["ctx"], {})["model"] == "chatty:1b"  # went to the machine's URL, not the project's
    from backfill.config import config_problems

    assert any("machine config" in p for p in config_problems(world["project"] / ".agents" / "backfill.toml"))


def test_ask_uses_the_first_chat_model_and_returns_only_safe_commands(world, ollama):
    enable(world, ollama)
    reply = repair.ask(world["ctx"], repair.bundle(world["ctx"], world["project"]))
    assert reply["model"] == "chatty:1b" and reply["commands"] == [["install"], ["doctor", "--fix"]]
    sent = Fake.seen[0]
    assert sent["model"] == "chatty:1b" and sent["stream"] is False and "DIAGNOSIS BUNDLE" in sent["messages"][0]["content"]


def test_cli_ask_prints_suggestions_and_refuses_apply_without_a_terminal(world, ollama, capsys):
    enable(world, ollama, 'model = "chatty:1b"\n')
    args = [*base(world), "repair", "--ask", "--project", str(world["project"])]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "chatty:1b" in out and "backfill install" in out and "uninstall" not in out.split("Runnable suggestions")[1]
    assert cli.main([*args, "--apply"]) == 2


def test_cli_repair_prints_the_prompt_and_unreachable_ollama_is_an_error(world, capsys):
    assert cli.main([*base(world), "repair", "--project", str(world["project"])]) == 0
    assert "DIAGNOSIS BUNDLE" in capsys.readouterr().out
    enable(world, "http://127.0.0.1:9")  # nothing listens there
    assert cli.main([*base(world), "repair", "--ask", "--project", str(world["project"])]) == 1
    assert "cannot reach Ollama" in capsys.readouterr().err


def test_a_slow_model_is_reported_as_slow_not_unreachable(world, capsys):
    import socket

    quiet = socket.socket()
    quiet.bind(("127.0.0.1", 0))
    quiet.listen(1)  # accepts the connection, never answers
    enable(world, f"http://127.0.0.1:{quiet.getsockname()[1]}", "timeout = 1\n")
    try:
        assert cli.main([*base(world), "repair", "--ask", "--project", str(world["project"])]) == 1
    finally:
        quiet.close()
    assert "did not answer within 1 s" in capsys.readouterr().err


def test_doctor_notices_a_runtime_copy_that_differs_with_the_same_version(world):
    from backfill import runtime, status

    ctx = world["ctx"]
    assert repair.fix(ctx, world["project"])["ok_after"] is not None  # installs the runtime
    names = lambda: [c for c in status.doctor(ctx, world["project"])["checks"] if c["name"] == "runtime copy matches this backfill"]  # noqa: E731
    assert names()[0]["status"] == "ok"
    (ctx.runtime_dir / "backfill" / "letters.py").unlink()
    (ctx.runtime_dir / "backfill" / "util.py").write_text("# old copy\n", encoding="utf-8")
    item = names()[0]
    assert item["status"] == "warn" and "letters.py" in item["detail"] and "util.py" in item["detail"]
    assert runtime.package_differences(runtime.package_source(), runtime.package_source()) == []
    out = repair.fix(ctx, world["project"])
    assert any(r["action"] == "install" for r in out["repairs"]) and names()[0]["status"] == "ok"
