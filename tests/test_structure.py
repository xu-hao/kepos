"""Anti-gaming structural ceilings: file caps and Python AST complexity/fan-out."""

from __future__ import annotations

import textwrap

from conftest import branchy_function, kepos_json, long_function, write

STRICT = """
[files]
max_lines = 1000
[python]
max_function_lines = 13
max_branches = 3
max_module_symbols = 4
max_class_symbols = 3
"""


def _violations(tmp_path, capsys, monkeypatch, files: dict[str, str], policy: str = STRICT) -> list[tuple]:
    write(tmp_path, "kepos.toml", policy)
    for relpath, content in files.items():
        write(tmp_path, relpath, textwrap.dedent(content))
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == (1 if payload["violations"] else 0)
    return [(v["rule"], v["path"], v["symbol"], v["value"]) for v in payload["violations"]]


def test_non_python_files_get_line_and_byte_caps(tmp_path, capsys, monkeypatch) -> None:
    found = _violations(tmp_path, capsys, monkeypatch, {"web/app.ts": "let a = 1;\n" * 5, "x.go": "package x\n"},
                        "[files]\nmax_lines = 4\nmax_bytes = 40\n")
    assert found == [("file-lines", "web/app.ts", None, 5), ("file-bytes", "web/app.ts", None, 55)]


def test_binary_files_are_skipped(tmp_path, capsys, monkeypatch) -> None:
    found = _violations(tmp_path, capsys, monkeypatch, {}, "[files]\nmax_bytes = 4\n")
    write(tmp_path, "blob.py", b"\x00\x01" * 100)
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert found == [] and code == 0 and payload["summary"]["files_scanned"] == 0


def test_long_function_and_method(tmp_path, capsys, monkeypatch) -> None:
    method = textwrap.indent(long_function("run", 12), "    ")
    source = long_function("short", 2) + long_function("long_one", 12) + f"class Job:\n{method}"
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-lines", "m.py", "long_one", 14), ("function-lines", "m.py", "Job.run", 14)]


def test_async_and_nested_functions_have_qualified_names(tmp_path, capsys, monkeypatch) -> None:
    inner = textwrap.indent(long_function("inner", 12), "    ")
    source = f"async def outer():\n{inner}    return inner\n"
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert ("function-lines", "m.py", "outer.inner", 14) in found
    assert ("function-lines", "m.py", "outer", 16) in found


def test_functions_inside_conditional_blocks_are_measured(tmp_path, capsys, monkeypatch) -> None:
    body = textwrap.indent(long_function("fallback", 12), "    ")
    source = f"try:\n    import fast\nexcept ImportError:\n{body}"
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-lines", "m.py", "fallback", 14)]


def test_branch_complexity_counts_if_for_while_try_match(tmp_path, capsys, monkeypatch) -> None:
    source = """
    def busy(items, flag):
        for item in items:
            while flag:
                try:
                    match item:
                        case 1:
                            pass
                except ValueError:
                    pass
                flag = False
        return items
    """
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-branches", "m.py", "busy", 4)]


def test_boolop_ternary_and_comprehension_ifs_count(tmp_path, capsys, monkeypatch) -> None:
    source = """
    def sneaky(a, b, c, d):
        ok = a and b and c or d
        return [x for x in ok if x] if ok else None
    """
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-branches", "m.py", "sneaky", 5)]


def test_nested_function_branches_are_not_double_counted(tmp_path, capsys, monkeypatch) -> None:
    source = "def outer(x):\n" + textwrap.indent(branchy_function("inner", 4), "    ") + "    return inner(x)\n"
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-branches", "m.py", "outer.inner", 4)]


def test_module_symbol_fan_out_counts_public_names(tmp_path, capsys, monkeypatch) -> None:
    source = """
    import os
    A = 1
    B, C = 2, 3
    _private = 4
    d: int = 5
    def e(): pass
    class F: pass
    """
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("module-symbols", "m.py", None, 6)]


def test_module_symbol_fan_out_prefers_literal_dunder_all(tmp_path, capsys, monkeypatch) -> None:
    names = "".join(f"def f{i}(): pass\n" for i in range(8))
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": f"__all__ = ['f0', 'f1']\n{names}"})
    assert found == []


def test_class_symbol_fan_out_excludes_dunders(tmp_path, capsys, monkeypatch) -> None:
    source = """
    class Wide:
        kind = "x"
        size: int = 0
        def __init__(self): pass
        def __repr__(self): return ""
        def one(self): pass
        def _two(self): pass
    """
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("class-symbols", "m.py", "Wide", 4)]


def test_duplicate_qualnames_keep_the_worst_measurement(tmp_path, capsys, monkeypatch) -> None:
    source = long_function("handler", 2) + long_function("handler", 12)
    found = _violations(tmp_path, capsys, monkeypatch, {"m.py": source})
    assert found == [("function-lines", "m.py", "handler", 14)]


def test_unparseable_python_reports_a_note_and_still_caps_size(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[files]\nmax_lines = 1\n")
    write(tmp_path, "broken.py", "def (:\n  pass\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert [v["rule"] for v in payload["violations"]] == ["file-lines"]
    assert any("broken.py: Python parse error" in note for note in payload["notes"])
