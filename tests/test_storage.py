# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Storage footprint of a repository's artifacts in the agents' homes and in the repository."""

from __future__ import annotations

import json

from backfill import connections, storage
from backfill.agents import claude
from backfill.config import load_config
from backfill.layout import Layout

SID_C = "11111111-aaaa-bbbb-cccc-000000000001"
SID_X = "22222222-aaaa-bbbb-cccc-000000000002"


def write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def build(world):
    ctx, root = world["ctx"], world["project"]
    other = world["tmp"] / "work" / "other"
    (other / ".git").mkdir(parents=True)
    home, codex = ctx.claude_home, ctx.codex_home
    mine = home / "projects" / claude.project_dir_name(root)
    write(mine / f"{SID_C}.jsonl", 1000)
    write(mine / SID_C / "subagents" / "a.jsonl", 300)
    write(mine / "memory" / "m.md", 50)
    write(home / "projects" / (claude.project_dir_name(root) + "--claude-worktrees-w") / "w1.jsonl", 200)  # a worktree of this repo
    write(home / "projects" / claude.project_dir_name(other) / "zzz.jsonl", 99999)  # somebody else's
    write(home / "file-history" / SID_C / "f1", 70)
    write(home / "session-env" / SID_C / "e1", 20)
    write(home / "todos" / f"{SID_C}-agent-{SID_C}.json", 10)
    write(home / "file-history" / "unrelated-session" / "f", 5555)
    (home / "history.jsonl").write_text("".join(json.dumps(d) + "\n" for d in (
        {"display": "a", "project": str(root)}, {"display": "b", "project": str(root / "sub")}, {"display": "c", "project": str(other)})))
    rollout = codex / "sessions" / "2026" / "12" / "13" / f"rollout-2026-12-13T00-00-00-{SID_X}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": SID_X, "cwd": str(root)}}) + "\n" + "y" * 400)
    other_rollout = codex / "sessions" / "2026" / "12" / "13" / "rollout-2026-12-13T00-00-01-33333333-aaaa-bbbb-cccc-000000000003.jsonl"
    other_rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": "33333333-aaaa-bbbb-cccc-000000000003", "cwd": str(other)}}) + "\n" + "z" * 9000)
    write(codex / "generated_images" / SID_X / "i.png", 60)
    write(codex / "shell_snapshots" / f"{SID_X}.99.sh", 15)
    (codex / "session_index.jsonl").write_text(json.dumps({"id": SID_X, "thread_name": "t"}) + "\n" + json.dumps({"id": "other", "thread_name": "u"}) + "\n")
    config = load_config(ctx, root)
    write(Layout(root, "claude", config).transcript_path(SID_C), 1000)  # backfill's complete copy of the Claude session
    write(root / ".agents" / "memory" / "fact.md", 40)
    write(root / "_codex_logs" / "old.jsonl", 500)
    return config


def rows(data):
    return {r["label"]: r for r in data["rows"]}


def test_only_the_repos_own_artifacts_are_counted(world):
    config = build(world)
    data = storage.footprint(world["ctx"], world["project"], config)
    r = rows(data)
    assert r["transcripts"]["bytes"] == 1000 + 200  # this repo's session and its worktree's, not the other repository's 99999
    assert r["subagents and tool results"]["bytes"] == 300
    assert r["Claude's own memory of the repo"]["bytes"] == 50
    assert r["edit backups (file-history)"]["bytes"] == 70 and r["per-session environment"]["bytes"] == 20 and r["todo lists"]["bytes"] == 10
    assert (r["prompt history (this repo's lines)"]["files"], r["prompt history (this repo's lines)"]["unit"]) == (2, "lines")  # the repo and a subfolder, not the other
    assert r["rollouts (sessions)"]["bytes"] > 400 and r["rollouts (sessions)"]["files"] == 1  # 9000 bytes of the other repo's rollout are not here
    assert r["generated images"]["bytes"] == 60 and r["shell snapshots"]["bytes"] == 15
    assert r["session index (this repo's lines)"]["files"] == 1
    assert data["sessions"] == {"claude": 2, "codex": 1}  # the worktree session counts


def test_repository_side_and_totals(world):
    config = build(world)
    data = storage.footprint(world["ctx"], world["project"], config)
    r = rows(data)
    assert r["backfill claude logs"]["bytes"] >= 1000 and "transcripts" in r["backfill claude logs"]["detail"]
    assert r["older codex logger folder"]["bytes"] == 500
    assert r["project memory and config (.agents)"]["bytes"] >= 40
    totals = data["totals"]
    assert totals["all"] == totals["agent_homes"] + totals["repo"] and totals["agent_homes"] == totals["claude"] + totals["codex"]
    assert totals["all"] == sum(row["bytes"] for row in data["rows"])
    assert "sqlite" in " ".join(data["unattributed"])  # what was left out is said, so the totals are not read as everything


def test_a_transcript_backfill_holds_a_complete_copy_of_is_reported_as_duplicated(world):
    config = build(world)
    data = storage.footprint(world["ctx"], world["project"], config)
    assert data["duplicated"]["claude"] == 1000 and data["duplicated"]["codex"] == 0
    write(Layout(world["project"], "claude", config).transcript_path(SID_C), 10)  # a truncated copy is not a copy
    assert storage.footprint(world["ctx"], world["project"], config)["duplicated"]["claude"] == 0


def test_a_repo_with_nothing_has_no_rows_and_no_failure(world):
    data = storage.footprint(world["ctx"], world["project"], load_config(world["ctx"], world["project"]))
    assert data["rows"] == [] and data["totals"]["all"] == 0 and data["sessions"] == {"claude": 0, "codex": 0}
    assert "total: 0 B" in "\n".join(storage.render(data))


def test_the_map_includes_storage_and_survives_a_failure_in_it(world, monkeypatch):
    build(world)
    report = connections.build(world["ctx"], world["project"])
    assert report["project"]["storage"]["totals"]["all"] > 2000
    text = connections.render(report)
    assert "Storage used by this repository's artifacts" in text and "transcripts" in text and "total:" in text
    monkeypatch.setattr(storage, "footprint", lambda *a, **k: (_ for _ in ()).throw(OSError("disk on fire")))
    broken = connections.build(world["ctx"], world["project"])
    assert "disk on fire" in broken["project"]["storage"]["error"]
    assert "Storage could not be measured" in connections.render(broken) and "This machine" in connections.render(broken)
