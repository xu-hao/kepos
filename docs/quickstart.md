# Quickstart

## Install the CLI

`kepos` needs Python 3.11 or newer and has no runtime dependencies. It has no published
release yet, so install it from the repository:

```bash
uv tool install git+https://github.com/xu-hao/kepos
# or: pipx install git+https://github.com/xu-hao/kepos
# or: pip install git+https://github.com/xu-hao/kepos
kepos --version            # kepos 0.1.0
python -m kepos --version  # same CLI as a module (pip installs)
```

## Install the agent skills

The [`harden` and `prune` skills](skills.md) ship as a plugin for Codex, Claude Code,
Antigravity, and Gemini CLI; see [plugin installation](skills.md#plugin-installation).
They call the `kepos` CLI, so install both.

## Adopt the gate

Run the check at the root of a repository. Without a policy file it uses the
[defaults](configuration.md):

```bash
kepos check
```

An existing codebase usually has excess. Record it once, so it can only shrink:

```bash
kepos ratchet --init   # writes the [ratchets] baseline, creating kepos.toml if needed
kepos check            # passes; new excess or growth now fails
```

Commit `kepos.toml`, then add `kepos check` to the repository gate or CI. It reads only
workspace files, so it also works in containers and build sandboxes without `.git`.
After a cleanup, lock in the smaller footprint:

```bash
kepos ratchet --tighten
```

## Find what keeps going wrong

```bash
kepos scan --enqueue   # mine new commits, gate logs, and transcripts; queue what recurs
kepos queue list       # recurring smells that are ready to elevate come first
```

Add `--gate-log PATH` (or `[scan].gate_logs`) to mine test and CI logs. See
[`kepos scan`](cli.md#kepos-scan) for exactly what is read, and the confinement of agent
transcripts to this repository.

## Capture smells without derailing

An agent working one ticket records an unrelated smell and keeps going:

```bash
kepos queue add "JSON envelope assembled by hand in each subcommand" \
  --kind duplicate-helper --at src/app/cli.py:63
```

Then elevate recurring smells with [`harden`](skills.md#harden), and clear out bloat and
deadwood with [`prune`](skills.md#prune).
