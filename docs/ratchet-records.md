# How ratchet records merge without conflicts

This report explains the optional **records layout** of [`kepos ratchet`](cli.md#kepos-ratchet):
why the default layout conflicts in Git, how one-file-per-change storage removes the
conflict, how `kepos gate` turns those files back into one number per target, and where
the arithmetic stops being exact. To switch a repository, go to
[Migration](configuration.md#ratchet-records).

## Objective and tradeoffs

**Objective:** make the number of Git conflicts caused by ratchet bookkeeping zero, and
keep the *ceiling error* as small as possible. The ceiling error is the merged ceiling
minus the merged measurement, in the metric's own unit. With a merged file of 902 lines,
a ceiling of 902 has error 0. A ceiling of 913 has error +11: 11 lines could be added
without anyone giving a reason. A ceiling of 890 has error −12 and the gate fails.

**What it trades away:**

- **Readability.** An effective ceiling is no longer one number in one file. Read it from
  `kepos gate --json` (`baselined[].baseline`).
- **Files.** Each ratchet run that changes something adds one small file, and kepos never
  deletes one. 200 such runs leave 200 files.
- **Certainty of a conflict.** Two branches that touch the same target used to stop and
  ask a human. Now they add up. The [limits](#model-limits) list where adding is wrong.

**Assumptions**, each revisited under [Model limits](#model-limits):

1. Edits on two branches are *disjoint*: neither adds nor removes lines the other also
   added or removed.
2. The size of a file at the branch point is known to the ratchet. This holds for a file
   that already has an override, not for one below the configured ceiling.
3. Records are written by `kepos ratchet` and committed with the change they describe.
4. The configured ceiling is the same on both branches.

## The problem, from the smallest case

A **target** is one measured thing: a category, a key, and a metric, such as
`files`, `src/legacy.py`, `lines`. The **configured ceiling** is the repository-wide limit,
600 lines in every example here. An **override** is the recorded exception for one target,
such as 900 for a legacy file. The **limit** the gate enforces is the larger of the two:
`max(600, 900) = 900`.

Git's **three-way merge** compares both branches with their common ancestor, region by
region. It cannot combine two different edits to the same or directly adjacent lines. In
the default *inline* layout:

- every audited increase is appended to one `increases` array, so any two increases edit
  the same place;
- the overrides of `src/legacy_b.py` and `src/legacy_c.py` are neighboring lines, so two
  unrelated cleanups conflict too.

Suppose both branches start at 900 and each adds one line. Each branch writes
`lines = 901`. The right answer for the merged file is 902, which appears on neither
branch. Choosing a side cannot work. The information a merge needs is the **delta**, the
signed change: +1 and +1.

## Derivation

### Step 1: one file per change

Each `kepos ratchet` run that changes something writes one **record** into
`kepos.ratchets/`. The file name is a **content hash**: the first 32 hexadecimal digits
of the SHA-256 of the text. Different content gives a different name, so two branches
never write different text to one path. Git merges two such directories by taking the
**set union**: `{r1, r2}` and `{r1, r3}` give `{r1, r2, r3}`.

```toml
format = "kepos-ratchet-record-v1"
reason = "vendored parser lands before the split"

[[changes]]
category = "files"
key = "src/legacy.py"
metric = "lines"
action = "increase"
epoch = 0
old = 900
new = 910
edit = "5a0c1f77e2b94d38"
```

### Step 2: add the deltas

Write `B` for the **base**, the override in the policy file when the layout was enabled.
Those inline tables stay in place and kepos stops rewriting them. The override is

```text
override = B + sum(new - old, over the distinct changes for this target)
```

Addition is **commutative** and **associative** (order and grouping do not matter):
`900 − 200 + 10 = 900 + 10 − 200 = 710`. So the result depends only on *which* records
exist, not on merge order. Storing `new` alone would break this: one branch says 700, the
other 910, and neither `min` nor `max` nor "last one" gives 710.

### Step 3: count one edit once

A cleanup may reach two branches, for example by cherry-pick. A shrink from 900 to 870
counted twice gives 840, and the merged 870-line file fails the gate.

Each change therefore carries `edit`, a fingerprint of two things: the changes already
recorded for the target, and the file's content after the edit. Changes that agree in
every field are one change.

| Two branches from 900 | `edit` | Counted | Override |
| --- | --- | --- | --- |
| Both remove the same 30 lines | equal | once | 870 |
| One adds a line at the top, one at the bottom | differs: the contents differ | twice | 902 |

Both halves of the fingerprint are needed. Without the content, the second row counts
once: 901 for a 902-line file. Without the earlier changes, adding a line, removing it,
and adding it again on *one* branch repeats the first change exactly, giving
`900 + 1 − 1 = 900` for a 901-line file. The reason is not part of the comparison, so the
same edit with two explanations counts once and both explanations stay on file.

### Step 4: close an override, and reopen it in a new epoch

When a file drops to the configured ceiling or below, `--tighten` closes its override. A
`remove` change stores the *measured* size, not the ceiling. From 900 down to 590 the
delta is −310. If another branch added 20 lines, the merged file has 610 lines and the
override is `900 − 310 + 20 = 610`: exact. Storing 600 instead would give 620.

The change also stores the `ceiling` it closed at (600). The override applies again only
if its value exceeds that number. Without this, lowering the configured ceiling to 500
later would bring back a forgotten override of 590.

After closing, the ratchet no longer sees the file's size; it may drift from 500 to 600
with nothing to record. A later raise cannot continue from 500. It starts a new
**epoch**, a numbered lifetime of the override. Epoch 0 starts from the policy file. An
`add` change starts the next one, and its `old` is the configured ceiling. Only the
highest epoch counts. If two branches reopen the target to 620 and 615, both write
epoch 1 with `old = 600`, so the base is counted once: `600 + 20 + 15 = 635`. Continuing
from 500 would have given `500 + 120 + 115 = 735` for a 635-line file.

### The complete rule

For one target:

1. `E` is the highest epoch among its changes, or 0 if there are none.
2. The base is the policy file's override if `E = 0`, otherwise the smallest `old` among
   the `add` changes of epoch `E`. With no base there is no override.
3. The value is the base plus the deltas of the distinct changes of epoch `E`.
4. If epoch `E` has `remove` changes, the value must exceed the largest `ceiling` they
   store. Otherwise there is no override. A value of 0 or less is never an override.
5. The limit is the larger of the configured ceiling and the override.

A [split filename](configuration.md#ratchet-baseline) uses the same rule with value 1 for
"allowed" and 0 for "not allowed".

## Worked scenarios

The configured ceiling is 600. Both branches start from the same file. Branch A edits its
top and branch B its bottom, and each runs `kepos ratchet` before committing. "Override"
is what the gate applies to the merged file; "none" means the file is within the
configured ceiling or has no override.

<!-- scenarios:begin -->
| Scenario | Start | A | B | Merged size | Override | Limit | Gate |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Nothing changes | 900 | 0 | 0 | 900 | 900 | 900 | pass |
| Both grow | 900 | +1 | +1 | 902 | 902 | 902 | pass |
| One shrinks, one grows | 900 | -200 | +10 | 710 | 710 | 710 | pass |
| Both shrink | 900 | -100 | -50 | 750 | 750 | 750 | pass |
| One closes, one grows | 900 | -400 | +10 | 510 | none | 600 | pass |
| Closed by one, still needed after merge | 900 | -310 | +20 | 610 | 610 | 610 | pass |
| Two first overrides from exactly the ceiling | 600 | +20 | +15 | 635 | 635 | 635 | pass |
| Two first overrides from below the ceiling | 590 | +30 | +25 | 645 | 635 | 635 | violation |
| Growth within the ceiling | 500 | +50 | +40 | 590 | none | 600 | pass |
| Each fits, the sum does not | 560 | +30 | +30 | 620 | none | 600 | violation |
<!-- scenarios:end -->

**When the mechanism must not act.** In "Nothing changes" and "Growth within the ceiling"
no record is written. In "Each fits, the sum does not" neither branch asked for an
exception, so the merge must not invent one. The gate fails, as it would without a ratchet.

**Cold start.** With no records and no inline overrides, every limit is the configured
ceiling. `kepos ratchet --init` writes the first baseline into the policy file in either
layout, once.

**Recovery.** `git revert` of a merged +5 increase deletes its record. The rest still adds
up: `900 + 5 + 7` becomes `900 + 7 = 907`.

**Branches from before the migration.** An old branch edits the inline tables. If Git
merges that cleanly, the edit moves the epoch 0 base and is honored: an old-style raise
from 900 to 910 and a new record of −200 give 710. Where it cannot be honored, it is loud:

- the old branch creates the first ratchet table: Git reports a conflict;
- it adds an override for a target that a record already reopened: the record's epoch
  wins, and the gate fails if the merged file needs more;
- it drops the `layout` line while records exist: kepos exits `2`.

## Model limits

**Overlapping growth leaves slack (assumption 1).** Two branches from 900 add the same 6
lines, and one adds 1 more. The merged file has 907 lines, but the override is
`900 + 7 + 6 = 913`. The error is the size of the overlap, 6 lines here. The gate passes
and lists the target as tightenable; `kepos ratchet --tighten` sets 907. Nothing forces
that run, so until then 6 lines can be added without a reason. An identical *whole-file*
result recorded from the same state has no slack, because it counts once.

**The same edit recorded from different states counts twice.** The fingerprint includes
the earlier records. If one branch merged another increase of the same target first, the
same edit gets a different fingerprint and leaves slack equal to that edit.

**Overlapping shrinkage is too strict (assumption 1).** Two branches from 900 remove the
same 100 lines, and one removes 10 more. The merged file has 790 lines and the override is
`900 − 110 − 100 = 690`. The gate exits `1`. Record the difference with
`--allow-increase --reason`; no limit rises above the real size.

**Growth below the ceiling is unknown (assumption 2).** From 590, branches adding 30 and
25 lines record +20 and +15 above 600. The merged 645-line file has a limit of 635 and
fails. kepos does not read Git, so it cannot learn the 590. The error is always on the
strict side.

**Records are tamper-evident, not tamper-proof (assumption 3).** An edited, renamed, or
malformed record exits `2`, as does a raising record without a reason. But:

- someone can write a new, consistent record by hand with a matching name. It still needs
  a reason and shows up in the diff;
- deleting a record is a valid operation, because `git revert` does it. Deleting a
  *tightening* record raises the ceiling again;
- the inline base can be edited by hand, as in the default layout.

`kepos gate` does not read Git, so it cannot detect the last two. The safeguard is review
of `kepos.ratchets/` and the policy file. Nothing in kepos bounds this.

**Different configured ceilings (assumption 4).** If branches reopen a target under
different ceilings, the smallest `old` is the base. For 600 → 620 and 500 → 520 that gives
`500 + 20 + 20 = 540`, stricter than either branch, and the gate fails if the file is
larger.

**A stale epoch is ignored.** If one branch closes and reopens a target while another
raises the old epoch, only the new epoch counts. The gate fails if the merged file needs
the other raise.

**Records accumulate.** There is no compaction. Deleting folded records on one branch
while others still add to them would bring back the ordering problem this layout removes.

## Verifying the numbers

The scenario table is executable. The test suite reads it from this page, creates each
pair of branches in a real repository, merges them with plain `git merge` and
`git merge-tree --write-tree`, and compares every column. Separate tests cover the other
quoted cases (870, 907, 913, 690, 735 against 635, and the pre-migration merges):

```bash
python -m pytest tests/test_ratchet_merges.py tests/test_ratchet_records.py
```
