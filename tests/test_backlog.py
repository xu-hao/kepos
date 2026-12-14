"""`kepos backlog`: the worktree-shared, deduplicating smell backlog at its CLI and database boundaries."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import itertools
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from conftest import git, init_repo, isolated_env, kepos, kepos_json, run_module, write
from kepos.backlog import SmellBacklog, fingerprint
from kepos.cli import main
from kepos.models import KeposError

SUMMARY = "JSON envelope emit duplicated across subcommands"


def add(cwd: Path, capsys, monkeypatch, *extra: str, summary: str = SUMMARY) -> dict:
    args = ["backlog", "add", summary, "--kind", "duplicate-helper", *extra]
    code, payload = kepos_json(args, cwd, capsys, monkeypatch)
    assert code == 0, payload
    return payload


def listing(cwd: Path, capsys, monkeypatch, *extra: str) -> dict:
    code, payload = kepos_json(["backlog", "list", *extra], cwd, capsys, monkeypatch)
    assert code == 0, payload
    return payload


def backlog_error(args: list[str], cwd: Path, capsys, monkeypatch) -> str:
    code, out, err = kepos([*args, "--json"], cwd, capsys, monkeypatch)
    assert code == 2, out
    payload = json.loads(out)
    assert payload["format"] == "kepos-backlog-v1" and payload["ok"] is False and payload["exit_code"] == 2
    assert "error:" in err
    return payload["error"]


def database(repo: Path) -> Path:
    return (repo / ".git" / "kepos" / "backlog.sqlite3").resolve()


def connect(repo: Path) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(database(repo)))


def test_first_sighting_is_buffered_in_the_git_common_dir(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    payload = add(repo, capsys, monkeypatch, "--at", "src/app.py:12")
    assert payload["format"] == "kepos-backlog-v1" and payload["version"] == "0.2.0"
    assert payload["action"] == "add" and payload["ok"] is True and payload["exit_code"] == 0
    assert payload["database"] == str(database(repo)) and payload["promote_threshold"] == 2
    assert payload["created"] is True and payload["previous_status"] is None and payload["new_evidence"] == 1
    item = payload["item"]
    assert item["status"] == "buffered" and item["count"] == 1 and item["kind"] == "duplicate-helper"
    assert item["fingerprint"] == fingerprint("duplicate-helper", SUMMARY) and len(item["fingerprint"]) == 16
    assert item["evidence"] == [{"path": "src/app.py", "line": 12}]
    assert item["closed_at"] is None and item["first_seen"] == item["last_seen"]
    with connect(repo) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert git(["status", "--porcelain"], repo) == ""


def test_recurrence_deduplicates_counts_and_appends_evidence(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    first = add(repo, capsys, monkeypatch, "--at", "src/app.py:12")
    again = add(repo, capsys, monkeypatch, "--at", "src/app.py:12", "--at", "src/cli.py:40", "--at", "src/cli.py",
                summary="  json envelope EMIT duplicated\tacross subcommands. ")
    assert again["created"] is False and again["previous_status"] == "buffered" and again["new_evidence"] == 2
    item = again["item"]
    assert item["id"] == first["item"]["id"] and item["count"] == 2 and item["status"] == "ready"
    assert item["summary"] == SUMMARY
    assert item["evidence"] == [{"path": "src/app.py", "line": 12}, {"path": "src/cli.py", "line": None},
                                {"path": "src/cli.py", "line": 40}]
    assert len(listing(repo, capsys, monkeypatch)["items"]) == 1


def test_kind_and_key_define_the_fingerprint(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    a = add(repo, capsys, monkeypatch, "--key", "json-emit", summary="emit duplicated in cli")
    b = add(repo, capsys, monkeypatch, "--key", "JSON-emit", summary="the same helper again in backlog")
    code, other = kepos_json(["backlog", "add", "emit duplicated in cli", "--kind", "brittle-seam"],
                             repo, capsys, monkeypatch)
    assert code == 0
    assert b["item"]["id"] == a["item"]["id"] and b["item"]["count"] == 2
    assert b["item"]["summary"] == "emit duplicated in cli" and b["item"]["key"] == "json-emit"
    assert other["item"]["id"] != a["item"]["id"] and other["item"]["count"] == 1


def test_default_kind_is_smell(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    code, payload = kepos_json(["backlog", "add", "magic number in retry loop"], repo, capsys, monkeypatch)
    assert code == 0 and payload["item"]["kind"] == "smell"


def test_promote_threshold_comes_from_tracked_policy(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    write(repo, "kepos.toml", "[backlog]\npromote_threshold = 3\n")
    assert add(repo, capsys, monkeypatch)["item"]["status"] == "buffered"
    second = add(repo, capsys, monkeypatch)
    assert second["promote_threshold"] == 3 and second["item"]["status"] == "buffered"
    assert add(repo, capsys, monkeypatch)["item"]["status"] == "ready"
    code, gate = kepos_json(["gate"], repo, capsys, monkeypatch)
    assert code == 0 and gate["ok"] is True


def test_threshold_override_rebalances_open_smells(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    add(repo, capsys, monkeypatch)
    add(repo, capsys, monkeypatch)
    [item] = listing(repo, capsys, monkeypatch, "--promote-threshold", "3")["items"]
    assert item["status"] == "buffered"
    [item] = listing(repo, capsys, monkeypatch)["items"]
    assert item["status"] == "ready"
    assert add(repo, capsys, monkeypatch, "--promote-threshold", "1", summary="other")["item"]["status"] == "ready"


@pytest.mark.parametrize("policy, needle", [
    ("[backlog]\npromote_threshold = 0\n", "backlog.promote_threshold must be a positive integer"),
    ("[backlog]\npromote_threshold = true\n", "backlog.promote_threshold must be a positive integer"),
    ("[backlog]\nthreshold = 2\n", "unknown key backlog.threshold"),
])
def test_invalid_backlog_policy_is_a_config_error(tmp_path, capsys, monkeypatch, policy, needle) -> None:
    repo = init_repo(tmp_path / "repo")
    write(repo, "kepos.toml", policy)
    assert needle in backlog_error(["backlog", "add", "x"], repo, capsys, monkeypatch)
    code, out, _ = kepos(["gate", "--json"], repo, capsys, monkeypatch)
    assert code == 2 and needle in json.loads(out)["error"]


def test_lifecycle_promote_then_resolve(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    add(repo, capsys, monkeypatch)
    smell_id = str(add(repo, capsys, monkeypatch)["item"]["id"])
    code, promoted = kepos_json(["backlog", "promote", smell_id, "--ref", "#12"], repo, capsys, monkeypatch)
    assert code == 0 and promoted["action"] == "promote"
    [item] = promoted["items"]
    assert item["status"] == "promoted" and item["ref"] == "#12" and item["closed_at"] is None
    code, resolved = kepos_json(["backlog", "resolve", smell_id, "--note", "check added"], repo, capsys, monkeypatch)
    [item] = resolved["items"]
    assert code == 0 and item["status"] == "resolved" and item["note"] == "check added" and item["ref"] == "#12"
    assert item["closed_at"] is not None
    code, again = kepos_json(["backlog", "resolve", smell_id], repo, capsys, monkeypatch)
    assert code == 0 and again["items"][0]["closed_at"] == item["closed_at"]
    assert listing(repo, capsys, monkeypatch)["items"] == []
    assert [i["status"] for i in listing(repo, capsys, monkeypatch, "--all")["items"]] == ["resolved"]


def test_buffered_smells_need_force_to_promote(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    smell_id = str(add(repo, capsys, monkeypatch)["item"]["id"])
    assert "is buffered (1 sighting(s))" in backlog_error(["backlog", "promote", smell_id], repo, capsys, monkeypatch)
    code, payload = kepos_json(["backlog", "promote", smell_id, "--force"], repo, capsys, monkeypatch)
    assert code == 0 and payload["items"][0]["status"] == "promoted"


def test_closed_smells_cannot_change_state(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    resolved = str(add(repo, capsys, monkeypatch, summary="resolved one")["item"]["id"])
    dismissed = str(add(repo, capsys, monkeypatch, summary="dismissed one")["item"]["id"])
    assert kepos(["backlog", "resolve", resolved], repo, capsys, monkeypatch)[0] == 0
    assert kepos(["backlog", "resolve", dismissed, "--dismiss"], repo, capsys, monkeypatch)[0] == 0
    assert "already resolved" in backlog_error(["backlog", "resolve", resolved, "--dismiss"], repo, capsys, monkeypatch)
    assert "already resolved" in backlog_error(["backlog", "promote", resolved, "--force"], repo, capsys, monkeypatch)
    assert "kepos backlog gc" in backlog_error(["backlog", "resolve", dismissed], repo, capsys, monkeypatch)


def test_transitions_are_all_or_nothing(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    smell_id = str(add(repo, capsys, monkeypatch)["item"]["id"])
    assert "no backlog smell matches '99'" in backlog_error(["backlog", "resolve", smell_id, "99"], repo, capsys,
                                                            monkeypatch)
    assert listing(repo, capsys, monkeypatch)["items"][0]["status"] == "buffered"


def test_recurrence_reopens_resolved_but_not_dismissed_smells(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    fixed = str(add(repo, capsys, monkeypatch, summary="fixed once")["item"]["id"])
    noise = str(add(repo, capsys, monkeypatch, summary="not worth it")["item"]["id"])
    tracked = str(add(repo, capsys, monkeypatch, summary="tracked")["item"]["id"])
    kepos(["backlog", "resolve", fixed], repo, capsys, monkeypatch)
    code, dismissed = kepos_json(["backlog", "resolve", noise, "--dismiss"], repo, capsys, monkeypatch)
    kepos(["backlog", "promote", tracked, "--force", "--ref", "#7"], repo, capsys, monkeypatch)
    reopened = add(repo, capsys, monkeypatch, summary="fixed once")
    assert reopened["previous_status"] == "resolved"
    assert reopened["item"]["status"] == "ready" and reopened["item"]["closed_at"] is None
    still = add(repo, capsys, monkeypatch, summary="not worth it")["item"]
    assert still["status"] == "dismissed" and still["count"] == 2
    assert still["closed_at"] == dismissed["items"][0]["closed_at"]
    again = add(repo, capsys, monkeypatch, summary="tracked")["item"]
    assert again["status"] == "promoted" and again["count"] == 2 and again["ref"] == "#7"


def test_list_orders_and_filters(tmp_path, capsys, monkeypatch) -> None:
    # Recency breaks count ties, so give each sighting its own second instead of using the wall clock.
    ticks = itertools.count()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr("kepos.backlog.utc_now", lambda: start + timedelta(seconds=next(ticks)))
    repo = init_repo(tmp_path / "repo")
    for summary, times in (("once", 1), ("thrice", 3), ("twice", 2)):
        for _ in range(times):
            add(repo, capsys, monkeypatch, summary=summary)
    kepos_json(["backlog", "add", "other kind", "--kind", "dead-code"], repo, capsys, monkeypatch)
    payload = listing(repo, capsys, monkeypatch)
    summaries = [i["summary"] for i in payload["items"]]
    assert summaries == ["thrice", "twice", "other kind", "once"]
    assert payload["counts"] == {"buffered": 2, "ready": 2, "promoted": 0, "resolved": 0, "dismissed": 0}
    assert [i["summary"] for i in listing(repo, capsys, monkeypatch, "--status", "buffered")["items"]] == [
        "other kind", "once"]
    assert [i["summary"] for i in listing(repo, capsys, monkeypatch, "--kind", "dead-code")["items"]] == [
        "other kind"]
    assert [i["summary"] for i in listing(repo, capsys, monkeypatch, "--limit", "1")["items"]] == ["thrice"]


def test_smells_are_addressable_by_fingerprint_prefix(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    item = add(repo, capsys, monkeypatch)["item"]
    code, payload = kepos_json(["backlog", "resolve", item["fingerprint"][:8].upper()], repo, capsys, monkeypatch)
    assert code == 0 and payload["items"][0]["id"] == item["id"]
    assert "fingerprint prefix" in backlog_error(["backlog", "resolve", "abc"], repo, capsys, monkeypatch)
    assert "no backlog smell matches" in backlog_error(["backlog", "resolve", "ffffffff"], repo, capsys, monkeypatch)


def test_ambiguous_fingerprint_prefix_is_rejected(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    seen: dict[str, str] = {}
    for index in range(20000):
        summary = f"smell number {index}"
        prefix = fingerprint("smell", summary)[:4]
        if prefix in seen and not prefix.isdigit():
            break
        seen[prefix] = summary
    else:
        pytest.fail("no 4-character fingerprint collision found")
    for text in (seen[prefix], summary):
        assert kepos(["backlog", "add", text], repo, capsys, monkeypatch)[0] == 0
    assert "ambiguous fingerprint prefix" in backlog_error(["backlog", "resolve", prefix], repo, capsys, monkeypatch)


def test_evidence_paths_are_relative_to_the_worktree_root(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    worktree = tmp_path / "wt"
    git(["worktree", "add", "-q", "-b", "side", str(worktree)], repo)
    (repo / "src").mkdir()
    add(repo / "src", capsys, monkeypatch, "--at", "app.py:3")
    payload = add(worktree, capsys, monkeypatch, "--at", str(worktree / "src" / "app.py") + ":3",
                  "--at", str(tmp_path / "elsewhere.py"))
    assert payload["database"] == str(database(repo))
    assert payload["item"]["evidence"] == [{"path": str(tmp_path / "elsewhere.py"), "line": None},
                                           {"path": "src/app.py", "line": 3}]
    assert git(["status", "--porcelain"], worktree) == ""


@pytest.mark.parametrize("args, needle", [
    (["backlog", "add", "   "], "summary must not be empty"),
    (["backlog", "add", "x" * 501], "at most 500 characters"),
    (["backlog", "add", "x", "--kind", "Bad Kind"], "kebab-case"),
    (["backlog", "add", "x", "--at", "src/app.py:0"], "line numbers start at 1"),
    (["backlog", "add", "x", "--at", ":7"], "needs a path"),
    (["backlog", "promote", "1", "--ref", "r" * 501], "--ref must be at most 500"),
])
def test_invalid_input_is_a_usage_error(tmp_path, capsys, monkeypatch, args, needle) -> None:
    repo = init_repo(tmp_path / "repo")
    assert needle in backlog_error(args, repo, capsys, monkeypatch)


@pytest.mark.parametrize("args", [
    ["backlog"], ["backlog", "add"], ["backlog", "list", "--promote-threshold", "0"],
    ["backlog", "gc", "--closed-days", "-1"], ["backlog", "list", "--status", "bogus"], ["backlog", "promote"],
])
def test_malformed_arguments_exit_two(args, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2


def test_reads_never_create_the_store(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    payload = listing(repo, capsys, monkeypatch)
    assert payload["items"] == [] and payload["counts"]["buffered"] == 0
    assert "no backlog smell matches" in backlog_error(["backlog", "promote", "1"], repo, capsys, monkeypatch)
    code, gc = kepos_json(["backlog", "gc"], repo, capsys, monkeypatch)
    assert code == 0 and gc["removed"] == [] and gc["remaining"] == 0
    assert not (repo / ".git" / "kepos").exists()


def test_outside_a_repository_needs_state_dir(tmp_path, capsys, monkeypatch) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert "outside a Git repository" in backlog_error(["backlog", "add", "x"], plain, capsys, monkeypatch)
    state = tmp_path / "state"
    payload = add(plain, capsys, monkeypatch, "--state-dir", str(state), "--at", "lib/x.py:2")
    assert payload["database"] == str((state / "backlog.sqlite3").resolve())
    assert payload["item"]["evidence"] == [{"path": "lib/x.py", "line": 2}]


def test_state_dir_works_without_git_installed(tmp_path: Path) -> None:
    env = isolated_env(tmp_path, with_git=False)
    state = tmp_path / "state"
    for _ in range(2):
        proc = run_module(["backlog", "add", "x", "--state-dir", str(state), "--json"], tmp_path, env)
        assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["item"]["status"] == "ready"
    proc = run_module(["backlog", "list"], tmp_path, env)
    assert proc.returncode == 2 and "git is required" in proc.stderr


def test_unsupported_or_corrupt_databases_are_errors(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    add(repo, capsys, monkeypatch)
    with connect(repo) as conn:
        conn.execute("PRAGMA user_version = 99")
    assert "schema version 99 is not supported" in backlog_error(["backlog", "list"], repo, capsys, monkeypatch)
    database(repo).write_bytes(b"not a database at all" * 100)
    assert "backlog database error" in backlog_error(["backlog", "list"], repo, capsys, monkeypatch)


def test_schema_makes_invalid_states_unrepresentable(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    add(repo, capsys, monkeypatch, "--at", "a.py:1")
    with connect(repo) as conn:
        for statement in ("UPDATE smells SET status = 'bogus'", "UPDATE smells SET status = 'resolved'",
                          "UPDATE smells SET count = 0", "UPDATE evidence SET line = 0",
                          "INSERT INTO evidence (smell_id, path, line, first_seen) SELECT smell_id, path, line, "
                          "first_seen FROM evidence"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(statement)


def test_gc_forgets_closed_and_stale_smells_only(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    ids = {}
    for summary, times in (("closed", 1), ("ready", 2), ("promoted", 2), ("buffered", 1)):
        for _ in range(times):
            ids[summary] = str(add(repo, capsys, monkeypatch, "--at", f"{summary}.py:1", summary=summary)["item"]["id"])
    kepos(["backlog", "resolve", ids["closed"]], repo, capsys, monkeypatch)
    kepos(["backlog", "promote", ids["promoted"]], repo, capsys, monkeypatch)
    code, dry = kepos_json(["backlog", "gc", "--closed-days", "0", "--dry-run"], repo, capsys, monkeypatch)
    assert code == 0 and dry["dry_run"] is True and dry["remaining"] == 4
    assert [(r["summary"], r["reason"]) for r in dry["removed"]] == [("closed", "closed")]
    code, kept = kepos_json(["backlog", "gc"], repo, capsys, monkeypatch)
    assert code == 0 and kept["removed"] == []
    code, swept = kepos_json(["backlog", "gc", "--closed-days", "0", "--stale-days", "0"], repo, capsys, monkeypatch)
    assert sorted(r["summary"] for r in swept["removed"]) == ["buffered", "closed"] and swept["remaining"] == 2
    assert [i["summary"] for i in listing(repo, capsys, monkeypatch, "--all")["items"]] == ["ready", "promoted"]
    with connect(repo) as conn:
        assert sorted(row[0] for row in conn.execute("SELECT path FROM evidence")) == ["promoted.py", "ready.py"]


def test_gc_age_boundaries(tmp_path: Path) -> None:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with SmellBacklog(tmp_path / "backlog.sqlite3", 2, create=True) as backlog:
        closed = backlog.add("smell", "closed", now=start).smell
        backlog.add("smell", "buffered", now=start)
        backlog.transition([str(closed.id)], "dismissed", now=start)
        later = start + timedelta(days=29)
        assert backlog.gc(closed_days=30, stale_days=90, now=later) == []
        removed = backlog.gc(closed_days=30, stale_days=90, now=start + timedelta(days=30))
        assert [(smell.summary, reason) for smell, reason in removed] == [("closed", "closed")]
        removed = backlog.gc(closed_days=30, stale_days=90, now=start + timedelta(days=90))
        assert [(smell.summary, reason) for smell, reason in removed] == [("buffered", "stale")]


def test_text_output_is_one_line_per_sighting(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    args = ["backlog", "add", SUMMARY, "--kind", "duplicate-helper", "--at", "src/app.py:3"]
    code, out, _ = kepos(args, repo, capsys, monkeypatch)
    assert code == 0 and out.startswith("kepos backlog: recorded #1 buffered") and "1/2 [duplicate-helper]" in out
    code, out, _ = kepos(args, repo, capsys, monkeypatch)
    assert "recurred #1 ready" in out and "harden skill" in out and "kepos backlog promote 1" in out
    code, out, _ = kepos(["backlog", "list"], repo, capsys, monkeypatch)
    assert code == 0 and "    src/app.py:3" in out and "1 ready" in out and str(database(repo)) in out
    code, out, _ = kepos(["backlog", "resolve", "1"], repo, capsys, monkeypatch)
    assert code == 0 and "#1 resolved" in out
    code, out, _ = kepos(["backlog", "gc", "--closed-days", "0"], repo, capsys, monkeypatch)
    assert code == 0 and "removed (closed) #1" in out and "kepos backlog gc: removed 1 smell(s); 0 remain" in out


def _run_workers(commands: list[tuple[Path, list[str]]], env: dict[str, str]) -> list[dict]:
    procs: list[subprocess.Popen[str]] = []
    try:
        for cwd, args in commands:
            procs.append(subprocess.Popen([sys.executable, "-m", "kepos", *args, "--json"], cwd=cwd, env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        outputs = [proc.communicate(timeout=120) for proc in procs]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    for proc, (_, err) in zip(procs, outputs, strict=True):
        assert proc.returncode == 0, err
    return [json.loads(out) for out, _ in outputs]


def test_concurrent_workers_in_linked_worktrees_share_one_atomic_buffer(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    worktrees = [repo]
    for name in ("wt-a", "wt-b"):
        git(["worktree", "add", "-q", "-b", name, str(tmp_path / name)], repo)
        worktrees.append(tmp_path / name)
    workers = 18
    commands = [(worktrees[i % 3], ["backlog", "add", SUMMARY, "--kind", "duplicate-helper",
                                    "--at", "src/shared.py:10", "--at", f"src/worker_{i}.py:{i + 1}"])
                for i in range(workers)]
    payloads = _run_workers(commands, isolated_env(tmp_path, with_git=True))
    assert {payload["database"] for payload in payloads} == {str(database(repo))}
    assert sum(payload["created"] for payload in payloads) == 1
    assert sorted(payload["item"]["count"] for payload in payloads) == list(range(1, workers + 1))
    [final] = _run_workers([(worktrees[1], ["backlog", "list"])], isolated_env(tmp_path, with_git=True))
    [item] = final["items"]
    assert item["count"] == workers and item["status"] == "ready"
    assert len(item["evidence"]) == workers + 1 and {"path": "src/shared.py", "line": 10} in item["evidence"]
    for worktree in worktrees:
        assert git(["status", "--porcelain"], worktree) == ""


def test_concurrent_first_use_never_loses_a_sighting(tmp_path: Path) -> None:
    env = isolated_env(tmp_path, with_git=False)
    for round_index in range(4):
        state = tmp_path / f"state-{round_index}"
        commands = [(tmp_path, ["backlog", "add", f"distinct smell {i % 4}", "--state-dir", str(state)])
                    for i in range(12)]
        payloads = _run_workers(commands, env)
        assert sum(payload["created"] for payload in payloads) == 4
        [final] = _run_workers([(tmp_path, ["backlog", "list", "--state-dir", str(state)])], env)
        assert sorted(item["count"] for item in final["items"]) == [3, 3, 3, 3]
        assert not [path.name for path in state.iterdir() if not path.name.startswith("backlog.sqlite3")]


def test_add_records_several_sightings_at_once(tmp_path: Path) -> None:
    with SmellBacklog(tmp_path / "backlog.sqlite3", 3, create=True) as backlog:
        first = backlog.add("smell", "duplicated helper", sightings=2).smell
        assert (first.count, first.status) == (2, "buffered")
        second = backlog.add("smell", "duplicated helper", sightings=4).smell
        assert (second.count, second.status) == (6, "ready")
        with pytest.raises(KeposError, match="positive integer"):
            backlog.add("smell", "duplicated helper", sightings=0)
