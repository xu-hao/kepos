"""Public CLI surface: version, entry points, exit codes, and JSON envelopes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import isolated_env, kepos, kepos_json, run_module, write
from kepos import __version__
from kepos.cli import main


def test_version_is_0_3_1() -> None:
    assert __version__ == "0.3.1"


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "kepos 0.3.1"


def test_python_dash_m_entry_point(tmp_path: Path) -> None:
    proc = run_module(["--version"], tmp_path, isolated_env(tmp_path, with_git=False))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "kepos 0.3.1"


def test_help_lists_agile_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "{gate,ratchet,retro,store,backlog}" in out


@pytest.mark.parametrize("removed", ["bogus", "c" + "heck", "s" + "can", "q" + "ueue"])
def test_unknown_subcommand_is_usage_error(removed: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main([removed])
    assert exc.value.code == 2


def test_no_command_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage: kepos" in capsys.readouterr().err


def test_unknown_option_is_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["gate", "--bogus"])
    assert exc.value.code == 2


def test_ratchet_requires_a_mode(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["ratchet"])
    assert exc.value.code == 2


def test_ratchet_modes_are_mutually_exclusive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["ratchet", "--init", "--tighten"])
    assert exc.value.code == 2


def test_clean_tree_exits_zero_with_json_envelope(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "src/app.py", "def run():\n    return 1\n")
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 0
    assert payload["format"] == "kepos-gate-v1"
    assert payload["version"] == "0.3.1"
    assert payload["ok"] is True and payload["exit_code"] == 0
    assert payload["config"] is None
    assert payload["summary"]["files_scanned"] == 1
    assert payload["violations"] == [] and payload["baselined"] == [] and payload["tightenable"] == []


def test_violation_exits_one_with_finding_shape(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 2\n")
    write(tmp_path, "src/app.py", "a = 1\nb = 2\nc = 3\n")
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert payload["ok"] is False and payload["exit_code"] == 1
    [item] = payload["violations"]
    assert item == {
        "rule": "file-lines", "category": "files", "path": "src/app.py", "symbol": None, "line": None,
        "metric": "lines", "value": 3, "ceiling": 2, "baseline": None, "limit": 2,
    }


def test_text_output_lists_violations(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_bytes = 4\n")
    write(tmp_path, "tool.sh", "echo hello\n")
    code, out, _ = kepos(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert "VIOLATION file-bytes tool.sh: 11 bytes > limit 4" in out
    assert "kepos gate: FAILED: 1 violation(s)" in out


def test_config_error_exits_two_with_json_error(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 'many'\n")
    code, out, err = kepos(["gate", "--json"], tmp_path, capsys, monkeypatch)
    assert code == 2
    payload = json.loads(out)
    assert payload["format"] == "kepos-gate-v1"
    assert payload["ok"] is False and payload["exit_code"] == 2
    assert "files.max_lines" in payload["error"]
    assert "error:" in err


def test_root_must_be_a_directory(tmp_path, capsys, monkeypatch) -> None:
    code, _, err = kepos(["gate", "--root", str(tmp_path / "missing")], tmp_path, capsys, monkeypatch)
    assert code == 2
    assert "--root is not a directory" in err


def test_ratchet_json_error_envelope(tmp_path, capsys, monkeypatch) -> None:
    code, out, _ = kepos(["ratchet", "--allow-increase", "--json"], tmp_path, capsys, monkeypatch)
    assert code == 2
    payload = json.loads(out)
    assert payload["format"] == "kepos-ratchet-v1"
    assert "--reason" in payload["error"]


def test_reason_without_allow_increase_is_usage_error(tmp_path, capsys, monkeypatch) -> None:
    code, _, err = kepos(["ratchet", "--tighten", "--reason", "x"], tmp_path, capsys, monkeypatch)
    assert code == 2
    assert "--reason is only valid with --allow-increase" in err
