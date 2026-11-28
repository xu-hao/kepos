# kepos

Codebase self-examination, Rule-to-Enforcer elevation, size ratchets, and buffered
gardening for coding agents.

`kepos` 0.1.0 is a zero-dependency Python 3.11+ CLI (standard library only) plus two
agent skills:

- **`kepos check` / `kepos ratchet`**: a deterministic, `.git`-independent gate on
  always-loaded context budgets, anti-gaming structural ceilings, and inline
  escape-hatch ratchets, with a tracked baseline that lets legacy excess shrink but
  never grow.
- **`kepos scan`**: an incremental miner of recurring friction in Git history, gate
  logs, and this repository's agent transcripts, without calling a model.
- **`kepos queue`**: a deduplicating smell buffer shared by every worktree of a
  repository.
- **[`harden`](https://github.com/xu-hao/kepos/blob/main/skills/harden/SKILL.md)**:
  elevates recurring mistakes into structure and deletes the prose it replaces.
- **[`prune`](https://github.com/xu-hao/kepos/blob/main/skills/prune/SKILL.md)**:
  removes bloated instructions, deadwood, and hollow tests with proof, then ratchets
  the smaller footprint in.

## Install

`kepos` has no published release yet; install the CLI from the repository:

```bash
uv tool install git+https://github.com/xu-hao/kepos   # or pipx install / pip install
kepos --version                                       # kepos 0.1.0
```

Then install the plugin with the `harden` and `prune` skills:

```bash
# Claude Code
claude plugin install kepos --marketplace xu-hao/kepos
# Codex
codex plugin marketplace add xu-hao/kepos && codex plugin add kepos@kepos
# Antigravity
agy plugin install https://github.com/xu-hao/kepos
# Gemini CLI
gemini extensions install https://github.com/xu-hao/kepos
```

Add [`AGENTS.snippet.md`](https://github.com/xu-hao/kepos/blob/main/AGENTS.snippet.md)
to your project's agent instructions so agents know when to use the skills.

## Quick start

```bash
kepos check               # budgets and ceilings, from kepos.toml or the defaults
kepos ratchet --init      # record legacy excess once; it can only shrink from here
kepos ratchet --tighten   # lock in a cleanup

kepos scan --enqueue      # mine new friction and queue what recurs
kepos queue add "duplicated JSON envelope" --kind duplicate-helper --at src/app/cli.py:63
kepos queue list          # ready smells first
```

Exit codes are `0` (clean), `1` (violation), and `2` (usage or configuration error).
Every command has a versioned `--json` output.

## Documentation

The docs are built with Sphinx and MyST from
[`docs/`](https://github.com/xu-hao/kepos/tree/main/docs), configured for Read the Docs
by `.readthedocs.yaml`:

- [Quickstart](https://github.com/xu-hao/kepos/blob/main/docs/quickstart.md)
- [Skills and plugins](https://github.com/xu-hao/kepos/blob/main/docs/skills.md)
- [Command reference](https://github.com/xu-hao/kepos/blob/main/docs/cli.md)
- [Configuration](https://github.com/xu-hao/kepos/blob/main/docs/configuration.md)
- [Rules, exit codes, state, and JSON formats](https://github.com/xu-hao/kepos/blob/main/docs/reference.md)
- [Changelog](https://github.com/xu-hao/kepos/blob/main/CHANGELOG.md)

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
bash scripts/check
```

`scripts/check` runs `ruff`, `mypy`, `pytest`, `kepos check` on this repository,
`scripts/check-plugins.py` (which also validates with each installed host CLI, from
temporary home directories), a warning-free Sphinx build, `python -m build`, and
`scripts/verify-wheel.py`.
