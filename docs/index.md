# kepos

Quality gates, one-way shrinking ratchets, retrospective friction mining, and a shared
smell backlog for repositories where coding agents work.

`kepos` is a zero-runtime-dependency Python 3.11+ package (standard library only) plus
two agent skills (`harden` and `refine`).

## Why `kepos` exists alongside Ruff, mypy, and ESLint

Linters and type checkers (`ruff`, `mypy`, `eslint`, `tsc`, `pytest`) verify style,
types, and behavior — keep running them. `kepos` guards the **agent-specific failure
modes** that slip past traditional checks when agents iterate under pressure:

1. **Inline escape-hatch creep:** adding `# noqa`, `# type: ignore`, `pytest.skip`,
   `pytest.xfail`, `eslint-disable`, or `@ts-ignore` to make a gate green without fixing
   the underlying issue.
2. **Always-loaded context bloat:** stuffing `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and
   `SKILL.md` with prose warnings that consume context tokens on every future task.
3. **Lazy split-file workarounds:** bypassing file ceilings with `parser_part2.py`,
   `helpers2.py`, or `cli2.py` instead of cohesive refactoring, or letting functions and
   classes sprawl.
4. **One-way legacy overrides (`kepos ratchet`):** adopting strict ceilings on an
   existing repository without littering files with ignore comments — legacy files get
   tracked per-item overrides in `kepos.toml` that can shrink over time, never grow.
5. **Unexamined repeat friction:** repeating the same fixup commits, flaky checks, failed
   commands, and user corrections across sessions instead of mining them offline into
   structural fixes.

## Two separate loops

`kepos` is organized around two distinct workflows — a committed **Quality Gate** for CI
and a local **Retrospective & Backlog** loop for continuous improvement:

| Loop | Pieces | Reads | Writes | Committed vs. local | When to run |
| --- | --- | --- | --- | --- | --- |
| **1. Quality Gate** | [`kepos gate`](cli.md#kepos-gate), [`kepos ratchet`](cli.md#kepos-ratchet) | Current workspace tree + `kepos.toml` (never reads `.git`) | `[ratchets]` in `kepos.toml`, or `kepos.ratchets/` [records](configuration.md#ratchet-records) (only when `kepos ratchet` runs) | **Committed** in `kepos.toml` or `pyproject.toml` | Every PR and CI run (`gate`); after refactors (`ratchet --tighten`) |
| **2. Retrospective & Backlog** | [`kepos retro`](cli.md#kepos-retro), [`kepos backlog`](cli.md#kepos-backlog), [`harden`](skills.md#harden), [`refine`](skills.md#refine) | Past Git commits, opted-in gate logs, workspace-confined agent transcripts | `watermarks.json` and `backlog.sqlite3` under `<git-common-dir>/kepos/` | **Local only** (untracked, shared across linked worktrees) | After a batch of work (`retro --backlog`), mid-ticket (`backlog add`), or when running `harden` / `refine` |

- **Loop 1 (`kepos gate`)** is a fast, `.git`-independent pass/fail check (`0` clean,
  `1` violation).
- **Loop 2 (`kepos retro`)** is **not** a code linter: it performs deterministic, offline
  pattern matching over past history without calling a model or the network, and it always
  exits `0` so it never blocks CI.

New to `kepos`? Start with the [Quickstart](quickstart.md).

```{toctree}
:maxdepth: 2
:hidden:

quickstart
cli
configuration
ratchet-records
skills
reference
changelog
```
