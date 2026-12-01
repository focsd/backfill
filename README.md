# backfill

Keeps every **Claude Code** and **Codex** session of every project in the project itself, automatically.
Install it once per computer; from then on each session you start, in any repo, is saved to that repo's
`.claude-logs/` or `.codex-logs/` folder: readable history, every tool call, raw transcript, per-turn summaries.
Nothing leaves your machine, the folders ignore themselves in git, and secrets are stripped from the logs by default.

```bash
pipx install backfill        # or: brew install focsd/tap/backfill
backfill install             # hooks into Claude Code and Codex (whichever are on this machine)
backfill status              # what is installed, what is logged for the project you are in
```

macOS and Windows are supported; Linux is expected to work and is built in CI, but is not yet a declared target. Needs Python 3.11+ (the Homebrew formula brings it along). No third-party Python dependencies.

## What `backfill install` does

| Agent | Change (always backed up as `*.bak-<time>`, undone by `backfill uninstall`) |
|---|---|
| Claude Code | 8 hooks in `~/.claude/settings.json` (your own hooks stay), instruction block in `~/.claude/CLAUDE.md` |
| Codex | `notify` in `~/.codex/config.toml` (an existing notify command is **kept and chained**, not replaced), lifecycle hooks in `hooks.json`, instruction block in `AGENTS.md`; JetBrains Codex homes are found too |
| Both | a copy of the runtime in `~/.backfill/` (`%LOCALAPPDATA%\backfill` on Windows) so hooks keep working when a package manager moves or upgrades its own copy |

It also replaces the older `claude-logger` / `codex_repo_logger` hooks (any generation, including `codex_notify_fanout.py` / `codex_notify_router.py`), and imports the existing history
of the project you ran it in. If your Codex `notify` is a chain (Codex's own Computer Use plugin wraps it with `--previous-notify`), only backfill's link is replaced and the wrapper stays outermost. Hooks never block or fail a session: they always exit 0 and report problems to `~/.backfill/hook-errors.log`.

Codex may ask you to review the new lifecycle hooks once: type `/hooks` in Codex. Turn logging works through `notify` even before that.

## Commands

| Command | |
|---|---|
| `install [--agent claude\|codex] [--codex-profile minimal\|standard\|full] [--retain-days N] [--dry-run]` | hook the agents |
| `uninstall [--purge]` | remove the hooks (logs are never touched) |
| `status [--all] [--json]` | installation + what is logged for this project (sessions, turns, size, history waiting to be imported) |
| `doctor [--json]` | checks that logging will really happen, with a fix hint per problem; exit 1 on failure |
| `init` | create `.agents/backfill.toml` for the project |
| `on` / `off` | switch logging on/off for the project |
| `sync [--all]` | import history the agents already have, plus logs of the older loggers (`_codex_logs`, `_claude_logs`, `.claude/logs`); safe to repeat, never touches the old folders |
| `summary` | sessions, turns, tool calls, tokens, models, active days |
| `search <text>` / `show [session]` | find and read past sessions |
| `digest` | markdown hand-off of the latest sessions: paste it into a fresh session to continue |
| `audit [--fix]` | find (and redact) secrets in existing logs |
| `retain --days N [--apply]` | delete old journals (dry run by default) |
| `export --output logs.zip`, `list`, `config` | archive, list projects, show effective settings |

## Per-project config: `.agents/backfill.toml`

Commit it to share settings with a team. First existing file wins: `.agents/backfill.toml`, `.agents/backfill/config.toml`,
`.backfill.toml`, `.backfill/config.toml`. A config file also marks the project root (handy in monorepos). `backfill init` writes a commented template:

```toml
enabled = true                   # false = log nothing for this project
agents = ["claude", "codex"]
[logs]
claude_dir = ".claude-logs"      # one folder name inside the project; paths outside it are rejected
codex_dir  = ".codex-logs"
[capture]
transcripts = "raw"              # raw | redacted | off
[redact]
enabled = true
extra_patterns = ["ACME-[0-9]{8}"]
[retention]
days = 0                         # used by `backfill retain`
[context]
announce = true                  # tell the agent where earlier sessions live
resume = false                   # also hand it a digest of the previous session
notes = ""
```

Machine-wide settings live in `~/.backfill/config.toml`; `mode = "opt-in"` there logs only projects that have a config file.
Project root detection: `BACKFILL_ROOT`, then the nearest config file / `.backfill-root`, `.git`, `.idea`, a manifest
(`package.json`, `pyproject.toml`, ...), then the working directory. The home directory and the agents' own folders are never logged.
`BACKFILL_DISABLE=1` stops logging for one process; `~/.backfill/denylist.txt` / `allowlist.txt` list folders, one per line.

## What is kept

```text
.claude-logs/  (or .codex-logs/)
  INDEX.md                      one row per session
  history/<session>.md          readable conversation, tool calls and (capped) results
  transcripts/<session>.jsonl   the agent's raw transcript, refreshed every turn
  events-DAY.jsonl  turns-DAY.jsonl  sessions-DAY.jsonl
  artifacts/<session>/          Claude only: edit backups, todos, subagents
  session_state/  latest-*.json  .gitignore ("*")  README.md
```

## Built for real machines

Lessons from the earlier Claude and Codex loggers that are built in:

- **Overlapping hooks are safe.** Codex runs most hooks asynchronously; a per-session file lock (`flock` / `msvcrt`) means every transcript line is processed exactly once.
  On Windows, replacing a file another process has open is retried instead of failing.
- **Nothing is overwritten silently.** If an agent rewrites a transcript so that it shrinks, the previous copy is kept as `<session>.prev-<time>.jsonl`.
- **Read-only folders are skipped quietly** (a session started in `C:\Program Files\...` is not an error).
- **Where it ran:** session records carry workspace, IDE (`TERM_PROGRAM`, `BACKFILL_IDE`), host, user and `BACKFILL_TAGS`, which helps when several IDEs share a repo.
- **Env lists:** `BACKFILL_ALLOWLIST` / `BACKFILL_DENYLIST` (paths separated like `PATH`; the old `CODEX_REPO_LOG_*` variables still work).

## Privacy

Logs contain full conversations. Redaction removes well-known credential formats (API keys, tokens, private keys, JWTs, URL
passwords, `password=...`) from journals and histories. The raw transcript copy is byte-exact unless you choose
`transcripts = "redacted"`. Redaction is best effort: treat the folders like source credentials. `backfill audit` shows what is
in them. Claude Code deletes its own transcripts after 30 days by default; the copies here are not affected (`--retain-days` also keeps Claude's own).

## Development

```bash
python -m pip install pytest ruff && python -m pytest -q && ruff check src tests
python scripts/check_versions.py     # the version in the code must match the tag
```

Layout: `src/backfill/` (core, `agents/claude.py`, `agents/codex.py`), `tests/`. Needs no third-party packages.

## Support

Questions and problems: open an issue, or write to support@focsd.com. Security reports: see `SECURITY.md`.

## Releasing (maintainers)

1. Bump `__version__` in `src/backfill/__init__.py`; `python scripts/check_versions.py`.
2. Tag `vX.Y.Z` and push: the workflow publishes to PyPI (trusted publisher, environment `pypi`).
3. Update `url` and `sha256` in the formula of the `homebrew-tap` repository.

## License

MIT, see `LICENSE`.
