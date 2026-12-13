# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""``backfill files`` and ``backfill commit``: classifying backfill's own files and committing each group on its own."""

from __future__ import annotations

import subprocess

import pytest

from backfill import cli, memory


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test User")
    git(root, "config", "user.email", "test@example.com")
    (root / "AGENTS.md").write_text("# Rules\n\nBe kind.\n")
    (root / "app.py").write_text("print(1)\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
    return root


def block():
    return memory.instruction_block({"memory": {"dir": ".agents/memory"}})


def add_setup(root):
    (root / "AGENTS.md").write_text(memory.with_block((root / "AGENTS.md").read_text(), block()))
    (root / ".agents").mkdir()
    (root / ".agents" / "backfill.toml").write_text("[retention]\ndays = 0\n")
    (root / "docs/knowledge/inbox").mkdir(parents=True)
    (root / "docs/knowledge/inbox/README.md").write_text("# inbox\n")


def run(root, *args, capsys=None):
    return cli.main(["--shared-root", str(root.parent / "shared"), *args, "--project", str(root)])


def subjects(root):
    return git(root, "log", "--format=%s").splitlines()


def test_files_lists_groups_and_leaves_user_changes_alone(repo, capsys):
    add_setup(repo)
    (repo / "docs/knowledge/inbox/2026-12-13.md").write_text("# digest\n")
    (repo / "app.py").write_text("print(2)\n")  # the user's own work
    assert run(repo, "files") == 0
    out = capsys.readouterr().out
    assert "setup (3):" in out and "digests (1):" in out and "app.py" not in out and "1 other changed file" in out


def test_commit_makes_one_commit_per_group_without_touching_other_work(repo):
    add_setup(repo)
    (repo / "docs/knowledge/inbox/2026-12-13.md").write_text("# digest\n\nnothing secret\n")
    (repo / "app.py").write_text("print(2)\n")
    assert run(repo, "commit") == 0
    assert subjects(repo)[:2] == ["docs: knowledge digest 2026-12-13 (backfill mine --digest)", "chore: backfill setup - memory block, project config and knowledge folders"]
    assert git(repo, "status", "--porcelain").strip() == "M app.py"  # the user's change is still uncommitted and unstaged
    body = git(repo, "log", "-2", "--format=%B").lower()
    assert "co-authored" not in body and "generated with" not in body
    assert "Be kind." in (repo / "AGENTS.md").read_text() and memory.START in (repo / "AGENTS.md").read_text()


def test_an_agents_file_with_other_edits_is_left_to_the_user(repo, capsys):
    (repo / "AGENTS.md").write_text(memory.with_block("# Rules\n\nBe kind.\nAnd a new rule.\n", block()))
    assert run(repo, "files") == 0
    out = capsys.readouterr().out
    assert "setup" not in out and "besides the memory block" in out
    assert run(repo, "commit") == 0 and subjects(repo) == ["start"]


def test_letter_folder_rename_is_one_migration_commit(repo):
    old = repo / "_codex_letters"
    old.mkdir()
    (old / "a-2026-01-01.md").write_text("# a\n- Keywords: a, b, c\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "letters")
    (old / "a-2026-01-01.md").rename(repo / "a.tmp")
    old.rmdir()
    new = repo / ".codex-letters"
    new.mkdir()
    (repo / "a.tmp").rename(new / "a-2026-01-01.md")
    assert run(repo, "commit") == 0
    assert subjects(repo)[0].startswith("chore: rename the post-mortem letter folders")
    assert "R100" in git(repo, "show", "--name-status", "--format=", "-M", "HEAD")


def test_nothing_is_committed_when_something_is_already_staged(repo, capsys):
    add_setup(repo)
    (repo / "app.py").write_text("print(3)\n")
    git(repo, "add", "app.py")
    assert run(repo, "commit") == 1
    assert "already staged" in capsys.readouterr().out and subjects(repo) == ["start"]
    assert git(repo, "diff", "--cached", "--name-only").strip() == "app.py"  # left exactly as it was


def test_a_digest_with_a_secret_is_not_committed(repo, capsys):
    add_setup(repo)
    (repo / "docs/knowledge/inbox/2026-12-13.md").write_text("key sk-ant-api03-" + "a" * 40 + "\n")
    assert run(repo, "commit") == 1
    assert "secret patterns" in capsys.readouterr().out
    assert not any("digest" in s for s in subjects(repo)) and any("setup" in s for s in subjects(repo))


def test_a_failing_hook_leaves_nothing_staged(repo, capsys):
    add_setup(repo)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho refused by the repository >&2\nexit 1\n")
    hook.chmod(0o755)
    assert run(repo, "commit") == 1
    assert "refused" in capsys.readouterr().out
    assert git(repo, "diff", "--cached", "--name-only").strip() == "" and subjects(repo) == ["start"]


def test_dry_run_changes_nothing(repo, capsys):
    add_setup(repo)
    assert run(repo, "commit", "--dry-run") == 0
    assert "would commit" in capsys.readouterr().out and subjects(repo) == ["start"]


def test_only_limits_the_groups(repo):
    add_setup(repo)
    (repo / "docs/knowledge/inbox/2026-12-13.md").write_text("# digest\n")
    assert run(repo, "commit", "--only", "digests") == 0
    assert len(subjects(repo)) == 2 and "digest" in subjects(repo)[0]
