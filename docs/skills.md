# Skills and plugins

`kepos` ships two Agent Skills: one turns recurring mistakes
into structure, the other subtracts what has piled up. Neither keeps a separate memory
vault: fixes live in code, schemas, and the gate; smells in [`kepos queue`](cli.md#kepos-queue);
and history in Git.

## `harden`

[`skills/harden/SKILL.md`](https://github.com/xu-hao/kepos/blob/main/skills/harden/SKILL.md)
turns a recurring mistake (a `ready` queue smell, a repeated review correction or gate
failure, or an instruction a tool could check) into structure, climbing a strict
subtract-first ladder:

1. delete the dead or redundant state, or make the bad state unrepresentable in types
   or schema;
2. enforce it with a deterministic `kepos check`/`kepos ratchet`, compiler, or AST rule
   whose message names the replacement;
3. add a behavioral test;
4. write prose only for judgment that no tool can check.

The new enforcement must first fail on the real mistake, run in the repository gate, and
delete the `AGENTS.md` prose it supersedes in the same commit. There is never a
Rule-to-Enforcer table.

## `prune`

[`skills/prune/SKILL.md`](https://github.com/xu-hao/kepos/blob/main/skills/prune/SKILL.md)
shrinks what has grown past its use:

1. **Measure** with `kepos check`, `kepos scan --enqueue`, `kepos queue list`, and the
   size of the always-loaded files.
2. **Subtract**, starting with always-loaded context: stale or redundant instructions
   (rules a tool can check go through `harden`), overlapping docs, compatibility shims
   without a supported consumer, dead and duplicated code, and tautological or mock-only
   tests.
3. **Prove** each removal: search every way it can be reached, keep one cohesive removal
   per commit, and show a public-boundary test still catches the behavior breaking.
   Removing a published interface is the owner's decision.
4. **Lock it in** with `kepos ratchet --tighten`, never by raising a ceiling or adding a
   suppression, then resolve or dismiss the queue smells it handled.

(plugin-installation)=
## Plugin installation

The skills call the `kepos` CLI, so [install it](quickstart.md#install-the-cli) as well.

| Host | Install | Manifests it reads |
| --- | --- | --- |
| Codex | `codex plugin marketplace add xu-hao/kepos`, then `codex plugin add kepos@kepos` | `plugin.json` (or `.codex-plugin/plugin.json`) and `.agents/plugins/marketplace.json` |
| Claude Code | `claude plugin marketplace add xu-hao/kepos`, then `claude plugin install kepos@kepos` | `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json` |
| Antigravity (`agy`) | `agy plugin install https://github.com/xu-hao/kepos` | `.antigravity-plugin/plugin.json` |
| Gemini CLI | `gemini extensions install https://github.com/xu-hao/kepos` | `gemini-extension.json` |

For a local checkout, substitute its path for `xu-hao/kepos` or the repository URL.
Hosts load a skill when its description matches the task. To name one explicitly,
Claude Code lists them as `/kepos:harden` and `/kepos:prune`, Codex as `kepos:harden`
and `kepos:prune`, and Antigravity as `harden` and `prune`.

(agents-snippet)=
## Tell agents when to use them

After installing the plugin, add this to your project's persistent agent instructions
(`AGENTS.md`, `CLAUDE.md`, or `GEMINI.md`):

```{literalinclude} ../AGENTS.snippet.md
:language: markdown
```

It only says when to use the skills. Commands and flags live in the skills and the CLI,
so your instructions need not change when they do. The text is the repository's root
`AGENTS.snippet.md`, which the source distribution also ships.

## Validate the plugin payloads

```bash
python scripts/check-plugins.py
```

The check fails when a manifest, marketplace catalog, or skill drifts from the package
version or from the others. For each host CLI on `PATH` it also validates the payload
natively: `claude plugin validate --strict`; `agy plugin validate` (strict on the exact
Antigravity payload) plus conversion of the Gemini CLI manifest; and, because Codex has
no validate command, an install into a temporary `CODEX_HOME` followed by
`codex debug prompt-input`, which shows the model's input without calling a model. Every
host command runs with temporary home and config directories, so your own host
configuration and state (`~/.codex`, `~/.claude`, `~/.gemini`) are not used or changed.
The repository gate runs it.
