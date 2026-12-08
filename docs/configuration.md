# Configuration

`kepos` reads tracked policy from `kepos.toml`, or from `[tool.kepos]` in
`pyproject.toml` (with the same tables under `[tool.kepos.*]`); `kepos.toml` wins when
both exist. Without either, the defaults below apply. [`--root` and `--config`](cli.md#workspace-root)
choose another workspace or policy file.

All sections and keys are optional; unknown sections or keys are configuration errors
(exit `2`). Any ceiling may be `false` to disable it.

```toml
[context]
files = ["AGENTS.md", "CLAUDE.md", "GEMINI.md", "SKILL.md"]  # add e.g. "docs/index.md"
max_lines = 200
max_bytes = 16384
ignore_managed_blocks = true

[files]
include = [
    "*.py", "*.pyi", "*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.go", "*.rs",
    "*.java", "*.kt", "*.rb", "*.php", "*.c", "*.h", "*.cc", "*.cpp", "*.hpp", "*.cs",
    "*.swift", "*.scala", "*.sh", "*.bash", "*.lua",
]
exclude = []        # globs for files or directories, e.g. ["vendor", "gen_*.py"]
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

[queue]
promote_threshold = 2  # sightings before a `kepos queue` smell becomes ready (positive integer)

[scan]
gate_logs = []      # relative globs for `kepos scan`, confined to the workspace
```

`kepos ratchet --init` writes these defaults into a new `kepos.toml` when a repository
has no policy yet.

## Globs

A pattern without `/` matches a basename at any depth; a pattern with `/` matches the
path from the workspace root, and `**` spans directories.

(context)=
## `[context]`

Files that agents load on every task, each held to `max_lines` and `max_bytes`. The
default names match at any depth, so every `SKILL.md` is budgeted. Add index documents
that are always loaded. Symlinks (such as `CLAUDE.md -> AGENTS.md`) are counted once.

When `ignore_managed_blocks` is `true` (the default), well-formed, non-nested blocks
delimited by standalone `<!-- <name>:begin -->` and `<!-- <name>:end -->` comment lines
(`<name>` matching `[A-Za-z0-9][A-Za-z0-9._-]*`, outside fenced code blocks) and at most
one adjacent blank separator line are excluded from both `max_lines` and `max_bytes`.
Unclosed, orphan, mismatched, nested, or inline markers stay counted. Set
`ignore_managed_blocks = false` to measure raw whole-file counts.

(files)=
## `[files]`

Source files matched by `include` and not by `exclude` get line and byte ceilings, the
Python structure checks, split-name detection, and suppression counts. `exclude` also
removes matching directories from the whole walk, including context files.

## `[python]`

Ceilings for Python function length, branch complexity, and exported symbols per module
and per class. See the [rules](reference.md#rules) for what each one measures.

## `[split_names]`

Rejects shallow split names; list intentional numbered names in `allow`.

## `[suppressions]`

The inline escape hatches to count and how many each file may hold. Keep `max_per_file`
at `0` and record any legacy ones in the ratchet baseline.

(queue)=
## `[queue]`

`promote_threshold` is the number of sightings after which a [`kepos
queue`](cli.md#kepos-queue) smell becomes `ready`.

## `[scan]`

`gate_logs` opts gate and test logs into [`kepos scan`](cli.md#gate-logs).

## Ratchet baseline

The `[ratchets]` table (`[tool.kepos.ratchets]` in `pyproject.toml`) records legacy
excess above the configured ceilings. It is written by
[`kepos ratchet`](cli.md#kepos-ratchet), not by hand:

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

A recorded value replaces the ceiling for that item only when it is higher; a new item,
or growth past its recorded value, is a violation. `ratchets.context` and
`ratchets.symbols` hold the other categories, and `ratchets.increases` is the audit log
of `--allow-increase` changes.

## Lowering ceilings

The ratchet shrinks recorded excess but never changes a configured ceiling. When a
cleanup leaves everything in a category well below its ceiling, lower the ceiling in
`kepos.toml` to keep the gain.
