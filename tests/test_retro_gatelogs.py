"""Gate and test logs: signatures, flaky and slow checks, retry churn, and incremental reads."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import init_repo, kepos, write
from kepos.friction.gatesignatures import parse_runs
from retro_fixtures import by_kind, counts, retro

HEADER = "============================= test session starts ==============================\n"
TEST_A = "pytest tests/test_a.py::test_a"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo")


def run_log(*lines: str, summary: str = "1 failed in 0.40s") -> str:
    return HEADER + "".join(f"{line}\n" for line in lines) + f"=========== {summary} ===========\n"


def failing(duration: str = "0.40") -> str:
    return run_log("FAILED tests/test_a.py::test_a - assert 1 == 2", summary=f"1 failed in {duration}s")


def passing() -> str:
    return run_log("tests/test_a.py .", summary="1 passed in 0.30s")


def gate(repo: Path, capsys, monkeypatch, *logs: Path, extra: tuple[str, ...] = ()) -> dict:
    flags = [flag for log in logs for flag in ("--gate-log", str(log))]
    return retro(repo, capsys, monkeypatch, "--no-transcripts", *flags, *extra)


def aged(path: Path, minutes: int) -> Path:
    moment = path.stat().st_mtime - minutes * 60
    os.utime(path, (moment, moment))
    return path


@pytest.mark.parametrize(
    ("output", "signature"),
    [
        ("FAILED tests/test_a.py::test_a[x y-1] - boom", "pytest tests/test_a.py::test_a[x y-1]"),
        ("ERROR tests/test_a.py - ImportError", "pytest tests/test_a.py"),
        ("FAIL: test_total (tests.test_a.Totals.test_total)", "unittest tests.test_a.Totals.test_total"),
        ("src/a.py:10:5: E501 Line too long", "lint E501 src/a.py"),
        ("F401 [*] `os` imported but unused\n  --> src/a.py:1:8", "lint F401 src/a.py"),
        ('src/a.py:4: error: Incompatible types  [assignment]', "mypy assignment src/a.py"),
        ('  src/a.py:4:7 - error: Nope (reportGeneralTypeIssues)', "pyright reportGeneralTypeIssues src/a.py"),
        ("web/a.ts(3,7): error TS2345: Argument", "tsc TS2345 web/a.ts"),
        ("web/a.tsx:3:7 - error TS2322: Type", "tsc TS2322 web/a.tsx"),
        ("web/a.js\n  3:7  error  Unexpected var  no-var", "eslint no-var web/a.js"),
        ("--- FAIL: TestTotals (0.00s)", "go-test TestTotals"),
        ("test math::adds ... FAILED", "cargo-test math::adds"),
        ("error[E0308]: mismatched types", "rustc E0308"),
        ("  ● Cart › adds totals", "jest Cart › adds totals"),
        ("VIOLATION file-lines src/a.py: 700 lines > limit 600", "kepos file-lines src/a.py"),
        ("make: *** [Makefile:12: lint] Error 1", "make lint"),
    ],
)
def test_failure_signatures(output: str, signature: str) -> None:
    [run] = parse_runs(output.split("\n"), 1)
    assert list(run.failures) == [signature]


@pytest.mark.parametrize("noise", ["ERROR something went wrong", "error: could not connect", "3 passed in 1.00s"])
def test_prose_is_not_a_failure_signature(noise: str) -> None:
    [run] = parse_runs([noise], 1)
    assert run.failures == {}


def test_recurring_failures_ignore_line_numbers(repo, tmp_path, capsys, monkeypatch) -> None:
    first = aged(write(tmp_path, "one.log", "src/a.py:10:5: E501 Line too long (90 > 88)\n"), 20)
    second = write(tmp_path, "two.log", "src/a.py:42:1: E501 Line too long (101 > 88)\n")
    payload = gate(repo, capsys, monkeypatch, first, second)
    finding = by_kind(payload, "gate-failure")["lint E501 src/a.py"]
    assert finding["count"] == 2
    assert [e["line"] for e in finding["evidence"]] == [1, 1]
    assert finding["evidence"][-1]["log"].endswith("two.log")


def test_one_failure_listed_twice_in_a_run_counts_once(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", run_log("tests/test_a.py::test_a FAILED", "FAILED tests/test_a.py::test_a"))
    assert counts(gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1")))[("gate-failure", TEST_A)] == 1


def test_appended_runs_are_read_once(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", failing("0.40"))
    gate(repo, capsys, monkeypatch, log)
    with log.open("a") as handle:
        handle.write(failing("0.41"))
    payload = gate(repo, capsys, monkeypatch, log)
    assert payload["processed"]["gate_logs"] == {"files": 1, "lines": 3, "runs": 1}
    finding = by_kind(payload, "gate-failure")[TEST_A]
    assert (finding["count"], finding["new"]) == (2, 1)
    assert finding["evidence"][-1]["line"] == 5


def test_partial_last_line_waits_for_the_next_scan(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", "FAILED tests/test_a.py::te")
    first = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert first["findings"] == [] and first["processed"]["gate_logs"]["lines"] == 0
    with log.open("a") as handle:
        handle.write("st_a\n")
    second = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert counts(second) == {("gate-failure", TEST_A): 1}


def test_finished_log_without_a_newline_is_read_in_full(repo, tmp_path, capsys, monkeypatch) -> None:
    log = aged(write(tmp_path, "g.log", "FAILED tests/test_a.py::test_a"), 5)
    payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert counts(payload) == {("gate-failure", TEST_A): 1}


def test_copied_or_rotated_logs_are_not_recounted(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", failing())
    gate(repo, capsys, monkeypatch, log)
    copy = write(tmp_path, "g.log.1", failing())
    payload = gate(repo, capsys, monkeypatch, log, copy, extra=("--min-count", "1"))
    assert counts(payload)[("gate-failure", TEST_A)] == 1


def test_failure_that_returns_after_a_pass_is_counted_again(repo, tmp_path, capsys, monkeypatch) -> None:
    log = tmp_path / "g.log"
    for content in (failing(), passing(), failing()):
        log.write_text(content)
        payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert counts(payload) == {("gate-failure", TEST_A): 2}


def test_rerunning_with_unchanged_failures_is_retry_churn(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", failing("0.1") + failing("0.2") + failing("0.3"))
    churn = by_kind(gate(repo, capsys, monkeypatch, log), "gate-retry")
    [(key, finding)] = churn.items()
    assert key.startswith(f"unchanged failures re-run: {TEST_A} #") and finding["count"] == 2


def test_a_passing_run_ends_retry_churn(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", failing("0.1") + passing() + failing("0.2"))
    payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert by_kind(payload, "gate-retry") == {}


def test_explicit_retry_markers(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", "download failed, retrying (2 of 5)\ndownload failed, retrying (3 of 5)\n"
                "another attempt 1/5\n")
    payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert list(by_kind(payload, "gate-retry")) == ["download failed, retrying (N of N)"]


def test_flaky_tests_from_reruns_and_mixed_outcomes(repo, tmp_path, capsys, monkeypatch) -> None:
    first = aged(write(tmp_path, "one.log", run_log(
        "RERUN tests/test_a.py::test_a", "tests/test_b.py::test_b FAILED", "tests/test_b.py::test_b PASSED",
        summary="2 passed, 1 rerun in 0.5s")), 20)
    second = write(tmp_path, "two.log", run_log(
        "tests/test_a.py::test_a RERUN", "[gw1] [ 50%] FAILED tests/test_b.py::test_b",
        "[gw0] [100%] PASSED tests/test_b.py::test_b", summary="2 passed, 1 rerun in 0.6s"))
    flaky = by_kind(gate(repo, capsys, monkeypatch, first, second), "gate-flaky")
    assert {k: v["count"] for k, v in flaky.items()} == {TEST_A: 2, "pytest tests/test_b.py::test_b": 2}


def test_a_fix_between_runs_is_not_flakiness(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", run_log("tests/test_a.py::test_a FAILED")
                + run_log("tests/test_a.py::test_a PASSED", summary="1 passed in 0.2s"))
    assert by_kind(gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1")), "gate-flaky") == {}


def test_slow_tests_and_slow_runs(repo, tmp_path, capsys, monkeypatch) -> None:
    body = run_log("12.50s call     tests/test_a.py::test_a", "0.20s call     tests/test_a.py::test_quick",
                   summary="2 passed in 412.00s (0:06:52)")
    log = write(tmp_path, "g.log", body + body.replace("12.50s", "13.10s"))
    slow = by_kind(gate(repo, capsys, monkeypatch, log), "gate-slow")
    assert {k: v["count"] for k, v in slow.items()} == {TEST_A: 2, "whole test run": 2}


def test_directory_and_glob_arguments(repo, tmp_path, capsys, monkeypatch) -> None:
    aged(write(tmp_path, "logs/a.log", failing("0.1")), 10)
    write(tmp_path, "logs/b.log", failing("0.2"))
    for argument in (tmp_path / "logs", tmp_path / "logs" / "*.log"):
        payload = gate(repo, capsys, monkeypatch, argument, extra=("--full",))
        assert counts(payload)[("gate-failure", TEST_A)] == 2
    empty = gate(repo, capsys, monkeypatch, tmp_path / "logs" / "*.nothing")
    assert any("nothing matched" in note for note in empty["notes"])


def test_literal_paths_with_glob_characters(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "run [1]/gate[ci].log", failing())
    payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert counts(payload)[("gate-failure", TEST_A)] == 1


def test_configured_globs_are_scanned(repo, capsys, monkeypatch) -> None:
    write(repo, "kepos.toml", '[retro]\ngate_logs = ["artifacts/**/*.log"]\n')
    write(repo, "artifacts/ci/a.log", "src/a.py:1:1: E501 long\n")
    write(repo, "artifacts/b.log", "src/a.py:2:1: E501 long\n\n")
    payload = retro(repo, capsys, monkeypatch, "--no-transcripts")
    assert by_kind(payload, "gate-failure")["lint E501 src/a.py"]["count"] == 2


@pytest.mark.parametrize("pattern", ["/etc/*.log", "../other/*.log", "~/secrets.log", "a/../../b.log"])
def test_configured_globs_cannot_leave_the_workspace(repo, capsys, monkeypatch, pattern: str) -> None:
    write(repo, "kepos.toml", f'[retro]\ngate_logs = ["{pattern}"]\n')
    code, _, err = kepos(["retro"], repo, capsys, monkeypatch)
    assert code == 2 and "inside the workspace" in err


def test_configured_symlinks_out_of_the_workspace_are_skipped(repo, tmp_path, capsys, monkeypatch) -> None:
    outside = write(tmp_path, "private/outside.log", "FAILED tests/test_private.py::test_x\n")
    write(repo, "kepos.toml", '[retro]\ngate_logs = ["logs/*.log"]\n')
    (repo / "logs").mkdir()
    (repo / "logs" / "link.log").symlink_to(outside)
    payload = retro(repo, capsys, monkeypatch, "--no-transcripts", "--min-count", "1")
    assert payload["findings"] == []
    assert any("outside the workspace" in note for note in payload["notes"])


def test_ansi_and_workspace_paths_are_normalized(repo, tmp_path, capsys, monkeypatch) -> None:
    log = write(tmp_path, "g.log", f"\x1b[31m{repo}/src/a.py:1:1: E501 long\x1b[0m\n"
                "/ci/checkout/project/src/b.py:2:2: E501 long\n")
    payload = gate(repo, capsys, monkeypatch, log, extra=("--min-count", "1"))
    assert sorted(by_kind(payload, "gate-failure")) == ["lint E501 src/a.py", "lint E501 …/src/b.py"]
    assert "\x1b" not in str(payload) and str(repo) not in str(payload["findings"])
