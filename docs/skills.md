# Skills and plugins

`kepos` ships two Agent Skills that close the loop between the
[`kepos backlog`](cli.md#kepos-backlog) and the [`kepos gate`](cli.md#kepos-gate):

- **`harden`** turns a recurring mistake into code, schema, gate checks, or behavioral
  tests — and deletes the `AGENTS.md` prose warning it supersedes.
- **`refine`** subtracts bloated instructions, redundant docs, dead helpers, stale
  compatibility shims, and hollow mock-only tests with proof — then locks the smaller
  footprint in via `kepos ratchet --tighten`.

Neither skill keeps a separate "memory vault" or archive markdown file: enforcement lives
in the gate and tests, pending smells live in `kepos backlog`, and history lives in Git.

## `harden`

[`skills/harden/SKILL.md`](https://github.com/xu-hao/kepos/blob/main/skills/harden/SKILL.md)
fires when a `ready` backlog item recurs, when a review correction, revert, or gate
failure happens more than once, or when an `AGENTS.md` rule describes something a tool
could check mechanically. It climbs a strict subtract-first ladder and picks the highest
rung that prevents the entire class of mistake:

1. **Subtract or make unrepresentable:** delete dead/duplicate state, or reshape types,
   schemas, and module boundaries so the bad state cannot be constructed.
2. **Deterministic check:** enforce it in `kepos gate` / `kepos ratchet`, type-checker
   settings, or a linter/AST rule whose failure message names what to write instead.
3. **Behavioral test:** test the real behavior at a public boundary.
4. **Prose or learned retro rule, for human judgment only:** keep one concise line in the
   most local file loaded when needed, or commit a tracked
   [`[[retro.rules]]`](configuration.md#retro-rules) entry for `kepos retro --llm` — never
   add `AGENTS.md` prose for anything rungs 1–3 can check. When a `rule:<id>` or
   `candidate-rule` smell becomes mechanically checkable, promote it to rungs 1–3 and
   delete the rule.

Before landing, `harden` proves the new check fails on the real mistake, wires it into
the repository gate, deletes every superseded instruction line in the same commit, and
closes the backlog item (`kepos backlog resolve ID --ref '#PR'`).

## `refine`

[`skills/refine/SKILL.md`](https://github.com/xu-hao/kepos/blob/main/skills/refine/SKILL.md)
fires when you ask an agent to simplify, compact, or refine a repository, when
`AGENTS.md`/`SKILL.md`/docs have grown bloated, or when `kepos gate` reports `baselined`
or `tightenable` legacy excess:

1. **Measure** with `kepos gate --json`, `kepos retro --backlog` (or `--llm --backlog`
   when configured), `kepos backlog list --json`, and line/byte counts of always-loaded
   context files.
2. **Subtract**, starting with always-loaded context: stale or redundant instructions
   (routing enforceable rules to `harden`), superseded `[[retro.rules]]`, duplicated docs,
   dead code and unused shims, and tautological mock-only tests.
3. **Prove** every removal safe by searching all dynamic/config/CLI call paths, keeping
   cohesive commits, and confirming public-boundary tests fail when behavior breaks.
   Published API or format removals always require owner approval.
4. **Lock it in** with `kepos ratchet --tighten` (never by raising ceilings or adding
   suppressions) and resolve or dismiss the handled backlog items.

(plugin-installation)=
## Plugin installation

Both skills call the `kepos` CLI, so [install the CLI](quickstart.md#install-the-cli)
first.

| Host | Install command | Manifests read |
| --- | --- | --- |
| Claude Code | `claude plugin marketplace add xu-hao/kepos`, then `claude plugin install kepos@kepos` | `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` |
| Codex | `codex plugin marketplace add xu-hao/kepos`, then `codex plugin add kepos@kepos` | `plugin.json` (or `.codex-plugin/plugin.json`) and `.agents/plugins/marketplace.json` |
| Antigravity (`agy`) | `agy plugin install https://github.com/xu-hao/kepos` | `.antigravity-plugin/plugin.json` |
| Gemini CLI | `gemini extensions install https://github.com/xu-hao/kepos` | `gemini-extension.json` |

To install from a local checkout instead, pass its directory path in place of
`xu-hao/kepos` or the repository URL. Hosts match skills automatically from their front
matter descriptions; to invoke one explicitly, Claude Code lists `/kepos:harden` and
`/kepos:refine`, Codex lists `kepos:harden` and `kepos:refine`, and Antigravity lists
`harden` and `refine`.

(agents-snippet)=
## Tell agents when to use them

Paste this snippet into your repository's `AGENTS.md` (or `CLAUDE.md` / `GEMINI.md`):

```{literalinclude} ../AGENTS.snippet.md
:language: markdown
```

The snippet stays tiny and trigger-focused so it costs minimal always-loaded context;
full procedures and CLI flags live inside the skills themselves.

## Validate the plugin payloads

```bash
python scripts/check-plugins.py
```

`scripts/check-plugins.py` verifies that all five plugin manifests, both marketplace
catalogs, `AGENTS.snippet.md`, and the `harden` and `refine` skills agree with
`kepos.__version__`. For each host CLI found on `PATH` (`claude`, `agy`, `codex`), it
also runs native host validation inside isolated temporary home/config directories so
`~/.codex`, `~/.claude`, and `~/.gemini` are never read or modified.
