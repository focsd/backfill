# Contributing

Bug reports and ideas: open an issue with `backfill version`, your OS and the output of `backfill doctor`.

Code changes:

```bash
python -m pip install pytest ruff
python -m pytest -q && ruff check src tests
```

- Standard library only, Python 3.11+. No new runtime dependencies.
- Tests use temporary homes (see `tests/conftest.py`); a test must never touch the real `~/.claude`, `~/.codex` or `~/.backfill`.
- Hooks must never fail or block an agent session: they exit 0 and write problems to `hook-errors.log`.
- Keep the README and `CHANGELOG.md` in step with the behavior you change.
