# kepos contributor instructions

Keep this file limited to repository-wide guardrails; `kepos gate` enforces its own
always-loaded context budget on it. User-facing behavior is documented in
[docs/](docs/index.md), summarized in [README.md](README.md), and changes are recorded
in [CHANGELOG.md](CHANGELOG.md).

- Keep `kepos` a zero-runtime-dependency Python 3.11+ package (standard library only).
- Keep `kepos gate` independent of `.git`: it reads only workspace files plus
  `kepos.toml` (or `[tool.kepos]` in `pyproject.toml`). Only stateful subcommands may
  resolve `<git-common-dir>/kepos/` through `kepos.store.resolve_kepos_store`.
- Preserve the exit-code contract (`0` clean, `1` violation, `2` usage/config error)
  and the versioned JSON formats (`kepos-gate-v1`, `kepos-ratchet-v1`, `kepos-store-v1`,
  `kepos-backlog-v1`, `kepos-retro-v1`).
- This repository dogfoods its own policy: `scripts/check` runs `kepos gate`. Shrink
  or split code cohesively instead of raising `[ratchets]`; never add `*_part2`-style
  modules or inline suppressions to pass the gate.

<!-- gardenia:begin -->
- File an issue (`#N — one sentence describing the work`) for each code, test, docs, or packaging
  change; work in an issue-named `/var/tmp` worktree from `origin/main`, keep the primary checkout
  read-only, and keep check logs complete (never truncated).
- Verify behavior at public boundaries with focused tests (bug fixes start with a failing one) and
  add canonical docs plus a `CHANGELOG.md` entry for user-facing changes. Tests stop and remove all
  they create and never touch `~/.codex`, `~/.claude`, `~/.gemini`, `~/.config`, or `~/.local`.
- Docs-only changes (every path `README.md`, `CHANGELOG.md`, `AGENTS.md`, Markdown in `docs/`, or
  a `docs/assets/` `.png`/`.svg` with provenance in `docs/assets/README.md`) skip tests and the
  gate; verify the PR file list and diff, then merge via the forge.
- Gate and land only through `agc run` / `agc land <pr>`.
- Never put private project names, machine-local paths, or other repositories' issue links in
  tracked files, commits, or pull requests.
- PyPI uploads and live host or production changes need explicit owner approval per operation.
<!-- gardenia:end -->

<!-- agrein:begin -->
Default top-level implementation intake, first and later requests, to
workstream-coordinator; honor explicit workflows. Use ticket-delivery before
changes, epic-queue within epics, bug-investigation for defects, owner-escalation
for rulings/live approvals, and handoff to wrap up. Delegate non-trivial
implementation, bug-fix, and independent-review tickets where subagents exist;
keep read-only questions, ticket upkeep, owner escalations, and explicit
single-session/no-subagent fallback inline. Briefs name role and owning ticket
or epic: leaf workers execute directly via ticket-delivery without delegation;
epic/interior coordinators use epic-queue and dispatch the next level, returning
child briefs to their parent if nested spawning is unavailable.
<!-- agrein:end -->

<!-- agroute:begin -->
Before delegating an authorized task to a worker, invoke the installed `agroute` and `howhard` skills to inspect live
quota, select an eligible route, and honor `needs_review` and the native or cross-agent execution plan; report
unavailable routing or exhausted quota instead of bypassing them. Afterward, record the truthful outcome and measured
usage in `howhard` memory. Assigned leaf workers execute their task directly, without recursive delegation.
<!-- agroute:end -->

<!-- agcoord:begin -->
When running checks or landing pull requests, follow the installed `agcoord` skill: pass a
short plain-English `--label` and integer byte resource claims with `agc run`, and keep
heavy checks portable for overflow unless they are host-bound. Where `agc repo-config` reports
repository defaults (`agcoord.toml` or `[tool.agcoord]`), let them supply claims and the
`full` or `land` gate command, and pass only what you need to change. Use one `agc land` request
for gate and publication. Never run `agc` recursively inside an admitted job or merge a
pull request directly.
<!-- agcoord:end -->

<!-- kepos:begin -->
Use the installed `kepos` plugin skills. Invoke `harden` when a mistake, review correction, revert, or gate
failure recurs, when a `kepos backlog` smell is ready, when an instruction describes something a tool could check,
or when you notice a smell outside your current ticket (add it to the backlog instead of fixing it mid-change).
Invoke `refine` when asked to simplify, compact, or refine the repository, or when instructions, docs, or code have bloated.
<!-- kepos:end -->
