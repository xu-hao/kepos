"""Glob matching and TOML emission/replacement helpers."""

from __future__ import annotations

import tomllib

import pytest

from kepos.models import KeposError
from kepos.ratchet import default_template
from kepos.tomlwrite import replace_tables, split_dotted, toml_string, write_tables
from kepos.tree import glob_match


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("a/b/AGENTS.md", "AGENTS.md", True),
        ("src/x.py", "*.py", True),
        ("src/x.py", "src/*.py", True),
        ("src/pkg/x.py", "src/*.py", False),
        ("src/pkg/x.py", "src/**/*.py", True),
        ("src/x.py", "src/**/*.py", True),
        ("docs/index.md", "./docs/index.md", True),
        ("a/x1.py", "a/x[0-9].py", True),
        ("a/xa.py", "a/x[!0-9].py", True),
        ("a/x.py", "a/?.py", True),
        ("vendor/lib/x.py", "vendor/", False),
    ],
)
def test_glob_match(path: str, pattern: str, expected: bool) -> None:
    assert glob_match(path, pattern) is expected


def test_toml_string_escapes_round_trip() -> None:
    value = 'q"b\\s\tn\nctl\x01'
    assert tomllib.loads(f"k = {toml_string(value)}")["k"] == value


def test_split_dotted_handles_quotes_and_spaces() -> None:
    assert split_dotted(' tool . kepos."ratchets" ') == ("tool", "kepos", "ratchets")


def test_replace_tables_drops_old_subtables_only() -> None:
    text = "[a]\nx = 1\n[ratchets]\ny = 2\n[ratchets.files]\n'f' = { lines = 1 }\n[b]\nz = '''\n[ratchets]\n'''\n"
    updated = replace_tables(text, ("ratchets",), "[ratchets]\nw = 3\n")
    data = tomllib.loads(updated)
    assert data == {"a": {"x": 1}, "b": {"z": "[ratchets]\n"}, "ratchets": {"w": 3}}


def test_write_tables_refuses_when_isolation_fails(tmp_path) -> None:
    path = tmp_path / "kepos.toml"
    original = "ratchets.files = { }\n"
    path.write_text(original, encoding="utf-8")
    with pytest.raises(KeposError, match="refusing to write"):
        write_tables(path, original, ("ratchets",), "[ratchets]\n", {})
    assert path.read_text(encoding="utf-8") == original


def test_default_template_is_valid_policy() -> None:
    data = tomllib.loads(default_template())
    assert set(data) == {"context", "files", "python", "split_names", "suppressions", "backlog", "retro"}
    assert data["context"]["ignore_managed_blocks"] is True
    assert data["backlog"] == {"promote_threshold": 2}
    assert data["retro"] == {"gate_logs": []}
