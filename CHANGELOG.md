# Changelog

All notable changes to `kepos` are documented in this file.

## Unreleased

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

## 0.1.0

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
