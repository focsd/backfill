# Contributing

Bug reports and ideas: open an issue with `backfill version`, your OS and the output of `backfill doctor`.

Code changes:

```bash
python -m pip install pytest ruff
python -m pytest -q && ruff check src tests scripts
python scripts/build_docs.py   # after changing a command, an option, a setting or src/backfill/manual_text.py
```

`pre-commit install` (see `.pre-commit-config.yaml`) runs the same checks before each commit.

- Standard library only, Python 3.11+. No new runtime dependencies.
- Tests use temporary homes (see `tests/conftest.py`); a test must never touch the real `~/.claude`, `~/.codex` or `~/.backfill`.
- Hooks must never fail or block an agent session: they exit 0 and write problems to `hook-errors.log`.
- Keep the README and `CHANGELOG.md` in step with the behavior you change.
- Every source file starts with the two license lines (`# SPDX-License-Identifier: Apache-2.0`, `# Copyright (c) 2026 Dausuva Labs`) and every module, public function, class and method has a docstring: a first line that says what it does, then what it returns or raises when that is not obvious. `ruff` (rule set D1) and `tests/test_hygiene.py` fail the build otherwise.
- The manual is generated, never edited by hand: the options come from the argument parser, the prose from `src/backfill/manual_text.py`. Add the prose of a new command there (a description, examples that parse, files, see-also), run `python scripts/build_docs.py`, and commit `man/`, `manual/` and `completions/` with the change. CI fails on a stale manual. When a release is cut, update `DATE` in `manual_text.py` and rebuild.
- Man pages are checked with `mandoc -Tlint -Wwarning` when it is installed (`brew install mandoc` or `apt install mandoc`).
