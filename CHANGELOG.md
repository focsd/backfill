# Changelog

## 0.3.0

- Capture presets (`minimal`, `standard`, `everything`) in `[capture] preset`; keys written next to it override the preset.
- Monthly layout (`[logs] layout = "monthly"`): journals, histories, transcripts and artifacts in `YYYY-MM/` folders.
- Scratchpads (Claude) and generated images (Codex): `[capture] scratchpad = "off" | "manifest" | "copy"`.
- `exclude_tools` (leave a tool's output out of history and journal) and `session_max_mb` (cap on the readable history).
- `backfill clean`: map what the agents keep on the machine and prune it safely (dry run, trash, verified copies only).
- `backfill recap`: what happened since a time, across projects.
- `backfill doctor` lists what is and is not covered (`covers:` lines); `backfill init --preset ... --layout ...`.

## 0.2.0

- Import of the logs of older loggers (`_codex_logs`, `_claude_logs`, `.claude/logs/transcripts`) with `backfill sync`.
- Per-session file locking (overlapping hooks log every line once), Windows-safe file replacement, preservation of a transcript that shrinks,
  session metadata (workspace, IDE, host, user, tags), `BACKFILL_ALLOWLIST` / `BACKFILL_DENYLIST`.

## 0.1.0

- First version: Claude Code and Codex session logging for every project, installed once per machine; `status`, `doctor`, per-project `.agents/backfill.toml`,
  redaction of secrets, search, digest, export, retention, audit.
