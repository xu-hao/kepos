"""Transcript isolation: only this repository's sessions, records, and commands are ever reported."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

import pytest

from conftest import git, init_repo, write
from kepos.friction import antigravity, claude
from kepos.friction.workspace import discover_workspace
from retro_fixtures import Antigravity, Claude, Codex, backlogged, by_kind, home, jsonl, retro

LEAK = "zzleak"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = init_repo(tmp_path / "work" / "repo")
    (path / "docs" / "guides").mkdir(parents=True)
    return path


def failures(agent: Claude, name: str, **extra) -> list[dict]:
    return [r for _ in range(2) for r in agent.bash(f"make {name}", 2, f"{name} exploded", **extra)]


def retro_all(repo: Path, capsys, monkeypatch, *args: str) -> tuple[dict, str]:
    """Run retro with backlog write and return the payload plus every byte produced or stored."""

    payload = retro(repo, capsys, monkeypatch, "--min-count", "1", "--backlog", *args)
    stored = (repo / ".git" / "kepos" / "watermarks.json").read_text()
    return payload, f"{payload}{stored}{backlogged(repo, capsys, monkeypatch)}"


def commands(payload: dict) -> dict[str, int]:
    return {k: v["count"] for k, v in by_kind(payload, "command-failure").items()}


def test_claude_discovery_skips_unrelated_and_colliding_projects(repo, tmp_path) -> None:
    other = init_repo(tmp_path / "work" / "other")
    sibling = init_repo(tmp_path / "work" / "repo-sibling")
    for directory in (repo, repo / "docs" / "guides", other, sibling, tmp_path / "work"):
        agent = Claude(directory)
        jsonl(agent.path(), [agent.user("hello")])
    found = list(claude.discover(str(home() / ".claude"), discover_workspace(repo)))
    assert sorted(found) == sorted(
        str(Claude(directory).path()) for directory in (repo, repo / "docs" / "guides"))


def test_other_projects_never_reach_findings_or_state(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / f"other-{LEAK}")
    # Lossy slugs: ``repo/docs`` and the sibling ``repo-docs`` share one project directory name.
    sibling = init_repo(tmp_path / "work" / "repo-docs")
    for directory, name in ((other, f"{LEAK}-other"), (sibling, f"{LEAK}-sibling"), (repo / "docs", "inside")):
        agent = Claude(directory, session=f"s-{name}")
        jsonl(agent.path(), failures(agent, name))
    assert Claude(sibling).path().parent == Claude(repo / "docs").path().parent
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == {"make inside": 2}
    # The sibling shares the opened directory, but neither its session file nor its content is recorded.
    assert LEAK not in everything and "s-inside.jsonl" in everything


def test_records_after_leaving_the_repository_are_dropped(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / "other")
    inside, outside = Claude(repo), Claude(other)
    jsonl(inside.path(), [*failures(inside, "here"), *failures(outside, LEAK), inside.record("user", f"no, {LEAK}")])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == {"make here": 2}
    assert f"make {LEAK}" not in everything


@pytest.mark.parametrize(
    "command",
    [
        "cd {other} && make " + LEAK,
        "cd ../other; make " + LEAK,
        "cd .. && make " + LEAK,
        'cd "$OTHER_PROJECT" && make ' + LEAK,
        "cd ~ && make " + LEAK,
        "cd && make " + LEAK,
        "pushd {other} && make " + LEAK,
        "git -C {other} push " + LEAK,
        "make -C {other} " + LEAK,
        "git --git-dir={other}/.git show " + LEAK,
        "make {other}/" + LEAK,
        "cat ../other/" + LEAK,
        "bash -c 'true' && cat {other}/notes-" + LEAK,
        "python3 - <<'EOF'\nopen('{other}/" + LEAK + "').read()\nEOF",
        "bash <<'EOF'\ncd {other} && make " + LEAK + "\nEOF",
        "python3 -c \"open('{other}/" + LEAK + "')\"",
        "python3 -c \"open('../other/" + LEAK + "')\"",
    ],
)
def test_commands_reaching_outside_are_dropped(repo, tmp_path, capsys, monkeypatch, command: str) -> None:
    other = init_repo(tmp_path / "work" / "other")
    agent = Claude(repo)
    text = command.format(other=other)
    jsonl(agent.path(), [*agent.bash(text, 2, f"{LEAK} output"), *agent.bash(text, 2, f"{LEAK} output")])
    payload, everything = retro_all(repo, capsys, monkeypatch, "--no-transcripts")
    assert payload["findings"] == []
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


def test_file_tools_outside_the_repository_are_dropped(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / "other")
    agent = Claude(repo)
    records = []
    for name, key in (("Edit", "file_path"), ("Read", "file_path"), ("Grep", "path"), ("NotebookEdit", "notebook_path"),
                      ("mcp__shell__run", "cwd"), ("mcp__exec__run", "workdir")):
        records += agent.tool(name, {key: str(other / LEAK)}, f"{LEAK} not found", error=True)
    jsonl(agent.path(), records)
    rollout = Codex(repo)
    jsonl(rollout.path(), [
        rollout.meta(), rollout.item(type="function_call", name="mcp__exec", call_id="m1",
                                     arguments=json.dumps({"cwd": str(other)})),
        rollout.item(type="function_call_output", call_id="m1", output=f"error: {LEAK}"),
    ])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


def test_external_paths_and_urls_in_output_are_scrubbed(repo, tmp_path, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    output = (f"error: {repo}/src/a.py conflicts with /srv/{LEAK}/b.py and ../{LEAK}/c.py "
              f"see https://example.com/{LEAK}/repo and git@example.com:{LEAK}/repo.git >/opt/{LEAK}/x")
    jsonl(agent.path(), agent.bash("make build", 2, output))
    payload, _ = retro_all(repo, capsys, monkeypatch)
    [item] = payload["findings"]
    assert item["evidence"][0]["excerpt"] == (
        "error: src/a.py conflicts with <path> and <path> see <url> and <remote> ><path>")


def test_nested_foreign_repositories_are_excluded(repo, capsys, monkeypatch) -> None:
    nested = init_repo(repo / "vendor" / "dep")
    agent = Claude(nested, session="nested")
    jsonl(agent.path(), failures(agent, LEAK))
    local = Claude(repo)
    jsonl(local.path(), [*local.bash(f"cd vendor/dep && make {LEAK}", 2), *local.bash("make mine", 2)])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == {"make mine": 1} and LEAK not in everything


def test_linked_worktrees_belong_to_the_repository(repo, tmp_path, capsys, monkeypatch) -> None:
    linked = tmp_path / "elsewhere" / "ticket-wt"
    git(["worktree", "add", "-q", "-b", "ticket", str(linked)], repo)
    inner = repo / ".trees" / "inner"
    git(["worktree", "add", "-q", "-b", "inner", str(inner)], repo)
    for directory, name in ((linked, "linked"), (inner, "inner"), (repo, "main")):
        agent = Claude(directory, session=name)
        jsonl(agent.path(), agent.bash(f"cd {repo} && make {name}", 2))
    for workdir in (repo, linked):
        payload = retro(workdir, capsys, monkeypatch, "--min-count", "1", "--full")
        assert commands(payload) == {"make linked": 1, "make inner": 1, "make main": 1}


def test_a_new_worktree_brings_older_sessions_into_view(repo, tmp_path, capsys, monkeypatch) -> None:
    linked = tmp_path / "later-wt"
    agent = Claude(linked, session="early")
    path = jsonl(agent.path(), agent.bash("make early", 2))
    os.utime(path, (1_000_000, 1_000_000))
    assert retro(repo, capsys, monkeypatch, "--min-count", "1")["findings"] == []
    git(["worktree", "add", "-q", "-b", "later", str(linked)], repo)
    assert commands(retro(repo, capsys, monkeypatch, "--min-count", "1")) == {"make early": 1}


def test_removed_worktree_path_reused_by_another_repository(repo, tmp_path, capsys, monkeypatch) -> None:
    reused = tmp_path / "reused"
    git(["worktree", "add", "-q", "-b", "gone", str(reused)], repo)
    shutil.rmtree(reused)
    init_repo(reused)
    agent = Claude(reused)
    jsonl(agent.path(), failures(agent, LEAK))
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


def test_codex_rollouts_are_confined_by_session_turn_and_workdir(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / "other")
    foreign = Codex(other, session="foreign")
    jsonl(foreign.path(), [foreign.meta(), foreign.turn(repo), *foreign.shell(f"make {LEAK}-meta", 2)])
    agent = Codex(repo, session="local")
    script = (f'await tools.exec_command({{cmd: "make {LEAK}-script", workdir: "{other}"}});\n'
              'await tools.exec_command({cmd: "make scripted"});')
    dynamic = f'const d = "{other}";\nawait tools.exec_command({{cmd: "make {LEAK}-dyn", workdir: d}});'
    shorthand = f'const workdir = "{other}";\nawait tools.exec_command({{cmd: "make {LEAK}-short", workdir}});'
    jsonl(agent.path(), [
        agent.meta(), agent.turn(repo), *agent.shell("make local", 2),
        *agent.shell(f"make {LEAK}-workdir", 2, workdir=str(other)),
        *agent.shell(f"cd {other} && make {LEAK}-cd", 2),
        *agent.script(script, [(2, f"{LEAK} out"), (2, "boom")]),
        *agent.script(dynamic, [(2, LEAK)]), *agent.script(shorthand, [(2, LEAK)]),
        agent.turn(other), *agent.shell(f"make {LEAK}-turn", 2), agent.user(f"no, {LEAK}"),
        agent.turn(repo), *agent.shell("make local", 2),
    ])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == {"make local": 2, "make scripted": 1}
    assert LEAK not in everything
    assert str(foreign.path()) not in everything and "rollout-foreign" not in everything


@pytest.mark.parametrize(
    "call",
    [
        'tools.exec_command({cmd: "make LEAK", "workdir": "OTHER"})',
        "tools.exec_command({cmd: \"make LEAK\", 'workdir': 'OTHER'})",
        """tools.exec_command({cmd: "jq 'map({b})' LEAK.json", workdir: "OTHER"})""",
        """tools.exec_command({cmd: "echo '})' LEAK", yield_time_ms: 1, workdir: "OTHER"})""",
        """tools.exec_command({cmd: "echo workdir: '.' LEAK", workdir: "OTHER"})""",
        'tools.exec_command({note: "}", cmd: "make LEAK", workdir: "OTHER"})',
        'tools.exec_command({...inOtherProject, cmd: "make LEAK"})',
        'tools.exec_command(args);\nconst unrelated = {cmd: "make LEAK"}',
        'tools.exec_command({cmd: "make LEAK", workdir: base + "/x"})',
        'tools.exec_command({cmd: "make LEAK" + suffix})',
        '// workdir: "."\ntools.exec_command({cmd: "make LEAK", /* workdir: "." */ workdir: "OTHER"})',
    ],
    ids=["double-quoted-key", "single-quoted-key", "brace-in-jq", "closer-in-string", "decoy-in-command",
         "brace-in-field", "spread", "variable-arguments", "computed-workdir", "computed-command", "comment-decoy"],
)
def test_codex_wrappers_that_cannot_be_confined_are_dropped(repo, tmp_path, capsys, monkeypatch, call: str) -> None:
    other = init_repo(tmp_path / "work" / "other")
    agent = Codex(repo)
    script = f"await {call.replace('OTHER', str(other)).replace('LEAK', LEAK)};"
    jsonl(agent.path(), [agent.meta(), *agent.script(script, [(2, f"{LEAK} failed")])])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


@pytest.mark.parametrize(
    "call",
    [
        'tools.exec_command({"cmd": "make quoted", "workdir": "."})',
        'tools.exec_command({\n  cmd: "make quoted",\n  workdir: "docs",\n  yield_time_ms: 100\n})',
        'tools.exec_command({cmd:"make quoted",max_output_tokens:5})',
    ],
    ids=["json-style", "multi-line", "compact"],
)
def test_codex_literal_wrapper_arguments_are_read(repo, capsys, monkeypatch, call: str) -> None:
    agent = Codex(repo)
    jsonl(agent.path(), [agent.meta(), *agent.script(f"await {call};", [(2, "boom")])])
    assert commands(retro(repo, capsys, monkeypatch, "--min-count", "1")) == {"make quoted": 1}


def test_codex_patches_must_stay_inside(repo, tmp_path, capsys, monkeypatch) -> None:
    agent = Codex(repo)
    patch = f"*** Begin Patch\n*** Update File: ../other/{LEAK}.py\n*** End Patch"
    jsonl(agent.path(), [
        agent.meta(), agent.item(type="custom_tool_call", name="apply_patch", call_id="p1", input=patch),
        agent.item(type="custom_tool_call_output", call_id="p1", output="apply_patch verification failed"),
    ])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


def test_antigravity_requires_every_mapped_workspace_inside(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / "other")
    host = Antigravity()
    host.map("conv-local", repo)
    host.map("conv-foreign", other)
    host.map("conv-mixed", repo)
    host.map("conv-mixed", other)
    for conversation, name in (("conv-local", "local"), ("conv-foreign", f"{LEAK}-a"),
                               ("conv-mixed", f"{LEAK}-b"), ("conv-unmapped", f"{LEAK}-c")):
        jsonl(host.path(conversation), [*host.command(f"make {name}", 2), *host.command(f"make {name}", 2)])
    jsonl(host.path("conv-local"), host.command(f"cd {other} && make {LEAK}-d", 2), append=True)
    workspace = discover_workspace(repo)
    assert list(antigravity.discover(str(host.base), workspace)) == [str(host.path("conv-local"))]
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == {"make local": 2} and LEAK not in everything
    assert "conv-foreign" not in everything and "conv-unmapped" not in everything


@pytest.mark.parametrize("explicit", [False, True], ids=["default-location", "transcripts-dir"])
def test_antigravity_mapping_recorded_after_a_scan_is_still_picked_up(
    repo, tmp_path, capsys, monkeypatch, explicit: bool
) -> None:
    host = Antigravity(tmp_path / "export" if explicit else None)
    args = ["--min-count", "1", *(["--transcripts", str(host.base)] if explicit else [])]
    path = jsonl(host.path("conv-late"), host.command("make late", 2))
    os.utime(path, (1_000_000, 1_000_000))
    assert retro(repo, capsys, monkeypatch, *args)["findings"] == []
    # The host records the conversation's workspace only after the transcript was last written.
    host.map("conv-late", repo)
    assert commands(retro(repo, capsys, monkeypatch, *args)) == {"make late": 1}


def test_antigravity_last_conversation_cache_also_scopes(repo, tmp_path, capsys, monkeypatch) -> None:
    host = Antigravity()
    host.map("conv-a", repo)
    write(host.base, "cache/last_conversations.json", f'{{"{tmp_path}": "conv-a"}}')
    jsonl(host.path("conv-a"), host.command(f"make {LEAK}", 2))
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert payload["findings"] == [] and LEAK not in everything


@pytest.mark.parametrize(("scheme", "kept"), [
    ("", {"make local": 1}),
    ("file://", {"make local": 1}),
    ("file://localhost", {}),  # A URI with a host part names no local directory.
], ids=["plain-cwd", "file-uri-cwd", "file-uri-with-host-cwd"])
@pytest.mark.parametrize("escape", ["-f ../../../other/Makefile", "&& cd ../../.. && make"], ids=["operand", "cd"])
def test_antigravity_command_directory_is_resolved_before_confinement(
    repo, tmp_path, capsys, monkeypatch, scheme: str, kept: dict[str, int], escape: str
) -> None:
    init_repo(tmp_path / "work" / "other")
    inside = f"{scheme}{repo / 'docs' / 'guides'}"
    host = Antigravity()
    host.map("conv-a", repo)
    # From docs/guides, three levels up is outside this repository.
    jsonl(host.path("conv-a"), [*host.command(f"make {LEAK} {escape}", 2, Cwd=inside),
                                *host.command("make local -f ../../README.md", 2, Cwd=inside)])
    payload, everything = retro_all(repo, capsys, monkeypatch)
    assert commands(payload) == kept and LEAK not in everything


def test_explicit_transcript_directories_are_still_confined(repo, tmp_path, capsys, monkeypatch) -> None:
    other = init_repo(tmp_path / "work" / "other")
    export = tmp_path / "export"
    for agent, name in ((Claude(repo), "claude"), (Claude(other, session="x"), f"{LEAK}-claude")):
        jsonl(export / "claude" / f"{agent.session}.jsonl", agent.bash(f"make {name}", 2))
    for rollout, name in ((Codex(repo), "codex"), (Codex(other, session="y"), f"{LEAK}-codex")):
        jsonl(export / "codex" / f"{rollout.session}.jsonl", [rollout.meta(), *rollout.shell(f"make {name}", 2)])
    host = Antigravity(export / "agy")
    host.map("conv-a", repo)
    jsonl(host.path("conv-a"), host.command("make agy", 2))
    jsonl(export / "loose.jsonl", host.command(f"make {LEAK}-loose", 2))
    default = Claude(repo, session="default-location")
    jsonl(default.path(), default.bash("make default-location", 2))
    payload, everything = retro_all(repo, capsys, monkeypatch, "--transcripts", str(export))
    assert commands(payload) == {"make claude": 1, "make codex": 1, "make agy": 1}
    assert LEAK not in everything
    # The explicit directory replaced the defaults; a later default scan still finds them.
    assert "make default-location" in commands(retro(repo, capsys, monkeypatch, "--min-count", "1"))


def test_explicit_claude_files_may_open_with_many_metadata_records(repo, tmp_path, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    metadata = [{"type": "queue-operation", "sessionId": agent.session}] * 60
    jsonl(tmp_path / "export" / "session.jsonl", [*metadata, *agent.bash("make late", 2)])
    payload = retro(repo, capsys, monkeypatch, "--min-count", "1", "--transcripts", str(tmp_path / "export"))
    assert commands(payload) == {"make late": 1}


def test_environment_overrides_select_host_directories(repo, tmp_path, capsys, monkeypatch) -> None:
    claude_home, codex_home = tmp_path / "claude-home", tmp_path / "codex-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    agent, rollout = Claude(repo), Codex(repo)
    jsonl(claude_home / agent.path().relative_to(home() / ".claude"), agent.bash("make a", 2))
    jsonl(codex_home / "archived_sessions" / "r.jsonl", [rollout.meta(), *rollout.shell("make b", 2)])
    assert commands(retro(repo, capsys, monkeypatch, "--min-count", "1")) == {"make a": 1, "make b": 1}


def test_no_transcripts_flag_reads_none(repo, capsys, monkeypatch) -> None:
    agent = Claude(repo)
    jsonl(agent.path(), failures(agent, "x"))
    payload = retro(repo, capsys, monkeypatch, "--no-transcripts", "--min-count", "1")
    assert payload["findings"] == [] and "transcripts" not in payload["processed"]
