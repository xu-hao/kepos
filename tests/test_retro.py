"""``kepos retro`` at the CLI boundary: watermarks, windows, state placement, and the backlog hook."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from conftest import git, init_repo, isolated_env, kepos, run_module, write
from retro_fixtures import Claude, backlogged, by_kind, commit, counts, jsonl, retro

FAILED = "FAILED tests/test_app.py::test_total - AssertionError: 1 != 2\n"
HOTSPOT = ("fix-hotspot", "src/app.py")
GATE = ("gate-failure", "pytest tests/test_app.py::test_total")
COMMAND = ("command-failure", "pytest")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Claude]:
    """A repository with two fixes, a gate log with one failing run, and a failing session."""

    repo = init_repo(tmp_path / "repo")
    commit(repo, "add app", {"src/app.py": "a = 0\n"}, monkeypatch, "2026-03-01T01:00:00Z")
    for number in (1, 2):
        commit(repo, f"fix: total {number}", {"src/app.py": f"a = {number}\n"}, monkeypatch,
               f"2026-03-0{number + 3}T01:00:00Z")
    log = write(tmp_path, "logs/gate.log", f"{FAILED}1 failed in 0.50s\n")
    agent = Claude(repo)
    jsonl(agent.path(), [*agent.bash("pytest -q", 1, "E assert"), *agent.bash("pytest -q tests", 1, "E assert")])
    return repo, log, agent


def test_first_retro_reports_every_source(world, capsys, monkeypatch) -> None:
    repo, log, _ = world
    payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--min-count", "1")
    found = counts(payload)
    assert found[HOTSPOT] == 2 and found[GATE] == 1 and found[COMMAND] == 2
    assert payload["format"] == "kepos-retro-v1" and payload["mode"] == "incremental"
    assert payload["ok"] is True and payload["exit_code"] == 0 and payload["backlog"] is None
    assert payload["processed"]["git"] == {"commits": 4}
    assert payload["processed"]["gate_logs"] == {"files": 1, "lines": 2, "runs": 1}
    assert payload["processed"]["transcripts"] == {"files": 1, "records": 4}
    assert payload["state"] == str((repo / ".git" / "kepos" / "watermarks.json").resolve())
    assert (repo / ".git" / "kepos" / "retro.lock").is_file()
    state_json = json.loads(Path(payload["state"]).read_text())
    assert state_json["format"] == "kepos-retro-state-v1" and "backlog" in state_json


def test_second_retro_processes_nothing_and_counts_nothing_twice(world, capsys, monkeypatch) -> None:
    repo, log, _ = world
    first = retro(repo, capsys, monkeypatch, "--gate-log", str(log))
    second = retro(repo, capsys, monkeypatch, "--gate-log", str(log))
    assert second["processed"] == {
        "git": {"commits": 0}, "gate_logs": {"files": 0, "lines": 0, "runs": 0},
        "transcripts": {"files": 0, "records": 0},
    }
    assert counts(second) == counts(first)
    assert second["summary"]["with_new_activity"] == 0 and first["summary"]["with_new_activity"] > 0


def test_later_retros_process_only_what_is_new(world, capsys, monkeypatch) -> None:
    repo, log, agent = world
    retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--min-count", "1")
    commit(repo, "fix: total again", {"src/app.py": "a = 9\n"}, monkeypatch, "2026-03-09T01:00:00Z")
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"{FAILED}1 failed in 0.61s\n")
    jsonl(agent.path(), agent.bash("pytest -q", 1, "E assert"), append=True)
    payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--min-count", "1")
    assert payload["processed"]["git"] == {"commits": 1}
    assert payload["processed"]["gate_logs"] == {"files": 1, "lines": 2, "runs": 1}
    assert payload["processed"]["transcripts"] == {"files": 1, "records": 2}
    found = {(f["kind"], f["key"]): (f["count"], f["new"]) for f in payload["findings"]}
    assert found[HOTSPOT] == (3, 1) and found[GATE] == (2, 1) and found[COMMAND] == (3, 1)
    assert by_kind(payload, "fix-hotspot")["src/app.py"]["metrics"] == {"fix": 3, "touches": 4, "density": 0.75}


def test_full_rebuilds_without_doubling(world, capsys, monkeypatch) -> None:
    repo, log, _ = world
    first = retro(repo, capsys, monkeypatch, "--gate-log", str(log))
    rebuilt = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--full")
    assert rebuilt["mode"] == "full"
    assert rebuilt["processed"] == first["processed"]
    assert counts(rebuilt) == counts(first)


def test_since_is_a_read_only_lookback(world, capsys, monkeypatch) -> None:
    repo, log, _ = world
    state = Path(retro(repo, capsys, monkeypatch, "--gate-log", str(log))["state"])
    before = state.read_bytes()
    window = retro(repo, capsys, monkeypatch, "--since", "2026-03-02", "--gate-log", str(log), "--min-count", "1")
    assert window["mode"] == "since" and window["processed"]["git"] == {"commits": 2}
    assert counts(window)[HOTSPOT] == 2 and counts(window)[GATE] == 1
    # The session records are dated 2026-03-01, before this window.
    assert COMMAND not in counts(window)
    wider = retro(repo, capsys, monkeypatch, "--since", "2026-03-01T00:00:00Z", "--min-count", "1")
    assert counts(wider)[COMMAND] == 2
    assert state.read_bytes() == before
    empty = retro(repo, capsys, monkeypatch, "--since", "2099-01-01", "--gate-log", str(log), "--min-count", "1")
    assert empty["findings"] == [] and empty["processed"]["git"] == {"commits": 0}


def test_since_accepts_a_git_revision(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    payload = retro(repo, capsys, monkeypatch, "--since", "HEAD~1", "--no-transcripts", "--min-count", "1")
    assert payload["processed"]["git"] == {"commits": 1}
    assert counts(payload)[HOTSPOT] == 1


@pytest.mark.parametrize("value", ["yesterday-ish", "--output=/tmp/x", "HEAD~99"])
def test_since_rejects_unknown_values(world, capsys, monkeypatch, value: str) -> None:
    repo, _, _ = world
    code, out, err = kepos(["retro", f"--since={value}", "--json"], repo, capsys, monkeypatch)
    assert code == 2
    payload = json.loads(out)
    assert payload["format"] == "kepos-retro-v1" and payload["ok"] is False
    assert "--since expects" in err


@pytest.mark.parametrize("bad_args", [["--full", "--since", "1d"], ["--en" + "queue"]])
def test_exclusive_or_removed_flags_exit_two(world, capsys, monkeypatch, bad_args: list[str]) -> None:
    repo, _, _ = world
    with pytest.raises(SystemExit) as exc:
        kepos(["retro", *bad_args], repo, capsys, monkeypatch)
    assert exc.value.code == 2


def test_linked_worktrees_share_watermarks(world, tmp_path, capsys, monkeypatch) -> None:
    repo, _, _ = world
    first = retro(repo, capsys, monkeypatch, "--no-transcripts")
    worktree = tmp_path / "wt"
    git(["worktree", "add", "-q", "-b", "feature", str(worktree)], repo)
    shared = retro(worktree, capsys, monkeypatch, "--no-transcripts")
    assert shared["state"] == first["state"] and shared["processed"]["git"] == {"commits": 0}
    commit(worktree, "fix: on a branch", {"src/app.py": "a = 7\n"}, monkeypatch, "2026-03-10T01:00:00Z")
    branch = retro(worktree, capsys, monkeypatch, "--no-transcripts")
    assert branch["processed"]["git"] == {"commits": 1}
    back = retro(repo, capsys, monkeypatch, "--no-transcripts")
    assert back["processed"]["git"] == {"commits": 0}
    again = retro(worktree, capsys, monkeypatch, "--no-transcripts")
    assert again["processed"]["git"] == {"commits": 0}
    assert counts(again)[HOTSPOT] == 3


def test_rewritten_history_is_not_counted_twice(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    first = retro(repo, capsys, monkeypatch, "--no-transcripts")
    # Same author date, subject, and files under a new commit id, as after a rebase.
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-03-20T01:00:00Z")
    git(["commit", "--amend", "--no-edit", "-q"], repo)
    amended = retro(repo, capsys, monkeypatch, "--no-transcripts")
    assert amended["processed"]["git"] == {"commits": 1}
    assert counts(amended)[HOTSPOT] == counts(first)[HOTSPOT] == 2


def test_pruned_watermark_commit_is_reported_and_survived(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    state = Path(retro(repo, capsys, monkeypatch, "--no-transcripts")["state"])
    data = json.loads(state.read_text())
    data["git"].update(tips=["f" * 40], last_commit_sha="f" * 40)
    state.write_text(json.dumps(data))
    payload = retro(repo, capsys, monkeypatch, "--no-transcripts")
    assert any("history was rewritten" in note for note in payload["notes"])
    assert payload["processed"]["git"] == {"commits": 4}
    assert counts(payload)[HOTSPOT] == 2


def test_max_commits_bounds_the_first_retro(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    payload = retro(repo, capsys, monkeypatch, "--max-commits", "2", "--no-transcripts")
    assert payload["processed"]["git"] == {"commits": 2}
    assert any("newest 2 commits" in note for note in payload["notes"])


def test_repository_without_commits(tmp_path, capsys, monkeypatch) -> None:
    repo = tmp_path / "empty"
    repo.mkdir()
    git(["init", "-q", "-b", "main"], repo)
    payload = retro(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and "git: no commits yet" in payload["notes"]


def test_concurrent_retros_count_each_occurrence_once(world, tmp_path: Path, capsys, monkeypatch) -> None:
    repo, log, _ = world
    env = {**isolated_env(tmp_path, with_git=True), "HOME": os.environ["HOME"]}
    command = [sys.executable, "-m", "kepos", "retro", "--json", "--backlog", "--gate-log", str(log),
               "--min-count", "1"]
    processes = [subprocess.Popen(command, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) for _ in range(4)]
    try:
        results = [process.communicate(timeout=60) for process in processes]
    finally:
        for process in processes:
            process.kill()
            process.wait()
    assert [process.returncode for process in processes] == [0] * 4, [err for _, err in results]
    payloads = [json.loads(out) for out, _ in results]
    assert sorted(p["processed"]["git"]["commits"] for p in payloads) == [0, 0, 0, 4]
    assert all(counts(p) == counts(payloads[0]) for p in payloads)
    assert counts(payloads[0])[HOTSPOT] == 2 and counts(payloads[0])[COMMAND] == 2
    assert sum(p["backlog"]["sightings"] for p in payloads) == sum(f["count"] for f in payloads[0]["findings"])
    smells = backlogged(repo, capsys, monkeypatch)
    assert {key: item["count"] for key, item in smells.items()} == counts(payloads[0])


def test_outside_git_requires_a_state_dir(tmp_path, capsys, monkeypatch) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    code, _, err = kepos(["retro"], plain, capsys, monkeypatch)
    assert code == 2 and "--state-dir" in err
    log = write(tmp_path, "gate.log", FAILED)
    state = tmp_path / "state"
    for _ in range(2):
        payload = retro(plain, capsys, monkeypatch, "--state-dir", str(state), "--gate-log", str(log),
                        "--min-count", "1")
    assert counts(payload) == {GATE: 1}
    assert "git" not in payload["processed"] and (state / "watermarks.json").is_file()
    assert any("not a Git repository" in note for note in payload["notes"])


def test_runs_with_no_git_on_path(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    proc = run_module(["retro", "--state-dir", str(tmp_path / "state"), "--json"], plain,
                      isolated_env(tmp_path, with_git=False))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["findings"] == []


def test_state_dir_overrides_the_git_store(world, tmp_path, capsys, monkeypatch) -> None:
    repo, _, _ = world
    payload = retro(repo, capsys, monkeypatch, "--state-dir", str(tmp_path / "elsewhere"), "--no-transcripts")
    assert payload["state"] == str((tmp_path / "elsewhere" / "watermarks.json").resolve())
    assert not (repo / ".git" / "kepos").exists()


def test_state_of_another_workspace_is_rejected(world, tmp_path, capsys, monkeypatch) -> None:
    repo, _, _ = world
    other = init_repo(tmp_path / "other")
    state = str(tmp_path / "shared-state")
    retro(repo, capsys, monkeypatch, "--state-dir", state)
    code, _, err = kepos(["retro", "--state-dir", state], other, capsys, monkeypatch)
    assert code == 2 and "different workspace" in err


def test_corrupt_state_exits_two_and_full_recovers(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    state = Path(retro(repo, capsys, monkeypatch)["state"])
    state.write_text("{not json")
    code, _, err = kepos(["retro"], repo, capsys, monkeypatch)
    assert code == 2 and "kepos retro --full" in err
    assert retro(repo, capsys, monkeypatch, "--full")["processed"]["git"] == {"commits": 4}


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--min-count", "0"], "at least 1"),
        (["--max-commits", "0"], "at least 1"),
        (["--limit", "-1"], "--limit"),
        (["--gate-log", "no-such.log"], "--gate-log not found"),
        (["--transcripts", "no-such-dir"], "--transcripts is not a directory"),
    ],
)
def test_usage_errors_exit_two(world, capsys, monkeypatch, args: list[str], message: str) -> None:
    repo, _, _ = world
    code, _, err = kepos(["retro", *args], repo, capsys, monkeypatch)
    assert code == 2 and message in err


def test_failed_usage_does_not_advance_watermarks(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    assert kepos(["retro", "--transcripts", "no-such-dir"], repo, capsys, monkeypatch)[0] == 2
    assert not (repo / ".git" / "kepos" / "watermarks.json").exists()


def test_fingerprints_are_stable_across_independent_states(world, tmp_path, capsys, monkeypatch) -> None:
    repo, log, _ = world
    runs = [retro(repo, capsys, monkeypatch, "--state-dir", str(tmp_path / name), "--gate-log", str(log),
                  "--min-count", "1") for name in ("one", "two")]
    ids = [{(f["kind"], f["key"]): f["id"] for f in run["findings"]} for run in runs]
    assert ids[0] == ids[1]
    assert all(value.startswith("kr-") and len(value) == 19 for value in ids[0].values())
    scores = [f["score"] for f in runs[0]["findings"]]
    assert scores == sorted(scores, reverse=True)
    for item in runs[0]["findings"]:
        assert item["evidence"] and item["title"] and item["last_seen"]


def test_terminal_table_shows_ids_counts_and_evidence(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    code, out, _ = kepos(["retro", "--limit", "1", "--backlog"], repo, capsys, monkeypatch)
    assert code == 0
    assert out.splitlines()[0].split() == ["COUNT", "NEW", "KIND", "ID", "FINDING"]
    assert "kr-" in out and "↳" in out and "more (use --limit or --json)" in out
    assert "kepos retro (incremental): processed 4 commit(s)" in out
    assert "backlog: 4 new sighting(s)" in out and "watermarks: " in out


def test_backlog_is_untouched_without_backlog_flag(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    assert retro(repo, capsys, monkeypatch)["backlog"] is None
    assert not (repo / ".git" / "kepos" / "backlog.sqlite3").exists()


def test_backlog_flag_records_findings_in_kepos_backlog(world, capsys, monkeypatch) -> None:
    repo, log, _ = world
    with log.open("a", encoding="utf-8") as handle:
        handle.write("=== test session starts ===\n" + FAILED)
    payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--backlog")
    smells = backlogged(repo, capsys, monkeypatch)
    assert {key: item["count"] for key, item in smells.items()} == counts(payload)
    assert payload["backlog"] == {
        "database": str((repo / ".git" / "kepos" / "backlog.sqlite3").resolve()),
        "created": len(smells), "recurred": 0, "sightings": sum(counts(payload).values()),
    }
    assert {item["status"] for item in smells.values()} == {"ready"}
    assert smells[HOTSPOT]["summary"] == "recurring fix and revert commits in src/app.py"
    assert smells[HOTSPOT]["evidence"] == [{"path": "src/app.py", "line": None}]
    assert [(e["path"].endswith("gate.log"), e["line"]) for e in smells[GATE]["evidence"]] == [(True, 1), (True, 4)]
    assert all(e["path"].endswith("session-a.jsonl") and e["line"] for e in smells[COMMAND]["evidence"])


def test_each_occurrence_is_backlogged_once_even_across_full(world, capsys, monkeypatch) -> None:
    repo, _, agent = world
    retro(repo, capsys, monkeypatch, "--backlog")
    for extra in ((), ("--full",), ("--full",)):
        assert retro(repo, capsys, monkeypatch, "--backlog", *extra)["backlog"]["sightings"] == 0
    jsonl(agent.path(), agent.bash("pytest -q", 1, "E assert"), append=True)
    again = retro(repo, capsys, monkeypatch, "--backlog")["backlog"]
    # The new retry cluster has a single occurrence, below --min-count, so it is not sent yet.
    assert (again["created"], again["recurred"], again["sightings"]) == (0, 1, 1)
    assert backlogged(repo, capsys, monkeypatch)[COMMAND]["count"] == 3
    jsonl(agent.path(), agent.bash("pytest -q", 1, "E assert"), append=True)
    retried = retro(repo, capsys, monkeypatch, "--backlog")["backlog"]
    assert (retried["created"], retried["recurred"], retried["sightings"]) == (1, 1, 3)


def test_full_without_a_source_does_not_resend_it_later(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    retro(repo, capsys, monkeypatch, "--backlog")
    assert retro(repo, capsys, monkeypatch, "--full", "--no-transcripts", "--backlog")["backlog"]["sightings"] == 0
    assert retro(repo, capsys, monkeypatch, "--backlog")["backlog"]["sightings"] == 0
    assert backlogged(repo, capsys, monkeypatch)[COMMAND]["count"] == 2


def test_new_activity_after_history_is_deleted_still_reaches_the_backlog(world, capsys, monkeypatch) -> None:
    repo, _, agent = world
    retro(repo, capsys, monkeypatch, "--backlog")
    agent.path().unlink()
    retro(repo, capsys, monkeypatch, "--full", "--backlog")
    jsonl(agent.path(), agent.bash("pytest -q", 1, "E assert"))
    retro(repo, capsys, monkeypatch, "--backlog", "--min-count", "1")
    assert backlogged(repo, capsys, monkeypatch)[COMMAND]["count"] == 3


def test_backlog_later_sends_everything_mined_so_far(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    first = retro(repo, capsys, monkeypatch)
    later = retro(repo, capsys, monkeypatch, "--backlog")
    assert later["backlog"]["sightings"] == sum(counts(first).values())


def test_a_resolved_smell_reopens_only_when_it_recurs(world, capsys, monkeypatch) -> None:
    repo, _, agent = world
    retro(repo, capsys, monkeypatch, "--backlog")
    ident = str(backlogged(repo, capsys, monkeypatch)[COMMAND]["id"])
    assert kepos(["backlog", "resolve", ident], repo, capsys, monkeypatch)[0] == 0
    retro(repo, capsys, monkeypatch, "--backlog", "--full")
    assert backlogged(repo, capsys, monkeypatch)[COMMAND]["status"] == "resolved"
    jsonl(agent.path(), agent.bash("pytest -q", 1, "E assert"), append=True)
    retro(repo, capsys, monkeypatch, "--backlog")
    reopened = backlogged(repo, capsys, monkeypatch)[COMMAND]
    assert (reopened["status"], reopened["count"]) == ("ready", 3)


def test_failed_backlog_write_keeps_counts_and_is_retried(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    database = repo / ".git" / "kepos" / "backlog.sqlite3"
    database.mkdir(parents=True)
    code, _, err = kepos(["retro", "--backlog"], repo, capsys, monkeypatch)
    assert code == 2 and "backlog" in err
    database.rmdir()
    retried = retro(repo, capsys, monkeypatch, "--backlog")
    assert retried["processed"]["git"] == {"commits": 0}, "watermarks were committed before backlog write"
    assert retried["backlog"]["sightings"] == sum(counts(retried).values()) > 0


def test_state_dir_holds_its_own_backlog(world, tmp_path, capsys, monkeypatch) -> None:
    repo, _, _ = world
    state = str(tmp_path / "state")
    payload = retro(repo, capsys, monkeypatch, "--state-dir", state, "--backlog")
    assert {key: item["count"] for key, item in
            backlogged(repo, capsys, monkeypatch, "--state-dir", state).items()} == counts(payload)
    assert not (repo / ".git" / "kepos").exists()


def test_since_cannot_backlog(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    code, _, err = kepos(["retro", "--since", "1d", "--backlog"], repo, capsys, monkeypatch)
    assert code == 2 and "read-only look-back" in err


def test_promote_threshold_policy_applies_to_backlogged_smells(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    write(repo, "kepos.toml", "[backlog]\npromote_threshold = 5\n")
    retro(repo, capsys, monkeypatch, "--backlog")
    smells = backlogged(repo, capsys, monkeypatch, "--promote-threshold", "5")
    assert {item["status"] for item in smells.values()} == {"buffered"}


def test_a_single_suppression_spike_is_one_backlog_sighting(world, capsys, monkeypatch) -> None:
    repo, _, _ = world
    commit(repo, "quiet", {"src/b.py": "a = 1  # noqa\nb = 2  # noqa\nc = 3  # noqa\n"}, monkeypatch)
    payload = retro(repo, capsys, monkeypatch, "--backlog", "--no-transcripts")
    assert counts(payload)[("suppression-added", "noqa")] == 3
    smell = backlogged(repo, capsys, monkeypatch)[("suppression-added", "noqa")]
    assert (smell["count"], smell["status"]) == (1, "buffered")
    assert smell["evidence"] == [{"path": "src/b.py", "line": None}]
