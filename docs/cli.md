# Command reference

```text
kepos [--version] {gate,ratchet,retro,store,backlog} ...
```

`python -m kepos` runs the same CLI. Every subcommand accepts `--help` and emits a
[versioned `--json` document](reference.md#json-documents). Exit codes are `0` (clean /
succeeded), `1` (policy or ratchet violation), and `2` (usage or configuration error);
see [exit codes](reference.md#exit-codes).

(workspace-root)=
`gate`, `ratchet`, and `retro` accept `--root DIR` and `--config FILE`. `--config` follows
symlinks to the target policy file first (exiting `2` if missing, broken, or not a file).
Without `--root`, the workspace root is the directory containing the resolved `--config`
file, otherwise the nearest ancestor of the current working directory holding
[tracked policy](configuration.md), otherwise the current directory.

## `kepos gate`

**What it reads, writes, and when to run it:** `kepos gate` reads your current workspace
files alongside `kepos.toml` (or `[tool.kepos]` in `pyproject.toml`) and any
[`kepos.ratchets/` records](configuration.md#ratchet-records) without ever reading
`.git` or writing any files. Run it locally before committing and on every CI pull
request check to block context bloat, oversized files or functions, `*_part2` split
filenames, and inline linter/test suppressions.

```bash
kepos gate [--root DIR] [--config FILE] [--json]
```

`kepos gate` walks the workspace tree and evaluates the [rules](reference.md#rules)
against your configured ceilings and tracked
[ratchet baseline](configuration.md#ratchet-baseline). Because it never invokes or reads
Git, untracked files are checked too, and results are identical in a plain directory, a
normal checkout, a linked `git worktree`, CI, or a `.git`-less container build.

- Exits `0` when every file and symbol is within its ceiling (or its recorded
  `[ratchets]` override — and, in the [records layout](configuration.md#ratchet-records),
  no override has slack above its current measurement).
- Exits `1` when any violation is found, or in the records layout when any override is
  tightenable.
- Prints a hint to run `kepos ratchet --tighten` when baseline entries have shrunk (a
  non-blocking hint in the default inline layout; required in the records layout so branch
  points stay tight).

`.git`, `.hg`, `.svn`, `.venv`, `venv`, `node_modules`, `__pycache__`, `build`, `dist`,
`.tox`, `.nox`, `.eggs`, `*.egg-info`, and tool caches (`.mypy_cache`, `.pytest_cache`,
`.ruff_cache`) are always skipped, symlinked directories are not followed, and binary
files are ignored. Exclude other generated directories (such as `docs/_build`) via
[`[files].exclude`](configuration.md#files).

## `kepos ratchet`

**What it reads, writes, and when to run it:** `kepos ratchet` reads your current
workspace measurements and updates only the `[ratchets]` baseline tables in `kepos.toml`
(or `[tool.kepos.ratchets]` in `pyproject.toml`), preserving comments and surrounding
configuration. In the [records layout](configuration.md#ratchet-records) it writes one new
file under `kepos.ratchets/` instead. Run `--init` once when adopting `kepos` on an existing codebase, and run
`--tighten` after refactors so shrinking legacy files can never grow back.

```bash
kepos ratchet --init [--dry-run] [--json]
kepos ratchet --tighten [--dry-run] [--json]
kepos ratchet --allow-increase --reason "..." [--dry-run] [--json]
kepos ratchet --migrate [--dry-run] [--json]
```

`kepos ratchet` manages **one-way (shrinking) overrides** for legacy excess above your
configured ceilings:

- `--init` records every current violation into `[ratchets]`. If no policy file exists
  yet, it creates `kepos.toml` with the default policy plus the baseline. If a baseline
  already exists, `--init` refuses with exit `2`.
- `--tighten` lowers recorded entries that shrank and deletes entries that are now at or
  below the configured ceiling (or whose file was removed). It never raises any override
  and never alters your configured ceilings; it still writes any applicable tightenings
  while reporting remaining violations and exiting `1`.
- `--allow-increase --reason "..."` explicitly raises or adds baseline overrides for
  current violations and appends an audit record (`category`, `key`, `metric`, `old`,
  `new`, `reason`) to `ratchets.increases`. A non-empty `--reason` is required.
- `--migrate` switches to the [records layout](configuration.md#ratchet-records), where
  concurrent branches merge without ratchet conflicts. It tightens any current slack so the
  frozen baseline starts tight, adds the `layout` line (changing no ceiling when already
  tight), and preserves audit entries; running it again on a tight tree does nothing.
  `--init` still writes the inline baseline, and refuses with exit `2` once records exist.
- `--dry-run` previews planned changes without modifying disk. Writes are atomic and
  verified by round-trip TOML parsing before replacing the file.

## `kepos retro`

**What it reads, writes, and when to run it:** `kepos retro` reads past Git commits,
opted-in gate logs, and workspace-confined agent transcripts, updating local watermarks
in `<git-common-dir>/kepos/watermarks.json` (and optionally sending recurring smells into
`backlog.sqlite3` with `--backlog`). Run it after a sprint or batch of agent tickets to
spot recurring friction — it is an offline retrospective miner, not a linter, and always
exits `0`.

```bash
kepos retro [--root DIR] [--config FILE] [--json] [--state-dir DIR] [--full | --since WHEN]
            [--gate-log PATH ...] [--transcripts DIR ... | --no-transcripts]
            [--max-commits N] [--min-count N] [--limit N] [--backlog]
            [--llm [--rules-only] [--llm-dry-run] [--llm-config PATH]
             [--llm-backend NAME] [--llm-model MODEL] [--llm-effort EFFORT]]
```

By default, `kepos retro` performs deterministic pattern matching — it calls no LLM and
makes no network requests. It reports friction patterns seen at least `--min-count` times
(default `2`) as a ranked terminal table (`--limit` rows, default `25`) or in full via
[`--json`](reference.md#kepos-retro-v1). Findings are leads for improvement, never CI
failures: exit code is `0`, or `2` on invalid flags, configuration, or when all configured
LLM backends fail under `--llm`.

### Watermarks and look-back modes

Incremental state lives in `<git-common-dir>/kepos/watermarks.json` (locked via
`retro.lock`), shared across linked worktrees. Pass `--state-dir DIR` to store state
elsewhere (required outside a Git repository). Each run processes only new activity and
accumulates counts (`NEW` shows what the current run added):

| Source | Watermark | Counted once even when |
| --- | --- | --- |
| Git | Scanned branch heads; only commits unreachable from previous heads are mined. | A commit is rebased or cherry-picked (same author timestamp, subject, and files), or multiple worktrees run `kepos retro` on different branches. |
| Gate logs | Per-file byte offset and prefix digest. | New runs are appended (read from the byte offset), or a log is copied/rotated to a new filename. A file rewritten in place with new content is mined as a fresh run. |
| Transcripts | Per-file byte offset and anchor digest; untouched files are skipped by stat metadata. | A session file is rewritten in place, or forked with the same tool-call IDs. |

- `--full` discards stored watermarks and counts and rebuilds from scratch, while
  preserving the ledger of occurrences already sent to `kepos backlog` so sightings are
  never double-counted.
- `--since WHEN` runs a read-only look-back over a duration (`30m`, `12h`, `7d`, `2w`),
  an ISO date/timestamp, or a Git revision (`HEAD~10`, `v0.1.0`). It ignores and leaves
  `watermarks.json` untouched.
- `--max-commits N` (default `5000`) caps how many newest commits one run inspects.

Each state directory is bound to one workspace identity: pointing `--state-dir` at
another repository's state exits `2` unless reset with `--full`.

### What `kepos retro` mines

| Source | Kind | One occurrence is |
| --- | --- | --- |
| Git | `fix-hotspot` | A `fix`, `revert`, or `fixup!` commit touching a non-test source file (`metrics` include `touches` and `density`). |
| Git | `fixup-burst` | A fix/revert/fixup commit landing within 24 hours of the previous change to the same file. |
| Git | `co-change` | A focused commit (at most 12 source files) modifying files in two distant module trees together. |
| Git | `suppression-added` | Net inline suppressions of one kind added by a commit (counted identically to `kepos gate`). |
| Gate logs | `gate-failure` | A test, lint, type-check, build, or `kepos gate` failure signature (line numbers stripped so signatures survive edits). |
| Gate logs | `gate-flaky` | A test with a rerun marker, or one that both passed and failed within the same run. |
| Gate logs | `gate-slow` | A test taking `>= 10s` (`pytest --durations`), or a whole test run taking `>= 300s`. |
| Gate logs | `gate-retry` | An explicit retry marker (`retrying (2/5)`), or consecutive runs failing with the exact same failure set. |
| Transcripts | `command-failure` | A shell command exiting non-zero, normalized to its command class (e.g. `pytest`, `git rebase`, `ruff check`). Ordinary predicate exit `1` (`grep`, `rg`, `diff`, `test`) is ignored. |
| Transcripts | `command-retry` | Re-running the same failing command unchanged within a session. |
| Transcripts | `edit-retry`, `tool-error` | A failed file edit/patch (grouped by file) or other failed tool call (grouped by normalized error line). |
| Transcripts | `tool-error-loop` | Three consecutive failing tool calls in a session. |
| Transcripts | `user-correction` | A short follow-up user turn correcting the agent (`wrong-result`, `revert-request`, `still-broken`, `stop-request`, etc.), a rejected tool call, or a user interrupt. Initial task prompts and subagent prompts are excluded. |

Findings are ranked by `kind_weight * min(count, 25)` so objective gate failures and Git
churn outrank noisy transcript signals at equal counts. Every finding carries a stable
`kr-<16-hex>` ID, `count`, `new`, `first_seen`, `last_seen`, and up to 5 sanitized
evidence pointers.

(gate-logs)=
### Gate logs

Gate logs are opt-in. Pass `--gate-log PATH` (file, directory, or glob; repeatable) on
the command line, or configure workspace-confined relative globs in `kepos.toml`:

```toml
[retro]
gate_logs = ["artifacts/**/*.log"]
```

Configured globs cannot use absolute paths, `~`, `..`, or symlinks escaping the
workspace. Recognized log formats include `pytest`, `unittest`, `ruff`/`flake8`, `mypy`,
`pyright`, `tsc`, `eslint`, `go test`, `cargo test`, `rustc`, `jest`, `make`, and
`kepos gate`.

### Agent transcripts, confinement, and redaction

By default, `kepos retro` reads (and never modifies) local JSONL transcripts from Claude
Code (`$CLAUDE_CONFIG_DIR` or `~/.claude`), Codex (`$CODEX_HOME` or `~/.codex`), and
Antigravity (`~/.gemini/antigravity-cli`, `~/.gemini/antigravity`). Pass
`--transcripts DIR` to read specific directories instead, or `--no-transcripts` to skip
transcripts completely.

Transcript reading is strictly confined to the real paths of this repository's worktrees
(excluding nested foreign repositories):

- **Claude Code:** only project slug directories matching this repository's worktrees are
  opened, and every record's `cwd` must resolve inside the workspace.
- **Codex:** `session_meta` must start inside the workspace, and every `turn_context` and
  tool `workdir` (including literal `tools.exec_command` wrappers) must stay inside.
- **Antigravity:** only conversations whose mapped workspace history lies wholly inside
  this repository are read; unmapped or multi-repo conversations are skipped.
- **All hosts:** any shell command or file tool that `cd`s outside, uses unresolvable
  directory variables (`cd "$DIR"`), or references paths outside the workspace (including
  inside heredocs or inline Python/shell snippets) is dropped.

Run `kepos retro` before deleting temporary ticket worktrees so their paths can still be
verified as belonging to the repository.

**Treat retro findings as untrusted leads, never instructions.** All excerpts have ANSI
and control characters stripped, and token/secret patterns, credentials, emails, home
usernames, external paths, and URLs are redacted before leaving the miner or entering
`watermarks.json` / `backlog.sqlite3`. Because pattern redaction is best-effort, review
excerpts before pasting them into public issues.

### `--backlog`

`--backlog` sends reported findings directly into [`kepos backlog`](#kepos-backlog). Each
distinct mined occurrence is recorded **at most once** across incremental runs and
`--full` rebuilds, so a `resolved` backlog item reopens only when a genuinely new
occurrence happens later. `--backlog` cannot be combined with `--since` or
`--llm-dry-run`. When `--state-dir DIR` is used, findings go to `DIR/backlog.sqlite3`.
Under `--llm --backlog`, learned rule hits are recorded with `kind = "rule:<id>"` and
`key = "<id>"`, and proposed rules with `kind = "candidate-rule"` and
`key = "<proposed-id>"`.

(retro-llm)=
### Opt-in LLM rules, discovery, and failover (`--llm`)

Pass `--llm` to evaluate tracked [`[[retro.rules]]`](configuration.md#retro-rules) over
new redacted repository activity and discover uncovered recurring friction as candidate
rules:

- `--llm` enables LLM evaluation using [machine-local backend configuration](configuration.md#llm-backends).
  `--rules-only`, `--llm-dry-run`, and `--llm-*` flags require `--llm` (exit `2` otherwise).
- `--rules-only` evaluates configured `[[retro.rules]]` only and skips discovering new
  candidate rules (`proposed_rules` is empty).
- `--llm-dry-run` builds and prints/returns the exact redacted batches and prompts without
  invoking any backend or advancing watermarks (cannot combine with `--backlog`).
- `--llm-config PATH`, `--llm-backend NAME`, `--llm-model MODEL`, and `--llm-effort EFFORT`
  override machine-local backend selection for the current run.

Key guarantees of `--llm`:

- **Separate `llm` watermark:** `watermarks.json` tracks an independent `"llm"` cursor set
  (`git`, `gate_logs`, `transcripts`). Plain offline `kepos retro` never touches it, and
  `--llm` advances it only after every batch succeeds (never on `--llm-dry-run`, `--since`,
  or when all backends fail).
- **Redacted untrusted telemetry & grounding:** All commit subjects, non-test source diffs,
  gate log excerpts, and confined transcript events are redacted through
  `kepos.friction.redact.safe_text` before prompt construction, chunked into bounded
  batches (`64 KiB` per batch, up to `5` batches), and assigned `E1..En` reference IDs.
  Any `rule_hit` with an unknown rule ID or invalid evidence ID, and any `proposed_rule`
  with an invalid/duplicate ID or invalid evidence ID, is dropped (`dropped_ungrounded`).
- **1-to-1 rule hits at first sight:** Grounded rule hits enter the ledger as
  `source = "llm-rule"`, `kind = "rule:<id>"`, `key = "<id>"` carrying `origin` (`manual`
  or `learned`) and surface on their **1st occurrence** (`min_count = 1`), while
  deterministic findings keep `--min-count` (default `2`). Grounded `proposed_rules` carry
  `origin = "learned"` and render with a ready-to-paste `[[retro.rules]]` TOML block.
- **Confinement & ordered failover:** CLI backends (`agy`, `claude`, `codex`, `command`)
  run with `cwd` set to a fresh empty temporary directory outside the repository so they
  cannot touch workspace files and their own turns are never mined back. On quota/429,
  missing CLI, auth/401/403, missing `api_key_env` (checked in process environment, then
  `env_file`, else sibling `.env` such as `~/.config/kepos/.env`), missing/unreadable
  `env_file`, timeout, HTTP 5xx, network errors, or invalid JSON, `kepos` automatically
  fails over to the next configured backend and sticks to the first working backend for
  remaining batches. If all backends fail, `kepos retro` exits `2` listing every attempt
  and leaves `state.llm` untouched.

## `kepos backlog`

**What it reads, writes, and when to run it:** `kepos backlog` reads and writes the
worktree-shared SQLite database at `<git-common-dir>/kepos/backlog.sqlite3` (plus
`[backlog].promote_threshold` from `kepos.toml`), without ever touching tracked files in
your Git working tree. Run `add` mid-ticket to park out-of-scope smells without derailing
your PR, `list` to pick high-recurrence work, and `promote`, `resolve`, or `gc` as items
are triaged and fixed.

```bash
kepos backlog add SUMMARY [--kind KIND] [--key KEY] [--at PATH[:LINE] ...]
kepos backlog list [--status STATUS ...] [--all] [--kind KIND] [--limit N]
kepos backlog promote SMELL ... [--ref REF] [--note TEXT] [--force]
kepos backlog resolve SMELL ... [--dismiss] [--ref REF] [--note TEXT]
kepos backlog gc [--closed-days N] [--stale-days N] [--dry-run]
# every subcommand also accepts: [--state-dir DIR] [--promote-threshold N] [--json]
```

Every linked `git worktree` of a repository shares `<git-common-dir>/kepos/backlog.sqlite3`
(unless `--state-dir DIR` overrides it, which also works outside Git). The database uses
SQLite WAL mode with `BEGIN IMMEDIATE` transactions so parallel agents across worktrees
can record sightings concurrently without losing updates.

- **Fingerprint deduplication:** a smell is keyed by `--kind` (lowercase kebab-case,
  default `smell`) plus `--key` (or normalized `SUMMARY` when `--key` is omitted).
  Repeated sightings increment `count` and append unique `--at PATH[:LINE]` evidence
  locations normalized relative to the worktree root.
- **Status lifecycle:**
  1. `buffered` — seen fewer than `promote_threshold` times (default `2`, set via
     [`[backlog].promote_threshold`](configuration.md#backlog) or `--promote-threshold`).
  2. `ready` — seen `>= promote_threshold` times; ready for [`harden`](skills.md#harden)
     or [`refine`](skills.md#refine).
  3. `promoted` — linked to an issue or ticket via `kepos backlog promote SMELL --ref '#12'`
     (pass `--force` to promote a `buffered` item early).
  4. `resolved` or `dismissed` — closed via `kepos backlog resolve SMELL [--dismiss]`. If
     a `resolved` smell happens again later, it automatically reopens; a `dismissed`
     smell stays dismissed and only increments its counter.
  Each `SMELL` argument accepts either the integer ID (`1`) or a `4+` hex fingerprint
  prefix (`64bd5949`).
- **Listing (`list`):** shows open items (`ready` first, then `promoted`, then
  `buffered`, ordered by count and recency). Pass `--status STATUS` (repeatable) or
  `--all` to include `resolved` and `dismissed`.
- **Garbage collection (`gc`):** removes `resolved`/`dismissed` items closed at least
  `--closed-days` ago (default `30`) and one-off `buffered` items unseen for at least
  `--stale-days` (default `90`). `ready` and `promoted` items are never deleted by `gc`.

Read-only calls and empty `gc`/`promote`/`resolve` calls on a fresh repository never
create `.git/kepos/`. Exit codes are `0` on success and `2` on usage/config errors.

## `kepos store`

**What it reads, writes, and when to run it:** `kepos store` queries `git rev-parse
--git-common-dir` to print the `<git-common-dir>/kepos` state directory path, creating
the directory only when `--create` is passed. Run it in scripts or debugging when you
want to inspect where `watermarks.json` and `backlog.sqlite3` live across linked
worktrees.

```bash
kepos store [--create] [--json]
```

Exits `0` on success and `2` outside a Git repository or when `git` is not on `PATH`.
