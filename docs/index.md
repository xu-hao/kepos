# kepos

Codebase self-examination, Rule-to-Enforcer elevation, size ratchets, and buffered
gardening for coding agents.

`kepos` keeps a codebase lean while agents work in it. A deterministic gate holds
always-loaded context, code structure, and inline suppressions under ceilings that only
shrink; an incremental scanner mines recurring friction; a queue shared by every worktree
buffers smells noticed out of scope; and two agent skills turn what recurs into
enforcement and remove what no longer earns its place. It is a zero-dependency
Python 3.11+ package (standard library only).

| Piece | What it does |
| --- | --- |
| [`kepos check`](cli.md#kepos-check) | Fails on context, size, complexity, fan-out, split-name, and suppression excess, without Git. |
| [`kepos ratchet`](cli.md#kepos-ratchet) | Records legacy excess once, then only lets it shrink. |
| [`kepos scan`](cli.md#kepos-scan) | Mines recurring friction from Git history, gate logs, and this repository's agent transcripts. |
| [`kepos queue`](cli.md#kepos-queue) | Buffers and deduplicates out-of-scope smells across all worktrees. |
| [`harden`](skills.md#harden) | Turns a recurring mistake into structure and deletes the prose it replaces. |
| [`prune`](skills.md#prune) | Removes bloated instructions, deadwood, and hollow tests, then ratchets the result. |

Start with the [quickstart](quickstart.md).

```{toctree}
:maxdepth: 2
:hidden:

quickstart
skills
cli
configuration
reference
changelog
```
