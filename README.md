# kepos

Quality gates, one-way shrinking ratchets, retrospective friction mining, and a shared
smell backlog for repositories where coding agents work.

`kepos` (`0.4.0`) is a zero-dependency Python 3.11+ CLI (standard library only) paired
with two agent skills (`harden` and `refine`).

## Why `kepos` exists alongside Ruff, mypy, and ESLint

Keep your existing linters, type checkers, and test runners — they check syntax, style,
types, and runtime behavior. `kepos` sits beside them to catch the **agent-specific
shortcuts and drift** that ordinary linters do not guard:

- **Inline suppression creep:** agents silencing failures with `# noqa`, `# type: ignore`,
  `pytest.skip`, `pytest.xfail`, `eslint-disable`, or `@ts-ignore` instead of fixing root
  causes.
- **Always-loaded prompt bloat:** `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `SKILL.md`
  accumulating long prose rules that tax every future agent turn.
- **Lazy split workarounds:** dodging file-size ceilings by creating `cli_part2.py`,
  `helpers2.py`, or `utils_2.py` instead of extracting cohesive modules, or letting
  functions and classes grow unchecked.
- **Legacy adoption without inline ignores:** `kepos ratchet` records existing oversized
  files or legacy suppressions once in `kepos.toml` as **one-way (shrinking) overrides** —
  legacy debt can shrink over time, never grow.
- **Repeated cross-session fumbles:** `kepos retro` mines past Git commits, CI/test logs,
  and workspace-confined agent transcripts offline so recurring pain turns into backlog
  items and permanent fixes.

## Two separate loops

`kepos` separates pass/fail CI enforcement from offline learning so retrospective mining
never blocks a build or dirties your working tree:

| Loop | Commands & skills | What it reads | What it writes | Tracked vs. local | When to run |
| --- | --- | --- | --- | --- | --- |
| **1. Quality Gate** | `kepos gate`, `kepos ratchet` | Current workspace files + `kepos.toml` (never reads `.git`) | `[ratchets]` in `kepos.toml` or `kepos.ratchets/` (only via `kepos ratchet`) | **Committed** in Git | Every local check & CI run (`gate`); after cleanups (`ratchet --tighten`) |
| **2. Retrospective & Backlog** | `kepos retro`, `kepos backlog`, `harden`, `refine` | Past Git history, opted-in gate logs, workspace-confined agent transcripts | `.git/kepos/watermarks.json` and `.git/kepos/backlog.sqlite3` | **Local only** (untracked, shared across worktrees) | Periodically / after sprints (`retro --backlog`), mid-ticket (`backlog add`), and during `harden` / `refine` |

- **`kepos gate`** is a deterministic pass/fail gate (`0` clean, `1` violation, `2`
  usage/config error).
- **`kepos retro`** is **not** a code linter: by default it calls no LLM and no network
  service, mines historical patterns deterministically, and exits `0` (or `2` on invalid
  flags/config). Pass `--llm` to opt into evaluating tracked `[[retro.rules]]` and
  discovering candidate rules with multi-backend failover (`agy`, `claude`, `codex`,
  `openai-compat`, `command`).
- **[`harden`](https://github.com/xu-hao/kepos/blob/main/skills/harden/SKILL.md)** turns
  a recurring mistake or `ready` backlog smell into a type, schema, gate check, or test
  and deletes the `AGENTS.md` prose it replaces.
- **[`refine`](https://github.com/xu-hao/kepos/blob/main/skills/refine/SKILL.md)** removes
  bloated instructions, dead code, stale shims, and hollow mock-only tests with proof,
  then locks the smaller footprint in with `kepos ratchet --tighten`.

## Install

Install the CLI from PyPI (Python 3.11+):

```bash
uv tool install kepos
# or: pipx install kepos
# or: pip install kepos
kepos --version  # kepos 0.4.0
```

Install the plugin so your coding agent gets the `harden` and `refine` skills:

```bash
# Claude Code
claude plugin marketplace add xu-hao/kepos && claude plugin install kepos@kepos
# Codex
codex plugin marketplace add xu-hao/kepos && codex plugin add kepos@kepos
# Antigravity
agy plugin install https://github.com/xu-hao/kepos
# Gemini CLI
gemini extensions install https://github.com/xu-hao/kepos
```

Paste [`AGENTS.snippet.md`](https://github.com/xu-hao/kepos/blob/main/AGENTS.snippet.md)
into your project's `AGENTS.md` (or `CLAUDE.md` / `GEMINI.md`) so agents know when to
invoke `harden` and `refine`.

## Quick start

```bash
# Loop 1: Quality Gate
kepos gate                # check context budgets, structure ceilings, split names, suppressions
kepos ratchet --init      # baseline existing legacy excess once so it can only shrink
kepos ratchet --tighten   # lower or remove baseline overrides after a cleanup
kepos ratchet --migrate   # optional: one file per change, so concurrent branches merge cleanly

# Loop 2: Retrospective & Backlog
kepos retro               # rank recurring friction across commits, gate logs, and transcripts
kepos retro --backlog     # send recurring findings into the shared worktree backlog
kepos retro --llm         # opt-in: evaluate [[retro.rules]] + discover candidate rules
kepos backlog add "duplicated JSON envelope" --kind duplicate-helper --at src/app/cli.py:63
kepos backlog list        # view open smells, ready-to-fix items first
```

Every command supports `--help` and emits a versioned `--json` envelope.

## Documentation

Full documentation lives in [`docs/`](https://github.com/xu-hao/kepos/tree/main/docs)
(built with Sphinx and MyST):

- [Quickstart](https://github.com/xu-hao/kepos/blob/main/docs/quickstart.md) — adopting
  the gate, a Day 1 → Day 10 → Day 30 `kepos ratchet` walkthrough, and sample
  `kepos retro` output
- [Command reference](https://github.com/xu-hao/kepos/blob/main/docs/cli.md) — plain-English
  guides and flags for `gate`, `ratchet`, `retro`, `backlog`, and `store`
- [Configuration](https://github.com/xu-hao/kepos/blob/main/docs/configuration.md) —
  `kepos.toml` / `[tool.kepos]` defaults, `[ratchets]` tables, and conflict-free records
- [How ratchet records merge](https://github.com/xu-hao/kepos/blob/main/docs/ratchet-records.md) —
  the ceiling rule behind the records layout, worked scenarios, and limits
- [Skills and plugins](https://github.com/xu-hao/kepos/blob/main/docs/skills.md) — how
  `harden` and `refine` close the loop
- [Rules, exit codes, state, and JSON formats](https://github.com/xu-hao/kepos/blob/main/docs/reference.md)
- [Changelog](https://github.com/xu-hao/kepos/blob/main/CHANGELOG.md)

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
bash scripts/check
```

`scripts/check` runs `ruff`, `mypy`, `pytest`, `kepos gate` on this repository,
`scripts/check-plugins.py` (including isolated native host validation for installed agent
CLIs), a warning-free Sphinx HTML build, `python -m build`, and `scripts/verify-wheel.py`.

The build uses `flit_core` to set archive file modes regardless of the build umask.
Run the release check from the Git checkout used to build the archives. It compares
file modes and symlink targets with the Git index, requires `0755` on directory entries,
and rejects untracked content in the sdist and wheel package.
