# Agent settings backfill relies on, with their sources

Checked on 2026-12-13 against the vendors' own documentation. Quotes are from the pages linked; anything the pages did not
confirm is listed under "Not confirmed" and is **not** relied on by the code. Re-check these pages when an agent updates:
the settings are the vendors' to change.

## Claude Code

### `autoMemoryDirectory` (where auto memory is stored)

- Source: <https://code.claude.com/docs/en/memory.md#auto-memory> ("Storage location"), index row in <https://code.claude.com/docs/en/settings-reference.md#automemorydirectory>.
- "To store auto memory in a different location, set `autoMemoryDirectory` in your `settings.json`. It is read from any settings scope: user, project, local, policy, or `--settings`."
- The value must be an absolute path or start with `~/`; relative paths are not documented as accepted. This is why backfill writes the absolute path of
  the project's store into the **untracked** `.claude/settings.local.json` and not into the committed `.claude/settings.json`.
- Default location: `~/.claude/projects/<project>/memory/`.
- Used by: `src/backfill/memory.py` (`_claude_setting`).

### `CLAUDE_CODE_DISABLE_AUTO_MEMORY`

- Sources: <https://code.claude.com/docs/en/memory.md#auto-memory> ("Enable or disable auto memory"), <https://code.claude.com/docs/en/env-vars.md>.
- "Set to `1` to disable auto memory. Set to `0` to force auto memory on even when `autoMemoryEnabled: false` would otherwise disable it. When disabled, Claude does not create or load auto memory files."
- Used by: `backfill doctor` only (`guard.diagnose`): it warns that the project store is then unused. backfill never sets environment variables.

### `permissions.deny` for the log folders

- Source: <https://code.claude.com/docs/en/permissions.md> ("Read and Edit", "Manage permissions"), <https://code.claude.com/docs/en/settings.md> ("Lists merge instead of overriding").
- Path patterns follow gitignore syntax: `/path` is "Path relative to the settings source"; in project or local settings it "resolves to `<primary working directory>/path`".
  A pattern without the slash, such as `Read(secrets/**)`, "matches a directory named `secrets` at any depth", so backfill writes the anchored form
  `Edit(/.claude-logs/**)` and `Edit(/.codex-logs/**)` (the configured folder names).
- "`Edit` rules apply to all built-in tools that edit files." For rule syntax the page says to use `Edit(...)` in place of `Write(...)`, `NotebookEdit` and legacy `MultiEdit`.
- Order: "Rules are evaluated in order: deny, then ask, then allow." "An allow rule can't carve an exception out of a deny rule." A deny at one scope wins over an allow at another.
- Lists are merged: "When you set the same list key, such as `permissions.allow`, in more than one file, Claude Code combines the lists instead of picking one."
  backfill appends to the existing `permissions.deny` list and keeps every other key.
- Reading stays allowed on purpose (agents are told to read `INDEX.md` and `history/`), so no `Read` deny is written. A `Read` deny would also block Edit and Write on the same path.
- Limits, stated by the page: Edit denies apply to the built-in file tools and to Bash redirections and file commands it recognises (`cat`, `head`, `tail`, `sed`, `tee`,
  `>`, `>>`). "A subprocess that reads or writes files indirectly, like a Python or Node script that opens files itself" can still change a denied file. For a hard boundary the
  page points to sandboxing: <https://code.claude.com/docs/en/sandboxing.md>. The deny rules are a guard rail, not a security boundary.
- `settings.local.json` is "You, in this one project only", kept out of git when Claude Code creates it (backfill also relies on a global git ignore for it where one exists).
- Used by: `src/backfill/guard.py` (`protect_logs`); switch off with `[logs] protect = false`.

### Not confirmed

- The full `autoMemoryDirectory` entry on the settings-reference page (the fetch was truncated).
- Whether `rm`, `mv`, `cp` or `find -delete` are among the Bash file commands an `Edit` deny recognises.
- Whether an `Edit` deny blocks creating a new file (the page says so only for `Read` denies).
- Whether an `Edit` deny covers `NotebookEdit` at runtime (the page gives only the rule-syntax substitution).
- No environment variable that relocates the auto-memory directory was found; `CLAUDE_CONFIG_DIR` relocates the whole `~/.claude` tree.

## Codex

### Built-in memories: `[features] memories`

- Sources: <https://learn.chatgpt.com/docs/customization/memories?surface=app> (the former <https://developers.openai.com/codex/memories> redirects there),
  <https://learn.chatgpt.com/docs/config-file/config-reference> (default values come from a summary of the page, not verbatim).
- "Local Codex memories are off by default." "For config-based setup, add the feature flag to `config.toml`:" `[features]` `memories = true`.
- "Codex stores memories under your Codex home directory. By default, that's `~/.codex`." A fresh home uses `$CODEX_HOME/memories_v2/`; "If `$CODEX_HOME/memories/` already exists,
  the CLI continues to use that store by default." No setting moves only the memories; `CODEX_HOME` moves all Codex state.
- Consequence for backfill: Codex has no memory-location setting, so it is pointed at the project store with instructions in the project's `AGENTS.md`, and `backfill doctor` warns when
  `memories = true` is set in `~/.codex/config.toml` or the project's `.codex/config.toml` (a second, competing store). backfill never changes Codex's memory settings.
- Used by: `guard.diagnose`.

### `AGENTS.md` discovery

- Source: <https://learn.chatgpt.com/codex/agent-configuration/agents-md>.
- "Starting at the project root (typically the Git root), Codex walks down to your current working directory." "Codex includes at most one file per directory." Files are concatenated root down.
- `project_doc_max_bytes` limits how much is read ("32 KiB by default" per a summary of the page): "Codex stops adding files once the combined size reaches the limit." The managed memory block is
  kept short for this reason.
- Used by: `memory._codex_instructions`.

### Project `.codex/config.toml`

- Source: <https://learn.chatgpt.com/docs/config-file/config-basic>: "For security, Codex loads project `.codex/` layers only when you trust the project."
- Not confirmed: whether `features.memories` / `memories.*` are honoured in a project config (the list of keys a project config cannot set did not include them, but no page says they work).
  `doctor` therefore checks both files and reports where the flag was found.

## Which agent is running (used to pick the letters folder)

`backfill letters new` writes to `.claude-letters/` or `.codex-letters/` after the agent in use (`letters.detect_agent`).

- Claude Code: the environment variable `CLAUDECODE` is set in the shell of its tools. Observed directly in a live Claude Code session (no vendor page read).
- Codex: `CODEX_CI=1` appears in the environment printed by a Codex tool call in a Codex session log (`~/.codex/sessions`); the earlier Codex loggers in `docs/` also read `CODEX_THREAD_ID`, so either counts.
- Not confirmed: that either variable is documented or stable across versions. When both or neither is present, `--agent` decides, then the one letters folder the project has, then claude.

## Related keys seen but not used

- Codex `memories.generate_memories`, `memories.use_memories`, `memories.version`, `memories.dual_write`: from a summary of the config reference; not read verbatim, not used.
- Claude `autoMemoryEnabled`: mentioned on the memory page; not used.
