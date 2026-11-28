"""Git mining: fix and revert hotspots, fixup bursts, distant coupling, and added suppressions."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import git, init_repo, write
from kepos.check import run_check
from kepos.friction.githistory import classify_subject, distant, is_test_path
from scan_fixtures import by_kind, commit, counts, scan


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo")


def mine(repo: Path, capsys, monkeypatch, *args: str) -> dict:
    return scan(repo, capsys, monkeypatch, "--no-transcripts", *args)


def day(number: int, hour: int = 0) -> str:
    return f"2026-02-{number:02d}T{hour:02d}:00:00Z"


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("fix: off by one", "fix"),
        ("fix(parser)!: handle tabs", "fix"),
        ("Fixes crash on empty input", "fix"),
        ("hotfix the release", "fix"),
        ("Repair a regression in totals", "fix"),
        ("fixup! add parser", "fixup"),
        ("squash! add parser", "fixup"),
        ('Revert "add parser"', "revert"),
        ("revert: add parser", "revert"),
        ("Add fixtures for the parser", None),
        ("Rename prefix handling", None),
        ("Add parser", None),
    ],
)
def test_classify_subject(subject: str, expected: str | None) -> None:
    assert classify_subject(subject) == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("backend/api/a.py", "frontend/ui/b.ts", True),
        ("src/app/billing/a.py", "src/app/auth/b.py", True),
        ("packages/a/src/x.ts", "packages/b/src/y.ts", True),
        ("src/pkg/a.py", "src/pkg/b.py", False),
        ("src/pkg/a.py", "src/pkg/sub/b.py", False),
        ("setup.py", "src/pkg/b.py", False),
        ("a/b/c/x.py", "a/b/d/y.py", False),
    ],
)
def test_distant_modules(first: str, second: str, expected: bool) -> None:
    assert distant(first, second) is expected
    assert distant(second, first) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [("tests/a.py", True), ("pkg/test_a.py", True), ("pkg/a_test.go", True), ("web/a.spec.ts", True),
     ("src/testing_tools.py", False), ("src/contest.py", False)],
)
def test_is_test_path(path: str, expected: bool) -> None:
    assert is_test_path(path) is expected


def test_fix_density_counts_fixes_reverts_and_fixups(repo, capsys, monkeypatch) -> None:
    for number, subject in enumerate(
        ["add", "extend", "fix: one", 'Revert "extend"', "fixup! add", "tidy"], start=1
    ):
        commit(repo, subject, {"src/core.py": f"v = {number}\n"}, monkeypatch, day(number * 3))
    hotspot = by_kind(mine(repo, capsys, monkeypatch), "fix-hotspot")["src/core.py"]
    assert hotspot["count"] == 3
    assert hotspot["metrics"] == {"fix": 1, "revert": 1, "fixup": 1, "touches": 6, "density": 0.5}
    assert hotspot["title"] == "src/core.py: 3 fix/revert commits of 6 touching it (50%)"
    assert hotspot["first_seen"] == day(9) and hotspot["last_seen"] == day(15)
    assert {e["path"] for e in hotspot["evidence"]} == {"src/core.py"}
    assert hotspot["evidence"][-1]["excerpt"] == "fixup! add"


def test_changelog_docs_and_tests_are_not_hotspots(repo, capsys, monkeypatch) -> None:
    for number in (1, 2, 3):
        files = {"CHANGELOG.md": f"{number}\n", "tests/test_a.py": f"v = {number}\n", "src/a.py": f"v = {number}\n"}
        commit(repo, f"fix: {number}", files, monkeypatch, day(number * 3))
    assert list(by_kind(mine(repo, capsys, monkeypatch), "fix-hotspot")) == ["src/a.py"]


def test_configured_excludes_apply(repo, capsys, monkeypatch) -> None:
    write(repo, "kepos.toml", '[files]\nexclude = ["vendor"]\n')
    for number in (1, 2):
        commit(repo, f"fix: {number}", {"vendor/lib/a.py": f"v = {number}\n"}, monkeypatch, day(number * 3))
    assert by_kind(mine(repo, capsys, monkeypatch), "fix-hotspot") == {}


def test_fixup_burst_needs_a_fix_soon_after_a_change(repo, capsys, monkeypatch) -> None:
    commit(repo, "add a and b", {"a.py": "v = 0\n", "b.py": "v = 0\n"}, monkeypatch, day(1))
    commit(repo, "fix: a soon", {"a.py": "v = 1\n"}, monkeypatch, day(1, 2))
    commit(repo, "fix: a again", {"a.py": "v = 2\n"}, monkeypatch, day(1, 5))
    commit(repo, "fix: b much later", {"b.py": "v = 1\n"}, monkeypatch, day(8))
    commit(repo, "fix: b even later", {"b.py": "v = 2\n"}, monkeypatch, day(20))
    payload = mine(repo, capsys, monkeypatch)
    assert {k: v["count"] for k, v in by_kind(payload, "fixup-burst").items()} == {"a.py": 2}


def test_fixup_burst_spans_two_scans(repo, capsys, monkeypatch) -> None:
    commit(repo, "add", {"a.py": "v = 0\n"}, monkeypatch, day(1))
    mine(repo, capsys, monkeypatch)
    for hour in (1, 2):
        commit(repo, f"fix: {hour}", {"a.py": f"v = {hour}\n"}, monkeypatch, day(1, hour))
        payload = mine(repo, capsys, monkeypatch)
    assert counts(payload)[("fixup-burst", "a.py")] == 2


def test_distant_modules_changing_together_are_coupled(repo, capsys, monkeypatch) -> None:
    for number in (1, 2):
        files = {"api/handlers/a.py": f"v = {number}\n", "worker/jobs/b.py": f"v = {number}\n",
                 "api/handlers/c.py": f"v = {number}\n", "tests/test_a.py": f"v = {number}\n"}
        commit(repo, f"change {number}", files, monkeypatch, day(number * 3))
    coupled = by_kind(mine(repo, capsys, monkeypatch), "co-change")
    assert sorted(coupled) == ["api/handlers/a.py <-> worker/jobs/b.py", "api/handlers/c.py <-> worker/jobs/b.py"]
    assert {v["count"] for v in coupled.values()} == {2}


def test_sweeping_commits_do_not_create_coupling(repo, capsys, monkeypatch) -> None:
    for number in (1, 2):
        files = {f"m{i}/x/f.py": f"v = {number}\n" for i in range(14)}
        commit(repo, f"sweep {number}", files, monkeypatch, day(number * 3))
    assert by_kind(mine(repo, capsys, monkeypatch), "co-change") == {}


def test_added_inline_suppressions_spike(repo, capsys, monkeypatch) -> None:
    body = "import os  # noqa: F401\nx = 1  # type: ignore\ny = 2  # noqa\n"
    commit(repo, "quiet the linter", {"src/a.py": body}, monkeypatch, day(1))
    commit(repo, "quiet the web too", {"web/a.ts": "// eslint-disable-next-line\nconst a = 1;\n"}, monkeypatch, day(2))
    commit(repo, "skip tests", {"tests/test_a.py": "import pytest\n\n@pytest.mark.skip\ndef test_a(): pass\n"
                                "\n@pytest.mark.skip\ndef test_b(): pass\n"}, monkeypatch, day(3))
    spikes = by_kind(mine(repo, capsys, monkeypatch), "suppression-added")
    assert {k: v["count"] for k, v in spikes.items()} == {"noqa": 2, "pytest-skip": 2}
    assert spikes["noqa"]["evidence"][0]["path"] == "src/a.py"
    assert spikes["noqa"]["title"] == "2 net inline noqa suppression(s) added by commits"
    everything = mine(repo, capsys, monkeypatch, "--full", "--min-count", "1")
    assert set(by_kind(everything, "suppression-added")) == {"noqa", "pytest-skip", "type-ignore", "eslint-disable"}


def test_moved_removed_and_quoted_markers_are_not_new_suppressions(repo, capsys, monkeypatch) -> None:
    marked = "import os  # noqa\nimport re  # noqa\n"
    commit(repo, "baseline", {"src/a.py": marked}, monkeypatch, day(1))
    mine(repo, capsys, monkeypatch)
    commit(repo, "move", {"src/a.py": "", "src/b.py": marked}, monkeypatch, day(2))
    commit(repo, "mention", {"src/c.py": 'HELP = "add # noqa or pytest.mark.skip"\n',
                             "README.md": "Use `# noqa` sparingly. # noqa\n"}, monkeypatch, day(3))
    git(["rm", "-q", "src/b.py"], repo)
    git(["commit", "-q", "-m", "delete"], repo)
    payload = mine(repo, capsys, monkeypatch, "--min-count", "1")
    assert payload["processed"]["git"] == {"commits": 3}
    # Only the baseline's two additions remain counted; the later commits added none.
    noqa = by_kind(payload, "suppression-added")["noqa"]
    assert (noqa["count"], noqa["new"]) == (2, 0)
    assert list(by_kind(payload, "suppression-added")) == ["noqa"]


def test_suppression_kinds_follow_policy(repo, capsys, monkeypatch) -> None:
    write(repo, "kepos.toml", '[suppressions]\nkinds = ["type-ignore"]\n')
    commit(repo, "quiet", {"a.py": "a = 1  # noqa\nb = 2  # noqa\nc = 3  # type: ignore\n"}, monkeypatch, day(1))
    spikes = by_kind(mine(repo, capsys, monkeypatch, "--min-count", "1"), "suppression-added")
    assert list(spikes) == ["type-ignore"]


def test_markers_inside_multi_line_strings_are_not_suppressions(repo, capsys, monkeypatch) -> None:
    fixture = '''FIXTURE = """
import os  # noqa
x = 1  # type: ignore
@pytest.mark.skip
"""
'''
    commit(repo, "add fixtures", {"tests/test_a.py": fixture}, monkeypatch, day(1))
    commit(repo, "edit inside the string", {"tests/test_a.py": fixture.replace("x = 1", "y = 2  # noqa")},
           monkeypatch, day(2))
    assert by_kind(mine(repo, capsys, monkeypatch, "--min-count", "1"), "suppression-added") == {}


def test_mined_additions_agree_with_kepos_check(repo, capsys, monkeypatch) -> None:
    files = {
        "src/a.py": "import os  # noqa\nHELP = '# noqa'\n# don't worry, noqa\n",
        "src/broken.py": "def (:\n    pass  # type: ignore\n",
        "web/a.ts": "// @ts-ignore\nconst s = 'eslint-disable';\n",
    }
    commit(repo, "mixed", files, monkeypatch, day(1))
    mined = by_kind(mine(repo, capsys, monkeypatch, "--min-count", "1"), "suppression-added")
    checked: dict[str, int] = {}
    for measurement in run_check(repo).scan.measurements:
        if measurement.category == "suppressions":
            checked[measurement.metric] = checked.get(measurement.metric, 0) + measurement.value
    assert {kind: item["count"] for kind, item in mined.items()} == checked
    assert checked == {"noqa": 2, "type-ignore": 1, "ts-ignore": 1, "eslint-disable": 1}


def test_paths_with_spaces_and_unicode(repo, capsys, monkeypatch) -> None:
    for number in (1, 2):
        commit(repo, f"fix: {number}", {"src/héllo world.py": f"v = {number}  # noqa\n" * number},
               monkeypatch, day(number * 3))
    payload = mine(repo, capsys, monkeypatch)
    assert counts(payload)[("fix-hotspot", "src/héllo world.py")] == 2
    assert by_kind(payload, "suppression-added")["noqa"]["evidence"][-1]["path"] == "src/héllo world.py"


def test_merge_commits_are_not_double_counted(repo, capsys, monkeypatch) -> None:
    git(["checkout", "-q", "-b", "side"], repo)
    for number in (1, 2):
        commit(repo, f"fix: side {number}", {"a.py": f"v = {number}\n"}, monkeypatch, day(number * 3))
    git(["checkout", "-q", "main"], repo)
    git(["merge", "-q", "--no-ff", "-m", "Merge fix branch", "side"], repo)
    payload = mine(repo, capsys, monkeypatch)
    assert payload["processed"]["git"] == {"commits": 3}
    assert counts(payload)[("fix-hotspot", "a.py")] == 2


def test_repository_git_config_cannot_inject_diff_programs(repo, tmp_path, capsys, monkeypatch) -> None:
    marker = tmp_path / "ran"
    tool = write(tmp_path, "tool.sh", f"#!/bin/sh\ntouch {marker}\n")
    tool.chmod(0o755)
    git(["config", "diff.external", str(tool)], repo)
    git(["config", "diff.noprefix", "true"], repo)
    commit(repo, "quiet", {"src/a.py": "a = 1  # noqa\nb = 2  # noqa\n"}, monkeypatch, day(1))
    payload = mine(repo, capsys, monkeypatch)
    assert counts(payload)[("suppression-added", "noqa")] == 2
    assert not marker.exists()
