# How ratchet records merge without conflicts

This report explains the optional **records layout** of [`kepos ratchet`](cli.md#kepos-ratchet):
why the default layout conflicts in Git, how one-file-per-change storage removes the
conflict, how `kepos gate` turns those files back into one number per target, why tight
branch points are required, and where the arithmetic stops being exact. To switch a
repository, go to [Migration](configuration.md#ratchet-records).

## Objective and tradeoffs

**Objective:** make the number of Git conflicts caused by ratchet bookkeeping zero, and
keep the *ceiling error* at zero on every passing tree. The ceiling error is the derived
ceiling minus the current measurement, in the metric's own unit. With a merged file of
902 lines, a ceiling of 902 has error 0 (`kepos gate` exits `0`). A ceiling of 890 has
error −12 (`kepos gate` exits `1` on the violation). A ceiling of 913 has error +11 (11
lines of **slack** above the 902-line measurement); in the records layout `kepos gate`
also exits `1` on slack and tells you to run `kepos ratchet --tighten` before the tree can
pass.

**What it trades away:**

- **Readability.** An effective ceiling is no longer one number in one file. Read it from
  `kepos gate --json` (`baselined[].baseline`).
- **Tightening discipline.** In the default inline layout, shrinking a file without
  running `kepos ratchet --tighten` only prints a hint. In the records layout, slack fails
  `kepos gate` (exit `1`) so no branch ever starts from an untightened override.
- **Files.** Each ratchet run that changes something adds one small file, and kepos never
  deletes one. 200 such runs leave 200 files.
- **Certainty of a conflict.** Two branches that touch the same target used to stop and
  ask a human. Now they add up. The [limits](#model-limits) list where adding is not
  exact and how `kepos gate` responds.

**Assumptions**, each revisited under [Model limits](#model-limits):

1. Edits on two branches are *disjoint*: neither adds nor removes lines the other also
   added or removed.
2. The size of a file at the branch point is known to the ratchet. Every passing tree in
   the records layout (and every tree produced by `kepos ratchet --migrate`) is *tight*,
   so this holds for any target that already has an override at the branch point — not for
   growth or shrinkage while a file sits at or below the configured ceiling, nor across a
   file rename.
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
of the SHA-256 of the LF-normalized text. Different content gives a different name, so two
branches never write different text to one path. Git merges two such directories by taking
the **set union**: `{r1, r2}` and `{r1, r3}` give `{r1, r2, r3}`.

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

### Step 2: keep branch points tight, then add the deltas

Write `B` for the **base**, the override in the policy file when the layout was enabled.
Those inline tables stay in place and kepos stops rewriting them. Within one lifetime of
an override, the derived value is

```text
override = B + sum(new - old, over the distinct changes for this target)
```

Addition is **commutative** and **associative** (order and grouping do not matter):
`900 − 200 + 10 = 900 + 10 − 200 = 710`. So the result depends only on *which* records
exist, not on merge order. Storing `new` alone would break this: one branch says 700, the
other 910, and neither `min` nor `max` nor "last one" gives 710.

Adding deltas is exact only when `B` (or the derived override at the branch point) equals
the file's actual measurement at the branch point — that is, when the branch point is
**tight** (zero slack). Suppose `src/x.py` shrank from 900 to 880 without tightening,
leaving 20 lines of slack (`900 − 880 = 20`). Because `--tighten` and `--allow-increase`
both tighten every slack target in the tree, two branches that each run `kepos ratchet` —
even if one only edits a line in `src/x.py` and the other only grows `src/y.py` — would
both record `900 → 880` (`−20`), and the merge would subtract that 20-line gap twice:
`900 − 20 − 20 = 860`, failing an 880-line file.

Because `kepos gate` never reads `.git`, it cannot look up the ancestor commit to detect
pre-existing slack at merge time. Instead, it makes untightened branch points
unrepresentable among passing trees:

1. `kepos ratchet --migrate` tightens any existing slack before freezing the inline tables.
2. In the records layout, `kepos gate` exits `1` whenever any override is above its
   current measurement (`tightenable` is non-empty), instructing you to run
   `kepos ratchet --tighten`.

Every commit that passes `kepos gate` is therefore a tight branch point.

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

### Step 4: close an override, reopen it in a new epoch, and carry earlier tightenings

When a file drops to the configured ceiling or below, `--tighten` closes its override. A
`remove` change stores the *measured* size, not the ceiling. From 900 down to 590 the
delta is −310. If another branch added 20 lines, the merged file has 610 lines and the
override is `900 − 310 + 20 = 610`: exact. Storing 600 instead would give 620.

The `remove` change also stores the `ceiling` it closed under (600). Within an epoch, the
override applies only above the *smallest* stored `ceiling`. With that single `remove`,
the threshold is 600, so lowering `max_lines` to 500 later does not revive the closed 590
override. Conversely, if `900 → 590` (ceiling 600) merged with `+20` to stay open at 610,
and the team later lowered `max_lines` to 500 and shrank the file to 590, `--tighten`
records `ceiling = 500` on `610 → 590`; `min(600, 500) = 500` keeps the live 590 override
instead of dropping it under the old 600.

After closing, the ratchet no longer sees the file's size; it may drift from 500 to 600
with nothing to record. A later raise cannot continue from 500. It starts a new
**epoch**, a numbered lifetime of the override. Epoch 0 starts from the policy file. An
`add` change starts epoch `state.epoch + 1` (1 on the first reopen, 2 on the second, and
so on), and its `old` starts from the configured ceiling. If two branches reopen a closed
target from 600 to 620 and 615, both write epoch 1 with `old = 600`, so the base is
counted once: `600 + 20 + 15 = 635`. Continuing from 500 would have given
`500 + 120 + 115 = 735` for a 635-line file.

Starting a new epoch must never discard a concurrent **tightening** recorded in an earlier
epoch. Suppose from 900 (ceiling 600), branch A deletes 400 lines (`remove: 900 → 500` in
epoch 0) and adds 350 lines (`add: 600 → 850` in epoch 1, delta +250), while branch B
deletes 100 lines (`tighten: 900 → 800` in epoch 0, delta −100). The merged file has
`900 − 400 + 350 − 100 = 750` lines. Ignoring epoch 0 would leave the limit at 850 and
let 100 lines enter without a reason.

To prevent that, each earlier epoch `e < E` passes forward its unabsorbed tightening
**carry** (`carry <= 0`):

- Compare epoch `e`'s derived value `value_e` against its closing **anchor** (the largest
  `new` among `remove` changes in epoch `e`, or if none closed it, the largest value
  reached in epoch `e`).
- On branch A alone, `value_0 = 900 − 400 = 500` equals `anchor_0 = 500`, so
  `carry = min(0, 500 − 500) = 0`.
- After merging branch B (whether B wrote an epoch 0 tightening record or tightened the
  inline table from 900 to 800 before migration), `value_0 = 400` sits 100 below
  `anchor_0 = 500`, so `carry = min(0, 400 − 500) = −100`.
- Epoch 1 adds `carry`: `600 + 250 − 100 = 750`, matching the 750-line merged file.
- If A and B merge while still closed (`400` lines, `carry = −100`) and a later branch
  reopens the file to 850, `add` shifts `old` and `new` by `−carry` (`700 → 950`, delta
  +250) so `700 + 250 − 100 = 850` does not subtract −100 twice; if epoch 1 later closes
  too, `value_1` equals `anchor_1` and resets `carry` to 0 for epoch 2. Any ignored
  positive surplus (`value_e > anchor_e`) in a stale epoch is drained when `kepos ratchet`
  next writes for that target so it cannot mask a later tightening.

### The complete rule

For one target:

1. `E` is the highest epoch among its changes, or 0 if there are none.
2. Sweep earlier epochs `e = 0 … E − 1` starting from `carry = 0`: for each non-empty
   epoch `e`, compute `value_e = base_e + sum(deltas in epoch e) + carry` (using `0` when
   an inline base was removed), set `anchor_e` to the largest `remove.new` in epoch `e`
   (else `max(base_e, raises)`), and update `carry = min(0, value_e − anchor_e)`.
3. At epoch `E`, the base is the policy file's override if `E = 0`, otherwise the smallest
   `old` among the `add` changes of epoch `E`. With no base there is no override.
4. The value is that base plus the deltas of the distinct changes of epoch `E`, plus
   `carry`.
5. If epoch `E` stores any `ceiling` values (on `remove`, or on `tighten` after a ceiling
   drop), the value must exceed the *smallest* stored `ceiling` (and always exceed 0);
   otherwise there is no override.
6. The limit is `max(configured ceiling, override)`, and in the records layout `kepos gate`
   passes (`0`) only when no measurement exceeds its limit *and* no active override exceeds
   its current measurement (`tightenable` is empty).

A [split filename](configuration.md#ratchet-baseline) uses the same rule with value 1 for
"allowed" and 0 for "not allowed".

## Worked scenarios

The configured ceiling is 600. Both branches start from the same tight branch point.
Branch A edits the file's top and branch B its bottom, and each runs `kepos ratchet`
before committing. "Override" is what the gate derives for the merged file; "none" means
no override applies.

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
merges that cleanly, the edit moves the epoch 0 base and is honored — both for an
old-style raise (`900 → 910` merged with a `−200` record gives `710`) and for an
old-style tightening across a close-and-reopen (`900 → 800` inline merged with
`900 → 500 → 850` gives `750`). Where it cannot be honored, it fails loudly:

- the old branch creates the first ratchet table: Git reports a conflict;
- it adds a first override for a target that a record also opened: epoch 1 wins, and the
  gate exits `1` if the merged file needs more;
- it shrinks a file without tightening inline: the merged tree has slack and `kepos gate`
  exits `1` until `kepos ratchet --tighten` runs;
- it drops the `layout` line while records exist: kepos exits `2`.

## Model limits

**Overlapping growth leaves slack, which fails the gate until tightened (assumption 1).**
Two branches from 900 add the same 6 lines, and one adds 1 more. The merged file has 907
lines, while the derived override is `900 + 7 + 6 = 913` (6 lines of slack). Because slack
is rejected in the records layout, `kepos gate` exits `1` (listing `913 → 907` as
tightenable and telling you to run `kepos ratchet --tighten`); running `--tighten` sets
907 so no unreasoned lines can be added and later branches start tight. An identical
*whole-file* result recorded from the same state has no slack, because it counts once.

**The same edit recorded from different states counts twice.** The fingerprint includes
the earlier records. If one branch merged another increase of the same target first, the
same +4 edit gets a different fingerprint (`900 + 5 + 4 + 4 = 913` for a 909-line file).
`kepos gate` exits `1` on the 4-line slack until `kepos ratchet --tighten` locks in 909.

**Overlapping shrinkage is too strict (assumption 1).** Two branches from 900 remove the
same 100 lines, and one removes 10 more. The merged file has 790 lines and the override is
`900 − 110 − 100 = 690`. `kepos gate` exits `1`; record the difference with
`--allow-increase --reason`. No limit rises above the real size.

**Growth below the ceiling is unknown (assumption 2).** From 590, branches adding 30 and
25 lines record +20 and +15 above 600. The merged 645-line file has a limit of 635 and
exits `1`. `kepos gate` does not read Git, so it cannot learn the 590; the error is always
on the strict side.

**Unrecorded shrinkage after closing can leave slack on merge, which fails the gate until
tightened (assumption 2).** Once a branch closes an override (`900 → 500`, `--tighten`),
shrinking further to 300 writes no record because 300 is already below 600 with no active
override. Merged with a concurrent +150 raise (`900 → 1050`), the 450-line merged file
derives override `900 − 400 + 150 = 650`. `kepos gate` exits `1` on that tightenable
override (`remove 650 → None`) until `kepos ratchet --tighten` clears it.

**File renames are keyed by path, not Git history (assumption 2).** If one branch renames
`src/legacy.py` (900 lines) to `src/renamed.py` (closing the old path and opening the new
path at 900) while another grows `src/legacy.py` by 10 lines to 910, Git merges the +10
into `src/renamed.py` (910 lines) while `src/renamed.py` keeps override 900. `kepos gate`
exits `1` (`910 > 900`) until reconciled with `kepos ratchet --allow-increase --reason`
(or `--tighten` if the other branch shrank the file).

**Records are tamper-evident, not tamper-proof (assumption 3).** An edited, renamed
(including to a hidden dotfile), symlinked, or malformed record exits `2`, as do
unexpected files in `kepos.ratchets/`, a non-directory or symlink at `kepos.ratchets`, and
a raising record without a reason. Honest limits remain:

- someone can write a new, consistent record by hand with a matching SHA-256 file name; it
  still requires a non-empty `reason` and appears in the diff;
- deleting a record is valid because `git revert` does it, so deleting a *tightening*
  record by hand raises the ceiling again (if that leaves slack above the file, `kepos gate`
  exits `1`);
- the inline base can be edited by hand, as in the default layout.

`kepos gate` does not read Git, so review of `kepos.ratchets/` and the policy file is the
safeguard for hand-authored records, deleted tightenings paired with growth, and inline
edits.

**Different configured ceilings (assumption 4).** If branches reopen a target under
different ceilings, the smallest `old` is the base. Starting from 500 lines, one branch at
ceiling 600 growing +120 (`600 → 620`, branch limit 620) and one lowering the ceiling to
500 and growing +20 (`500 → 520`, branch limit 520) merge to a 640-line file with derived
override `500 + 20 + 20 = 540` — 100 lines below the 640-line merged file (missing the
growth between the two ceilings, looser than 520 but stricter than 620 and the merged
file) — so `kepos gate` exits `1`.

**Stale-epoch raises are ignored while tightenings carry forward.** When one branch closes
and reopens a target, concurrent tightenings in earlier epochs carry forward (`carry <= 0`),
while concurrent *raises* in earlier epochs do not (`900 → 500 → 620` merged with
`900 → 910` derives 620 for the 630-line file and exits `1`). Likewise, if two branches
*both* close and reopen the same target independently, each non-maximum close `r.new <= C`
contributes `r.new − C <= 0`, erring only on the strict side.

**Records accumulate.** There is no compaction. Deleting folded records on one branch
while others still add to them would bring back the ordering problem this layout removes.

## Verifying the numbers

The scenario table is executable. The test suite reads it from this page, creates each
pair of branches in a real repository, merges them with plain `git merge` and
`git merge-tree --write-tree`, and compares every column. Separate tests cover every other
quoted figure (`880 / 860`, `750`, `870`, `907 / 913`, `909 / 913`, `690 / 790`, `540 / 640`,
`450 / 650`, `910 / 900` on rename, `590` after lowering the ceiling to `500`, `735` against
`635`, and the pre-migration merges):

```bash
python -m pytest tests/test_ratchet_merges.py tests/test_ratchet_records.py
```
