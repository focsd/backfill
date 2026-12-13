# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The shared mining index: incremental indexing, signals, ranking, the review queue and the evaluation."""

from __future__ import annotations

import json

from test_mine import history

from backfill import cli, mine, minedb, minereview


def journal(path, session, turns, tool_calls):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for number in range(1, turns + 1):
        calls = tool_calls if number == turns else []
        lines.append(json.dumps({"timestamp_utc": f"2026-12-06T10:{number:02d}:00Z", "event_type": "agent-turn-complete", "session_id": session,
                                 "turn_number": number, "message_summary": {"tool_calls": calls}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


WORDS = mine.Words()


def two_projects(world):
    ctx, a = world["ctx"], world["project"]
    b = world["tmp"] / "work" / "other"
    (b / ".git").mkdir(parents=True)
    rule = "don't use dot separators in code, output or docs, update the agent instructions"
    history(a / ".claude-logs" / "history" / "aaaa1111.md", [
        ("2026-12-01T09:00:00Z", "take all the intelligence from this session and write it down"),
        ("2026-12-01T09:10:00Z", "continue please with the next step now"),
        ("2026-12-01T09:11:00Z", "continue please with the next step now"),  # repeated but nothing else: not a candidate
        ("2026-12-02T09:00:00Z", rule),
    ])
    history(b / ".claude-logs" / "history" / "bbbb2222.md", [("2026-12-03T09:00:00Z", rule), ("2026-12-03T09:05:00Z", "fix the failing parser test")])
    journal(a / ".claude-logs" / "turns-2026-12-06.jsonl", "aaaa1111", 6, [
        {"tool_name": "Write", "input_preview": '{"file_path": "/x/docs/HANDOFF.md", "content": "..."}'},
        {"tool_name": "Write", "input_preview": '{"file_path": "/x/scripts/run.sh"}'},
        {"tool_name": "Bash", "input_preview": '{"command": "git commit -m done"}'},
    ])
    return ctx, a, b


def ranked(ctx, roots):
    conn = minedb.open_index(ctx)
    stats = minedb.refresh(conn, ctx, roots)
    return conn, stats, minedb.candidates(conn, WORDS)


def test_signals_and_reasons(world):
    ctx, a, b = two_projects(world)
    conn, _, items = ranked(ctx, [a, b])
    kinds = {i["kind"] for i in items}
    assert kinds == {"prompt", "session"}
    texts = [i["text"] for i in items if i["kind"] == "prompt"]
    assert not any("continue please" in t or "failing parser" in t for t in texts)  # no signal, or repetition alone
    rule = [i for i in items if "dot separators" in i["text"]]
    assert len(rule) == 2 and {r["signal"] for i in rule for r in i["reasons"]} == {"correction", "cross-project"}
    assert rule[0]["score"] == 4.5 and rule[0]["memory_type"] == "feedback"
    session = next(i for i in items if i["kind"] == "session")
    assert "2 document(s) or script(s)" in session["text"] and session["project"] == "demo" and session["score"] == 1.9
    assert items[0]["score"] >= items[-1]["score"]
    capture = next(i for i in items if "intelligence" in i["text"])
    assert capture["tier"] == "strong" and capture["reasons"][0]["signal"] == "words"
    conn.close()


def test_index_is_incremental_and_rebuildable(world):
    ctx, a, b = two_projects(world)
    conn, first, items = ranked(ctx, [a, b])
    assert first["files_read"] == 3 and first["files_unchanged"] == 0
    assert minedb.search(conn, "intelligence")[0]["project"] == "demo"
    conn.close()
    conn, second, again = ranked(ctx, [a, b])
    assert second == {"files_read": 0, "files_unchanged": 3} and [i["fingerprint"] for i in again] == [i["fingerprint"] for i in items]
    conn.close()
    (ctx.shared_root / minedb.INDEX_NAME).unlink()  # a cache: deleting it changes nothing
    conn, rebuilt, _ = ranked(ctx, [a, b])
    assert rebuilt["files_read"] == 3
    conn.close()


def test_secrets_never_enter_the_index(world):
    ctx, a = world["ctx"], world["project"]
    history(a / ".claude-logs" / "history" / "cccc3333.md", [("2026-12-01T09:00:00Z", "take the knowledge, my token=abcdef123456789 is here")])
    conn, _, items = ranked(ctx, [a])
    assert "abcdef123456789" not in json.dumps([dict(r) for r in conn.execute("SELECT * FROM prompts")]) and "REDACTED" in items[0]["text"]
    conn.close()


def test_review_accept_promote_reject_and_evaluation(world):
    ctx, a, b = two_projects(world)
    conn, _, items = ranked(ctx, [a, b])
    conn.close()
    capture = next(i for i in items if "intelligence" in i["text"])
    rule = next(i for i in items if "dot separators" in i["text"] and i["project"] == "other")
    session = next(i for i in items if i["kind"] == "session")

    accepted = minereview.apply(ctx, capture, "accept")
    store = a / ".agents" / "memory"
    memory_file = store / f"mined-{capture['fingerprint']}.md"
    assert accepted["written"] and memory_file.read_text().startswith("---\nname: mined-") and "intelligence" in memory_file.read_text()
    assert f"(mined-{capture['fingerprint']}.md)" in (store / "MEMORY.md").read_text()
    minereview.apply(ctx, capture, "accept")  # idempotent: no second index line, file kept
    assert (store / "MEMORY.md").read_text().count(f"mined-{capture['fingerprint']}.md)") == 1

    promoted = minereview.apply(ctx, rule, "promote")
    assert (ctx.shared_root / "memory" / f"mined-{rule['fingerprint']}.md").exists() and promoted["decision"] == "promote"
    minereview.apply(ctx, session, "reject")
    pending = minereview.pending(ctx, items)
    assert all(p["fingerprint"] not in {capture["fingerprint"], rule["fingerprint"], session["fingerprint"]} for p in pending)

    labels = minereview.labels_from_decisions(ctx)
    assert labels == {capture["fingerprint"]: "relevant", rule["fingerprint"]: "relevant", session["fingerprint"]: "noise"}
    report = minedb.evaluate(items, labels | {"bbbb2222@2026-12-03T09:00": "relevant"})
    assert report["labelled_found"] >= 2 and set(report["words_only"]) == {"p@5", "p@10", "p@20"}

    cli.main(["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root), "sync", "--project", str(b)])
    assert (b / ".agents" / "memory" / "global" / f"mined-{rule['fingerprint']}.md").exists()  # the promoted fact reaches other projects


def test_cli_rank_decide_and_non_interactive_review(world, capsys):
    ctx, a, b = two_projects(world)
    base = ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]
    assert cli.main([*base, "mine", "--rank", "--explain", "--all", "--project", str(a)]) in (0, 2)
    capsys.readouterr()
    assert cli.main([*base, "mine", "--rank", "--explain", "--project", str(a)]) == 0
    out = capsys.readouterr().out
    assert "words: strong word match" in out and "Decide with" in out
    fingerprint = next(line.split()[1] for line in out.splitlines() if line.startswith("- ") and "intelligence" in line)
    assert cli.main([*base, "mine", "--decide", fingerprint[:6], "reject", "--project", str(a)]) == 0
    capsys.readouterr()
    assert cli.main([*base, "mine", "--review", "--project", str(a)]) == 0  # not a terminal: lists, never blocks
    assert fingerprint not in capsys.readouterr().out
    assert cli.main([*base, "mine", "--decide", "zzzzzz", "accept", "--project", str(a)]) == 2
    assert cli.main([*base, "mine", "--eval", "--project", str(a)]) == 0


def test_interactive_review_asks_and_applies(world, monkeypatch, capsys):
    ctx, a, b = two_projects(world)
    base = ["--claude-home", str(ctx.claude_home), "--codex-home", str(ctx.codex_home), "--shared-root", str(ctx.shared_root)]
    answers = iter(["x", "a", "p", "r", "q"])  # an unknown key asks again; then accept, promote, reject, quit
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert cli.main([*base, "mine", "--review", "--project", str(a)]) == 0
    decided = minereview.load_decisions(ctx)
    assert sorted(d["decision"] for d in decided.values()) == ["accept", "promote", "reject"]
    assert len(list((a / ".agents" / "memory").glob("mined-*.md"))) == 1 and len(list((ctx.shared_root / "memory").glob("mined-*.md"))) == 1
    capsys.readouterr()
