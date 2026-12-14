"""Transcript friction signals for all three hosts, and incremental reading of growing files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import init_repo
from kepos.friction.commands import expected_failure, signature
from kepos.friction.signals import classify_correction
from retro_fixtures import Antigravity, Claude, Codex, by_kind, counts, jsonl, retro


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo")


def signals(repo: Path, capsys, monkeypatch, *args: str) -> dict[tuple[str, str], int]:
    return counts(retro(repo, capsys, monkeypatch, "--min-count", "1", *args))


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("pytest -q tests", "pytest"),
        ("python -m pytest -x", "pytest"),
        ("/opt/venvs/x/bin/python3.12 -m pytest", "pytest"),
        ("cd sub && TMPDIR=/tmp/x timeout 60 pytest", "pytest"),
        ("export A=1; set -e\nruff check .", "ruff check"),
        ("git -C . rebase origin/main", "git rebase"),
        ("gh pr view 3 --json state", "gh pr view"),
        ("npm run lint -- --fix", "npm run lint"),
        ("uv run --with rich pytest", "pytest"),
        ("bash scripts/check > log 2>&1", "bash scripts/check"),
        ("./scripts/check --fast", "scripts/check"),
        ("bash -lc 'cargo test --all'", "cargo test"),
        ("python tools/gen.py", "python tools/gen.py"),
        ("python -c 'print(1)'", "python -c"),
        ("cat > notes <<'EOF'\nrm -rf /\nEOF\nmake test", "cat"),
        ("curl -H 'Authorization: x' https://example.com", "curl"),
        ("cd /somewhere", None),
        ("", None),
    ],
)
def test_command_signature(command: str, expected: str | None) -> None:
    assert signature(command) == expected


@pytest.mark.parametrize(
    ("command", "code", "expected"),
    [
        ("grep -r TODO src", 1, True),
        ("rg TODO | head", 1, False),
        ("pytest -q | grep FAIL", 1, True),
        ("git diff --exit-code", 1, True),
        ("git diff", 1, False),
        ("test -f x", 1, True),
        ("grep -r TODO src", 2, False),
        ("pytest", 1, False),
    ],
)
def test_expected_failures(command: str, code: int, expected: bool) -> None:
    assert expected_failure(command, code) is expected


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("No, use the existing helper", "wrong-result"),
        ("that's not right", "wrong-result"),
        ("please revert that change", "revert-request"),
        ("I didn't ask for a refactor", "not-what-was-asked"),
        ("as I said, keep the API", "repeated-instruction"),
        ("the test is still failing", "still-broken"),
        ("that didn't work", "still-broken"),
        ("stop editing the lockfile", "stop-request"),
        ("don't add new dependencies", "stop-request"),
        ("looks great, now add docs", None),
        ("Notice the new module and describe it", None),
        ("no, " + "x" * 700, None),
    ],
)
def test_classify_correction(text: str, category: str | None) -> None:
    assert classify_correction(text) == category


def test_claude_failures_retries_loops_and_edit_retries(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    edit = {"file_path": str(repo / "src" / "a.py")}
    miss = "<tool_use_error>String to replace not found in file.</tool_use_error>"
    jsonl(agent.path(), [
        *agent.bash("pytest -q", 1, "FAILED tests/a.py"), *agent.bash("pytest -q", 1, "FAILED tests/a.py"),
        *agent.tool("Edit", edit, miss, error=True), *agent.tool("Edit", edit, miss, error=True),
        *agent.bash("pytest -q", 0, "ok"), *agent.bash("pytest -q", 1),
        *agent.tool("WebSearch", {"query": "x"}, "Error: rate limited after 30 seconds", error=True),
        *agent.bash("grep -r nothing .", 1),
    ])
    payload = retro(repo, capsys, monkeypatch, "--min-count", "1")
    found = counts(payload)
    assert found[("command-failure", "pytest")] == 3
    assert found[("command-retry", "pytest")] == 2, "a success clears the retry memory"
    assert found[("edit-retry", "src/a.py")] == 2
    assert found[("tool-error-loop", "pytest")] == 1
    assert found[("tool-error", "WebSearch: Error: rate limited after N seconds")] == 1
    assert ("command-failure", "grep") not in found
    evidence = by_kind(payload, "command-failure")["pytest"]["evidence"][0]
    assert evidence["exit_code"] == 1 and evidence["command"] == "pytest -q"
    assert evidence["excerpt"] == "FAILED tests/a.py" and evidence["line"] == 2
    assert evidence["host"] == "claude" and evidence["transcript"].endswith("session-a.jsonl")


def test_heredoc_bodies_stay_out_of_command_excerpts(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    jsonl(agent.path(), agent.bash("cat > notes.txt <<'EOF'\nprivate body text\nEOF\nmake notes", 2, "boom"))
    payload = retro(repo, capsys, monkeypatch, "--min-count", "1")
    [finding] = payload["findings"]
    assert finding["evidence"][0]["command"] == "cat > notes.txt <<'EOF' make notes"
    assert "private body text" not in Path(payload["state"]).read_text()


def test_claude_user_corrections_skip_the_task_and_injected_text(repo, capsys, monkeypatch) -> None:
    for session in ("one", "two"):
        agent = Claude(repo, session=session)
        jsonl(agent.path(), [
            agent.user("Don't break the API while adding a flag"),
            agent.user("no, that is wrong"),
            agent.user("<system-reminder>stop doing that</system-reminder>"),
            agent.user("don't do that", isMeta=True),
            agent.user("stop", isSidechain=True),
            agent.user("This session is being continued; don't repeat yourself"),
            agent.user("thanks, ship it"),
        ])
    payload = retro(repo, capsys, monkeypatch, "--min-count", "1")
    assert counts(payload) == {("user-correction", "wrong-result"): 2}
    assert payload["findings"][0]["evidence"][0]["excerpt"] == "no, that is wrong"


def test_claude_refusals_and_interrupts_are_corrections(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    refusal = "The user doesn't want to proceed with this tool use. The tool use was rejected."
    jsonl(agent.path(), [
        *agent.bash("make deploy", 0),
        *agent.tool("Bash", {"command": "make deploy"}, refusal, error=True),
        agent.record("user", [{"type": "text", "text": "[Request interrupted by user]"}]),
    ])
    assert signals(repo, capsys, monkeypatch) == {
        ("user-correction", "rejected-tool-call"): 1, ("user-correction", "interrupt"): 1}


def test_subagent_transcripts_are_included(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    sidechain = agent.path().parent / "session-a" / "subagents" / "agent-1.jsonl"
    jsonl(sidechain, [agent.user("stop", isSidechain=True),
                      *agent.bash("make x", 2, isSidechain=True)])
    jsonl(agent.path().parent / "memory" / "notes.jsonl", agent.bash("make from-memory", 2))
    assert signals(repo, capsys, monkeypatch) == {("command-failure", "make x"): 1}


def test_codex_function_calls_wrappers_and_corrections(repo, capsys, monkeypatch) -> None:
    agent = Codex(repo)
    script = ('const r = await Promise.all([\n tools.exec_command({cmd: "make one"}),\n'
              ' tools.exec_command({cmd:`make two`, yield_time_ms: 1000}),\n]);')
    jsonl(agent.path(), [
        agent.meta(), agent.user("<environment_context>don't</environment_context>"),
        agent.user("Fix the parser"), *agent.shell("pytest", 1, "assert failed"),
        *agent.shell("pytest", 1, "assert failed"), *agent.script(script, [(0, "fine"), (2, "two broke")]),
        agent.user("that didn't work"),
        agent.item(type="function_call", name="shell", call_id="list-form",
                   arguments=json.dumps({"command": ["bash", "-lc", "make three"]})),
        agent.item(type="function_call_output", call_id="list-form",
                   output=json.dumps({"output": "bad", "metadata": {"exit_code": 2}})),
        agent.record("event_msg", {"type": "turn_aborted"}),
    ])
    assert signals(repo, capsys, monkeypatch) == {
        ("command-failure", "pytest"): 2, ("command-retry", "pytest"): 1,
        ("command-failure", "make two"): 1, ("command-failure", "make three"): 1,
        # No three-in-a-row loop: the successful ``make one`` ended the failing streak.
        ("user-correction", "still-broken"): 1, ("user-correction", "interrupt"): 1,
    }


def test_codex_patch_failures_are_edit_retries(repo, capsys, monkeypatch) -> None:
    agent = Codex(repo)
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n*** End Patch"
    records = [agent.meta()]
    for ident in ("p1", "p2"):
        records += [agent.item(type="custom_tool_call", name="apply_patch", call_id=ident, input=patch),
                    agent.item(type="custom_tool_call_output", call_id=ident,
                               output="apply_patch verification failed: missing context")]
    records += agent.script('await tools.apply_patch("*** Begin Patch\\n*** Update File: src/b.py\\n");', [],
                            header="Script failed")
    jsonl(agent.path(), records)
    assert signals(repo, capsys, monkeypatch) == {
        ("edit-retry", "src/a.py"): 2, ("edit-retry", "src/b.py"): 1, ("tool-error-loop", "apply_patch"): 1}


def test_codex_subagent_prompts_are_not_corrections(repo, capsys, monkeypatch) -> None:
    agent = Codex(repo)
    jsonl(agent.path(), [agent.meta(source={"subagent": {}}), agent.user("do it"), agent.user("don't stop")])
    assert signals(repo, capsys, monkeypatch) == {}


def test_antigravity_commands_edits_and_corrections(repo, capsys, monkeypatch) -> None:
    host = Antigravity()
    host.map("conv", repo)
    edit = {"name": "edit_file", "args": {"Path": json.dumps(str(repo / "a.py")), "Target": "x"}}
    jsonl(host.path("conv"), [
        host.user("Add the flag"), *host.command("make test", 2, "broken"), *host.command("make test", 2, "broken"),
        host.record("MODEL", "PLANNER_RESPONSE", tool_calls=[edit, edit]),
        host.record("MODEL", "GENERIC", "ERROR", content="Encountered error in step execution: nope",
                    error="target content not found"),
        host.record("MODEL", "GENERIC", content="Created At: x\nedited"),
        *host.command("make bg", 0, "running"),
        host.user("no, undo that change"),
    ])
    assert signals(repo, capsys, monkeypatch) == {
        ("command-failure", "make test"): 2, ("command-retry", "make test"): 1,
        ("edit-retry", "a.py"): 1, ("tool-error-loop", "make test"): 1,
        ("user-correction", "revert-request"): 1,
    }


def test_a_call_and_its_result_may_straddle_two_scans(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    call, result = agent.bash("make slow", 2, "boom")
    path = jsonl(agent.path(), [call])
    assert signals(repo, capsys, monkeypatch) == {}
    jsonl(path, [result], append=True)
    payload = retro(repo, capsys, monkeypatch, "--min-count", "1")
    assert counts(payload) == {("command-failure", "make slow"): 1}
    assert payload["processed"]["transcripts"] == {"files": 1, "records": 1}


def test_codex_scope_and_turn_survive_across_scans(repo, tmp_path, capsys, monkeypatch) -> None:
    agent = Codex(repo)
    path = jsonl(agent.path(), [agent.meta(), agent.turn(tmp_path)])
    assert signals(repo, capsys, monkeypatch) == {}
    jsonl(path, agent.shell("make while-away", 2), append=True)
    assert signals(repo, capsys, monkeypatch) == {}
    jsonl(path, [agent.turn(repo), *agent.shell("make back", 2)], append=True)
    assert signals(repo, capsys, monkeypatch) == {("command-failure", "make back"): 1}


def test_a_partial_record_waits_for_its_newline(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    call, result = agent.bash("make x", 2)
    path = jsonl(agent.path(), [call])
    text = json.dumps(result)
    with path.open("a") as handle:
        handle.write(text[:20])
    assert signals(repo, capsys, monkeypatch) == {}
    with path.open("a") as handle:
        handle.write(text[20:] + "\n")
    assert signals(repo, capsys, monkeypatch) == {("command-failure", "make x"): 1}


def test_rewritten_and_forked_transcripts_are_not_recounted(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    history = agent.bash("make x", 2)
    path = jsonl(agent.path(), [*history, agent.user("y" * 500)])
    signals(repo, capsys, monkeypatch)
    # Rewritten in place (shorter), then forked into a second session file with the same call ids.
    jsonl(path, history)
    jsonl(path.with_name("forked.jsonl"), [*history, *agent.bash("make new", 2)])
    assert signals(repo, capsys, monkeypatch) == {
        ("command-failure", "make x"): 1, ("command-failure", "make new"): 1}


def test_malformed_records_are_ignored(repo, capsys, monkeypatch) -> None:
    agent, rollout = Claude(repo), Codex(repo)
    for path in (agent.path(), rollout.path()):
        path.parent.mkdir(parents=True, exist_ok=True)
    odd = [[1, 2], "text", {"type": "user", "cwd": 7, "message": {}}, {"type": "assistant", "cwd": str(repo),
           "message": {"content": [None, {"type": "tool_use", "input": "x"}]}}]
    agent.path().write_bytes(b"\xff\xfe\n{broken\n" + "".join(json.dumps(o) + "\n" for o in odd).encode())
    jsonl(agent.path(), agent.bash("make ok", 2), append=True)
    jsonl(rollout.path(), [rollout.meta(), {"type": "response_item"}, rollout.item(type="function_call"),
                           rollout.item(type="function_call", call_id="c", name="exec_command", arguments="["),
                           rollout.item(type="message", role="user", content="x")])
    assert signals(repo, capsys, monkeypatch) == {("command-failure", "make ok"): 1}


def test_state_keeps_only_in_scope_files(repo, tmp_path, capsys, monkeypatch) -> None:
    inside, foreign = Codex(repo, session="in"), Codex(tmp_path, session="out")
    jsonl(inside.path(), [inside.meta()])
    jsonl(foreign.path(), [foreign.meta(), *foreign.shell("make foreign", 2)])
    state = Path(retro(repo, capsys, monkeypatch)["state"])
    files = json.loads(state.read_text())["transcripts"]["files"]
    assert [Path(name).name for name in files] == ["rollout-in.jsonl"]
