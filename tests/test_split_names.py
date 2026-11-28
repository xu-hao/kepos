"""Shallow split-name detection (`*_part2.*`, `*_utils2.*`, `*_helpers2.*`, numbered siblings)."""

from __future__ import annotations

import pytest

from conftest import kepos_json, write
from kepos.measure import is_split_name


@pytest.mark.parametrize(
    "relpath",
    ["pkg/cli_part2.py", "pkg/models_utils2.py", "pkg/view_helpers2.ts", "a/b/core-part3.go",
     "pkg/utils2.py", "pkg/helper_3.rb", "pkg/misc2.py", "x/handlers_more2.js", "pkg/Part2.py"],
)
def test_split_suffixes_are_flagged(relpath: str) -> None:
    assert is_split_name(relpath, set())


@pytest.mark.parametrize(
    "relpath",
    ["pkg/oauth2.py", "pkg/base64.py", "pkg/test_part2_detection.py", "pkg/http2.py", "pkg/v1.py",
     "pkg/departments.py", "pkg/utils.py"],
)
def test_legitimate_names_are_not_flagged(relpath: str) -> None:
    assert not is_split_name(relpath, set())


def test_numbered_sibling_of_an_existing_module_is_flagged() -> None:
    existing = {"pkg/cli.py", "pkg/cli2.py", "pkg/store_2.py", "pkg/store.py", "top.py", "top2.py"}
    assert is_split_name("pkg/cli2.py", existing)
    assert is_split_name("pkg/store_2.py", existing)
    assert is_split_name("top2.py", existing)
    assert not is_split_name("pkg/cli2.py", {"other/cli.py"})
    assert not is_split_name("pkg/cli1.py", {"pkg/cli.py"})


def test_check_reports_split_names(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "src/engine.py", "x = 1\n")
    write(tmp_path, "src/engine2.py", "y = 1\n")
    write(tmp_path, "src/engine_part2.py", "z = 1\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert [(v["rule"], v["path"]) for v in payload["violations"]] == [
        ("split-name", "src/engine2.py"), ("split-name", "src/engine_part2.py")]


def test_allow_list_and_disable(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "src/engine_part2.py", "z = 1\n")
    write(tmp_path, "kepos.toml", "[split_names]\nallow = ['src/engine_part*.py']\n")
    assert kepos_json(["check"], tmp_path, capsys, monkeypatch)[0] == 0
    write(tmp_path, "kepos.toml", "[split_names]\nenabled = false\n")
    assert kepos_json(["check"], tmp_path, capsys, monkeypatch)[0] == 0
