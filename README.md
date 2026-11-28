# kepos

Codebase self-examination, Rule-to-Enforcer elevation, size ratchets, and buffered
gardening for coding agents.

`kepos` 0.1.0 ships the deterministic policy gate: always-loaded context budgets,
anti-gaming structural ceilings, and inline escape-hatch ratchets, with a tracked
baseline that lets legacy excess shrink but never grow. It is a zero-dependency
Python 3.11+ package (standard library only).

## Install

```bash
pip install kepos          # or: uv tool install kepos / pipx install kepos
kepos --version            # kepos 0.1.0
python -m kepos --version  # same CLI as a module
```

## `kepos check`

```bash
kepos check [--root DIR] [--config FILE] [--json]
```

`kepos check` walks the workspace tree and reads tracked policy from `kepos.toml`
(or `[tool.kepos]` in `pyproject.toml`; `kepos.toml` wins when both exist). It never
runs or reads Git: untracked files are checked too, and results are identical in a
plain directory, a regular checkout, a linked worktree, CI, or a `.git`-less container.

Without `--root`, the root is the nearest ancestor of the current directory holding
policy (falling back to the current directory with built-in defaults). `.git`, `.hg`,
`.svn`, `.venv`, `venv`, `node_modules`, `__pycache__`, `build`, `dist`, `.tox`,
`.nox`, `.eggs`, `*.egg-info`, and tool caches are always skipped; binary files are ignored.

Exit codes: `0` clean, `1` budget/ratchet violation, `2` usage or configuration error.
`--json` emits a `kepos-check-v1` document:

```json
{
  "format": "kepos-check-v1", "version": "0.1.0", "root": "/repo", "config": "/repo/kepos.toml",
  "ok": false, "exit_code": 1,
  "summary": {"files_scanned": 12, "context_files": 1, "violations": 1, "baselined": 2, "tightenable": 0},
  "violations": [{"rule": "function-lines", "category": "functions", "path": "src/app.py",
                  "symbol": "Job.run", "line": 40, "metric": "lines", "value": 120,
                  "ceiling": 80, "baseline": null, "limit": 80}],
  "baselined": [], "tightenable": [], "notes": []
}
```

Configuration errors with `--json` print `{"format": "kepos-check-v1", "ok": false, "exit_code": 2, "error": "..."}`.

### Rules

| Rule | Measures |
| --- | --- |
| `context-lines`, `context-bytes` | Always-loaded context files (`[context].files`: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md` at any depth, plus any index docs you add). Symlinks such as `CLAUDE.md -> AGENTS.md` are counted once. |
| `file-lines`, `file-bytes` | Every source file matched by `[files].include` (Python, JS/TS, Go, Rust, Java, Kotlin, Ruby, PHP, C/C++, C#, Swift, Scala, shell, Lua by default). |
| `function-lines` | Python function/method length from the `def` line to its last line (`ast`). Nested functions are measured separately as `outer.inner`. |
| `function-branches` | Python branch complexity: each `if`/`elif`, `for`, `while`, `try`, `match`, and conditional expression counts 1; each extra `and`/`or` operand and each comprehension `if` counts 1. Nested functions and classes are excluded. |
| `module-symbols` | Exported top-level symbols: the length of a literal `__all__`, otherwise the public (non-`_`) functions, classes, and assigned names. |
| `class-symbols` | Methods, nested classes, and attributes defined in a class body (dunders excluded). |
| `split-name` | Shallow split names such as `*_part2.*`, `*_utils2.*`, `*_helpers2.*`, `*_misc2.*`, and numbered siblings like `cli2.py` beside `cli.py`. |
| `suppression-<kind>` | Inline escape hatches per file: `noqa`, `type-ignore`, `eslint-disable`, `ts-ignore`, `pytest-skip` (`pytest.mark.skip`/`skipif`, `pytest.skip()`, `unittest.skip*`), `pytest-xfail` (`pytest.mark.xfail`, `pytest.xfail()`, `unittest.expectedFailure`). In Python only real comments and real attribute uses count, never string literals. |

### Policy (`kepos.toml`)

All sections and keys are optional; unknown sections or keys are configuration errors.
Any ceiling may be `false` to disable it.

```toml
[context]
files = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "SKILL.md"]  # add e.g. "docs/index.md"
max_lines = 200
max_bytes = 16384

[files]
include = ["*.py", "*.ts", "..."]  # globs; a pattern without "/" matches the basename at any depth
exclude = []                       # globs for files or directories, e.g. ["vendor", "gen_*.py"]
max_lines = 600
max_bytes = 32768

[python]
max_function_lines = 80
max_branches = 15
max_module_symbols = 40
max_class_symbols = 30

[split_names]
enabled = true
allow = []          # globs for intentional numbered names

[suppressions]
kinds = ["noqa", "type-ignore", "eslint-disable", "ts-ignore", "pytest-skip", "pytest-xfail"]
max_per_file = 0    # per kind, per file, before any baseline
```

In `pyproject.toml`, use the same tables under `[tool.kepos.*]`.

## `kepos ratchet`

```bash
kepos ratchet --init [--dry-run] [--json]
kepos ratchet --tighten [--dry-run] [--json]
kepos ratchet --allow-increase --reason "..." [--dry-run] [--json]
```

The `[ratchets]` table (`[tool.kepos.ratchets]` in `pyproject.toml`) records legacy
excess above the configured ceilings so a repository can adopt `kepos` without first
fixing everything — and so that excess can never grow:

```toml
[ratchets]
split_names = ["src/legacy_part2.py"]

[ratchets.files]
"src/legacy.py" = { lines = 1200, bytes = 52000 }

[ratchets.functions]
"src/legacy.py::Parser.parse" = { lines = 140, branches = 31 }

[ratchets.suppressions]
"tests/test_legacy.py" = { pytest-skip = 2 }
```

A recorded value replaces the ceiling for that item only when it is higher; a new
item, or growth past its recorded value, is a violation.

- `--init` records every current excess. It creates `kepos.toml` from the defaults when
  no policy exists, and refuses (exit `2`) when a baseline already exists.
- `--tighten` lowers entries that shrank and drops entries that are back under the
  ceiling or gone. It never raises anything; remaining violations are reported and
  exit `1`. `kepos check` lists available tightenings under `tightenable`.
- `--allow-increase --reason "..."` additionally raises or adds entries for every
  current violation and appends an audit record (`category`, `key`, `metric`, `old`,
  `new`, `reason`) to `ratchets.increases`. A non-empty reason is required.

Only the ratchet tables are rewritten; the rest of the policy file, including comments,
is preserved, and the write is refused if the result would not round-trip. `--json`
emits `kepos-ratchet-v1` (`mode`, `config`, `dry_run`, `written`, `ok`, `exit_code`,
`changes`, `remaining_violations`).

## Local state store

Stateful subcommands keep machine-local state in `<git-common-dir>/kepos/`, shared by
all linked worktrees of a repository. `kepos store [--create] [--json]` prints the path
(`kepos-store-v1`) and exits `2` outside a Git repository or without `git`. The policy
gate (`kepos check`, `kepos ratchet`) never uses the store.

## Development

```bash
bash scripts/check   # pytest, kepos check on this repository, python -m build, scripts/verify-wheel.py
```
