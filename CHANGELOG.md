# Changelog

All notable changes to `kepos` are documented in this file.

## 0.4.0 — 2026-12-29

- Resolved symlinked `--config` paths before deriving the default workspace root, policy
  kind (`kepos.toml` vs. `pyproject.toml`), and sibling `<stem>.ratchets/` records
  directory across `kepos gate`, `kepos ratchet`, and `kepos retro`, updating the target
  policy file without replacing the symlink and rejecting broken, looping, or non-file
  `--config` targets with exit `2` (`#41`).
- Added an opt-in records layout for ratchets, so concurrent branches that tighten or raise
  ceilings merge with plain `git merge` and no merge driver (`#39`):
  - `kepos ratchet --migrate` tightens any existing slack and adds `layout = "records"` to
    `[ratchets]`, preserving audit entries (a one-line change when already tight).
    Repositories that do not migrate behave as before.
  - `--tighten` and `--allow-increase` then write one immutable, content-named file per run
    to `kepos.ratchets/`. `kepos gate` derives overrides from the inline baseline plus
    recorded deltas (carrying tightenings across closed-and-reopened epochs) and exits `1`
    while any override has slack above its current measurement so branch points stay tight.
  - Edited, renamed (including dotfiles), symlinked, or malformed records, unexpected
    files, non-directory or symlinked `kepos.ratchets` paths (dangling or valid), raising
    records without a reason, and records without the `layout` line exit `2`.
  - `kepos-ratchet-v1` gained `layout` and `record`; records use the new
    `kepos-ratchet-record-v1` file format.
  - Added a [technical report](https://github.com/xu-hao/kepos/blob/main/docs/ratchet-records.md) with the ceiling rule and its limits.

## 0.3.1 — 2026-12-21

- Built the sdist and wheel with `flit_core` to normalize file modes regardless of
  the build umask (`#33`). The release check requires `0644` for regular files and
  `0755` for executables, directory entries, and symlinks. It checks file modes and symlink
  targets against the Git index and rejects untracked content in the sdist and wheel
  package. The sdist omits `MANIFEST.in`, `setup.cfg`, and the egg-info directory,
  and the wheel omits `top_level.txt`.

## 0.3.0 — 2026-12-15

- Opt-in LLM learned-rule evaluation, uncovered-friction rule discovery, and ordered
  multi-backend failover for `kepos retro --llm` (`#29`):
  - Added tracked `[[retro.rules]]` (and `[[tool.kepos.retro.rules]]` in `pyproject.toml`)
    with strict validation (`id`, `description`, `sources`, `weight`, `origin`), preserved
    verbatim by `kepos ratchet`, while rejecting any backend commands, URLs, or credentials
    in tracked policy.
  - Added machine-local backend configuration (`--llm-config`, `KEPOS_LLM_CONFIG`,
    `$XDG_CONFIG_HOME/kepos/config.toml`, `~/.config/kepos/config.toml`), `[retro.llm]`
    shorthand and `[[retro.llm.backends]]` failover chains, env/CLI overrides, optional
    `env_file` / `KEPOS_LLM_ENV_FILE` and sibling `.env` (`~/.config/kepos/.env`) lookup
    for `api_key_env`, literal secret rejection, and 5 zero-dependency adapters (`agy`,
    `claude`, `codex`, `openai-compat` via `urllib.request`, and `command` speaking
    `kepos-llm-request-v1`) confined to empty temporary working directories with
    sticky-winner failover across quota/auth/missing-CLI/missing-env-file/timeout/5xx/network/invalid-JSON errors.
  - Added a separate additive `"llm"` cursor section in `watermarks.json`, redacted
    untrusted-telemetry batching (`E1..En`), mandatory evidence grounding
    (`dropped_ungrounded`), 1st-occurrence surfacing for `llm-rule` (`kind = "rule:<id>"`,
    `key = "<id>"`, `origin`), `proposed_rules` (`origin = "learned"`) with ready-to-paste
    TOML snippets, `--rules-only`, `--llm-dry-run`, additive `kepos-retro-v1` fields, and
    once-only `--llm --backlog` recording for `rule:<id>` and `candidate-rule`.
- **Breaking (Agile terminology clean break):**
  - Renamed CLI subcommands `kepos check` → `kepos gate`, `kepos scan` → `kepos retro`
    (flag `--enqueue` → `--backlog`), and `kepos queue` → `kepos backlog`; kept
    `kepos ratchet` and `kepos store` (`#27`).
  - Renamed policy sections `[queue]` → `[backlog]` (`promote_threshold`) and `[scan]` →
    `[retro]` (`gate_logs`) (`#27`).
  - Renamed versioned JSON and state formats `kepos-check-v1` → `kepos-gate-v1`,
    `kepos-scan-v1` → `kepos-retro-v1` (finding ID prefix `ks-` → `kr-`, JSON field
    `enqueued` → `backlog`), `kepos-scan-state-v1` → `kepos-retro-state-v1`, and
    `kepos-queue-v1` → `kepos-backlog-v1`, plus local state store filenames
    `queue.sqlite3` → `backlog.sqlite3` and `scan.lock` → `retro.lock` (`#27`).
  - Renamed the `prune` plugin skill (`skills/prune/SKILL.md`) to `refine`
    (`skills/refine/SKILL.md`) across all host manifests and `AGENTS.snippet.md` (`#27`).
- Rewrote `README.md` and `docs/` for newcomers: upfront positioning alongside
  Ruff/mypy/ESLint, a side-by-side Quality Gate vs. Retrospective & Backlog comparison, a
  Day 1 → Day 10 → Day 30 `kepos ratchet` walkthrough, realistic `kepos retro` sample
  output, and plain-English openers for every CLI command (`#27`).

## 0.2.0 — 2026-12-08

- `[context].ignore_managed_blocks` (default `true`) excludes well-formed, non-nested
  `<!-- <name>:begin -->` … `<!-- <name>:end -->` blocks (outside fenced code blocks) and
  at most one adjacent blank separator line from `context-lines` and `context-bytes`,
  while keeping unclosed, orphan, mismatched, nested, and inline markers counted (`#20`).

## 0.1.0 — 2026-12-01

- `skills/prune/SKILL.md`: the subtraction and compaction skill. It audits bloated
  instructions and docs, compatibility shims, dead code, and tautological or mock-only
  tests, requires proof for each removal, routes enforceable prose through `harden`,
  and ratchets the smaller footprint in (`#5`).
- Plugin manifests and marketplace catalogs for Codex, Claude Code, Antigravity, and
  Gemini CLI, plus a trigger-only `AGENTS.snippet.md` to add to project instructions
  (`#5`).
- Sphinx + MyST documentation configured for Read the Docs; the README is now an
  overview that links to it, and installs from the repository (`#5`).
- `scripts/check` also runs `ruff`, `mypy`, `scripts/check-plugins.py` (manifest
  consistency plus native host validation from temporary home directories), and a
  warning-free Sphinx build (`#5`).
- `kepos scan` no longer attributes an Antigravity command to the repository when a
  `file://` working directory let a relative path or `cd` leave it; a `file://` URI
  with a host part drops the call (`#10`).
- `kepos scan` incrementally mines recurring friction without calling a model: Git
  fix/revert/fixup hotspots, fixup bursts, coupling between distant modules, and added
  inline suppressions; failing, flaky, slow, and retried checks in opted-in gate logs
  (`--gate-log`, `[scan].gate_logs`); and failed or retried commands, edit retries,
  tool-error loops, and user corrections in Claude Code, Codex, and Antigravity
  transcripts. Findings have stable fingerprints, recurrence counts, and evidence
  pointers, as a table or `--json` (`kepos-scan-v1`) (`#3`).
- Watermarks and cumulative counts in `<git-common-dir>/kepos/watermarks.json` (or
  `--state-dir`) make later scans process only new commits, log bytes, and transcript
  records; `--full` rebuilds and `--since` is a read-only look-back (`#3`).
- Transcript reading is confined to the repository's worktrees by real path, drops
  tool calls that reach outside them, and strips control sequences and redacts
  credential-shaped text in excerpts (`#3`).
- `kepos scan --enqueue` records each new occurrence of a reported finding in
  `kepos queue` exactly once (`#3`).
- `kepos queue add|list|promote|resolve|gc` buffers out-of-scope smells in a SQLite
  queue at `<git-common-dir>/kepos/queue.sqlite3` (or `--state-dir`) shared by every
  linked worktree, with WAL and `BEGIN IMMEDIATE` writes for concurrent workers,
  fingerprint deduplication that counts recurrences and appends evidence locations, a
  `buffered` → `ready` → `promoted`/`resolved`/`dismissed` lifecycle, and `--json`
  (`kepos-queue-v1`) on every subcommand (`#4`).
- `[queue].promote_threshold` (default `2`) sets how many sightings make a smell
  `ready`; `kepos ratchet --init` now writes it into a generated `kepos.toml` (`#4`).
- `skills/harden/SKILL.md`: the subtract-first structural elevation skill (delete or
  make unrepresentable, then deterministic check, then behavioral test, prose only for
  judgment) that deletes superseded `AGENTS.md` prose in the same change (`#4`).

- Initial zero-runtime-dependency Python 3.11+ package with the `kepos` console script
  and `python -m kepos` (`#2`).
- `kepos check` evaluates the workspace tree against `kepos.toml` (or `[tool.kepos]` in
  `pyproject.toml`) without Git, with exit codes `0`/`1`/`2` and `--json`
  (`kepos-check-v1`) (`#2`).
- Always-loaded context budgets for `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md`,
  and configured index docs (`#2`).
- Structural ceilings: per-file line/byte caps, Python function length, branch
  complexity, module/class symbol fan-out, and shallow split-name detection
  (`*_part2.*`, `*_utils2.*`, `*_helpers2.*`, numbered siblings) (`#2`).
- Inline suppression ratchets for `noqa`, `type: ignore`, `eslint-disable`,
  `@ts-ignore`, pytest/unittest skips, and xfails (`#2`).
- `kepos ratchet --init`, `--tighten`, and `--allow-increase --reason` maintain a tracked
  `[ratchets]` baseline that only shrinks unless an audited increase is requested
  (`kepos-ratchet-v1`) (`#2`).
- `kepos store` and `resolve_kepos_store` resolve the local state store at
  `<git-common-dir>/kepos/` for stateful subcommands (`#2`).
