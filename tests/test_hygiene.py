# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""Code quality rules that must hold in every commit: the license header on every source file, a docstring on every module and every
public function, class and method of the package and the scripts, and the files a typed, documented package ships."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADER = ("SPDX-License-Identifier: Apache-2.0", "Copyright (c) 2026 Dausuva Labs")


def sources() -> list[Path]:
    found = [p for folder in ("src", "tests", "scripts") for p in (ROOT / folder).rglob("*.py") if "__pycache__" not in p.parts]
    found += sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    return sorted(found)


def test_every_source_file_carries_the_license_header():
    missing = []
    for path in sources():
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#!")]
        if tuple(line.removeprefix("# ") for line in lines[:2]) != HEADER:
            missing.append(path.relative_to(ROOT).as_posix())
    assert not missing, f"missing the two-line SPDX and Dausuva Labs copyright header: {missing}"


def public_without_docstring(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing: list[str] = [] if ast.get_docstring(tree) else ["<module>"]

    def walk(node: ast.AST, prefix: str, public: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = child.name
                is_public = public and not name.startswith("_")
                if is_public and not ast.get_docstring(child) and not (name.startswith("__") and name.endswith("__")):
                    missing.append(f"{prefix}{name}")
                if isinstance(child, ast.ClassDef):
                    walk(child, f"{prefix}{name}.", is_public)

    walk(tree, "", True)
    return missing


def test_modules_and_public_definitions_have_docstrings():
    problems = {}
    for path in sources():
        if path.suffix == ".py" and path.relative_to(ROOT).parts[0] != "tests":
            gaps = public_without_docstring(path)
            if gaps:
                problems[path.relative_to(ROOT).as_posix()] = gaps
    assert not problems, problems


def test_test_modules_open_with_a_docstring():
    undocumented = [p.name for p in (ROOT / "tests").glob("*.py") if not ast.get_docstring(ast.parse(p.read_text(encoding="utf-8")))]
    assert not undocumented, undocumented


def test_the_package_is_typed_and_the_manual_ships_in_the_source_distribution():
    assert (ROOT / "src" / "backfill" / "py.typed").is_file()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "py.typed" in pyproject and "Typing :: Typed" in pyproject
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert all(f"graft {folder}" in manifest for folder in ("man", "manual", "completions"))


def test_repository_files_that_keep_the_project_tidy_exist():
    for name in (".editorconfig", ".gitattributes", ".pre-commit-config.yaml", ".github/dependabot.yml", ".github/pull_request_template.md",
                 ".github/ISSUE_TEMPLATE/bug_report.yml", "CONTRIBUTING.md", "SECURITY.md", "LICENSE", "NOTICE"):
        assert (ROOT / name).is_file(), name


def test_the_license_is_apache_2_0_everywhere_it_is_named():
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text and "Version 2.0, January 2004" in license_text and "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION" in license_text
    assert "Dausuva Labs" in (ROOT / "NOTICE").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'license = { text = "Apache-2.0" }' in pyproject and "Apache Software License" in pyproject and "MIT" not in pyproject
    formula = ROOT / "packaging" / "homebrew" / "backfill.rb"  # private source of the tap's formula; not in the public tree
    if formula.is_file():
        assert 'license "Apache-2.0"' in formula.read_text(encoding="utf-8")
    from backfill import manual_text

    assert manual_text.LICENSE == "Apache-2.0"


def test_a_tag_publishes_only_when_the_owner_has_switched_publishing_on():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    pypi = workflow.split("  pypi:", 1)[1]
    assert "if: ${{ vars.PUBLISH_PYPI == 'true' }}" in pypi.split("steps:", 1)[0], "the pypi job must wait for the PUBLISH_PYPI repository variable"
    assert "check_versions.py" in workflow.split("  pypi:", 1)[0], "every tag still checks the versions"
