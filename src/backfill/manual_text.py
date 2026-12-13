# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Dausuva Labs

"""The hand-written part of the manual: what each command is for, examples, files and cross references.

``backfill.manual`` combines this prose with the options it reads from the live argument parser, so the option lists can never
drift from the code. Tests check that every command has prose, that every example parses with the real parser, that every
configuration key and every environment variable the source reads is described here, and that the generated pages in ``man/``,
``manual/`` and ``completions/`` equal what ``scripts/build_docs.py`` produces now.

Markup in the texts (one small subset, rendered the same way into roff, markdown and HTML):

- paragraphs are separated by a blank line;
- ``code`` in backticks is a command, option or file name;
- lines starting with ``- `` form a list;
- a block between lines of three backticks is preformatted.

Update ``DATE`` when a release is cut: it is the date printed on every man page.
"""

from __future__ import annotations

DATE = "2026-12-14"
PROJECT = "backfill"
SUMMARY = "Keeps every Claude Code and Codex session of a project in the project itself."
HOMEPAGE = "https://github.com/focsd/backfill"
LICENSE = "Apache-2.0"
COPYRIGHT = "Copyright (c) 2026 Dausuva Labs"

OVERVIEW = """\
backfill saves the conversation history of Claude Code and Codex into the project the work happened in. Every session leaves a readable history, \
the agent's raw transcript, an event journal and a short summary per turn, in `.claude-logs/` and `.codex-logs/` folders that ignore themselves in git.

`backfill install` registers a few hooks once per machine; after that every project is logged automatically and nothing has to be started by hand. \
The other commands read what was saved (`search`, `show`, `recap`, `summary`), keep it healthy (`doctor`, `repair`, `audit`, `retain`, `clean`) and turn it \
into lasting knowledge (`mine`, `letters`, `handoff`, `memory`).

backfill uses only the Python standard library (Python 3.11 or later), never starts an agent, never pushes to a remote and never edits a log folder \
behind your back: hooks that fail write to `~/.backfill/hook-errors.log` and exit with status 0, so a session is never blocked.\
"""

GROUPS: list[tuple[str, str, list[str]]] = [
    ("setup", "Set up and check", ["install", "uninstall", "init", "on", "off", "config", "status", "doctor", "repair"]),
    ("sessions", "Save and read sessions", ["sync", "list", "summary", "search", "show", "digest", "recap", "export", "retain", "audit"]),
    ("memory", "Memory", ["memory"]),
    ("knowledge", "Turn sessions into knowledge", ["mine", "letters", "schedule", "handoff", "agent"]),
    ("maintenance", "Maintenance", ["clean", "loggers", "files", "commit"]),
    ("manual", "Manual and shell", ["man", "completion", "version"]),
    ("internal", "Internal (called by the agents)", ["hook", "notify"]),
]

EXIT_STATUS = """\
- `0`: success.
- `1`: the command ran but found a problem: a failed check (`doctor`, `letters check`, `handoff --check`, `mine --check-secrets`, `audit --strict`), \
or something it was asked to do could not be done.
- `2`: the command line or an input was invalid (an unknown option value, a folder that is not a project, a file that cannot be read).\
"""

COMMON_OPTIONS = """\
These options come before the command name and apply to every command. They exist so a test or a second installation can run without touching \
the real homes of the agents.\
"""

COMMANDS: dict[str, dict] = {
    "install": {
        "description": """\
Install the hooks that make logging happen, for Claude Code and Codex, on this machine. It is done once; every project is logged from then on.

- Claude Code: eight hooks in `~/.claude/settings.json` (your own hooks stay) and an instruction block in `~/.claude/CLAUDE.md`.
- Codex: the `notify` entry in `~/.codex/config.toml` (an existing notify command is kept and chained behind backfill, not replaced), lifecycle hooks in `hooks.json` \
and an instruction block in `AGENTS.md`. JetBrains Codex homes are found too.
- Both: a copy of the program in `~/.backfill/runtime/`, so the hooks keep working when a package manager moves or upgrades its own copy.

Every file it changes is backed up first, into `~/.backfill/backups/`, and `backfill uninstall` undoes the change. Older logger hooks (any generation of \
`claude-logger` or `codex_repo_logger`) are replaced. Both agents' settings are checked with a dry run before anything is written, so a broken file stops \
the install without a half result. Unless `--no-sync` is given, the earlier sessions of the project you run it in are saved too.

Restart running agent sessions afterwards. Codex may ask you to review the new lifecycle hooks once: type `/hooks` in Codex.\
""",
        "examples": [
            ("backfill install", "Install for the agents found on this machine."),
            ("backfill install --dry-run", "Show what would change and write nothing."),
            ("backfill install --agent codex --codex-profile full", "Hook only Codex, with every lifecycle event."),
            ("backfill install --retain-days 365", "Also make Claude Code keep its own transcripts for a year."),
        ],
        "files": [
            "`~/.claude/settings.json`, `~/.claude/CLAUDE.md`",
            "`~/.codex/config.toml`, `~/.codex/hooks.json`, `~/.codex/AGENTS.md`",
            "`~/.backfill/runtime/`, `~/.backfill/run.py`, `~/.backfill/install.json`, `~/.backfill/backups/`",
        ],
        "see": ["uninstall", "doctor", "sync", "status"],
    },
    "uninstall": {
        "description": """\
Remove backfill's hooks and instruction blocks from Claude Code and Codex, restore a retention setting that `install --retain-days` changed, and put an \
existing chained Codex notify command back. Each file is backed up before it is edited.

Logs are never touched. `--purge` additionally deletes the backfill data folder (`~/.backfill`): the runtime copy, backups, the mining index and the \
global memory.\
""",
        "examples": [
            ("backfill uninstall", "Remove the hooks and keep all data."),
            ("backfill uninstall --purge", "Remove the hooks and delete `~/.backfill`."),
        ],
        "files": ["`~/.backfill/` (only with `--purge`)"],
        "see": ["install", "doctor"],
    },
    "init": {
        "description": """\
Create the project's own settings file, `.agents/backfill.toml`, from a commented template. It is committed with the repository and read by every \
session started inside it. Without it the defaults apply, so the file is only needed to change something.

`--preset` chooses how much to capture (`minimal`, `standard`, `everything`), `--layout monthly` sorts journals, histories and transcripts into `YYYY-MM/` \
folders, and `--knowledge` also creates the folders knowledge mining uses: `.claude-letters/`, `.codex-letters/` and the digest inbox. Existing files are never overwritten \
unless `--force` is given (and `--knowledge` never touches an existing file).\
""",
        "examples": [
            ("backfill init", "Write `.agents/backfill.toml` with the standard preset."),
            ("backfill init --preset minimal --layout monthly", "A small capture, filed by month."),
            ("backfill init --knowledge", "Also create the letter folders and the digest inbox."),
        ],
        "files": ["`.agents/backfill.toml`", "`.claude-letters/`, `.codex-letters/`, `docs/knowledge/inbox/` (with `--knowledge`)"],
        "see": ["config", "on", "off", "backfill.toml"],
    },
    "on": {
        "description": "Turn logging on for this project by setting `enabled = true` in its settings file, which is created from the template when it does not exist.",
        "examples": [("backfill on", "Log this project again.")],
        "files": ["`.agents/backfill.toml`"],
        "see": ["off", "config", "init"],
    },
    "off": {
        "description": """\
Turn logging off for this project by setting `enabled = false` in its settings file. Nothing already saved is removed. For a single run, set \
`BACKFILL_DISABLE=1` in the environment instead.\
""",
        "examples": [("backfill off", "Stop logging this project.")],
        "files": ["`.agents/backfill.toml`"],
        "see": ["on", "config", "backfill.toml"],
    },
    "config": {
        "description": """\
Print the settings in effect for this project as JSON: the built-in defaults, then the machine config (`~/.backfill/config.toml`), then the project's \
`.agents/backfill.toml`, each overriding the one before. A project file can only change how that project is logged.\
""",
        "examples": [("backfill config", "Show the effective settings.")],
        "files": ["`.agents/backfill.toml`", "`~/.backfill/config.toml`"],
        "see": ["init", "backfill.toml"],
    },
    "status": {
        "description": """\
Show the installation and what is logged for this project: the version, whether the hooks run the same code, the log folders with sessions, turns and size, and \
earlier history that is waiting to be imported.

`--map` shows how everything is connected instead: the hooks and the runtime copy they run, the data folder, project memory and where each agent reads it from, \
the letter folders, the digest inbox and schedule, older loggers that are in the way, and the storage the project's artifacts use in the agents' homes and in \
the repository. With `--all` it shows every registered project: the machine once, the map most projects share once, and for each project only what differs.\
""",
        "examples": [
            ("backfill status", "Installation and this project's logs."),
            ("backfill status --map", "How hooks, memory, letters and loggers are connected here."),
            ("backfill status --all --json", "Every logged project, for a script."),
        ],
        "see": ["doctor", "list", "summary", "loggers"],
    },
    "doctor": {
        "description": """\
Check that logging will really happen and say how to fix what is not right: the hooks of both agents, the runtime copy, the interpreter they use, the \
project's settings, the mining index, the hook error log, that the logs are ignored by git and protected from the agent, memory, and whether Claude Code keeps its own transcripts long enough. Each \
check is `[ok]`, `[warn]`, `[FAIL]` or `[info]`, with a fix hint.

`--fix` repairs what has a known, safe repair (reinstall the hooks and runtime, `sync`, rebuild a broken mining index) and checks again; with `--dry-run` it only \
lists the repairs. The exit status is 1 when a check fails.\
""",
        "examples": [
            ("backfill doctor", "Check this machine and project."),
            ("backfill doctor --fix --dry-run", "List the repairs without running them."),
            ("backfill doctor --fix", "Run the safe repairs, then check again."),
        ],
        "see": ["repair", "status", "install"],
    },
    "repair": {
        "description": """\
When something is wrong that `doctor --fix` cannot repair: print a redacted diagnosis bundle inside a ready prompt, to paste into a Claude Code or Codex \
session. The prompt fixes the scope: logs read-only, no push, only backfill commands from an allowlist.

`--show` prints only the bundle (what would be sent). `--ask` sends the prompt to the local housekeeper model, an Ollama server configured in `[housekeeper]` of \
`~/.backfill/config.toml`, and prints its answer; it never leaves your machine. `--apply` then offers the safe commands it suggests, asking before each one.\
""",
        "examples": [
            ("backfill repair", "Print the diagnosis prompt."),
            ("backfill repair --show", "Print only the diagnosis bundle."),
            ("backfill repair --ask --apply", "Ask the local model and run its safe suggestions after confirming each."),
        ],
        "see": ["doctor", "agent", "backfill.toml"],
    },
    "sync": {
        "description": """\
Save the history the agents already have for this project: Claude Code transcripts under `~/.claude/projects` and Codex rollouts under `~/.codex/sessions`, \
plus the logs of older loggers (`_codex_logs`, `_claude_logs`, `.claude/logs`), which are read and never changed. It is safe to repeat.

A plain `sync` also sets up the project's memory folder, points Claude Code at it, adds the managed block to `AGENTS.md`, and adds the deny rules that stop the agent \
from editing the log folders. `--agent` limits it to one agent (then only that agent's sessions are saved), and `--all` does the same for every project the agents know.\
""",
        "examples": [
            ("backfill sync", "Save this project's earlier sessions and set up its memory."),
            ("backfill sync --all", "Do it for every project the agents know."),
            ("backfill sync --agent codex --json", "Only Codex sessions, as JSON."),
        ],
        "files": ["`.claude-logs/`, `.codex-logs/`", "`.agents/memory/`", "`.claude/settings.local.json`", "`AGENTS.md`"],
        "see": ["install", "memory", "status", "doctor"],
    },
    "memory": {
        "description": """\
Project memory is one folder, `.agents/memory/` by default, that both agents read and write; it ignores itself in git. A machine-wide folder, `~/.backfill/memory/`, \
holds facts shared by every project.

- `status` (the default) shows the global files and what `pull` would change.
- `pull` mirrors the global files into this project's `global/` subfolder.
- `promote FILE` publishes a file of this project's memory to the global folder; an existing file of the same name is replaced only with `--force`.

Files in the mirrored `global/` folder are not edited in place; change them with `promote`.\
""",
        "examples": [
            ("backfill memory", "Show the global memory and what is pending here."),
            ("backfill memory pull", "Mirror the global memory into this project."),
            ("backfill memory promote .agents/memory/build-rules.md", "Publish a project fact to every project."),
        ],
        "files": ["`.agents/memory/`", "`~/.backfill/memory/`"],
        "see": ["sync", "mine", "backfill.toml"],
    },
    "mine": {
        "description": """\
Knowledge mining looks through the saved histories for what should not be lost: prompts that ask for knowledge to be captured (`strong` when they ask for capture \
and name knowledge, `loose` otherwise), post-mortem letters and knowledge artifacts such as handoffs and plans. A plain scan is read-only and redacted, and \
remembers when it last ran, so the next scan starts there. `--since` overrides that: `today`, `yesterday`, `36h`, `7d`, `2w` or `YYYY-MM-DD` (a date starts at midnight UTC).

The ranking mode (`--rank`) orders the candidates by signals (words, corrections, the same instruction in several projects, sessions that wrote documents and \
committed) using a local index in `~/.backfill/`. `--review` goes through the pending candidates one by one in a terminal: accept (writes a project memory file), promote (global \
memory), reject (remembered for good) or skip. `--decide ID ACTION` does one without prompting, and `--eval` measures the ranking against your decisions and an optional labels file.

`--digest` writes today's digest to the project's inbox with no agent involved (nothing is written when nothing is new). `--print-prompt` prints the knowledge-mining prompt, \
which `--mode DIGEST` (one dated file, never pushes) or `CAPTURE` (updates the curated documents) fills in. `--check-secrets FILE...` exits 1 when the files, or with `--staged` \
the staged changes, hold something that looks like a secret.\
""",
        "examples": [
            ("backfill mine --since 7d", "What asked for knowledge capture in the last week."),
            ("backfill mine --all --rank --explain --limit 10", "The ten best candidates across projects, with the reasons."),
            ("backfill mine --review", "Decide pending candidates in a terminal."),
            ("backfill mine --decide 1a2b3c4d5e6f reject", "Reject one candidate for good."),
            ("backfill mine --digest", "Write today's digest into the inbox."),
            ("backfill mine --check-secrets notes.md --staged", "Gate a commit on secrets."),
        ],
        "files": ["`~/.backfill/mine-index.sqlite`, `~/.backfill/mine-state.json`, `~/.backfill/mine-decisions.json`", "`docs/knowledge/inbox/` (digests)"],
        "see": ["letters", "schedule", "agent", "memory", "handoff"],
    },
    "letters": {
        "description": """\
Post-mortem letters record a mistake, what it cost and how to prevent it. They live in `.claude-letters/` and `.codex-letters/` (the folder of the agent in use is picked from the \
environment) and carry `Trigger`, `Impact`, `Correction` and `Prevention` fields.

- `search WORDS` finds letters by task words before a task starts: keyword hits rank above title hits above body hits, in both agents' folders. `--all` searches every project.
- `new TITLE` creates a letter from the template; `--keywords a,b` fills the keywords, and the file name starts with the first three.
- `check` verifies the format of every letter (exit 1 on problems).
- `migrate` renames the older `_claude_letters` and `_codex_letters` folders. Where the new folder already exists the files move one by one, and a file that is already there is never replaced: it is kept and listed.\
""",
        "examples": [
            ("backfill letters search wordpress plugin update", "Look for earlier mistakes before starting."),
            ("backfill letters new Cache not cleared after deploy --keywords cache,deploy", "Create a letter to fill in."),
            ("backfill letters check --all", "Check the format of every project's letters."),
            ("backfill letters migrate", "Rename the older folders in this project."),
        ],
        "files": ["`.claude-letters/`, `.codex-letters/`"],
        "see": ["mine", "agent", "handoff"],
    },
    "schedule": {
        "description": """\
Run `mine --digest` for this project daily or weekly: a per-user launchd agent on macOS or a Task Scheduler task on Windows. No agent is started; the job only writes a digest into \
the inbox when something is new. It needs `backfill install` first. `--dry-run` prints what would be installed and changes nothing; `status` shows the schedule and its last result, \
`uninstall` removes it. This job is only tested with stand-ins on Windows, so run `schedule install --dry-run` first.\
""",
        "examples": [
            ("backfill schedule install --every weekly --dry-run", "Preview a weekly job."),
            ("backfill schedule install", "Install a daily job."),
            ("backfill schedule status", "When did it last run?"),
            ("backfill schedule uninstall", "Remove the job."),
        ],
        "files": ["`~/Library/LaunchAgents/com.backfill-digest-*.plist` (macOS), Task Scheduler (Windows)", "`~/.backfill/schedules.json`, `~/.backfill/digest-errors.log`"],
        "see": ["mine", "install"],
    },
    "handoff": {
        "description": """\
Print the prompt that makes an agent write the handoff for the recent work into the project's knowledge folder (`knowledge/handoffs/` where the project keeps a private `knowledge/` \
folder, otherwise `docs/knowledge/handoffs/`). Paste it into a Claude Code or Codex session, or say "run `backfill handoff` and do what it says". Nothing runs by itself and backfill never starts an agent.

The prompt carries a context pack gathered without a model: branch, uncommitted files, commits and sessions of the window with where each session ended, letters and task files that \
changed, and earlier handoffs. The agent is told to treat it as leads, verify each, mark anything unverified, and write only that one file. `--since` sets how far back the pack looks \
(default `[handoff] window`: `last-handoff`, from the newest handoff of the project, 7 days back while there is none, and never less than a day), and `--dir` the folder. \
The newest handoff is dated by the `YYYY-MM-DD` in its file name, else by the file's age.

`--check FILE` verifies a written handoff against the repository: required sections, placeholders, secrets, and that every path and commit it names exists. It exits 1 on errors, so it can gate a commit. `--latest` prints \
the path of the newest handoff, to attach to a new session.\
""",
        "examples": [
            ("backfill handoff", "Print the handoff prompt."),
            ("backfill handoff --since 7d", "Look back a week."),
            ("backfill handoff --check knowledge/handoffs/2026-12-13-topic.md", "Verify what the agent wrote."),
            ("backfill handoff --latest", "Path of the newest handoff."),
        ],
        "files": ["`knowledge/handoffs/` or `docs/knowledge/handoffs/`"],
        "see": ["agent", "digest", "letters", "recap"],
    },
    "agent": {
        "description": """\
Print the prompt for an agent task, so an agent session can do the work and backfill can check the result. Without a task it lists them.

- `handoff`: write the handoff for recent work (the same as `backfill handoff`).
- `capture`: update the lasting documents from the lessons of the session (`--push yes` lets the run push).
- `digest`: write one dated knowledge digest into the inbox. This is the knowledge digest of `mine --digest`, not the `digest` command.
- `repair`: diagnose a broken backfill setup.
- `letter`: search the existing letters first, then write a post-mortem letter with `letters new`.

Every command and option these prompts name is checked against the real command line by the tests.\
""",
        "examples": [
            ("backfill agent", "List the tasks."),
            ("backfill agent letter", "The prompt for writing a post-mortem letter."),
            ("backfill agent capture --push no", "The capture prompt, forbidding a push."),
        ],
        "see": ["handoff", "mine", "letters", "repair"],
    },
    "list": {
        "description": "List the projects logged on this machine (the registry in `~/.backfill/projects.json`), one line each with the number of sessions per agent.",
        "examples": [("backfill list", "Every logged project."), ("backfill list --json", "The same, for a script.")],
        "files": ["`~/.backfill/projects.json`"],
        "see": ["status", "recap"],
    },
    "summary": {
        "description": "Count what this project's logs hold: per agent the sessions, turns, tool calls, tokens and size, the models used and the number of sessions per day over `--days` (default 14).",
        "examples": [("backfill summary", "The last two weeks."), ("backfill summary --days 90 --json", "The last quarter, as JSON.")],
        "see": ["recap", "status", "search"],
    },
    "search": {
        "description": "Find text in the readable histories of this project, newest history first. Each hit shows the agent, session, file, line number and the matching line. `--agent` limits it to one agent, `--limit` caps the hits (default 30).",
        "examples": [("backfill search \"cache invalidation\"", "Where was it discussed?"), ("backfill search migration --agent codex --limit 5", "Five Codex hits.")],
        "see": ["show", "letters", "recap"],
    },
    "show": {
        "description": "Print a session's readable history; the latest session by default, or the one whose id starts with the given characters. `--path` prints only the file path.",
        "examples": [("backfill show", "The latest session."), ("backfill show 3d87dab7 --path", "Where that session's history is.")],
        "see": ["search", "digest", "recap"],
    },
    "digest": {
        "description": """\
A plain markdown hand-off of the latest sessions (`--sessions`, default 3), to paste into a fresh session so it can continue. No agent is involved. This is not the knowledge digest of \
`mine --digest`, and not the handoff that `backfill handoff` asks an agent to write.\
""",
        "examples": [("backfill digest", "The last three sessions."), ("backfill digest --sessions 1", "Only the latest.")],
        "see": ["handoff", "recap", "show"],
    },
    "recap": {
        "description": """\
What happened since a time: per project, one line per session with the time of its last activity, the agent, the title and the number of turns and tool calls. `--since` takes `today`, `yesterday`, `36h`, `7d`, `2w` or `YYYY-MM-DD` \
(default `1d`; `today` and a bare date start at midnight UTC). `--all` covers every project logged on this machine.\
""",
        "examples": [("backfill recap", "The last day."), ("backfill recap --since 7d --all", "The last week, everywhere.")],
        "see": ["summary", "handoff", "digest"],
    },
    "export": {
        "description": "Write this project's log folders into a zip archive, with paths relative to the project. Temporary and lock files are left out. `--output` is required. The archive holds everything the logs hold, so treat it like the logs.",
        "examples": [("backfill export --output logs.zip", "Archive this project's logs.")],
        "see": ["audit", "retain"],
    },
    "retain": {
        "description": """\
Delete old journals. It is a dry run unless `--apply` is given. `--days` sets the age in days, at least 1 (default `[retention] days` of the project; when neither is set the command exits with status 2). \
`--include-sessions` also removes whole old sessions: history, transcript and state. Nothing outside the project's log folders is ever deleted.\
""",
        "examples": [("backfill retain --days 90", "List the journals older than 90 days."), ("backfill retain --days 90 --include-sessions --apply", "Delete them, sessions too.")],
        "see": ["clean", "export", "backfill.toml"],
    },
    "audit": {
        "description": """\
Look for secrets (API keys, tokens, private keys, passwords) in the existing logs. `--fix` redacts them in journals and histories; raw transcript copies are the agent's own record and are edited \
only with `--include-transcripts`. Plain `audit` always exits 0; `--strict` exits 1 while secrets remain (after `--fix`, if given), so it can gate a commit.\
""",
        "examples": [("backfill audit", "Report findings."), ("backfill audit --fix --strict", "Redact, and fail if any remain.")],
        "see": ["mine", "export", "backfill.toml"],
    },
    "clean": {
        "description": """\
Map what the agents keep on this machine (transcripts, caches, scratchpads, databases and project log folders) and prune it safely. It is a dry run unless `--apply` is given. \
A transcript is a removal candidate only when it is older than `--older-than` days (default 30) and backfill holds a complete saved copy. \
`--apply` moves the candidates into a trash folder inside the backfill data folder, so `--restore BATCH` can undo it; `--delete` removes them for good and `--empty-trash` empties the trash. \
Settings, credentials, skills, plugins and memories of the agents are never touched.\
""",
        "examples": [
            ("backfill clean", "What the agents keep, and what could go."),
            ("backfill clean --only transcripts --older-than 60 --apply", "Move old, saved transcripts to the trash."),
            ("backfill clean --restore 20261213T101500", "Undo that batch."),
        ],
        "files": ["`~/.backfill/trash/`"],
        "see": ["retain", "status", "export"],
    },
    "loggers": {
        "description": """\
Find older logger setups that are still active in a project: a project `notify` in `.codex/config.toml` that runs one (or chains one behind backfill), older logger hooks in `.claude/settings*.json`, \
repository command loggers such as `codex_log_command.py`, and older log folders that are still being written. Without options it only reports.

`--fix` turns them off in four steps: it copies their logs into backfill, backs the setup up (with the scripts it references) into `~/.backfill/backups/legacy-loggers/<project>-<time>/`, switches them off, \
and notes it in `.agents/legacy-loggers.md`. `--dry-run` previews that. `--archive PATH...` retires logger scripts for good: each file or folder is copied to the backup, verified byte for byte (SHA-256 in \
`manifest.json`) and removed from the working tree. `--all` covers every registered project.\
""",
        "examples": [
            ("backfill loggers", "Report older loggers in this project."),
            ("backfill loggers --fix --dry-run", "Preview turning them off."),
            ("backfill loggers --fix", "Turn them off, with a backup and a note."),
            ("backfill loggers --archive scripts/codex_log_turn.py", "Archive a retired script."),
        ],
        "files": ["`.agents/legacy-loggers.md`", "`~/.backfill/backups/legacy-loggers/`"],
        "see": ["doctor", "status", "sync"],
    },
    "files": {
        "description": "List the files backfill itself put into this repository (the memory block in `AGENTS.md`, `.agents/backfill.toml`, the letter and inbox folders, digests, renamed letter folders) with their git state. Your own changes are only counted.",
        "examples": [("backfill files", "What did backfill add here?"), ("backfill files --json", "The same, for a script.")],
        "see": ["commit", "status"],
    },
    "commit": {
        "description": """\
Commit only backfill's own files, each group on its own: `migration` (renamed letter folders), `setup` (config, memory block, folder READMEs, the loggers note) and `digests`. \
The message says what, why, what is affected, how it was kept safe and how it was verified, and carries no attribution line. It never pushes and never uses `--no-verify`, so a failing repository hook \
leaves nothing staged. It refuses to start when something is already staged, checks that the staged files are exactly its own, and skips a digest that matches a secret pattern. \
`AGENTS.md` counts only while the memory block is the whole change.\
""",
        "examples": [("backfill commit --dry-run", "Show what would be committed."), ("backfill commit --only setup", "Commit only the setup group.")],
        "see": ["files", "sync", "mine"],
    },
    "man": {
        "description": """\
Print a manual page as roff source (`man 7 man` describes the format), generated from the live command line. Without a name it prints the main page, `backfill(1)`; with a command name, \
for example `install`, that command's page; `backfill.toml` prints the settings file page, `backfill.toml(5)`. `--list` names every page.

The pages shipped with the source tree under `man/` are generated from the same data. To read one without installing it, use `backfill man install | man -l -`.\
""",
        "examples": [
            ("backfill man | man -l -", "Read the main page."),
            ("backfill man install | man -l -", "Read the page of one command."),
            ("backfill man backfill.toml | man -l -", "Read the settings file page."),
            ("backfill man --list", "Name every page."),
        ],
        "see": ["completion", "version"],
    },
    "completion": {
        "description": """\
Print a tab-completion script for a shell: `bash`, `zsh` or `fish`. It lists the commands, each command's options and the fixed choices of the options that have them. Add it to your shell's \
start-up, for example `eval "$(backfill completion bash)"` in `~/.bashrc`, `backfill completion zsh > ~/.zsh/completions/_backfill`, or \
`backfill completion fish > ~/.config/fish/completions/backfill.fish`.\
""",
        "examples": [
            ("backfill completion bash", "The bash script."),
            ("backfill completion zsh", "The zsh script."),
            ("backfill completion fish", "The fish script."),
        ],
        "see": ["man"],
    },
    "version": {
        "description": "Print the version of backfill that is running.",
        "examples": [("backfill version", "For a bug report: this, your OS and the output of `backfill doctor`.")],
        "see": ["doctor", "status"],
    },
    "hook": {
        "description": """\
Handle one agent hook event. It is called by the hooks `backfill install` registers, not by hand: it reads the event as JSON on standard input, saves it to the project's logs, and, for a few events, \
prints a JSON reply the agent understands. It always exits with status 0 and never raises: a problem is written to `~/.backfill/hook-errors.log`, so a logging failure cannot block a session.\
""",
        "examples": [("backfill hook claude", "Read one Claude Code event as JSON on standard input.")],
        "files": ["`~/.backfill/hook-errors.log`"],
        "see": ["notify", "install", "doctor"],
    },
    "notify": {
        "description": """\
The Codex `notify` entry point, called by the setting `backfill install` writes to `~/.codex/config.toml`. Codex passes a JSON payload as the last argument. backfill logs it, then runs the command given \
in `--previous-notify` (a JSON array) with the same payload, so a notify command that was there before keeps working. It always exits with status 0.\
""",
        "examples": [("backfill notify '{\"type\": \"agent-turn-complete\"}'", "Replay a Codex notification.")],
        "see": ["hook", "install"],
    },
}

SETTINGS_FILE = {
    "description": """\
backfill reads its settings from three places, each overriding the one before: the built-in defaults, the machine config `~/.backfill/config.toml`, and the project file `.agents/backfill.toml` \
(the first existing of `.agents/backfill.toml`, `.agents/backfill/config.toml`, `.backfill.toml` and `.backfill/config.toml`). A project file comes from a repository you may have just cloned, so it is validated \
and can only change how that project is logged: it cannot point logs outside the project or change the machine install. `backfill init` writes a commented template, and `backfill config` shows the settings in effect.

The machine config accepts the same keys, plus `mode` (`all`, the default, logs every project; `opt-in` logs only projects that have a project file). The `[mine]` and `[housekeeper]` tables are read from the machine config only.

The preset chosen in `[capture]` sets the capture keys below it; a key written in the file always wins over the preset.\
""",
    "presets": """\
- `minimal`: no event journal, no copied artifacts, no scratchpad, Codex profile `minimal`, and small limits (4000, 8000, 500 and 1000 characters).
- `standard`: the defaults in the table.
- `everything`: event journal, artifacts, scratchpad copies, Codex profile `full`, and large limits (100000, 100000, 20000 and 50000 characters).\
""",
    "example": """\
```
enabled = true
agents = ["claude", "codex"]

[logs]
layout = "monthly"

[capture]
preset = "standard"
exclude_tools = ["Read", "Glob"]

[redact]
extra_patterns = ["ACME-[0-9]{8}"]

[retention]
days = 180
```\
""",
}

CONFIG: dict[str, str] = {
    "enabled": "`false` logs nothing for the project.",
    "agents": "Which agents to log here: `claude`, `codex`.",
    "logs.claude_dir": "Claude's log folder, relative to the project; the folder ignores itself in git.",
    "logs.codex_dir": "Codex's log folder, relative to the project.",
    "logs.layout": "`flat`, or `monthly` to put journals, histories and transcripts into `YYYY-MM/` folders (existing files are found wherever they are).",
    "logs.protect": "`backfill sync` adds Claude Code deny rules so the agent cannot edit the log folders.",
    "capture.preset": "`minimal`, `standard` or `everything`; the keys below override what the preset sets.",
    "capture.transcripts": "`raw` keeps the agent's transcript as is, `redacted` removes secrets from the copy too, `off` keeps none.",
    "capture.codex_profile": "Which Codex lifecycle hooks are installed: `minimal`, `standard` or `full`.",
    "capture.journal_events": "Write the daily event journal.",
    "capture.copy_artifacts": "Copy what a session produced besides its transcript: edit backups, todos, subagent logs.",
    "capture.scratchpad": "`off`, `manifest` (list the files) or `copy`, for Claude's scratchpad files and Codex's generated images.",
    "capture.scratchpad_max_mb": "The largest single file `scratchpad = \"copy\"` keeps, in MB.",
    "capture.exclude_tools": "Tool names whose output is left out of the history and journal, for example `[\"Read\", \"Glob\"]`.",
    "capture.session_max_mb": "Cap on one session's readable history in MB; `0` is no cap.",
    "capture.event_value_limit": "Characters of any one value kept in the event journal.",
    "capture.markdown_text_limit": "Characters of one message kept in the readable history.",
    "capture.markdown_tool_input_limit": "Characters of a tool call's input kept in the readable history.",
    "capture.markdown_tool_output_limit": "Characters of a tool result kept in the readable history.",
    "redact.enabled": "Strip API keys, tokens, private keys and passwords from the logs.",
    "redact.extra_patterns": "Extra regular expressions to redact, for example `[\"ACME-[0-9]{8}\"]`.",
    "retention.days": "`backfill retain` removes journals older than this many days; `0` keeps everything.",
    "context.announce": "Tell the agent at session start where earlier sessions are kept.",
    "context.resume": "Also hand the agent a short digest of the previous session.",
    "context.notes": "Extra lines added to the session-start context.",
    "mine.capture_words": "Extra words that mark a prompt as asking for capture (machine config only).",
    "mine.knowledge_words": "Extra words that mark a prompt as naming knowledge (machine config only).",
    "mine.topic_words": "Extra topic words for `backfill mine` (machine config only).",
    "housekeeper.enabled": "Allow `repair --ask` to use the local model (machine config only).",
    "housekeeper.provider": "The local model server; only `ollama` is supported.",
    "housekeeper.url": "Where the server listens; it should be a local address.",
    "housekeeper.model": "The model to use; empty picks the first installed model that can chat.",
    "housekeeper.timeout": "Seconds to wait for an answer.",
    "handoff.dir": "Folder for handoffs, relative to the project; empty picks `knowledge/handoffs` or `docs/knowledge/handoffs`.",
    "handoff.window": "How far back the handoff context pack looks: `last-handoff` (since the newest handoff, 7 days back when there is none, never less than a day), `today`, `yesterday`, `36h`, `7d`, `2w` or `YYYY-MM-DD`.",
    "handoff.commits": "How many commits the context pack lists.",
    "handoff.sessions": "How many sessions the context pack lists.",
    "nudge.enabled": "`backfill status` reminds you once, after a long session, that a knowledge capture is available.",
    "nudge.turns": "A session with this many turns counts as long.",
    "nudge.tool_calls": "A session with this many tool calls counts as long.",
    "memory.enabled": "`backfill sync` points Claude Code and Codex at one memory folder in the project.",
    "memory.dir": "The memory folder, relative to the project; it ignores itself in git.",
}

ENVIRONMENT: list[tuple[str, str]] = [
    ("BACKFILL_DISABLE", "Set to `1` to log nothing in this process."),
    ("BACKFILL_ROOT", "Use this folder as the project root instead of searching for one."),
    ("BACKFILL_HOME", "Move backfill's data folder (default `~/.backfill`, or `%LOCALAPPDATA%\\backfill` on Windows)."),
    ("BACKFILL_ALLOWLIST", "Folders, separated like `PATH`, to log and nothing else."),
    ("BACKFILL_DENYLIST", "Folders, separated like `PATH`, never to log."),
    ("BACKFILL_TAGS", "Extra tags written into the session records."),
    ("BACKFILL_IDE", "The IDE name written into the session records (else `IDE_NAME` or `TERM_PROGRAM`)."),
    ("BACKFILL_HOST", "The host name written into the session records (else this machine's name)."),
    ("BACKFILL_WORKSPACE_LABEL", "A workspace label written into the session records."),
    ("BACKFILL_TMP_DIRS", "Where to look for Claude Code scratchpads (default: the system temp folders)."),
    ("CLAUDE_CONFIG_DIR", "Move Claude Code's home (default `~/.claude`)."),
    ("CODEX_HOME", "Move Codex's home (default `~/.codex`)."),
    ("CLAUDE_PROJECT_DIR", "Set by Claude Code for its hooks: a hint for the project root."),
    ("CLAUDE_REPO_ROOT", "Older name for the project root hint (`BACKFILL_ROOT` wins)."),
    ("CODEX_REPO_ROOT", "Older name for the project root hint (`BACKFILL_ROOT` wins)."),
    ("CLAUDE_REPO_LOG_DISABLE", "Older name of `BACKFILL_DISABLE`."),
    ("CODEX_REPO_LOG_DISABLE", "Older name of `BACKFILL_DISABLE`."),
    ("CODEX_REPO_LOG_ALLOWLIST", "Older name of `BACKFILL_ALLOWLIST`."),
    ("CODEX_REPO_LOG_DENYLIST", "Older name of `BACKFILL_DENYLIST`."),
    ("CODEX_REPO_LOG_TAGS", "Older name of `BACKFILL_TAGS`."),
    ("CODEX_REPO_LOG_IDE", "Older name of `BACKFILL_IDE`."),
    ("CODEX_REPO_LOG_WORKSPACE_LABEL", "Older name of `BACKFILL_WORKSPACE_LABEL`."),
    ("CLAUDECODE", "Set by Claude Code in the shell of its tools; tells backfill which agent is in use (for example for `letters new`)."),
    ("CODEX_CI", "Set in Codex tool environments; with `CODEX_THREAD_ID` it tells backfill that Codex is in use."),
    ("CODEX_THREAD_ID", "Set by Codex: the id of the running session."),
    ("CODEX_SESSION_ID", "The Codex session id, when the thread id is not set."),
    ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "When set, Claude Code's own auto memory is off; `doctor` warns because backfill's memory redirect then has nothing to read."),
]

FILES: list[tuple[str, str]] = [
    ("`.claude-logs/`, `.codex-logs/`", "A project's saved sessions: `history/`, `transcripts/`, `artifacts/`, `session_state/`, daily journals, `INDEX.md` and a self-ignoring `.gitignore`."),
    ("`.agents/backfill.toml`", "The project's settings (see `backfill.toml(5)`)."),
    ("`.agents/memory/`", "Project memory shared by both agents; ignored by git."),
    ("`.claude-letters/`, `.codex-letters/`", "Post-mortem letters."),
    ("`~/.backfill/`", "The data folder: runtime copy, `config.toml`, `install.json`, `projects.json`, backups, trash, global memory, the mining index and decisions, `hook-errors.log`."),
    ("`~/.claude/settings.json`, `~/.claude/CLAUDE.md`", "Claude Code's settings and instructions, where `install` registers its hooks and block."),
    ("`~/.codex/config.toml`, `~/.codex/hooks.json`, `~/.codex/AGENTS.md`", "Codex's configuration, hooks and instructions, where `install` registers its entries and block."),
]
