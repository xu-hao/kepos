"""Ratchet records under plain Git merges: no conflicts, exact ceilings, and loud failure when not exact."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

from conftest import git
from ratchet_repo import CEILING, LEGACY, RatchetRepo, legacy_repo, lines, ratchet_current, resize

REPORT = Path(__file__).resolve().parents[1] / "docs" / "ratchet-records.md"
ADJACENT = [f"src/legacy_{letter}.py" for letter in "abcd"]


@pytest.fixture
def repo(tmp_path, capsys, monkeypatch) -> RatchetRepo:
    return RatchetRepo(tmp_path / "repo", capsys, monkeypatch)


def _branch(repo: RatchetRepo, name: str, deltas: dict[str, int], *, head: bool, reason: str | None = None) -> None:
    repo.switch("main")
    repo.switch(name, create=True)
    for path, delta in deltas.items():
        resize(repo, path, delta, head=head, tag=name)
    ratchet_current(repo, reason or f"{name} needs it")
    repo.commit(name)


def test_increases_of_unrelated_targets_merge_and_both_apply(repo) -> None:
    legacy_repo(repo, {path: 900 for path in ADJACENT})
    _branch(repo, "a", {ADJACENT[1]: 5}, head=True)
    _branch(repo, "b", {ADJACENT[2]: 7}, head=False)
    repo.merge("a", "b")
    assert repo.run("gate")["tightenable"] == []
    assert repo.ceilings() == {ADJACENT[0]: 900, ADJACENT[1]: 905, ADJACENT[2]: 907, ADJACENT[3]: 900}


@pytest.mark.parametrize("reasons", [("a needs it", "b needs it"), ("same reason", "same reason")])
def test_increases_of_the_same_target_add_up(repo, reasons) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: 1}, head=True, reason=reasons[0])
    _branch(repo, "b", {LEGACY: 1}, head=False, reason=reasons[1])
    repo.merge("a", "b")
    report = repo.run("gate")
    assert repo.ceilings() == {LEGACY: 902} and report["tightenable"] == []
    assert sorted(record["reason"] for record in repo.records().values()) == sorted(reasons)
    resize(repo, LEGACY, 1, head=False, tag="extra")
    repo.run("gate", expect=1)


def test_tightening_adjacent_targets_merges_where_inline_tables_conflict(repo) -> None:
    legacy_repo(repo, {path: 900 for path in ADJACENT}, migrate=False)
    _branch(repo, "inline-a", {ADJACENT[1]: -100}, head=True)
    _branch(repo, "inline-b", {ADJACENT[2]: -50}, head=False)
    assert not repo.merges("inline-a", "inline-b")  # control: these entries really are adjacent lines
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    _branch(repo, "a", {ADJACENT[1]: -100}, head=True)
    _branch(repo, "b", {ADJACENT[2]: -50}, head=False)
    repo.merge("a", "b")
    assert repo.run("gate")["tightenable"] == []
    assert repo.ceilings() == {ADJACENT[0]: 900, ADJACENT[1]: 800, ADJACENT[2]: 850, ADJACENT[3]: 900}


def test_merge_order_and_repeated_subsets_do_not_matter(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: 3}, head=True)
    _branch(repo, "b", {LEGACY: -20}, head=False)
    repo.switch("main")
    repo.switch("c", create=True)
    git(["merge", "-q", "--no-edit", "a"], repo.root)  # c already holds a's record
    repo.write("src/other.py", lines(CEILING + 1))
    repo.raise_to_current("c needs it")
    repo.commit("c")
    results = []
    for order in (("a", "b", "c"), ("c", "b", "a"), ("b", "a", "c")):
        repo.merge(*order)
        results.append(repo.ceilings())
        assert repo.run("gate")["tightenable"] == []
        repo.switch("main")
        git(["branch", "-q", "-D", "merged"], repo.root)
    assert results == [{LEGACY: 883, "src/other.py": CEILING + 1}] * 3


def test_same_edit_on_two_branches_counts_once(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    for name in ("a", "b"):
        repo.switch("main")
        repo.switch(name, create=True)
        resize(repo, LEGACY, 4, head=False, tag="shared")
        repo.raise_to_current(f"{name} explains it differently")
        repo.commit(name)
    repo.merge("a", "b")
    assert len(repo.records()) == 2  # both reasons stay on file
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {LEGACY: 904}


def test_identical_records_are_one_file(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    for name in ("a", "b"):
        repo.switch("main")
        repo.switch(name, create=True)
        resize(repo, LEGACY, -30, head=False, tag="shared")
        repo.run("ratchet", "--tighten")
        repo.commit(name)
    repo.merge("a", "b")
    assert len(repo.records()) == 1 and repo.run("gate")["tightenable"] == []
    assert repo.ceilings() == {LEGACY: 870}


def test_repeating_an_edit_later_counts_again(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    for delta in (1, -1, 1):
        resize(repo, LEGACY, delta, head=False, tag="again")
        ratchet_current(repo, "same reason")
        assert repo.run("gate")["tightenable"] == []
    assert repo.ceilings() == {LEGACY: 901} and len(repo.records()) == 3


def test_migrating_a_repo_with_slack_prevents_double_subtraction_on_merge(repo) -> None:
    legacy_repo(repo, {"src/x.py": 900, "src/y.py": 900}, migrate=False)
    resize(repo, "src/x.py", -20, head=False, tag="")
    repo.run("ratchet", "--migrate")
    repo.commit("migrated")
    repo.switch("a", create=True)
    repo.write("src/x.py", "x = 0\n" + "".join(repo.read("src/x.py").splitlines(keepends=True)[1:]))
    repo.run("ratchet", "--tighten")
    repo.commit("a")
    repo.switch("main")
    repo.switch("b", create=True)
    resize(repo, "src/y.py", 1, head=False, tag="y")
    repo.raise_to_current("y needs it")
    repo.commit("b")
    repo.merge("b", "a")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {"src/x.py": 880, "src/y.py": 901}


def test_stale_epoch_raise_re_recorded_after_reopen_never_absorbs_later_tightening(repo) -> None:
    legacy_repo(repo, {LEGACY: 750})
    _branch(repo, "a", {LEGACY: -308}, head=True)
    resize(repo, LEGACY, 162, head=True, tag="reopen")
    repo.raise_to_current("reopen")
    repo.commit("reopen")
    repo.switch("main")
    repo.switch("b", create=True)
    resize(repo, LEGACY, 306, head=False, tag="grow")
    repo.raise_to_current("grow")
    resize(repo, LEGACY, -30, head=False, tag="")
    repo.run("ratchet", "--tighten")
    repo.commit("b")
    repo.switch("a")
    repo.switch("ab", create=True)
    git(["merge", "-q", "--no-edit", "b"], repo.root)
    repo.raise_to_current("re-record b in epoch 1")
    repo.commit("ab")
    repo.switch("main")
    repo.switch("c", create=True)
    body = repo.read(LEGACY).splitlines(keepends=True)
    repo.write(LEGACY, "".join(body[:350] + body[615:]))  # middle 265 lines, disjoint from head and tail
    repo.run("ratchet", "--tighten")
    repo.commit("c")
    repo.merge("ab", "c")
    assert repo.read(LEGACY).count("\n") == 615
    assert (repo.ceilings().get(LEGACY) or CEILING) <= 615


def test_overlapping_growth_slack_fails_gate_until_tightened(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    for name, own in (("a", True), ("b", False)):
        repo.switch("main")
        repo.switch(name, create=True)
        resize(repo, LEGACY, 6, head=True, tag="shared")
        if own:
            resize(repo, LEGACY, 1, head=False, tag="own")
        repo.raise_to_current(name)
        repo.commit(name)
    repo.merge("a", "b")
    [slack] = repo.run("gate", expect=1)["tightenable"]
    assert (slack["old"], slack["new"]) == (913, 907)
    repo.run("ratchet", "--tighten")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 907}


def test_tightened_branch_point_merges_exact_across_review_slack_reproductions(repo) -> None:
    legacy_repo(repo, {"src/x.py": 900, "src/y.py": 900})
    resize(repo, "src/x.py", -20, head=False, tag="")
    repo.commit("shrink-without-tighten")
    repo.run("gate", expect=1)
    repo.run("ratchet", "--tighten")
    repo.commit("tight-branch-point")

    repo.switch("a0", create=True)
    repo.write("src/x.py", "x = 0\n" + "".join(repo.read("src/x.py").splitlines(keepends=True)[1:]))
    repo.run("ratchet", "--tighten")
    repo.commit("a0")
    repo.switch("main")
    repo.switch("b0", create=True)
    resize(repo, "src/y.py", 1, head=False, tag="y")
    repo.raise_to_current("y needs it")
    repo.commit("b0")
    repo.merge("b0", "a0")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {"src/x.py": 880, "src/y.py": 901}

    for index, (da, db, expected) in enumerate(((30, 30, 940), (-180, 30, 730), (-10, -5, 865)), start=1):
        repo.switch("main")
        git(["branch", "-q", "-D", "merged"], repo.root)
        _branch(repo, f"a{index}", {"src/x.py": da}, head=True)
        _branch(repo, f"b{index}", {"src/x.py": db}, head=False)
        repo.merge(f"a{index}", f"b{index}")
        assert repo.run("gate")["ok"] is True and repo.ceilings()["src/x.py"] == expected


def test_overlapping_shrinkage_fails_loudly_and_needs_a_reason(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    for name, own in (("a", True), ("b", False)):
        repo.switch("main")
        repo.switch(name, create=True)
        resize(repo, LEGACY, -100, head=True, tag="")
        if own:
            resize(repo, LEGACY, -10, head=False, tag="")
        repo.run("ratchet", "--tighten")
        repo.commit(name)
    repo.merge("a", "b")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["baseline"]) == (790, 690)
    repo.raise_to_current("both branches removed the same 100 lines")
    assert repo.ceilings() == {LEGACY: 790}


def test_concurrent_new_overrides_share_one_base(repo) -> None:
    legacy_repo(repo, {LEGACY: CEILING})
    _branch(repo, "a", {LEGACY: 20}, head=True)
    _branch(repo, "b", {LEGACY: 15}, head=False)
    repo.merge("a", "b")
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {LEGACY: 635}


def test_reopened_override_starts_from_the_ceiling_on_both_branches(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, -400, head=False, tag="")
    repo.run("ratchet", "--tighten")
    resize(repo, LEGACY, 100, head=False, tag="regrow")  # back to the ceiling: nothing to record
    assert repo.run("ratchet", "--tighten")["written"] is False
    repo.commit("closed")
    _branch(repo, "a", {LEGACY: 20}, head=True)
    _branch(repo, "b", {LEGACY: 15}, head=False)
    repo.merge("a", "b")
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {LEGACY: 635}


def test_reopening_under_different_ceilings_uses_the_smaller_base(repo) -> None:
    legacy_repo(repo, {LEGACY: 500})
    _branch(repo, "a", {LEGACY: 120}, head=True)
    repo.switch("main")
    repo.switch("b", create=True)
    repo.write("kepos.toml", repo.read("kepos.toml").replace(f"max_lines = {CEILING}", "max_lines = 500"))
    resize(repo, LEGACY, 20, head=False, tag="b")
    repo.raise_to_current("lower ceiling")
    repo.commit("b")
    repo.merge("a", "b")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["baseline"]) == (640, 540)


def test_raise_of_an_epoch_that_was_closed_and_reopened_elsewhere_is_loud(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: -400}, head=True)
    resize(repo, LEGACY, 120, head=True, tag="again")
    repo.raise_to_current("reopened")
    repo.commit("reopen")
    _branch(repo, "b", {LEGACY: 10}, head=False)
    repo.merge("a", "b")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["baseline"]) == (630, 620)


def test_tightening_is_preserved_when_another_branch_closes_and_reopens(repo) -> None:
    legacy_repo(repo, {"src/x.py": 900, "src/y.py": 900})
    _branch(repo, "a", {"src/x.py": -400}, head=True)
    resize(repo, "src/x.py", 350, head=True, tag="reopen")
    repo.raise_to_current("reopen")
    repo.commit("reopen")
    _branch(repo, "b", {"src/x.py": -100}, head=False)
    for order in (("b", "a"), ("a", "b")):
        repo.merge(*order)
        assert repo.read("src/x.py").count("\n") == 750
        assert repo.run("gate")["ok"] is True and repo.ceilings() == {"src/x.py": 750, "src/y.py": 900}
        resize(repo, "src/x.py", 1, head=False, tag="sneak1")
        repo.run("gate", expect=1)
        resize(repo, "src/x.py", 99, head=False, tag="sneak100")
        repo.run("gate", expect=1)
        git(["switch", "-q", "-f", "main"], repo.root)
        git(["branch", "-q", "-D", "merged"], repo.root)


def test_pre_migration_inline_tightening_is_preserved_across_close_and_reopen(repo) -> None:
    legacy_repo(repo, {LEGACY: 900, "src/z.py": 700}, migrate=False)
    _branch(repo, "old", {LEGACY: -100}, head=False)
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    _branch(repo, "new", {LEGACY: -400}, head=True)
    resize(repo, LEGACY, 350, head=True, tag="reopen")
    repo.raise_to_current("reopen")
    repo.commit("reopen")
    repo.merge("new", "old")
    assert repo.read(LEGACY).count("\n") == 750
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 750, "src/z.py": 700}
    resize(repo, LEGACY, 1, head=False, tag="sneak")
    repo.run("gate", expect=1)


def test_reopening_after_merging_close_and_tighten_does_not_double_subtract(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: -400}, head=True)
    _branch(repo, "b", {LEGACY: -100}, head=False)
    repo.switch("main")
    git(["merge", "-q", "--no-edit", "a"], repo.root)
    git(["merge", "-q", "--no-edit", "b"], repo.root)
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {}
    resize(repo, LEGACY, 200, head=False, tag="fill")
    assert repo.run("gate")["ok"] is True
    repo.commit("at-ceiling")
    _branch(repo, "c", {LEGACY: 20}, head=True)
    _branch(repo, "d", {LEGACY: 15}, head=False)
    repo.merge("c", "d")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 635}


def test_second_reopen_advances_to_epoch_two_and_preserves_epoch_one_tightening(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, -400, head=False, tag="")
    repo.run("ratchet", "--tighten")
    resize(repo, LEGACY, 200, head=False, tag="e1")
    repo.raise_to_current("epoch 1")
    repo.commit("epoch1")
    _branch(repo, "a", {LEGACY: -200}, head=True)
    resize(repo, LEGACY, 350, head=True, tag="e2")
    repo.raise_to_current("epoch 2")
    repo.commit("epoch2")
    _branch(repo, "b", {LEGACY: -50}, head=False)
    repo.merge("a", "b")
    assert repo.read(LEGACY).count("\n") == 800
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 800}


def test_unrecorded_shrinkage_after_close_merged_with_raise_fails_gate_until_tightened(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    repo.switch("a", create=True)
    resize(repo, LEGACY, -400, head=True, tag="")
    repo.run("ratchet", "--tighten")
    resize(repo, LEGACY, -200, head=True, tag="")
    assert repo.run("gate")["ok"] is True
    repo.commit("a")
    _branch(repo, "b", {LEGACY: 150}, head=False)
    repo.merge("a", "b")
    assert repo.read(LEGACY).count("\n") == 450
    [slack] = repo.run("gate", expect=1)["tightenable"]
    assert (slack["action"], slack["old"], slack["new"]) == ("remove", 650, None)
    repo.run("ratchet", "--tighten")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {}


def test_renamed_file_merged_with_growth_on_old_path_fails_strictly(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    repo.switch("a", create=True)
    git(["mv", LEGACY, "src/renamed.py"], repo.root)
    repo.raise_to_current("rename")
    repo.commit("a")
    _branch(repo, "b", {LEGACY: 10}, head=False)
    repo.merge("a", "b")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["path"], violation["value"], violation["limit"]) == ("src/renamed.py", 910, 900)


def test_same_edit_recorded_from_different_states_fails_gate_until_tightened(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: 5}, head=True)
    for name, start in (("b", "main"), ("c", "a")):
        repo.switch(start)
        repo.switch(name, create=True)
        resize(repo, LEGACY, 4, head=False, tag="shared")
        repo.raise_to_current(name)
        repo.commit(name)
    repo.merge("b", "c")
    [slack] = repo.run("gate", expect=1)["tightenable"]
    assert (slack["old"], slack["new"]) == (913, 909)
    repo.run("ratchet", "--tighten")
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 909}


def test_split_names_add_and_remove_across_branches(repo) -> None:
    legacy_repo(repo, {"src/old_part2.py": 1, "src/kept_part2.py": 1}, migrate=False)
    repo.run("ratchet", "--init")
    repo.run("ratchet", "--migrate")
    repo.commit("split names")
    repo.switch("a", create=True)
    (repo.root / "src/old_part2.py").unlink()
    repo.run("ratchet", "--tighten")
    repo.commit("a")
    repo.switch("main")
    repo.switch("b", create=True)
    repo.write("src/new_part2.py", "x = 1\n")
    repo.raise_to_current("temporary split")
    repo.commit("b")
    repo.merge("a", "b")
    report = repo.run("gate")
    assert {item["path"] for item in report["baselined"]} == {"src/kept_part2.py", "src/new_part2.py"}
    repo.write("src/old_part2.py", "x = 1\n")
    repo.run("gate", expect=1)


def test_reverting_a_merged_increase_withdraws_only_its_share(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    _branch(repo, "a", {LEGACY: 5}, head=True)
    _branch(repo, "b", {LEGACY: 7}, head=False)
    repo.merge("a", "b")
    git(["revert", "--no-edit", "a"], repo.root)
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {LEGACY: 907}


def test_pre_migration_changes_are_honored_after_a_clean_merge(repo) -> None:
    legacy_repo(repo, {LEGACY: 900, "src/z.py": 700}, migrate=False)
    _branch(repo, "old", {LEGACY: 10}, head=True, reason="raised the old way")
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    _branch(repo, "new", {LEGACY: -200}, head=False)
    repo.merge("new", "old")
    assert repo.run("gate")["tightenable"] == []
    assert repo.ceilings() == {LEGACY: 710, "src/z.py": 700}
    assert "raised the old way" in repo.read("kepos.toml")


def test_pre_migration_removal_never_revives_an_override(repo) -> None:
    legacy_repo(repo, {LEGACY: 900, "src/z.py": 700}, migrate=False)
    _branch(repo, "old", {LEGACY: -400}, head=True)
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    _branch(repo, "new", {LEGACY: 10}, head=False)
    repo.merge("new", "old")
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {"src/z.py": 700}
    resize(repo, LEGACY, 91, head=False, tag="regrow")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["limit"]) == (601, CEILING)


def test_pre_migration_first_raise_shadowed_by_a_record_is_a_loud_violation(repo) -> None:
    legacy_repo(repo, {LEGACY: CEILING, "src/z.py": 700}, migrate=False)
    _branch(repo, "old", {LEGACY: 10}, head=True)
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    _branch(repo, "new", {LEGACY: 5}, head=False)
    repo.merge("new", "old")
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["baseline"]) == (615, 605)


def test_pre_migration_branch_that_creates_the_table_conflicts_loudly(repo) -> None:
    legacy_repo(repo, {LEGACY: CEILING}, migrate=False)
    _branch(repo, "old", {LEGACY: 10}, head=True)
    repo.switch("main")
    repo.run("ratchet", "--migrate")
    repo.commit("migrate")
    assert not repo.merges("main", "old")


def _scenarios() -> list[list[str]]:
    """Rows of the report's scenario table, so its published numbers are replayed on real branches."""

    text = REPORT.read_text(encoding="utf-8")
    table = text.split("<!-- scenarios:begin -->")[1].split("<!-- scenarios:end -->")[0]
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in table.strip().splitlines()[2:]]
    assert len(rows) >= 8
    return rows


@pytest.mark.parametrize("row", _scenarios(), ids=lambda row: re.sub(r"\W+", "-", row[0]))
def test_report_scenarios_match_the_implementation(repo, row) -> None:
    _, start, a, b, size, override, limit, verdict = row
    legacy_repo(repo, {LEGACY: int(start)})
    _branch(repo, "a", {LEGACY: int(a)}, head=True)
    _branch(repo, "b", {LEGACY: int(b)}, head=False)
    repo.merge("a", "b")
    report = repo.gate()
    assert repo.read(LEGACY).count("\n") == int(size)
    found = repo.ceilings().get(LEGACY)
    assert (str(found) if found is not None else "none") == override
    assert max(CEILING, found or 0) == int(limit)
    assert ("pass" if report["ok"] else "violation") == verdict
