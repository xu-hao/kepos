"""Always-loaded context budgets on AGENTS.md, CLAUDE.md, SKILL.md, and index docs."""

from __future__ import annotations

import os

from conftest import kepos_json, write


def test_agents_md_line_budget(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 5\n")
    write(tmp_path, "AGENTS.md", "rule\n" * 6)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    [item] = payload["violations"]
    assert (item["rule"], item["path"], item["value"], item["limit"]) == ("context-lines", "AGENTS.md", 6, 5)


def test_byte_budget_and_trailing_partial_line(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 1\nmax_bytes = 10\n")
    write(tmp_path, "SKILL.md", "one\ntwo")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    [item] = payload["violations"]
    assert (item["rule"], item["value"]) == ("context-lines", 2)


def test_bytes_violation(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_bytes = 10\n")
    write(tmp_path, "CLAUDE.md", "x" * 11 + "\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert [v["rule"] for v in payload["violations"]] == ["context-bytes"]
    assert payload["violations"][0]["value"] == 12


def test_nested_skill_files_are_budgeted(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 2\n")
    write(tmp_path, "skills/deploy/SKILL.md", "a\nb\nc\n")
    write(tmp_path, "skills/review/SKILL.md", "a\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert [v["path"] for v in payload["violations"]] == ["skills/deploy/SKILL.md"]
    assert payload["summary"]["context_files"] == 2


def test_configured_index_docs_are_budgeted(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nfiles = ['AGENTS.md', 'docs/index.md']\nmax_lines = 2\n")
    write(tmp_path, "docs/index.md", "a\nb\nc\n")
    write(tmp_path, "docs/other.md", "a\nb\nc\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert [v["path"] for v in payload["violations"]] == ["docs/index.md"]


def test_claude_symlink_to_agents_is_counted_once(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 2\n")
    write(tmp_path, "AGENTS.md", "a\nb\nc\n")
    os.symlink("AGENTS.md", tmp_path / "CLAUDE.md")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert [v["path"] for v in payload["violations"]] == ["AGENTS.md"]
    assert payload["summary"]["context_files"] == 1


def test_markdown_is_not_a_source_file_by_default(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 2\n")
    write(tmp_path, "README.md", "a\n" * 50 + "# noqa\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0
    assert payload["summary"]["files_scanned"] == 0
