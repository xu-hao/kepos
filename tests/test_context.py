"""Always-loaded context budgets on AGENTS.md, CLAUDE.md, SKILL.md, and index docs."""

from __future__ import annotations

import os

import pytest

from conftest import kepos_json, write
from kepos.measure import measure_size, strip_managed_blocks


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


def test_managed_blocks_excluded_from_context_lines_and_bytes(tmp_path, capsys, monkeypatch) -> None:
    prose = "# Rules\n\nKeep small.\n"
    stamped = (
        "\n<!-- gardenia:begin -->\n"
        + ("managed line\n" * 10)
        + "<!-- gardenia:end -->\n\n"
        + "  <!-- tool_1.0-a:begin -->\t\n"
        + "Mentions <!-- inline:begin --> safely.\n"
        + "\t<!-- tool_1.0-a:end -->  \n"
    )
    write(tmp_path, "AGENTS.md", prose + stamped)
    write(tmp_path, "kepos.toml", f"[context]\nmax_lines = 3\nmax_bytes = {len(prose)}\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0, payload["violations"]

    write(tmp_path, "kepos.toml", f"[context]\nmax_lines = 2\nmax_bytes = {len(prose) - 1}\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    found = {(v["rule"], v["value"]) for v in payload["violations"]}
    assert found == {("context-lines", 3), ("context-bytes", len(prose))}


@pytest.mark.parametrize(
    "content",
    [
        "# Header\n\nBody\n",
        "<!-- a:begin -->\nx\n<!-- a:end -->\n\n# Header\n\nBody\n",
        "<!-- a:begin -->\nx\n<!-- a:end -->\n\n<!-- 0b:begin -->\ny\nz\n<!-- 0b:end -->\n\n# Header\n\nBody\n",
        "# Header\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n\nBody\n",
        "# Header\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n\n<!-- b:begin -->\ny\n<!-- b:end -->\n\nBody\n",
        "# Header\n\n<!-- a:begin -->\nx\n<!-- a:end -->\nBody\n",
        "# Header\n\nBody\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n",
        "# Header\n\nBody\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n\n<!-- b:begin -->\ny\nmore\n<!-- b:end -->\n",
        "# Header\n\nBody\n\n<!-- a:begin -->\nx\n<!-- a:end -->",
        "# Header\n\nBody\n  \t \n<!-- a:begin -->\nx\n<!-- a:end -->\n",
    ],
)
def test_managed_block_blank_separator_invariance(tmp_path, capsys, monkeypatch, content: str) -> None:
    base = b"# Header\n\nBody\n"
    assert strip_managed_blocks(content.encode("utf-8")) == base
    write(tmp_path, "kepos.toml", f"[context]\nmax_lines = 3\nmax_bytes = {len(base)}\n")
    write(tmp_path, "AGENTS.md", content)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0, payload["violations"]


def test_at_most_one_adjacent_blank_separator_is_consumed() -> None:
    assert strip_managed_blocks(b"# Header\n\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n") == b"# Header\n\n"
    assert strip_managed_blocks(b"<!-- a:begin -->\nx\n<!-- a:end -->\n\n\nBody\n") == b"\nBody\n"
    assert strip_managed_blocks(b"# Header\n\n<!-- a:begin -->\nx\n<!-- a:end -->\n\n") == b"# Header\n\n"


@pytest.mark.parametrize(
    "only_blocks",
    [
        "<!-- a:begin -->\nx\n<!-- a:end -->\n",
        "<!-- a:begin -->\nx\n<!-- a:end -->",
        "<!-- a:begin -->\nx\n<!-- a:end -->\n\n<!-- b:begin -->\ny\n<!-- b:end -->\n",
        "\n<!-- a:begin -->\nx\n<!-- a:end -->\n",
        "<!-- a:begin -->\nx\n<!-- a:end -->\n   \t\n",
    ],
)
def test_file_with_only_managed_blocks_measures_zero(tmp_path, capsys, monkeypatch, only_blocks: str) -> None:
    stripped = strip_managed_blocks(only_blocks.encode("utf-8"))
    assert stripped == b"" and measure_size(stripped) == (0, 0)
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 0\nmax_bytes = 0\n")
    write(tmp_path, "AGENTS.md", only_blocks)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0, payload["violations"]


def test_byte_for_byte_identity_crlf_and_partial_lines() -> None:
    samples = (
        b"",
        b"one\ntwo",
        b"one\r\ntwo\r\n",
        b"<!-- normal html comment -->\nprose",
        b"# Title\r\n\r\nParagraph without newline",
    )
    for raw in samples:
        assert strip_managed_blocks(raw) == raw

    crlf_stamped = b"# Header\r\n\r\n<!-- a:begin -->\r\nx\r\n<!-- a:end -->\r\n\r\nBody\r\n"
    assert strip_managed_blocks(crlf_stamped) == b"# Header\r\n\r\nBody\r\n"
    crlf_eof = b"# Header\r\n\r\nBody\r\n\r\n<!-- a:begin -->\r\nx\r\n<!-- a:end -->\r\n"
    assert strip_managed_blocks(crlf_eof) == b"# Header\r\n\r\nBody\r\n"


def test_ignore_managed_blocks_false_restores_whole_file_counts(tmp_path, capsys, monkeypatch) -> None:
    doc = "# Header\n\n<!-- a:begin -->\nmanaged\n<!-- a:end -->\n"
    raw_lines, raw_bytes = measure_size(doc.encode("utf-8"))
    write(tmp_path, "AGENTS.md", doc)
    write(tmp_path, "kepos.toml", "[context]\nignore_managed_blocks = false\nmax_lines = 1\nmax_bytes = 9\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    found = {(v["rule"], v["value"]) for v in payload["violations"]}
    assert found == {("context-lines", raw_lines), ("context-bytes", raw_bytes)}

    (tmp_path / "kepos.toml").unlink()
    write(
        tmp_path,
        "pyproject.toml",
        "[project]\nname = 'x'\n\n[tool.kepos.context]\nignore_managed_blocks = false\nmax_lines = 1\n",
    )
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1 and payload["violations"][0]["value"] == raw_lines


def test_source_files_do_not_strip_managed_blocks(tmp_path, capsys, monkeypatch) -> None:
    source = 'x = """\n<!-- a:begin -->\n1\n2\n3\n<!-- a:end -->\n"""\n'
    raw_lines, raw_bytes = measure_size(source.encode("utf-8"))
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 2\nmax_bytes = 20\n")
    write(tmp_path, "app.py", source)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    found = {(v["rule"], v["value"]) for v in payload["violations"]}
    assert found == {("file-lines", raw_lines), ("file-bytes", raw_bytes)}


@pytest.mark.parametrize(
    "malformed",
    [
        b"<!-- foo:begin -->\nhidden 1\nhidden 2\n",
        b"prose 1\n<!-- foo:end -->\n",
        b"<!-- a:begin -->\nhidden\n<!-- b:end -->\n",
        b"<!-- :begin -->\nhidden\n<!-- :end -->\n",
        b"<!-- -bad:begin -->\nhidden\n<!-- -bad:end -->\n",
        b"<!-- _bad:begin -->\nhidden\n<!-- _bad:end -->\n",
        b"<!-- .bad:begin -->\nhidden\n<!-- .bad:end -->\n",
        b"<!-- a/b:begin -->\nhidden\n<!-- a/b:end -->\n",
        b"<!-- Foo:begin -->\nhidden\n<!-- foo:end -->\n",
        b"<!-- a:BEGIN -->\nhidden\n<!-- a:END -->\n",
        b"<!-- a:begin extra -->\nhidden\n<!-- a:end -->\n",
        b"Prose <!-- a:begin -->\nhidden\n<!-- a:end -->\n",
        b"<!-- a:begin --> prose\nhidden\n<!-- a:end -->\n",
        b"<!-- a:begin -->\nhidden\n<!-- a:end --> trailing\n",
        b"<!-- a:begin --> <!-- a:end -->\n",
        b"prose\r<!-- a:begin -->\rhidden\r<!-- a:end -->\n",
        b"<!-- a:begin -->\nsmuggled\n<!-- b:end -->\nmore\n<!-- a:end -->\n",
        b"<!-- a:begin -->\n<!-- b:begin -->\nx\n<!-- a:end -->\n<!-- b:end -->\n",
    ],
)
def test_anti_gaming_malformed_and_inline_markers_stay_counted(
    tmp_path, capsys, monkeypatch, malformed: bytes
) -> None:
    assert strip_managed_blocks(malformed) == malformed
    expected_lines, expected_bytes = measure_size(malformed)
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 0\nmax_bytes = 0\n")
    (tmp_path / "AGENTS.md").write_bytes(malformed)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    found = {(v["rule"], v["value"]) for v in payload["violations"]}
    assert found == {("context-lines", expected_lines), ("context-bytes", expected_bytes)}


def test_nested_markers_strip_only_valid_non_nested_inner_pair(tmp_path, capsys, monkeypatch) -> None:
    unclosed_outer = (
        b"<!-- outer:begin -->\nprose 1\n\n<!-- inner:begin -->\nstamped\n<!-- inner:end -->\n\nprose 2\n"
    )
    assert strip_managed_blocks(unclosed_outer) == b"<!-- outer:begin -->\nprose 1\n\nprose 2\n"

    duplicate_begin = b"<!-- a:begin -->\nsmuggled\n<!-- a:begin -->\nstamped\n<!-- a:end -->\n"
    assert strip_managed_blocks(duplicate_begin) == b"<!-- a:begin -->\nsmuggled\n"

    wrapped_outer = (
        b"<!-- outer:begin -->\n"
        b"smuggled before\n\n"
        b"<!-- inner:begin -->\n"
        b"stamped\n"
        b"<!-- inner:end -->\n\n"
        b"smuggled after\n"
        b"<!-- outer:end -->\n"
    )
    expected = b"<!-- outer:begin -->\nsmuggled before\n\nsmuggled after\n<!-- outer:end -->\n"
    assert strip_managed_blocks(wrapped_outer) == expected
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 1\n")
    (tmp_path / "AGENTS.md").write_bytes(wrapped_outer)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1 and payload["violations"][0]["value"] == 5


@pytest.mark.parametrize(
    "fenced",
    [
        b"```markdown\n<!-- a:begin -->\nx\n<!-- a:end -->\n```\n",
        b"~~~\n<!-- a:begin -->\nx\n<!-- a:end -->\n~~~\n",
        b"```\n~~~\n<!-- a:begin -->\nx\n<!-- a:end -->\n~~~\n```\n",
        b"~~~\n```\n<!-- a:begin -->\nx\n<!-- a:end -->\n```\n~~~\n",
        b"````markdown\n```\n<!-- a:begin -->\nx\n<!-- a:end -->\n```\n````\n",
        b"```\n``` not-a-closing-fence\n<!-- a:begin -->\nx\n<!-- a:end -->\n```\n",
        b"```\n<!-- a:begin -->\nx\n<!-- a:end -->\n",
        b"<!-- a:begin -->\n```\nunclosed fence swallows end\n<!-- a:end -->\nprose\n",
    ],
)
def test_markers_inside_fenced_code_blocks_stay_counted(tmp_path, capsys, monkeypatch, fenced: bytes) -> None:
    assert strip_managed_blocks(fenced) == fenced
    expected_lines, _ = measure_size(fenced)
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 0\n")
    (tmp_path / "AGENTS.md").write_bytes(fenced)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1 and payload["violations"][0]["value"] == expected_lines


def test_inline_backtick_span_and_closed_fence_inside_managed_block() -> None:
    inline_span = b"```<!-- a:begin -->``` prose\n\n<!-- real:begin -->\nx\n<!-- real:end -->\n"
    assert strip_managed_blocks(inline_span) == b"```<!-- a:begin -->``` prose\n"

    block_with_fence = b"# Header\n\n<!-- real:begin -->\n```md\n<!-- ex:begin -->\n```\n<!-- real:end -->\n"
    assert strip_managed_blocks(block_with_fence) == b"# Header\n"
