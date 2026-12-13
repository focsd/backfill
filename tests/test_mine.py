# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill mine``: the scan for knowledge-capture prompts, letters and artifacts, and its redaction gate."""

from __future__ import annotations

import json

from backfill import cli, mine


def history(path, turns):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "# Session\n\n"
    for stamp, text in turns:
        body += f"## User  _({stamp})_\n\n{text}\n\n_(injected message)_\n\n```\n<system-reminder>take all the intelligence</system-reminder>\n```\n\n## Assistant  _({stamp})_\n\nok\n\n"
    path.write_text(body, encoding="utf-8")


def tree(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size) for p in root.rglob("*") if p.is_file())


def build(world):
    project = world["project"]
    history(project / ".claude-logs" / "history" / "aaaa1111.md", [
        ("2026-12-01T09:00:00Z", "take all the intelligence from this session and write it down"),  # strong
        ("2026-12-01T09:05:00Z", "take all the intelligence from this session and write it down"),  # repeat
        ("2026-12-02T09:00:00Z", "explain the architecture behind the decisions"),  # loose
        ("2026-12-02T09:10:00Z", "fix the bug in parser.py please"),  # nothing
        ("2026-12-02T09:20:00Z", "short"),  # too short
        ("2026-12-02T09:30:00Z", "SYSTEM NOTIFICATION: take all the knowledge"),  # not the user's
    ])
    history(project / ".codex-logs" / "history" / "bbbb2222.md", [
        ("2026-12-03T09:00:00Z", "write a letter about what went wrong"),  # loose
        ("2026-12-03T09:05:00Z", "gather the insights; my token=abcdef123456789 stays secret"),  # strong, secret inside
    ])
    letters = project / "_codex_letters"
    letters.mkdir()
    (letters / "README.md").write_text("readme")
    (letters / "grep-first-2026-12-06.md").write_text("# L\n- Keywords: grep, existing mechanism\n- Trigger: x\n")
    (project / "docs").mkdir()
    (project / "docs" / "HANDOFF.md").write_text("handoff")
    (project / "node_modules" / "pkg").mkdir(parents=True)
    (project / "node_modules" / "pkg" / "HANDOFF.md").write_text("vendored")
    return project


def test_mine_finds_tiers_dedupes_and_redacts(world):
    ctx, project = world["ctx"], build(world)
    before = tree(project)
    result = mine.mine(ctx, [project], use_state=False)
    assert tree(project) == before  # read-only, logs included
    by_text = {r["text"][:30]: r for r in result["prompts"]}
    strong = [r for r in result["prompts"] if r["tier"] == "strong"]
    assert len(strong) == 2 and {r["tool"] for r in strong} == {"Claude Code", "Codex"}
    repeated = next(r for r in strong if r["tool"] == "Claude Code")
    assert repeated["repeats"] == 2
    assert [r["tier"] for r in result["prompts"] if r["tool"] == "Codex" and "letter" in r["text"]] == ["loose"]
    assert not any("SYSTEM NOTIFICATION" in r["text"] or r["text"] == "short" or "parser.py" in r["text"] for r in result["prompts"])
    assert not any("system-reminder" in r["text"] for r in result["prompts"])  # injected blocks are not the user's words
    secret = next(r for r in result["prompts"] if "gather the insights" in r["text"])
    assert "abcdef123456789" not in secret["text"] and "abcdef123456789" not in secret["excerpt"] and "REDACTED" in secret["text"]
    assert [x["keywords"] for x in result["letters"]] == ["grep, existing mechanism"]
    assert [x["file"] for x in result["artifacts"]] == ["docs/HANDOFF.md"]  # node_modules is skipped
    assert by_text  # sanity


def test_since_and_watermark(world):
    ctx, project = world["ctx"], build(world)
    first = mine.mine(ctx, [project], since=mine.ops.parse_since("2026-12-03"), use_state=False)
    assert {r["tool"] for r in first["prompts"]} == {"Codex"}
    code = cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root),
                     "mine", "--project", str(project), "--format", "json", "--dry-run"])
    assert code == 0 and not mine.state_path(ctx).exists()  # --dry-run does not move the mark
    cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root),
              "mine", "--project", str(project), "--format", "json"])
    assert json.loads(mine.state_path(ctx).read_text())["last_run"]
    again = mine.mine(ctx, [project])  # only what is newer than the last run: nothing
    assert again["prompts"] == []


def test_extra_words_come_from_the_machine_config(world):
    ctx, project = world["ctx"], world["project"]
    history(project / ".claude-logs" / "history" / "cccc3333.md", [("2026-12-04T09:00:00Z", "please look at the wisdom of this session")])
    assert mine.mine(ctx, [project], use_state=False)["prompts"] == []
    ctx.shared_root.mkdir(parents=True, exist_ok=True)
    (ctx.shared_root / "config.toml").write_text('[mine]\nknowledge_words = ["wisdom"]\n')
    assert [r["tier"] for r in mine.mine(ctx, [project], use_state=False)["prompts"]] == ["loose"]


SECRETS = {
    "cloudflare service token": "CF-Access-Client-Secret: 0123456789abcdef0123456789abcdef",
    "bearer": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789",
    "sudo -S": "echo 'hunter2hunter2' | sudo -S apt update",
    "private key": "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----",
    "assignment": "CLOUDFLARE_API_TOKEN=abcdefghij1234567890",
}


def test_every_secret_shape_is_redacted_and_checked(world, tmp_path):
    gate = mine.redactor()
    for name, text in SECRETS.items():
        out = gate.text(text)
        assert "REDACTED" in out, name
        for fragment in ("0123456789abcdef0123456789abcdef", "abcdefghijklmnopqrstuvwxyz0123456789", "hunter2hunter2", "MIIabc", "abcdefghij1234567890"):
            assert fragment not in out, (name, out)
    dirty, clean = tmp_path / "dirty.md", tmp_path / "clean.md"
    dirty.write_text("fine\n" + SECRETS["sudo -S"] + "\n")
    clean.write_text("nothing here\n")
    assert mine.check_secrets([clean]) == []
    assert [p["line"] for p in mine.check_secrets([dirty, clean])] == [2]
    base = ["--claude-home", str(tmp_path / "c"), "--codex-home", str(tmp_path / "x"), "--shared-root", str(tmp_path / "s")]
    assert cli.main([*base, "mine", "--check-secrets", str(clean)]) == 0
    assert cli.main([*base, "mine", "--check-secrets", str(dirty)]) == 1


def test_staged_changes_are_checked(world):
    import subprocess

    project = world["project"]
    run = lambda *a: subprocess.run(["git", "-C", str(project), *a], check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    (project / "note.md").write_text("ok\n")
    run("add", "note.md")
    assert mine.check_staged(project) == []
    (project / "note.md").write_text("ok\nCF-Access-Client-Secret: 0123456789abcdef0123456789abcdef\n")
    run("add", "note.md")
    assert [p["file"] for p in mine.check_staged(project)] == ["note.md"]


def test_keywords_on_later_lines_of_a_prompt_are_found(world):
    ctx, project = world["ctx"], world["project"]
    history(project / ".claude-logs" / "history" / "dddd4444.md", [
        ("2026-12-05T09:00:00Z", "first a long preamble about nothing in particular\nand then, on the second line,\ntake all the knowledge and write it down"),
    ])
    assert [r["tier"] for r in mine.mine(ctx, [project], use_state=False)["prompts"]] == ["strong"]
