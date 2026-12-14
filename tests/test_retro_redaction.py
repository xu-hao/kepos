"""Transcript and log text is untrusted: secrets and terminal control sequences never survive a scan."""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from conftest import init_repo, kepos, write
from kepos.friction.codex import _object_fields
from kepos.friction.gatesignatures import parse_runs
from kepos.friction.redact import safe_text
from kepos.friction.signals import error_line
from kepos.friction.workspace import Workspace
from retro_fixtures import Claude, backlogged, commit, jsonl, retro

# Assembled at runtime so no credential-shaped literal is committed.
PEM = "PRIVATE " + "KEY"
SECRETS = {
    "aws": "AKIA" + "Q7XJ2MZP4NRT8WKD",
    "github": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6",
    "fine-grained": "github_pat_" + "11ABCDEFG0123456789_abcdefghij",
    "api-key": "sk-" + "proj-9fQ2mXr7LkP0aZs4VbN8cTy1",
    "slack": "xoxb-" + "123456789012-abcdefABCDEF",
    "google": "AIza" + "SyD9x8Qw7Er6Ty5Ui4Op3As2Df1Gh0JkLz",
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N",
    "opaque": "Zm9vYmFyQkFaMTIzNDU2Nzg5MHF3ZXJ0eXVpb3BBU0RG",
}


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_token_shapes_are_redacted(name: str) -> None:
    result = safe_text(f"failed with {SECRETS[name]} here")
    assert SECRETS[name] not in result and "<redacted>" in result


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Authorization: Bearer abc.def-ghi_jkl123456", "abc.def-ghi"),
        ("header 'x-api-key: 12345abcde'", "12345abcde"),
        ("DB_PASSWORD=hunter2horse", "hunter2horse"),
        ('{"client_secret": "s3cr3t value"}', "s3cr3t value"),
        ("export GITHUB_TOKEN='abc123def'", "abc123def"),
        ("login --password hunter2horse --user a", "hunter2horse"),
        ("tool --api-key=zzz999yyy", "zzz999yyy"),
        ("curl -u admin:hunter2horse https://x", "hunter2horse"),
        ("git clone https://user:hunter2horse@example.com/r.git", "hunter2horse"),
        (f"-----BEGIN RSA {PEM}-----\nMIIEowIBAAKCAQEA\n-----END RSA {PEM}-----", "MIIEow"),
        (f"-----BEGIN OPENSSH {PEM}-----\nb3BlbnNzaC1rZXk", "b3BlbnNz"),
        ("mail someone.private@corp.example now", "someone.private"),
        ("open /home/someuser/notes", "someuser"),
        ("open /Users/someuser/notes", "someuser"),
    ],
)
def test_labelled_secrets_and_identities_are_redacted(text: str, secret: str) -> None:
    assert secret not in safe_text(text, 500)


@pytest.mark.parametrize(
    "text",
    ["commit 9b4f94ac0c36aed8ed5fe761ac15ff1e05353cd4",
     "tests/test_retro_gatelogs.py::test_configured_symlinks_out_of_the_workspace_are_skipped",
     "session 49848547-5d3e-4143-b30e-2bff2deb0306", "max_tokens exceeded", "3 passed: 12 bypass=off"],
)
def test_ordinary_identifiers_survive(text: str) -> None:
    assert safe_text(text, 500) == text


@pytest.mark.parametrize(
    "hostile",
    ["a." * 20000, "a-" * 20000, "x" * 40000, "token" * 8000, "a@" * 20000, " " * 40000 + "x", "\n" * 40000,
     "/a" * 20000, "--" * 20000],
    ids=["dots", "dashes", "run", "keywords", "ats", "spaces", "newlines", "slashes", "flags"],
)
def test_hostile_text_is_sanitized_in_linear_time(tmp_path: Path, hostile: str) -> None:
    workspace = Workspace(tmp_path, (str(tmp_path),), None)
    started = time.perf_counter()
    for _ in range(5):
        workspace.excerpt(hostile)
        safe_text(hostile)
        error_line(hostile)
        parse_runs([hostile, f"src/a.py:1: error: {hostile}  [x]"], 1)
    assert time.perf_counter() - started < 2.0


@pytest.mark.parametrize(
    ("text", "secret"),
    [("error: password=hunter2horse", "hunter2horse"), ("url?a=1&access_token=hunter2horse", "hunter2horse"),
     ("DB_PASS: hunter2horse", "hunter2horse"), ("gh --github-token hunter2horse", "hunter2horse")],
)
def test_secrets_nested_behind_other_labels_are_redacted(text: str, secret: str) -> None:
    assert secret not in safe_text(text, 500)


def test_redaction_precedes_truncation() -> None:
    padded = "x " * 70 + SECRETS["github"]
    assert "ghp_" not in safe_text(padded, 160)


def test_control_sequences_are_removed() -> None:
    hostile = "a\x1b[2J\x1b]0;title\x07b\r\nc\x00d‮e"
    assert safe_text(hostile) == "ab c d e"


def test_no_secret_survives_any_scan_output(tmp_path: Path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    token, key = SECRETS["github"], SECRETS["api-key"]
    for number in (1, 2):
        commit(repo, f"fix: rotate {token} \x1b[31m{number}", {"src/a.py": f"v = {number}\n"}, monkeypatch,
               f"2026-02-0{number * 3}T00:00:00Z")
    log = write(tmp_path, "gate.log", f"FAILED tests/test_a.py::test_a - bad token {token}\n"
                f"src/a.py:1:1: E501 {key} \x1b[2J\n")
    agent = Claude(repo)
    command = f"API_TOKEN={token} deploy-tool --password {key} # {token}"
    records = [agent.user("Ship it")]
    for _ in range(2):
        records += agent.bash(command, 1, f"error: rejected {token} \x1b[2J for {key}")
        records.append(agent.user(f"no, use {key} instead\x1b[0m"))
        records += agent.tool(f"mcp__x__{token}", {}, f"Error: {key}", error=True)
    jsonl(agent.path(), records)
    args = ["--gate-log", str(log), "--min-count", "1", "--backlog"]
    payload = retro(repo, capsys, monkeypatch, *args)
    _, table, _ = kepos(["retro", *args, "--full", "--limit", "100"], repo, capsys, monkeypatch)
    store = repo / ".git" / "kepos"
    smells = backlogged(repo, capsys, monkeypatch)
    assert len(smells) >= len(payload["findings"]) > 0
    database = "".join(path.read_bytes().decode("latin-1") for path in store.glob("backlog.sqlite3*"))
    assert token not in database and key not in database
    outputs = [str(payload), table, (store / "watermarks.json").read_text(), str(smells)]
    assert {item["source"] for item in payload["findings"]} == {"git", "gate", "transcript"}
    for output in outputs:
        assert token not in output and key not in output
        assert "\x1b" not in output and "\\x1b" not in output and "\\u001b" not in output
    assert "<redacted>" in outputs[0]


@pytest.mark.parametrize("hostile", ["{" + "/*" * 40000, "{" + '\\"' * 40000, "{cmd:" * 20000, "{`" * 40000],
                         ids=["comments", "escaped-quotes", "keys", "backticks"])
def test_hostile_codex_wrappers_are_parsed_in_bounded_time(hostile: str) -> None:
    started = time.perf_counter()
    _object_fields(hostile)
    assert time.perf_counter() - started < 5.0
