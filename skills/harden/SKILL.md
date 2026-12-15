---
name: harden
description: Use when a mistake, review correction, revert, gate failure, or ready `kepos backlog` smell recurs, or when an AGENTS.md rule describes something a tool could check. Elevates it up a strict subtract-first ladder — delete it or make the bad state unrepresentable, else a deterministic check, else a behavioral test — and deletes the superseded prose in the same change.
---

# harden

Turn a recurring mistake into structure so it cannot recur, then subtract the
instructions that structure makes redundant. A rule that lives only in prose is a
rule agents eventually miss; a rule the code, schema, or gate enforces costs no
context and cannot be forgotten.

## When to use

- `kepos backlog list --status ready` shows a smell seen at least `promote_threshold`
  times (default `2`).
- The same review correction, revert, fixup, or gate failure happens a second time.
- An `AGENTS.md`, `CLAUDE.md`, or `SKILL.md` line warns about something a tool could
  detect.

Smells you notice while working another ticket are out of scope: do not fix them
mid-PR. Record one sighting in the backlog and keep going; it is shared by every
worktree of the repository and never touches the Git tree:

```bash
kepos backlog add "JSON envelope assembled by hand in each subcommand" \
  --kind duplicate-helper --at src/app/cli.py:63
```

## The elevation ladder (strict order)

Start at rung 1 and take the first rung that prevents the whole class of mistake.
Never settle for a lower rung because it is quicker to write.

1. **Subtract, or make the bad state unrepresentable.** Delete the dead or redundant
   state, the duplicate helper, the second source of truth, the unused option.
   Otherwise reshape types, schema, or module boundaries so the mistake cannot be
   constructed or imported: enums or literal types instead of free strings, required
   fields instead of optional-plus-check, database `CHECK`/`UNIQUE`/foreign-key
   constraints, one constructor, one public module in front of private ones.
2. **Deterministic check.** If the bad state stays representable but is statically
   detectable, enforce it in the gate: a `kepos gate` ceiling or a tightened
   `kepos ratchet` baseline, stricter compiler or type-checker settings, a linter or
   AST rule. Its failure message names the exact replacement ("use `emit_json()` from
   `app.output`"), not only the violated rule.
3. **Behavioral test.** If only runtime behavior reveals it, add a test at the public
   boundary that fails on the real mistake.
4. **Prose or `[[retro.rules]]`, for judgment only.** Only a rule that needs human
   judgment and cannot be checked mechanically may stay prose: one concise line in the
   most local file loaded when it matters (a module docstring or skill before `AGENTS.md`),
   or a tracked `[[retro.rules]]` entry evaluated by `kepos retro --llm` (promote a
   `candidate-rule` backlog item here only if rungs 1–3 cannot enforce it). NEVER add an
   `AGENTS.md` warning or `[[retro.rules]]` entry for anything rungs 1–3 can enforce.

## Procedure

1. **Reproduce.** Find the real instance: the backlog evidence (`kepos backlog list
   --json`), the failing diff, the reverted commit. Name the general class of mistake,
   not just this instance.
2. **Pick the highest rung** that covers the whole class, and note in the PR why each
   higher rung does not apply.
3. **Prove it fails first.** Run the new enforcement against the real mistake (revert
   the fix locally, or a fixture holding the exact bad diff) and watch it fail with
   the intended message. A check that has never failed is unproven.
4. **Fix every current instance**, or record legacy excess once with
   `kepos ratchet --init` so it can only shrink (`kepos ratchet --tighten`). Never
   raise a ceiling, add inline suppressions, or split into `*_part2` modules to pass.
5. **Wire it into the repository gate** (`scripts/check`, CI) so every change runs it.
6. **Subtract the prose in the same commit.** When the enforcement supersedes an
   `AGENTS.md`, `CLAUDE.md`, `SKILL.md`, README rule, or `[[retro.rules]]` entry, delete
   that rule. Do not leave a pointer, a "now enforced by" note, or a softened restatement.
7. **Close the loop in the backlog.** `kepos backlog promote ID --ref '#N'` once the
   work is tracked; `kepos backlog resolve ID --ref '#PR'` once it lands, or
   `kepos backlog resolve ID --dismiss --note "why"` when it is not worth enforcing.
   A resolved smell that recurs reopens automatically: treat that as proof the rung
   chosen was too low.

## Anti-patterns

- A Rule-to-Enforcer table, an "enforced by X" registry, or any index of rules in
  `AGENTS.md`. The enforcer is the documentation; the prose is deleted.
- Keeping the old warning next to the new check "just in case".
- `NEVER`/`ALWAYS`/`IMPORTANT` prose for rules a tool can check.
- Tests that grep source files or documentation for phrases instead of exercising
  behavior.
- Making the gate green by raising `[ratchets]`, adding `noqa`, `type: ignore`, skips,
  or xfails, or moving code into numbered sibling modules.
- Failure messages that say what is wrong but not what to write instead.

## Done when

- The enforcement fails on the original mistake and passes on the fix.
- It runs in the repository gate on every change.
- The diff deletes every superseded prose rule (expect `-` lines in `AGENTS.md`).
- The backlog smell is promoted or resolved with a reference.
