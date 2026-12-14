# Quickstart

This guide walks through installing `kepos`, putting an existing repository behind the
**Quality Gate** without fixing all legacy debt upfront, and running your first
**Retrospective & Backlog** pass.

## Install the CLI

`kepos` requires Python 3.11+ and has zero runtime dependencies. Because it is pre-PyPI
(`0.2.0`), install it from the Git repository:

```bash
uv tool install git+https://github.com/xu-hao/kepos
# or: pipx install git+https://github.com/xu-hao/kepos
# or: pip install git+https://github.com/xu-hao/kepos
kepos --version            # kepos 0.2.0
python -m kepos --version  # same CLI when invoked as a module
```

## Install the agent skills

The [`harden` and `refine` skills](skills.md) ship as a plugin for Claude Code, Codex,
Antigravity, and Gemini CLI; see [plugin installation](skills.md#plugin-installation).
Both skills invoke the `kepos` CLI, so install the CLI first.

## Loop 1: Adopt the Quality Gate (`kepos gate` + `kepos ratchet`)

Run `kepos gate` from the root of your repository. Without a `kepos.toml`, it checks the
workspace against the [built-in defaults](configuration.md) (for example: `200` lines on
`AGENTS.md`/`SKILL.md`, `600` lines per source file, `80` lines per Python function, zero
inline `# noqa` / `# type: ignore` / `pytest.skip` suppressions, and no `*_part2.py`
split filenames):

```bash
kepos gate
```

On a brand-new repository, `kepos gate` exits `0`. On an existing repository, you will
usually have a few legacy files or suppressions that exceed those ceilings — and that is
where **`kepos ratchet`** comes in.

### How `kepos ratchet` works: a one-way (shrinking) override

Think of `kepos ratchet` as a **one-way override** for `kepos gate` checks. Instead of
raising your repository-wide ceiling from `600` lines to `1000` (which lets *every* file
bloat to `1000` lines) or adding inline ignore comments, `kepos ratchet` records the
exact current size of each legacy offender in a `[ratchets]` table inside `kepos.toml`.
From that day forward, the override can only **shrink**, never grow.

#### Day 1 — Baseline a 900-line legacy file

Suppose your default ceiling is `max_lines = 600`, and `src/legacy.py` currently has
`900` lines. Running `kepos gate` fails:

```text
VIOLATION file-lines src/legacy.py: 900 lines > limit 600
kepos gate: FAILED: 1 violation(s), 0 baselined, 0 tightenable; 14 source file(s) scanned in /repo
```

Record the current excess once with `--init`:

```bash
kepos ratchet --init
```

`kepos` writes (or updates) `kepos.toml` with a tracked `[ratchets]` override:

```toml
[files]
max_lines = 600

[ratchets]
# Managed by `kepos ratchet`: legacy ceilings only shrink (`kepos ratchet --tighten`);
# raising one requires `kepos ratchet --allow-increase --reason "..."`.

[ratchets.files]
"src/legacy.py" = { lines = 900 }
```

Commit `kepos.toml` and put `kepos gate` in CI. Now:

- `kepos gate` exits `0` (`0 violation(s), 1 baselined`).
- Any *other* file over `600` lines immediately fails `kepos gate`.
- If an agent adds even one line to `src/legacy.py` (`901` lines), `kepos gate` fails.

#### Day 10 — Tighten down to 700 lines after a partial cleanup

Ten days later, you extract a cohesive helper module and `src/legacy.py` drops from `900`
lines to `700` lines. `kepos gate` passes and reminds you that the baseline can shrink:

```text
kepos gate: OK: 0 violation(s), 1 baselined, 1 tightenable; 15 source file(s) scanned in /repo
hint: run `kepos ratchet --tighten` to lock in the shrinkage
```

Lock in the progress:

```bash
kepos ratchet --tighten
```

`kepos.toml` automatically updates to the lower watermark:

```toml
[ratchets.files]
"src/legacy.py" = { lines = 700 }
```

Commit the updated `kepos.toml`. Now `701` lines fails CI — `src/legacy.py` can never
drift back toward `900` lines.

#### Day 30 — Delete the override automatically once `<= 600` lines

On Day 30, another cleanup brings `src/legacy.py` down to `540` lines — below the
`600`-line `[files].max_lines` ceiling. Run `--tighten` again:

```bash
kepos ratchet --tighten
```

Because `src/legacy.py` now satisfies the standard `600`-line ceiling, `kepos ratchet`
**deletes** `"src/legacy.py"` from `[ratchets.files]` completely:

```toml
[files]
max_lines = 600
```

The legacy debt is gone, and `src/legacy.py` is governed by the normal `600`-line ceiling
like every other file.

## Loop 2: Run a Retrospective & Triage the Backlog (`kepos retro` + `kepos backlog`)

Unlike `kepos gate`, **`kepos retro` is not a linter** and never fails CI. By default it
mines *past* Git commits, opted-in test/CI logs, and local agent session transcripts for
patterns that keep repeating (at least `2` occurrences by default), using deterministic
offline heuristics — no LLM calls and no network access unless you opt in with `--llm`.

Run a retrospective in your repository:

```bash
kepos retro --gate-log artifacts/gate.log
```

Sample terminal output:

```text
COUNT  NEW  KIND               ID                   FINDING
    4    2  fix-hotspot        kr-3f2a9c1d7b6e4a05  src/app/billing.py: 4 fix/revert commits of 6 touching it (66%)
                                                   ↳ 9b4f94ac0c36 src/app/billing.py
    3    1  gate-failure       kr-8c1e04b7a92d5f31  pytest tests/test_billing.py::test_refund failed in 3 gate runs
                                                   ↳ artifacts/gate.log:142
    3    3  command-retry      kr-51d8e20f4a7c9b12  `pytest` was re-run unchanged after failing 3 times
                                                   ↳ claude:session-:88
kepos retro (incremental): processed 18 commit(s), 210 gate log line(s), 94 transcript record(s); 3 recurring finding(s) with count >= 2
watermarks: /repo/.git/kepos/watermarks.json
```

How to read that table:

- **`COUNT` / `NEW`:** cumulative occurrences seen so far, and how many were added since
  your last `kepos retro` watermark (`watermarks.json` under `.git/kepos/`).
- **`KIND` / `ID`:** the friction category (`fix-hotspot`, `gate-failure`,
  `command-retry`, `user-correction`, etc.) and its stable `kr-…` fingerprint ID.
- **`FINDING` & `↳`:** plain-English summary plus the latest evidence pointer (commit +
  path, log + line, or host + session prefix + line).

### What to do next

1. **Send recurring findings into the shared backlog:**

   ```bash
   kepos retro --gate-log artifacts/gate.log --backlog
   ```

   Each occurrence is sent once into `<git-common-dir>/kepos/backlog.sqlite3` — an
   untracked SQLite database shared across all linked `git worktree` checkouts of the
   repository.

2. **Record out-of-scope smells mid-ticket without derailing your PR:**

   When you or an agent notice an unrelated smell while working a focused ticket, log one
   sighting instead of expanding your diff:

   ```bash
   kepos backlog add "JSON envelope assembled by hand in each subcommand" \
     --kind duplicate-helper --at src/app/cli.py:63
   ```

   One sighting stays `buffered` (`1/2`). Once a pattern is seen `2` times (configurable
   via [`[backlog].promote_threshold`](configuration.md#backlog)), it becomes `ready`.

3. **Inspect what is ready to act on:**

   ```bash
   kepos backlog list
   ```

   ```text
   #1 ready       4x [fix-hotspot] recurring fix and revert commits in src/app/billing.py (a41c90e2)
       src/app/billing.py
   #2 ready       3x [gate-failure] recurring gate failure: pytest tests/test_billing.py::test_refund (7bc12d04)
       artifacts/gate.log:142
   #4 buffered   1/2 [duplicate-helper] JSON envelope assembled by hand in each subcommand (64bd5949)
       src/app/cli.py:63
   kepos backlog: 1 buffered, 2 ready, 0 promoted, 0 resolved, 0 dismissed (threshold 2) in /repo/.git/kepos/backlog.sqlite3
   ```

4. **Close the loop with `harden` or `refine`:**

   - Use **[`harden`](skills.md#harden)** on recurring mistakes (`#1`, `#2`) to make the
     bad state unrepresentable or add a deterministic check/test, delete any superseded
     `AGENTS.md` prose, and run `kepos backlog resolve ID --ref '#PR'`.
   - Use **[`refine`](skills.md#refine)** when instructions, docs, shims, or modules have
     bloated — prove each removal safe, run `kepos ratchet --tighten`, and resolve the
     backlog items you cleaned up.

### Optional: Opt-in LLM rules & discovery (`kepos retro --llm`)

When you want to track natural-language judgment lessons that deterministic regexes cannot
express, add [`[[retro.rules]]`](configuration.md#retro-rules) to `kepos.toml` and point
`~/.config/kepos/config.toml` at one or more [LLM backends](configuration.md#llm-backends)
(`agy`, `claude`, `codex`, `openai-compat`, or `command` with ordered failover):

```bash
kepos retro --llm --llm-dry-run          # preview exact redacted batches & prompts first
kepos retro --llm --backlog              # evaluate [[retro.rules]] + discover candidate rules
kepos retro --llm --rules-only           # evaluate existing [[retro.rules]] only
```

Grounded rule hits surface on their **1st occurrence** (`kind = "rule:<id>"`), and
uncovered friction prints as ready-to-paste `[[retro.rules]]` TOML blocks (`origin =
"learned"`) you can review and commit into `kepos.toml`.
