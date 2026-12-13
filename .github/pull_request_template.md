<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Copyright (c) 2026 Dausuva Labs -->

## What and why

## How it was checked

- [ ] `python -m pytest -q` and `ruff check src tests scripts`
- [ ] `python scripts/build_docs.py` run, and the generated `man/`, `manual/` and `completions/` committed (CI fails on a stale manual)
- [ ] `README.md` and `CHANGELOG.md` say what changed
- [ ] New source files carry the license header and every public function has a docstring
