"""Policy discovery and validation (kepos.toml and [tool.kepos])."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import kepos, kepos_json, write

BIG = "x = 1\n" * 5


def test_kepos_toml_is_loaded(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 4\n")
    write(tmp_path, "a.py", BIG)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert payload["config"] == str(tmp_path / "kepos.toml")


def test_pyproject_tool_kepos_is_loaded(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\n\n[tool.kepos.files]\nmax_lines = 4\n")
    write(tmp_path, "a.py", BIG)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert payload["config"] == str(tmp_path / "pyproject.toml")


def test_pyproject_without_tool_kepos_uses_defaults(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\n")
    write(tmp_path, "a.py", BIG)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 0
    assert payload["config"] is None


def test_kepos_toml_takes_precedence_over_pyproject(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "pyproject.toml", "[tool.kepos.files]\nmax_lines = 4\n")
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 100\n")
    write(tmp_path, "a.py", BIG)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 0
    assert payload["config"] == str(tmp_path / "kepos.toml")


def test_policy_is_discovered_from_a_subdirectory(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 4\n")
    write(tmp_path, "a.py", BIG)
    sub = tmp_path / "pkg" / "deep"
    sub.mkdir(parents=True)
    code, payload = kepos_json(["gate"], sub, capsys, monkeypatch)
    assert code == 1
    assert payload["root"] == str(tmp_path.resolve())
    assert [v["path"] for v in payload["violations"]] == ["a.py"]


def test_explicit_root_and_config(tmp_path, capsys, monkeypatch) -> None:
    project = tmp_path / "project"
    write(project, "a.py", BIG)
    policy = write(tmp_path, "policies/strict.toml", "[files]\nmax_lines = 4\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    code, payload = kepos_json(["gate", "--root", str(project), "--config", str(policy)], elsewhere,
                               capsys, monkeypatch)
    assert code == 1
    assert payload["config"] == str(policy)


@pytest.mark.parametrize(
    ("toml", "needle"),
    [
        ("[files\n", "invalid TOML"),
        ("[unknown]\nx = 1\n", "unknown section [unknown]"),
        ("[" + "q" + "ueue]\npromote_threshold = 2\n", "unknown section [" + "q" + "ueue]"),
        ("[" + "s" + "can]\ngate_logs = []\n", "unknown section [" + "s" + "can]"),
        ("[files]\nmax_lines = -1\n", "files.max_lines"),
        ("[files]\nmax_lines = true\n", "files.max_lines"),
        ("[files]\ninclude = 'src/*.py'\n", "files.include"),
        ("[files]\nmaxlines = 3\n", "unknown key files.maxlines"),
        ("[context]\nignore_managed_blocks = 'yes'\n", "context.ignore_managed_blocks"),
        ("[context]\nignore_managed_blocks = 1\n", "context.ignore_managed_blocks"),
        ("[split_names]\nenabled = 'yes'\n", "split_names.enabled"),
        ("[suppressions]\nkinds = ['noqa', 'pylint']\n", "unknown suppression kinds"),
        ("files = 3\n", "[files] must be a table"),
        ("[ratchets.files]\n'a.py' = { lines = 'x' }\n", "non-negative integer"),
        ("[ratchets.files]\n'a.py' = { branches = 3 }\n", "unknown metric"),
        ("[ratchets]\nsplit_names = 'a.py'\n", "split_names must be an array"),
        ("[ratchets]\nmystery = 1\n", "unknown ratchets key"),
        ("[ratchets.suppressions]\n'a.py' = { pylint = 1 }\n", "unknown metric"),
    ],
)
def test_invalid_policy_is_a_config_error(tmp_path, capsys, monkeypatch, toml: str, needle: str) -> None:
    write(tmp_path, "kepos.toml", toml)
    code, _, err = kepos(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 2
    assert needle in err


def test_missing_explicit_config_is_a_config_error(tmp_path, capsys, monkeypatch) -> None:
    code, _, err = kepos(["gate", "--root", str(tmp_path), "--config", str(tmp_path / "nope.toml")],
                        tmp_path, capsys, monkeypatch)
    assert code == 2
    assert "config file not found" in err


def test_explicit_pyproject_without_tool_kepos_is_an_error(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\n")
    code, _, err = kepos(["gate", "--config", str(tmp_path / "pyproject.toml")], tmp_path, capsys, monkeypatch)
    assert code == 2
    assert "no [tool.kepos] table" in err


def test_false_disables_a_ceiling(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = false\nmax_bytes = false\n")
    write(tmp_path, "a.py", "x = 1\n" * 2000)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 0, payload["violations"]


def test_exclude_patterns_skip_directories_and_files(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 4\nexclude = ['vendor', 'gen_*.py']\n")
    write(tmp_path, "vendor/lib/big.py", BIG)
    write(tmp_path, "src/gen_model.py", BIG)
    write(tmp_path, "src/ok.py", "x = 1\n")
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 0, payload["violations"]
    assert payload["summary"]["files_scanned"] == 1


def test_include_patterns_select_sources(tmp_path: Path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 4\ninclude = ['src/**/*.py']\n")
    write(tmp_path, "scripts/big.py", BIG)
    write(tmp_path, "src/pkg/big.py", BIG)
    code, payload = kepos_json(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert [v["path"] for v in payload["violations"]] == ["src/pkg/big.py"]
