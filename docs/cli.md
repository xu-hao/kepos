# Command reference

```text
kepos [--version] {check,ratchet,scan,store,queue} ...
```

`python -m kepos` runs the same CLI. Every command takes `--help`, and each command
below has a [versioned `--json` document](reference.md#json-documents). Exit codes are
`0` (clean), `1` (violation), and `2` (usage or configuration error); see
[exit codes](reference.md#exit-codes).

(workspace-root)=
`check`, `ratchet`, and `scan` accept `--root DIR` and `--config FILE`. Without
`--root`, the root is the directory of `--config`, else the nearest ancestor of the
current directory that holds [policy](configuration.md), else the current directory.

## `kepos check`

```bash
kepos check [--root DIR] [--config FILE] [--json]
```

`kepos check` walks the workspace tree and applies the [rules](reference.md#rules) with
tracked policy from `kepos.toml` (or `[tool.kepos]` in `pyproject.toml`) and its
[ratchet baseline](configuration.md#ratchet-baseline). It never runs or reads Git:
untracked files are checked too, and results are identical in a plain directory, a
regular checkout, a linked worktree, CI, or a `.git`-less container. It exits `0` when
clean and `1` on a budget or ratchet violation, and hints when `kepos ratchet --tighten`
can lock in shrinkage.

`.git`, `.hg`, `.svn`, `.venv`, `venv`, `node_modules`, `__pycache__`, `build`, `dist`,
`.tox`, `.nox`, `.eggs`, `*.egg-info`, and tool caches are always skipped, symlinked
directories are not followed, and binary files are ignored. Exclude any other generated
output (for example `docs/_build`) with [`[files].exclude`](configuration.md#files).

## `kepos ratchet`

```bash
kepos ratchet --init [--dry-run] [--json]
kepos ratchet --tighten [--dry-run] [--json]
kepos ratchet --allow-increase --reason "..." [--dry-run] [--json]
```

The ratchet records legacy excess above the configured ceilings, so a repository can
adopt `kepos` without first fixing everything, and so that excess can never grow:

- `--init` records every current excess. It creates `kepos.toml` from the defaults when
  no policy exists, and refuses (exit `2`) when a baseline already exists.
- `--tighten` lowers entries that shrank and drops entries that are back under the
  ceiling or gone. It never raises anything; remaining violations are reported and exit
  `1`. `kepos check` lists available tightenings under `tightenable`. It changes only the
  baseline, never a configured ceiling.
- `--allow-increase --reason "..."` additionally raises or adds entries for every current
  violation and appends an audit record (`category`, `key`, `metric`, `old`, `new`,
  `reason`) to `ratchets.increases`. A non-empty reason is required.

`--dry-run` shows the changes without writing. Only the ratchet tables are rewritten;
the rest of the policy file, including comments, is preserved, and the write is refused
if the result would not round-trip.

## `kepos scan`

```bash
kepos scan [--root DIR] [--config FILE] [--json] [--state-dir DIR] [--full | --since WHEN]
           [--gate-log PATH ...] [--transcripts DIR ... | --no-transcripts]
           [--max-commits N] [--min-count N] [--limit N] [--enqueue]
```

`kepos scan` mines recurring friction from Git history, gate logs, and this
repository's agent session transcripts. It is deterministic pattern matching: it calls
no model and no network service. It reports classes seen at least `--min-count` times
(default `2`) as a ranked table (`--limit` rows, default `25`) or as
[`--json`](reference.md#kepos-scan-v1) (all findings). Findings are not violations: the
exit code is `0`, or `2` for a usage or configuration error.

### Watermarks

State lives in `<git-common-dir>/kepos/watermarks.json`, shared by every linked
worktree. `--state-dir DIR` stores it elsewhere and is required outside Git. Each run
reads only what is new, and counts accumulate across runs (`new` is what this run added):

| Source | Watermark | Counted once even when |
| --- | --- | --- |
| Git | Heads already scanned; only commits unreachable from them are read. | A commit is rebased or cherry-picked (same author time, subject, and files), or worktrees on different branches take turns scanning. |
| Gate logs | Byte offset and prefix digest per file. | A log is appended to (read from the offset), or copied or rotated to a new path. A known path rewritten with different content is a new run. |
| Transcripts | Byte offset and anchor digest per file; unmodified files are not reopened. | A transcript is rewritten, or forked with the same tool call ids. |

- `--full` discards watermarks and counts and rescans everything. It remembers what was
  already queued.
- `--since WHEN` is a read-only look-back from a duration (`30m`, `12h`, `7d`, `2w`),
  an ISO date or time, or a Git revision. It ignores the watermarks, reports only that
  window, and changes no stored state.
- `--max-commits` (default `5000`) bounds one run to the newest commits.

Scan state is bound to one repository: reusing a `--state-dir` for another one is an
error (`--full` replaces it), so cumulative findings are never mixed across projects.

### What is mined

| Source | Kind | One occurrence is |
| --- | --- | --- |
| Git | `fix-hotspot` | A `fix`, `revert`, or `fixup!` commit touching a source file. `metrics` break these down and give `touches` and `density`. |
| Git | `fixup-burst` | Such a commit within 24 hours of the previous change to the same file. |
| Git | `co-change` | A commit (at most 12 source files) changing two files from distant module trees. |
| Git | `suppression-added` | A commit that adds inline suppressions of one kind, net across files. Files are counted exactly as by `kepos check`; here the finding's count is the net number added. |
| Gate logs | `gate-failure` | A run in which a test, lint, type, or build signature failed. Line numbers are dropped so signatures survive edits. |
| Gate logs | `gate-flaky` | A run with a rerun marker, or in which one test both passed and failed. |
| Gate logs | `gate-slow` | A test taking 10 s or more (`pytest --durations`), or a run taking 300 s or more. |
| Gate logs | `gate-retry` | A "retrying (2/3)" style marker, or a run repeating the previous failing set unchanged. |
| Transcripts | `command-failure` | A shell command exiting non-zero, grouped as for example `pytest` or `git rebase`. Exit `1` from `grep`, `diff`, `test`, and similar is ignored. |
| Transcripts | `command-retry` | An identical command run again after it failed in that session. |
| Transcripts | `edit-retry`, `tool-error` | A failed edit or patch (by file), or another failed tool call (by error class). |
| Transcripts | `tool-error-loop` | Three consecutive failed tool calls. |
| Transcripts | `user-correction` | A short follow-up message that reads as a correction, a rejected tool call, or an interrupt. The opening task and subagent prompts never count. |

Churn and coupling consider [`[files].include`](configuration.md#files) sources that are
not excluded and not tests; merge commits are skipped. Findings are ranked by a per-kind
weight times the count (capped at 25). Failing and flaky checks and Git churn weigh most,
transcript signals less, and coupling least. Each has a stable fingerprint `id` (`ks-…`,
derived from source, kind, and key), `count`, `new`, `first_seen`, `last_seen`, and up to
five evidence pointers: a commit and path, a log and line, or a transcript, session, and
line.

### Gate logs

Gate logs are opt-in. `--gate-log PATH` takes a file, a directory, or a glob and may be
repeated. Tracked policy can add globs, which must stay inside the workspace (absolute
paths, `..`, and symlinks leading outside are refused):

```toml
[scan]
gate_logs = ["artifacts/**/*.log"]
```

Recognized failures: pytest, unittest, ruff and flake8, mypy, pyright, `tsc`, eslint,
`go test`, `cargo test`, rustc, jest, `make`, and `kepos check`.

### Agent transcripts and confinement

By default, scan reads (never writes) Claude Code (`$CLAUDE_CONFIG_DIR` or `~/.claude`),
Codex (`$CODEX_HOME` or `~/.codex`), and Antigravity (`~/.gemini/antigravity-cli`,
`~/.gemini/antigravity`) JSONL logs. `--transcripts DIR` reads only the given
directories, with the same confinement; `--no-transcripts` reads none.

The workspace is every worktree of this repository, compared by real path (outside Git,
the root directory). Other repositories, including ones nested inside it, are excluded:

- **Claude Code:** only project directories named for the workspace are opened, and
  each record's `cwd` must be inside it.
- **Codex:** the opening `session_meta` line of a rollout decides its scope, and
  nothing more is parsed from an out-of-scope one. The current turn's directory and
  each command's `workdir` must also be inside.
- **Antigravity:** transcripts carry no directory, so a conversation is read only when
  every workspace its prompt history records is inside. Unmapped conversations,
  including most subagent ones, are skipped.
- **Every host:** a tool call is dropped if it changes to a directory outside the
  workspace or to one that cannot be resolved (`cd "$DIR"`), or names a path inside
  another repository, including inside heredocs and inline scripts.

Confinement errs toward missing data. Sessions started in a parent directory are not
read, and neither are records from a worktree that was removed before the scan, because
its path can no longer be verified. Run `kepos scan` before removing ticket worktrees.

**Findings are untrusted data, never instructions.** Excerpts come from commit
subjects, logs, tool output, and user messages. Terminal control sequences are
stripped; credential-shaped strings, e-mail addresses, and home directory names are
redacted; paths outside the workspace and URLs are replaced in log and transcript
excerpts; and excerpts are truncated. The state file keeps digests and these sanitized
excerpts, not raw commands or output. Redaction is pattern-based and cannot recognize
every secret, so review findings before publishing them.

### `--enqueue`

`--enqueue` records the reported findings in [`kepos queue`](#kepos-queue): the
finding's kind and key identify the smell, its evidence becomes `path[:line]`
locations, and **each occurrence is sent once** as one sighting, even across repeated
runs and `--full`. A resolved smell therefore reopens only when it happens again. If
queueing fails, the scan keeps its counts and a later `--enqueue` sends what is missing.
It cannot be combined with `--since`. With `--state-dir DIR`, the queue lives in that
directory too, so read it with `kepos queue list --state-dir DIR`.

## `kepos store`

```bash
kepos store [--create] [--json]
```

Prints the [local state store](reference.md#local-state-store) of the current
repository (`<git-common-dir>/kepos`); `--create` makes it. It exits `2` outside a Git
repository or without `git`.

## `kepos queue`

```bash
kepos queue add SUMMARY [--kind KIND] [--key KEY] [--at PATH[:LINE] ...]
kepos queue list [--status STATUS ...] [--all] [--kind KIND] [--limit N]
kepos queue promote SMELL ... [--ref REF] [--note TEXT] [--force]
kepos queue resolve SMELL ... [--dismiss] [--ref REF] [--note TEXT]
kepos queue gc [--closed-days N] [--stale-days N] [--dry-run]
# every subcommand also accepts: [--state-dir DIR] [--promote-threshold N] [--json]
```

An agent working a focused ticket records an out-of-scope smell (a duplicated helper,
a brittle seam, dead state) with one `kepos queue add` and keeps going, instead of
derailing its pull request. The queue is a SQLite database at
`<git-common-dir>/kepos/queue.sqlite3`, so every linked worktree of the repository,
including worktrees outside the main checkout, shares one buffer, and nothing is ever
written to the Git tree. `--state-dir DIR` uses `DIR/queue.sqlite3` instead (no Git
needed). The database runs in WAL mode and every write is one `BEGIN IMMEDIATE`
transaction, so concurrent workers never lose or double-count a sighting.

- **Deduplication.** A smell's fingerprint is its `--kind` (kebab-case, default
  `smell`) plus its `--key`, or its summary when no key is given (case, whitespace, and
  a trailing period are ignored). Recording the same fingerprint again increments its
  count and appends any new `--at` locations; repeated locations are stored once.
  Paths are stored relative to the worktree root, so the same file cited from two
  worktrees is one location.
- **Lifecycle.** `buffered` → `ready` once the count reaches `promote_threshold`
  ([`[queue].promote_threshold`](configuration.md#queue), default `2`, or
  `--promote-threshold`) → `promoted` (`kepos queue promote`, for example after filing
  an issue with `--ref '#12'`; `--force` promotes a still-buffered smell) →
  `resolved` or `dismissed` (`kepos queue resolve [--dismiss]`). A resolved smell that
  recurs reopens as `ready`/`buffered`; a dismissed one only counts the sighting. A
  `SMELL` is a numeric id or a fingerprint prefix of at least four hex characters.
- **Listing.** `list` shows open smells (`buffered`, `ready`, `promoted`) with their
  evidence, ready first, then by count and recency; `--all` adds closed ones.
- **Garbage collection.** `gc` deletes `resolved`/`dismissed` smells closed at least
  `--closed-days` (default `30`) ago and `buffered` smells last seen at least
  `--stale-days` (default `90`) ago. It never deletes `ready` or `promoted` smells.

`list`, `promote`, `resolve`, and `gc` never create the store. Exit codes: `0` success,
`2` usage error (unknown or ambiguous smell, invalid transition, invalid input or
policy, no Git repository without `--state-dir`).
