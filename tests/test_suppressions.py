"""Inline escape-hatch suppression ratchets."""

from __future__ import annotations

import textwrap

from conftest import kepos_json, write
from kepos.suppressions import count_text


def _counts(tmp_path, capsys, monkeypatch, relpath: str, content: str, policy: str = "") -> dict[str, int]:
    write(tmp_path, "kepos.toml", policy)
    write(tmp_path, relpath, textwrap.dedent(content))
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    found = {v["metric"]: v["value"] for v in payload["violations"] if v["category"] == "suppressions"}
    assert code == (1 if payload["violations"] else 0)
    return found


def test_python_comment_suppressions(tmp_path, capsys, monkeypatch) -> None:
    source = """
    import os  # noqa: F401
    import sys  # NOQA
    x: int = "a"  # type: ignore[assignment]
    y = 1  # eslint-disable-line
    """
    found = _counts(tmp_path, capsys, monkeypatch, "m.py", source)
    assert found == {"noqa": 2, "type-ignore": 1, "eslint-disable": 1}


def test_python_string_literals_are_not_suppressions(tmp_path, capsys, monkeypatch) -> None:
    source = '''
    DOC = "add # noqa or # type: ignore to silence"
    HELP = """pytest.mark.skip and pytest.mark.xfail"""
    '''
    assert _counts(tmp_path, capsys, monkeypatch, "m.py", source) == {}


def test_pytest_skip_and_xfail_markers(tmp_path, capsys, monkeypatch) -> None:
    source = """
    import pytest
    import unittest
    from pytest import mark

    pytestmark = pytest.mark.skipif(True, reason="x")

    @pytest.mark.skip(reason="flaky")
    def test_a(): pass

    @mark.xfail
    def test_b(): pass

    @unittest.expectedFailure
    def test_c(): pass

    def test_d():
        pytest.skip("later")
        pytest.xfail("later")
    """
    found = _counts(tmp_path, capsys, monkeypatch, "tests/test_m.py", source)
    assert found == {"pytest-skip": 3, "pytest-xfail": 3}


def test_javascript_and_typescript_suppressions(tmp_path, capsys, monkeypatch) -> None:
    source = """
    /* eslint-disable */
    // eslint-disable-next-line no-console
    // @ts-ignore
    // @ts-expect-error
    const x = 1; // eslint-enable is not a suppression
    """
    found = _counts(tmp_path, capsys, monkeypatch, "web/app.ts", source)
    assert found == {"eslint-disable": 2, "ts-ignore": 2}


def test_max_per_file_and_kind_selection(tmp_path, capsys, monkeypatch) -> None:
    source = "a = 1  # noqa\nb = 2  # noqa\nc = 3  # type: ignore\n"
    assert _counts(tmp_path, capsys, monkeypatch, "m.py", source, "[suppressions]\nmax_per_file = 2\n") == {}
    policy = "[suppressions]\nkinds = ['type-ignore']\n"
    assert _counts(tmp_path, capsys, monkeypatch, "m.py", source, policy) == {"type-ignore": 1}


def test_unparseable_python_falls_back_to_text_scanning(tmp_path, capsys, monkeypatch) -> None:
    found = _counts(tmp_path, capsys, monkeypatch, "broken.py", "def (:  # noqa\n")
    assert found == {"noqa": 1}


def test_count_text_counts_every_occurrence() -> None:
    text = "x  # noqa  # noqa\n@pytest.mark.xfail\npytest.mark.skipif(True)\n"
    assert dict(count_text(text)) == {"noqa": 2, "pytest-xfail": 1, "pytest-skip": 1}
