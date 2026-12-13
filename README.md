# backfill

Keeps every **Claude Code** and **Codex** session of every project in the project itself, automatically.
Install it once per computer; from then on each session you start, in any repo, is saved to that repo's
`.claude-logs/` or `.codex-logs/` folder: readable history, every tool call, raw transcript, per-turn summaries.
Nothing leaves your machine, the folders ignore themselves in git, and secrets are stripped from the logs by default.

## TL;DR

```bash
pipx install backfill   # or: uv tool install backfill  |  brew install focsd/tap/backfill
backfill install      # once per computer: hooks into Claude Code and Codex
backfill doctor       # everything green? then you are done
```

Restart open Claude Code / Codex sessions. From now on every session in any repo is saved to that repo's `.claude-logs/` / `.codex-logs/` (git-ignored, secrets removed).

| You want to | Run |
|---|---|
| see what is logged here | `backfill status` |
| read or search old sessions | `backfill search <text>`, `backfill show` |
| continue yesterday's work | `backfill digest` (paste into a new session) or `backfill recap` |
| tune this project | `backfill init --preset minimal\|standard\|everything [--layout monthly]` |
| free disk space | `backfill clean` (dry run), then `--apply` |
| stop logging here / everywhere | `backfill off` / `backfill uninstall` |

### Details

```bash
pipx install backfill        # or: uv tool install backfill   |   brew install focsd/tap/backfill
backfill install             # hooks into Claude Code and Codex (whichever are on this machine)
backfill status              # what is installed, what is logged for the project you are in
```

**Upgrading:** `pipx upgrade backfill` (or `brew upgrade backfill`), then run `backfill install` once more so the hooks' copy in `~/.backfill/` is refreshed.
**Removing:** `backfill uninstall` removes backfill's hooks from your agent settings (your own entries and the logs stay); `backfill uninstall --purge` also deletes `~/.backfill/`.

macOS, Windows and Linux are built and tested in CI (scheduled digests are for macOS and Windows only); macOS is the one used day to day. Needs Python 3.11+ (the Homebrew formula brings it along; on Windows install Python from python.org or the Microsoft Store and tick "Add to PATH"). No third-party Python dependencies.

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
| `status [--all] [--map] [--json]` | installation + what is logged for this project (sessions, turns, size, history waiting to be imported); `--map` shows how everything is connected (hooks and the runtime copy they run, the data folder, project memory and what Claude and Codex read it from, log protection, letters, digests, older loggers), each row `ok`, `warn` or info, then the storage the repo's artifacts occupy (see below). With `--all`: the machine once, the map most repositories share once, and per repository only the rows that differ from it plus its storage total |
| `doctor [--fix [--dry-run]] [--json]` | checks that logging will really happen, with a fix hint per problem; exit 1 on failure. `--fix` repairs what has a known, safe repair (reinstall hooks and runtime, `sync`, rebuild a broken mine index, restore the memory setting and deny rules), then checks again |
| `repair [--show] [--ask [--apply]]` | when something is wrong: prints a redacted diagnosis bundle inside a ready prompt (fixed scope: logs read-only, no push, only allowlisted backfill commands) to paste into a Claude Code or Codex session. `--ask` sends it to the local Ollama model ([housekeeper], below) and shows its answer; `--apply` runs the allowlisted commands it suggests, asking before each |
| `init [--preset minimal\|standard\|everything] [--layout flat\|monthly] [--knowledge]` | create `.agents/backfill.toml` for the project; `--knowledge` also creates `.claude-letters/`, `.codex-letters/` and the digest inbox (missing files only) and prints a snippet for `AGENTS.md` |
| `on` / `off` | switch logging on/off for the project |
| `sync [--all]` | import history the agents already have, plus logs of the older loggers (`_codex_logs`, `_claude_logs`, `.claude/logs`); safe to repeat, never touches the old folders |
| `summary` | sessions, turns, tool calls, tokens, models, active days |
| `search <text>` / `show [session]` | find and read past sessions |
| `digest` | markdown hand-off of the latest sessions: paste it into a fresh session to continue |
| `handoff [--since WHEN] [--dir DIR] [--json]` | prints the prompt that makes an agent write the handoff for recent work into the project's knowledge folder (`docs/knowledge/handoffs/`, or `knowledge/handoffs/` where the project keeps a private `knowledge/`): git state, commits, sessions and earlier handoffs are filled in from the logs, so the agent starts from evidence; see Handoff below |
| `handoff --check FILE` / `handoff --latest` | verify a written handoff (required sections, every path and commit it names exists, no placeholder, no secret; exit 1 on errors) / print the path of the newest one |
| `agent [TASK]` | the prompts backfill hands to an agent, in one place: `handoff`, `capture`, `digest` (the knowledge digest of `mine --digest`, not the `digest` command), `repair`, `letter`; without a task it lists them |
| `recap [--since 1d] [--all]` | what happened since yesterday / `7d` / a date, per project and session |
| `mine [--all] [--since 7d] [--format json] [--dry-run]` | prompts that ask for knowledge to be captured (strong/loose), post-mortem letters and knowledge artifacts; read-only, output redacted, remembers the last run |
| `mine --rank [--explain] [--limit N]` | the same material ranked by signals (words, corrections, the same instruction in several projects, sessions that wrote docs and committed) from a local index in `~/.backfill/` |
| `mine --review` / `mine --decide ID accept\|promote\|reject` | accept a candidate into the project's memory, promote it to global memory, or reject it for good; `mine --eval` measures the ranking against your decisions |
| `mine --check-secrets FILE... [--staged]` | exit 1 when files (or the staged changes) hold something that looks like a secret |
| `mine --print-prompt [--mode DIGEST\|CAPTURE] [--push yes\|no] [--inbox DIR]` | the knowledge-mining prompt, versioned with the tool and filled in; paste it into a session or a scheduled job (DIGEST writes one dated file and never pushes) |
| `mine --digest [--inbox DIR] [--quiet]` | write today's digest (ranked candidates, new letters and artifacts since the last digest) to the project's inbox, `docs/knowledge/inbox/` by default; no agent, nothing written when nothing is new |
| `schedule install [--every daily\|weekly] [--dry-run]` / `uninstall` / `status` | run `mine --digest` for this project on a schedule: a per-user launchd agent (macOS) or Task Scheduler task (Windows); needs `backfill install` first |
| `letters search WORDS [--all]` / `letters new TITLE --keywords a,b` / `letters check [--all]` | post-mortem letters (`.claude-letters/`, `.codex-letters/`): search by task words (keyword hits rank above title above body, both agents' folders), create one from the template in the folder of the agent you are using (never overwrites; `letters migrate` renames the older `_claude_letters` / `_codex_letters`), check the format (exit 1 on a problem) |
| `memory [status\|pull\|promote FILE]` | machine-wide memory shared with every project (see Project memory) |
| `clean [--older-than 30] [--apply]` | map what the agents keep on this machine (transcripts, caches, scratchpads, databases, log folders) and prune it safely |
| `loggers --archive PATH... [--dry-run]` | retires older logger scripts for good: each file or folder is copied to `~/.backfill/backups/legacy-loggers/<repo>-<time>/archive/`, every copy is verified byte for byte (sha256 in `manifest.json`), and only then removed from the working tree; the note in `.agents/legacy-loggers.md` lists them and gives the command that puts them back. Refuses paths outside the repository and backfill's own folders |
| `loggers [--all] [--fix] [--dry-run]` | finds older logger setups inside a project (a project `notify` in `.codex/config.toml` that runs one, older logger hooks in `.claude/settings*.json`, repo command loggers such as `codex_log_command.py` that fill the Codex log folder whichever agent runs them, old log folders that are still written) and, with `--fix`, **turns them off**, in this order and stopping at the first step that fails: (1) their logs are copied into backfill's own log folders (the ordinary legacy import; the old folder is only read), (2) the setup that is about to change, and the scripts the removed hooks ran, is copied to `~/.backfill/backups/legacy-loggers/<repo>-<time>/` with a manifest, (3) the logger is switched off (removed from the notify chain or the hook list, or an early return added to the script; when nothing but backfill is left of a project `notify` the line is dropped, so a committed config carries no machine path and the global backfill notify applies; other hooks, wrappers and settings stay, line endings are kept), (4) a note is appended to `.agents/legacy-loggers.md` in the repository with what was found, where the data and the backup are, and how to switch a logger back on. Nothing is deleted; repeating a fix changes nothing; a `notify` that is not a logger is kept and chained behind backfill. `doctor` and `status --map` warn while one is in the way |
| `files [--json]` | the files backfill itself put into this repository (memory block in `AGENTS.md`, `.agents/backfill.toml`, letter and inbox folders, digests, renamed letter folders) and their git state; your other changes are only counted |
| `commit [--only migration\|setup\|digests] [--dry-run]` | commits only those files, each group on its own, in a what/why/affected/safety/verification message with no attribution lines. Never pushes, never uses `--no-verify` (a failing hook leaves nothing staged), refuses when something is already staged, and does not commit a digest that matches a secret pattern. `AGENTS.md` counts only while the memory block is the whole change |
| `audit [--fix] [--strict]` | find (and redact) secrets in existing logs; `--strict` exits 1 while any remain |
| `retain --days N [--apply]` | delete old journals (dry run by default) |
| `export --output logs.zip`, `list`, `config` | archive, list projects, show effective settings |
| `man [PAGE]` / `completion bash\|zsh\|fish` | print a manual page as roff (`backfill man install \| man -l -`) / a tab-completion script |

The [manual](manual/index.md) describes every command and option.

## Manual

The reference is generated from the command line itself, so it cannot drift from the code, and it comes in the forms people and agents read:

| Where | What |
|---|---|
| `man/man1/backfill.1`, `man/man1/backfill-<command>.1`, `man/man5/backfill.toml.5` | man pages, one per command and one for the settings file: `man -l man/man1/backfill-install.1`, or without a copy of the repository `backfill man install \| man -l -` |
| `manual/index.html` | the same as HTML pages, for reading in a browser (no JavaScript, light and dark, printable); `manual/index.md` and `manual/commands/<command>.md` are the markdown of every page |
| `manual/llms.txt`, `manual/llms-full.txt` | the manual for language models: a map with one line per command, and the whole text in one file |
| `manual/commands.json` | every command, option, choice, default and example as data, for agents and tools |
| `completions/` | tab completion for bash, zsh and fish (`backfill completion zsh`) |

`python scripts/build_docs.py` regenerates all of it and `python scripts/build_docs.py --check` fails when a committed file is stale; CI runs it.

### What is new in 0.4 and how far it has been tested

Logging, `sync`, `status`, `doctor`, `search`, `clean` and the memory and letters commands run on every supported system and are covered by tests on macOS, Linux and
Windows (Python 3.11 and 3.13). These parts are newer and should be treated as experimental:

- **`schedule`** (launchd on macOS, Task Scheduler on Windows): the job definitions are tested, but the system calls were only exercised with stand-ins, never on a real
  Windows machine. Check with `schedule install --dry-run` first.
- **The capture nudge** (`[nudge]`, off by default) and **`repair --ask`** (a local Ollama model, off by default) have been run by hand only.
- **`mine --rank`** adds signals (corrections, the same instruction in several projects, long sessions that committed). In the author's own checks they did not beat plain word
  matching, so read the ranking as a way to find extra candidates, not as a better order; `mine --eval` measures it against your own review decisions.
- **The shipped prompts** (`mine --print-prompt`, `handoff`, `agent letter`) are checked against the CLI by tests, but they have not been evaluated across agents. Of `handoff`, the context pack and the check are tested; how well an agent follows the prompt is not.

## Per-project config: `.agents/backfill.toml`

Commit it to share settings with a team. First existing file wins: `.agents/backfill.toml`, `.agents/backfill/config.toml`,
`.backfill.toml`, `.backfill/config.toml`. A config file also marks the project root (handy in monorepos). `backfill init` writes a commented template:

```toml
enabled = true                   # false = log nothing for this project
agents = ["claude", "codex"]
[logs]
claude_dir = ".claude-logs"      # one folder name inside the project; paths outside it are rejected
codex_dir  = ".codex-logs"
layout = "flat"                  # flat | monthly (YYYY-MM/ folders for journals, histories, transcripts, artifacts)
[capture]
preset = "standard"              # minimal | standard | everything; keys below override the preset
transcripts = "raw"              # raw | redacted | off
scratchpad = "manifest"          # off | manifest | copy: Claude scratchpad files, Codex generated images
exclude_tools = ["Read"]         # leave these tools' output out of the history and journal
session_max_mb = 0               # cap on one session's readable history (0 = none); the raw transcript is never capped
[redact]
enabled = true
extra_patterns = ["ACME-[0-9]{8}"]
[retention]
days = 0                         # used by `backfill retain`
[context]
announce = true                  # tell the agent where earlier sessions live
resume = false                   # also hand it a digest of the previous session
notes = ""
[nudge]
enabled = false                  # true: `backfill status` reminds you once after a long session that a knowledge capture is available
turns = 30                       # a session with this many turns, or
tool_calls = 150                 # this many tool calls, counts as long
```

More keys under `[capture]` (all optional): `journal_events = true`, `copy_artifacts = true`, `codex_profile = "standard"` (`minimal|standard|full`, which Codex hooks `backfill install` registers),
`scratchpad_max_mb = 5`, and the size limits `event_value_limit = 20000`, `markdown_text_limit = 20000`, `markdown_tool_input_limit = 2000`, `markdown_tool_output_limit = 4000` (characters; longer values are cut in the history and journal, never in the raw transcript).
Unknown keys and wrong types are ignored, so a typo never stops logging; `backfill doctor` lists unknown keys and invalid choices. A project config comes with the repository, so it can only change how *that project* is logged: it cannot point logs outside the project or touch your install.

Machine-wide settings live in `~/.backfill/config.toml`; `mode = "opt-in"` there logs only projects that have a config file.

The local housekeeper (`backfill repair --ask`) is configured there too, and only there; a project config cannot set it (`doctor` says so):

```toml
[housekeeper]
enabled = false                  # true: `repair --ask` may send the diagnosis bundle to a model on this machine
provider = "ollama"              # the only one
url = "http://127.0.0.1:11434"   # must be localhost, 127.0.0.1 or ::1; anything else is refused
model = ""                       # empty: the first model Ollama lists that can chat
timeout = 180                    # seconds
```

The bundle is redacted before it is sent, and the model's answer is shown, never executed: only commands on a fixed allowlist
(`install`, `sync`, `doctor [--fix]`, `status`, `memory pull|status`, `mine --reindex --rank`, `letters check`, `schedule status`) are offered
as runnable, and `--apply` asks before each.
Project root detection: `BACKFILL_ROOT`, then the nearest config file / `.backfill-root`, `.git`, `.idea`, a manifest
(`package.json`, `pyproject.toml`, ...), then the working directory. The home directory and the agents' own folders are never logged.
`BACKFILL_DISABLE=1` stops logging for one process; `~/.backfill/denylist.txt` / `allowlist.txt` list folders, one per line.

## Project memory

`backfill sync` keeps agent memory inside the project: `.agents/memory/` (change with `[memory] dir`, switch off with `[memory] enabled = false`).
The folder ignores itself in git. Claude Code is pointed at it through `autoMemoryDirectory` in the project's untracked
`.claude/settings.local.json` (memory it already wrote under `~/.claude/projects/` is imported first); Codex is told to use it by a managed
block in the project's `AGENTS.md`. Both agents share one format: a `MEMORY.md` index plus one fact per file. No symlinks.

Machine-wide memory lives in `~/.backfill/memory/` (same format). Every `sync` mirrors it into the project's `.agents/memory/global/` and
lists it in a managed section of that project's `MEMORY.md`. A global update reaches a project only if the project's copy was not edited;
local edits are kept and reported. `backfill memory` shows what is pending, `backfill memory pull` mirrors now, and
`backfill memory promote <file>` publishes a project file (or an edited mirror) to the global store. Nothing is ever deleted.

`sync` also adds Claude Code `permissions.deny` rules (`Edit(/.claude-logs/**)`, `Edit(/.codex-logs/**)`) to the project's untracked
`.claude/settings.local.json`, so the agent cannot edit the logs (`[logs] protect = false` to skip). It is a guard rail: scripts that open the files themselves are not
stopped. `backfill doctor` warns if Claude's auto memory is disabled by `CLAUDE_CODE_DISABLE_AUTO_MEMORY` or if Codex's own memories (`[features] memories = true`) are on, which
would create a second store. The settings and the vendor documentation they come from are listed in `references/agent-settings.md`: Claude Code
[memory](https://code.claude.com/docs/en/memory.md), [permissions](https://code.claude.com/docs/en/permissions.md), [settings](https://code.claude.com/docs/en/settings.md);
Codex [memories](https://learn.chatgpt.com/docs/customization/memories?surface=app), [AGENTS.md](https://learn.chatgpt.com/codex/agent-configuration/agents-md).

## Handoff

`backfill handoff` (the same as `backfill agent handoff`) prints one prompt. Paste it into a Claude Code or Codex session, or say "run `backfill handoff` and do what it says", and the agent
writes the handoff for the recent work, then checks it with `backfill handoff --check`. Nothing runs by itself and backfill never starts an agent.

- **Context pack.** The prompt carries what backfill can know without a model: branch, uncommitted files, ahead or behind, the commits and sessions of the window (`--since`, default
  `[handoff] window`, by default since the newest handoff, 7 days back while there is none) with where each session ended, post-mortem letters and task files that changed, and earlier handoffs (the handoff folder plus any tracked `*handoff*.md` or `*handover*.md`, such as in `tasks/` or `docs/`, newest first; the agent continues from the newest and updates today's instead of writing a second). Prompts and replies are redacted and dead
  `file://` links are flattened. The agent is told to treat it as leads and check each one.
- **The document.** A header, then: state in one paragraph, what changed in order (each with its commit and how it was verified), decisions, open items for the owner, work in progress,
  gotchas linked to letters, an honest verification table, corrections to the earlier handoff, numbered first steps. It is saved as `YYYY-MM-DD-<topic>.md` in the handoff folder; a second handoff the same
  day updates that file. The rules in the prompt: evidence before claims (anything else is marked `(unverified)`), read-only except for that one file, no secrets, no push.
- **The check.** `backfill handoff --check FILE` reads the file, not the agent's word: required sections, placeholders, secret patterns, and that every backticked path and commit hash exists
  (a line that says `(to create)`, `(missing)` or `(removed)` is skipped). It exits 1 on errors, so it can gate a commit. `backfill handoff --latest` prints the newest file to attach to a new session.
- **Settings.** `[handoff]` in `.agents/backfill.toml`: `dir` (relative to the project; empty picks the folder above), `window` (`last-handoff`, or `7d`, `2026-12-01` and so on), `commits` (30) and `sessions` (12) shown in the pack.
  This is not `backfill digest`, which is a plain markdown excerpt of the latest sessions with no agent involved.

`backfill agent TASK` prints the other prompts the same way: `capture` and `digest` are the knowledge-mining prompt of `mine --print-prompt`, `repair` is the diagnosis prompt of `repair`, and
`letter` makes the agent search the existing letters first and then write a post-mortem letter with `letters new`. Every command and flag these prompts name is checked against the CLI by the tests.

## Capture presets

| Preset | What it does |
|---|---|
| `minimal` | transcript copy + readable history (shorter tool output); no event journal, no artifacts, no scratchpads |
| `standard` | the default: transcript, history, journal, per-turn summaries, edit backups/todos/subagents, scratchpad manifest |
| `everything` | standard plus scratchpad and generated-image copies, Codex `full` hook profile, long history limits |

Keys you write next to `preset` always win over the preset. `scratchpad = "manifest"` lists the files of a session's scratchpad
(names, sizes, SHA-256) in `artifacts/<session>/scratchpad-manifest.json`; `"copy"` also keeps files up to 5 MB (`scratchpad_max_mb`), text with secrets removed.
`exclude_tools` and `session_max_mb` shape the readable history and the journal; the transcript copy is separate (`transcripts = "redacted"` or `"off"` for that).
`backfill doctor` prints what is and is not covered in the current project (`covers:` lines).

## What is kept

```text
.claude-logs/  (or .codex-logs/)
  INDEX.md                      one row per session
  history/<session>.md          readable conversation, tool calls and (capped) results
  transcripts/<session>.jsonl   the agent's raw transcript, refreshed every turn
  events-DAY.jsonl  turns-DAY.jsonl  sessions-DAY.jsonl
  artifacts/<session>/          edit backups, todos, subagents, scratchpad manifest/copies (Claude); generated images (Codex)
  session_state/  latest-*.json  .gitignore ("*")  README.md
```

With `layout = "monthly"`, everything except `INDEX.md`, `session_state/`, `latest-*.json` and the housekeeping files sits inside `YYYY-MM/` folders
(`.claude-logs/2026-12/history/...`). A session lives in the month it started; changing the layout later keeps finding earlier files.

## Environment variables

| Variable | Effect |
|---|---|
| `BACKFILL_DISABLE=1` | log nothing in this process |
| `BACKFILL_ROOT` | use this folder as the project root |
| `BACKFILL_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME` | move backfill's data folder / Claude's / Codex's home |
| `BACKFILL_ALLOWLIST`, `BACKFILL_DENYLIST` | folders (separated like `PATH`) to log only / never log |
| `BACKFILL_TAGS`, `BACKFILL_IDE`, `BACKFILL_HOST`, `BACKFILL_WORKSPACE_LABEL` | extra fields in the session records |
| `BACKFILL_TMP_DIRS` | where to look for Claude Code scratchpads (default: the system temp folders) |

## Troubleshooting

- **Nothing is logged:** run `backfill doctor`; every failing check has a fix hint. Restart running Claude Code / Codex sessions after `backfill install`.
- **Codex logs only some events:** type `/hooks` in Codex once and approve the lifecycle hooks (turn logging works without it).
- **A session is missing:** `backfill sync` imports what the agents still have; `backfill status` shows sessions waiting to be imported.
- **Errors inside hooks:** they never break a session; they are written to `~/.backfill/hook-errors.log` (`%LOCALAPPDATA%\backfill\` on Windows).
- **Logging should stop for one project:** `backfill off` in it (or `enabled = false` in its config); for one run set `BACKFILL_DISABLE=1`.

## Storage used by a repository (`backfill status --map`)

The end of the map adds up what one repository's artifacts occupy, in three places:

- **Claude Code home** (`~/.claude`): `projects/<repo>/` (transcripts, the subagent and tool-result folders, Claude's own memory of the repo, and the folders of its git worktrees), `file-history`, `session-env`, `todos`, scratchpads in the temp folder, and the repo's lines of `history.jsonl`.
- **Codex home** (`~/.codex`): the rollouts in `sessions/` and `archived_sessions/` whose working directory is inside the repo, `generated_images`, `shell_snapshots`, and the repo's lines of `session_index.jsonl`.
- **The repository**: backfill's log folders (with the biggest parts named), older loggers' folders, `.agents`, letters, digests, `.claude/` and `.codex/`.

A file counts as the repo's when its folder is named after the repo, its rollout ran in the repo, or its name carries the id of one of those sessions. Databases, caches, plugins and the agents' own logs are shared between repos and are listed as not counted, so the total is not "everything the agent keeps". Backfill copies transcripts byte for byte, so the same data is usually stored twice; the map says how many bytes of the agents' transcripts backfill already holds complete, which is what `backfill clean` may prune.

## Cleaning up (`backfill clean`)

Agents keep a lot: Codex rollouts and throw-away folders, Claude edit backups and shell snapshots, scratchpads in the temp folder, databases.
`backfill clean` lists them with sizes and marks what is safe to prune, always a dry run first:

- an agent's own transcript is a candidate **only** when backfill holds a complete copy of that session in a project (otherwise it says `run backfill sync --all`);
- only items older than `--older-than` days (default 30); running sessions are never that old;
- `--apply` moves them to `<backfill data>/trash/<time>/` (`--restore <batch>` puts them back, `--empty-trash` frees the space); `--delete` removes for good;
- databases, credentials, config, memory, skills and plugins are never candidates; project log folders are reported with the `backfill retain` command that prunes them;
- `--scan ~/dev` also finds log folders of projects backfill has not seen yet.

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
python -m pip install pytest ruff && python -m pytest -q && ruff check src tests scripts
python scripts/check_versions.py     # the version in the code must match the tag
python scripts/build_docs.py         # regenerate man/, manual/ and completions/ after changing a command, an option or manual_text.py
```

Layout: `src/backfill/` (core, `agents/claude.py`, `agents/codex.py`, `manual.py` and `manual_text.py` for the manual), `tests/`, `scripts/`, and the generated `man/`, `manual/`, `completions/`. Needs no third-party packages. Every source file carries the license header and every public function a docstring; `tests/test_hygiene.py` enforces both.

## Support and contributing

Questions and problems: open an issue, or write to support@focsd.com. Security reports: see `SECURITY.md`. Contributions: see `CONTRIBUTING.md`. Changes per version: `CHANGELOG.md`.

## Releasing (maintainers)

1. Bump `__version__` in `src/backfill/__init__.py`; `python scripts/check_versions.py`.
2. Tag `vX.Y.Z` and push: the workflow publishes to PyPI (trusted publisher, environment `pypi`).
3. Update `url` and `sha256` in the formula of the `homebrew-tap` repository.

## License

Apache License 2.0, see `LICENSE` and `NOTICE`. Version 0.3.0 was released under the MIT license and stays so.
