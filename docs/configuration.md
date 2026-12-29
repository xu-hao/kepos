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

(retro-rules)=
### `[[retro.rules]]`

Tracked natural-language judgment rules evaluated by [`kepos retro --llm`](cli.md#retro-llm)
live in `[[retro.rules]]` (or `[[tool.kepos.retro.rules]]` in `pyproject.toml`):

```toml
[[retro.rules]]
id = "update-changelog-for-cli"
description = "User-facing CLI changes should update CHANGELOG.md and docs/cli.md."
sources = ["git", "transcripts"]   # optional subset of ["git", "gate_logs", "transcripts"]
weight = "high"                    # optional: "low" | "medium" (default) | "high"
origin = "learned"                 # optional: "manual" (default) | "learned"
```

- `id` (required): unique lowercase kebab-case slug (`^[a-z0-9]+(?:-[a-z0-9]+)*$`).
- `description` (required): non-empty rule statement.
- `sources` (optional): non-empty subset of `["git", "gate_logs", "transcripts"]`
  (defaults to all three).
- `weight` (optional): `"low"`, `"medium"` (default), or `"high"`.
- `origin` (optional): `"manual"` (default when omitted) or `"learned"` (auto-set on every
  rule proposed by `kepos retro --llm`).

`kepos ratchet` preserves `[[retro.rules]]` verbatim when rewriting `[ratchets]`. Tracked
policy files **never** accept backend commands, URLs, or credentials — any `[retro.llm]`
table or unknown key fails validation with exit code `2`.

(llm-backends)=
## Machine-local LLM backends (`config.toml`)

Because model endpoints, CLI preferences, and API key environment variables are
machine-local, `kepos retro --llm` loads backend configuration separately from tracked
`kepos.toml`, searching in strict precedence order:

1. `--llm-config PATH`
2. `KEPOS_LLM_CONFIG`
3. `$XDG_CONFIG_HOME/kepos/config.toml`
4. `~/.config/kepos/config.toml`

Define either an ordered fallback chain (`[[retro.llm.backends]]`) or a single-backend
shorthand (`[retro.llm]`):

```toml
[[retro.llm.backends]]
backend = "agy"
model = "gemini-2.5-pro"
effort = "high"
timeout_seconds = 120

[[retro.llm.backends]]
backend = "claude"
model = "sonnet"
effort = "medium"

[[retro.llm.backends]]
backend = "codex"
model = "o3"
effort = "medium"

[[retro.llm.backends]]
backend = "openai-compat"
base_url = "https://api.example.com/v1"
model = "gpt-4.1-mini"
api_key_env = "OPENAI_API_KEY"
env_file = ".env"  # optional; relative to config.toml (~ expanded)

[[retro.llm.backends]]
backend = "command"
command = ["python3", "/path/to/my-llm-bridge.py"]
```

Single-backend shorthand:

```toml
[retro.llm]
backend = "claude"
model = "sonnet"
```

Supported backends:

| Backend | Invocation | Required fields |
| --- | --- | --- |
| `agy` | `agy -p --output-format json --json-schema <file> --disable-slash-commands [--model M] [--effort E]` | `backend` |
| `claude` | `claude -p --output-format json --json-schema <str> --no-session-persistence --tools "" [--model M] [--effort E]` | `backend` |
| `codex` | `codex exec --ephemeral --skip-git-repo-check --sandbox read-only --output-schema <file> --json [--model M] [-c model_reasoning_effort=E]` | `backend` |
| `openai-compat` | Stdlib `urllib.request` POST to `{base_url}/chat/completions` with JSON Schema `response_format` and optional `Authorization: Bearer $<api_key_env>` | `backend`, `base_url`, `model` |
| `command` | Custom executable speaking [`kepos-llm-request-v1`](reference.md#kepos-llm-request-v1) on stdin/stdout | `backend`, `command` |

Environment overrides (`KEPOS_LLM_BACKEND`, `KEPOS_LLM_MODEL`, `KEPOS_LLM_EFFORT`,
`KEPOS_LLM_BASE_URL`, `KEPOS_LLM_API_KEY_ENV`, `KEPOS_LLM_ENV_FILE`) and CLI flags
(`--llm-backend`, `--llm-model`, `--llm-effort`) apply on top (`CLI > env > config file`).
Literal secret keys (`api_key`, `token`, `secret`, `password`, etc.), secret-shaped values
in `api_key_env`, and embedded URL credentials are rejected immediately with exit code `2`.

### Resolving `api_key_env` from `.env` files (`env_file`)

For `openai-compat` backends that set `api_key_env`, `kepos` resolves the bearer token in
strict order:

1. The live process environment (`os.environ[api_key_env]`), if set and non-empty.
2. An explicit `env_file = "<path>"` configured on `[retro.llm]`, the backend entry, or
   `KEPOS_LLM_ENV_FILE` (`~` expanded; relative paths resolved relative to the `config.toml`
   directory).
3. If `env_file` is omitted, a sibling `.env` file next to `config.toml` (for example
   `~/.config/kepos/.env`) if it exists.

`.env` files support `KEY=VALUE` lines, optional leading `export `, matching single or
double quotes, blank lines, and `#` comments. If an explicit `env_file` is missing,
unreadable, or does not define `api_key_env`, that backend fails over cleanly to the next
configured backend without ever logging or returning secret values. Tracked `kepos.toml`
never accepts `env_file` (exit `2`).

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

(ratchet-records)=
## Conflict-free ratchet records

By default every ratchet change rewrites the `[ratchets]` tables, so two branches that
each tighten or raise something usually conflict in Git. The optional **records layout**
stores each change as its own file instead. Branches then merge with plain `git merge`, on
forges, and in merge queues, with no custom merge driver:

```toml
[ratchets]
layout = "records"
```

- The inline tables stay as the frozen starting point, including `ratchets.increases`.
  `kepos ratchet` no longer rewrites them.
- `--tighten` and `--allow-increase` each write one new file to `kepos.ratchets/`, next to
  the policy file. `pyproject.toml` policies use the same name; a custom `--config
  strict.toml` uses `strict.ratchets/` (when `--config` is a symlink, `kepos` resolves it
  first so records live beside the target policy file and inline updates preserve the
  symlink).
- `kepos gate` adds the recorded changes to the inline value. From `900`, one branch that
  shrinks to `700` and one that grows to `910` merge to a limit of `710`.
- `kepos gate` requires overrides in the records layout to stay **tight**: whenever a file
  shrinks below its override (or overlapping edits leave slack after a merge), `kepos gate`
  exits `1` and tells you to run `kepos ratchet --tighten` so every passing commit is an
  exact branch point. Unmigrated single-file repositories keep slack as a non-blocking hint.

[How ratchet records merge without conflicts](ratchet-records.md) derives the rule and
lists the cases where the sum is not exact.

### Migrate from inline tables

1. Upgrade kepos everywhere it runs (developers, CI). Older versions reject the `layout`
   key with exit `2`; they never ignore records.
2. Run `kepos ratchet --migrate`. It tightens any existing slack in `[ratchets]` so the
   frozen base starts tight, adds the `layout` line (a one-line diff when already tight),
   and preserves every audit entry in `ratchets.increases`.
3. Commit the policy file, and from then on commit `kepos.ratchets/` with the code change
   it belongs to. Do not add the directory to `.gitignore`.

Branches created before the migration can still merge. If Git merges their inline edit
cleanly, the edit is honored (both inline raises and inline tightenings). Otherwise you
get a Git conflict or a failing gate. After resolving a conflict, keep the `layout` line
and run `kepos gate`.

### Rules for record files

- Never edit, rename, or merge record files. The name is a hash of the content, and a
  mismatch, a malformed record, a raising record without a reason, a symlinked record, any
  other file in the directory (including hidden dotfiles), or a non-directory or symlink at
  `kepos.ratchets` exits `2`.
- Do not delete records by hand: deleting a tightening raises the ceiling again. Undo a
  change with `git revert`, or record a new one.
- If records exist but the `layout` line is missing, every command that loads tracked
  policy (`kepos gate`, `kepos ratchet`, `kepos retro`, and `kepos backlog` unless
  `--promote-threshold` is passed) exits `2`; `kepos store` does not read policy.
- After merging branches that made overlapping edits, run `kepos gate`. If the merge left
  slack, `kepos gate` exits `1` and tells you to run `kepos ratchet --tighten`.

## Tightening vs. lowering ceilings

`kepos ratchet --tighten` shrinks or deletes per-item overrides in `[ratchets]`, never
the repository-wide ceilings in `[context]`, `[files]`, or `[python]`. Once every file in
a category sits comfortably below its ceiling, lower the ceiling in `kepos.toml` by hand
to lock in the healthier standard repository-wide.
