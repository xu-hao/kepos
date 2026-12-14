# Configuration

`kepos` loads tracked policy from `kepos.toml`, or from `[tool.kepos]` in
`pyproject.toml` (using `[tool.kepos.<section>]`); `kepos.toml` takes precedence if both
exist. When neither file is present, the built-in defaults below apply. Use
[`--root` and `--config`](cli.md#workspace-root) to target an explicit directory or
policy file.

Every section and key is optional. Unknown sections or keys fail fast with exit code `2`
so typos in policy never silently go unenforced. Any numeric ceiling (except
`promote_threshold`) can be set to `false` to disable that check.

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
exclude = []        # globs for generated or vendored paths, e.g. ["vendor", "docs/_build"]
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
max_per_file = 0    # per suppression kind, per file, before any [ratchets] override

[backlog]
promote_threshold = 2  # sightings before a `kepos backlog` smell becomes ready (>= 1)

[retro]
gate_logs = []      # relative globs inside the workspace for `kepos retro`
```

Running `kepos ratchet --init` in a repository without a policy file writes these
defaults into a fresh `kepos.toml`.

## Glob matching

A pattern without `/` matches file or directory basenames at any depth (for example,
`SKILL.md` matches `skills/harden/SKILL.md`). A pattern containing `/` matches relative
to the workspace root, and `**` matches across directory boundaries.

(context)=
## `[context]`

Budgets always-loaded agent instruction files (`max_lines` and `max_bytes`). Because
patterns without `/` match at any depth, every `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and
`SKILL.md` in the tree is checked automatically. Symlinks pointing to the same file (such
as `CLAUDE.md -> AGENTS.md`) are measured once.

When `ignore_managed_blocks = true` (default), well-formed, non-nested blocks bounded by
standalone `<!-- <name>:begin -->` and `<!-- <name>:end -->` lines (`<name>` matching
`[A-Za-z0-9][A-Za-z0-9._-]*`, outside fenced code blocks) plus at most one adjacent blank
separator line are excluded from `context-lines` and `context-bytes`. Malformed, unclosed,
nested, or inline markers stay counted so agents cannot smuggle prose past the budget.
Set `ignore_managed_blocks = false` to count raw whole-file lines and bytes.

(files)=
## `[files]`

Selects which source files `kepos gate` measures (`include` minus `exclude`) and caps
each file at `max_lines` and `max_bytes`. `exclude` also prunes matching directories from
the entire walk (including `[context]` discovery and `kepos retro` Git hotspot mining).

## `[python]`

AST structural ceilings for `.py` and `.pyi` files: function/method length
(`max_function_lines`), decision-point complexity (`max_branches`), exported top-level
names (`max_module_symbols`), and class body members (`max_class_symbols`). See
[Rules](reference.md#rules) for exact counting semantics.

## `[split_names]`

Blocks lazy split filenames like `cli_part2.py`, `helpers2.py`, or `store2.py` beside
`store.py`. Legitimate numbered names such as `oauth2.py`, `http2.py`, and `base64.py`
are allowed automatically; add globs to `allow` for any project-specific exceptions.

## `[suppressions]`

Controls which inline linter and test escape hatches `kepos gate` (and `kepos retro`'s
`suppression-added` miner) count, and how many per kind each file may contain. Keep
`max_per_file = 0` and let `[ratchets.suppressions]` hold any pre-existing legacy ones so
no new inline suppressions slip in.

(backlog)=
## `[backlog]`

`promote_threshold` (positive integer, default `2`) sets how many sightings move an item
in [`kepos backlog`](cli.md#kepos-backlog) from `buffered` to `ready`.

(retro)=
## `[retro]`

`gate_logs` lists workspace-relative globs of test or CI log files that
[`kepos retro`](cli.md#gate-logs) mines automatically on every run. Patterns must stay
inside the workspace.

(ratchet-baseline)=
## Ratchet baseline

The `[ratchets]` table (`[tool.kepos.ratchets]` in `pyproject.toml`) stores **one-way
(shrinking) overrides** for legacy items that currently exceed your ceilings. Maintain it
with [`kepos ratchet`](cli.md#kepos-ratchet) rather than editing numbers by hand:

```toml
[ratchets]
# Managed by `kepos ratchet`: legacy ceilings only shrink (`kepos ratchet --tighten`);
# raising one requires `kepos ratchet --allow-increase --reason "..."`.
split_names = ["src/legacy_part2.py"]

[ratchets.files]
"src/legacy.py" = { lines = 900, bytes = 38400 }

[ratchets.functions]
"src/legacy.py::Parser.parse" = { lines = 140, branches = 31 }

[ratchets.suppressions]
"tests/test_legacy.py" = { pytest-skip = 2 }
```

An entry in `[ratchets]` overrides the ceiling *only* for that exact file or symbol when
the recorded value is higher than the ceiling. Any growth past the recorded value — or
any new file/symbol exceeding the ceiling — fails `kepos gate`. Other categories use
`ratchets.context` and `ratchets.symbols`, and `ratchets.increases` records the audit
trail whenever `kepos ratchet --allow-increase --reason "..."` is used.

## Tightening vs. lowering ceilings

`kepos ratchet --tighten` shrinks or deletes per-item overrides in `[ratchets]`, never
the repository-wide ceilings in `[context]`, `[files]`, or `[python]`. Once every file in
a category sits comfortably below its ceiling, lower the ceiling in `kepos.toml` by hand
to lock in the healthier standard repository-wide.
