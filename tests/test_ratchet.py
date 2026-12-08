"""`kepos ratchet`: --init, monotonic --tighten, audited --allow-increase, and the [ratchets] table."""

from __future__ import annotations

import tomllib
from pathlib import Path

from conftest import kepos, kepos_json, write

POLICY = "# team policy\n[files]\nmax_lines = 3  # keep small\n\n[suppressions]\nmax_per_file = 0\n"


def _lines(n: int) -> str:
    return "".join(f"v{i} = {i}\n" for i in range(n))


def _ratchets(root: Path) -> dict:
    return tomllib.loads((root / "kepos.toml").read_text(encoding="utf-8")).get("ratchets", {})


def _legacy(root: Path) -> None:
    write(root, "kepos.toml", POLICY)
    write(root, "src/legacy.py", _lines(5) + "import os  # noqa\n")
    write(root, "src/legacy_part2.py", "x = 1\n")
    write(root, "src/ok.py", "x = 1\n")


def test_init_records_every_legacy_excess_and_check_passes(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 1
    code, payload = kepos_json(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert code == 0 and payload["written"] is True
    assert payload["format"] == "kepos-ratchet-v1" and payload["remaining_violations"] == []
    assert _ratchets(tmp_path) == {
        "split_names": ["src/legacy_part2.py"],
        "files": {"src/legacy.py": {"lines": 6}},
        "suppressions": {"src/legacy.py": {"noqa": 1}},
    }
    code, report = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0 and len(report["baselined"]) == 3


def test_init_preserves_policy_text_and_comments(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    text = (tmp_path / "kepos.toml").read_text(encoding="utf-8")
    assert text.startswith(POLICY)
    assert "# Managed by `kepos ratchet`" in text


def test_init_creates_kepos_toml_with_defaults_when_missing(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "m.py", "import os  # noqa\n")
    code, out, _ = kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert code == 0, out
    data = tomllib.loads((tmp_path / "kepos.toml").read_text(encoding="utf-8"))
    assert data["files"]["max_lines"] == 600 and data["context"]["max_bytes"] == 16384
    assert data["context"]["ignore_managed_blocks"] is True
    assert data["ratchets"] == {"suppressions": {"m.py": {"noqa": 1}}}
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 0


def test_init_refuses_when_a_baseline_exists(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    code, _, err = kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert code == 2 and "baseline already exists" in err


def test_growth_beyond_the_baseline_fails_check(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    write(tmp_path, "src/legacy.py", _lines(6) + "import os  # noqa\nimport re  # noqa\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert {(v["rule"], v["value"], v["baseline"]) for v in payload["violations"]} == {
        ("file-lines", 8, 6), ("suppression-noqa", 2, 1)}


def test_new_split_file_fails_even_with_a_baseline(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    write(tmp_path, "src/legacy_helpers2.py", "y = 1\n")
    code, payload = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 1
    assert [(v["rule"], v["path"]) for v in payload["violations"]] == [("split-name", "src/legacy_helpers2.py")]


def test_tighten_lowers_and_removes_entries(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    write(tmp_path, "src/legacy.py", _lines(4))
    (tmp_path / "src/legacy_part2.py").unlink()
    code, report = kepos_json(["check"], tmp_path, capsys, monkeypatch)
    assert code == 0 and len(report["tightenable"]) == 3
    code, payload = kepos_json(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    assert code == 0 and payload["written"] is True
    assert sorted(c["action"] for c in payload["changes"]) == ["remove", "remove", "tighten"]
    assert _ratchets(tmp_path) == {"files": {"src/legacy.py": {"lines": 4}}}
    write(tmp_path, "src/legacy.py", _lines(5))
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 1


def test_tighten_never_raises_and_reports_remaining_violations(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    before = (tmp_path / "kepos.toml").read_bytes()
    write(tmp_path, "src/legacy.py", _lines(9) + "import os  # noqa\n")
    write(tmp_path, "src/fresh.py", "import os  # type: ignore\n")
    code, payload = kepos_json(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    assert code == 1 and payload["written"] is False and payload["changes"] == []
    assert {v["path"] for v in payload["remaining_violations"]} == {"src/legacy.py", "src/fresh.py"}
    assert (tmp_path / "kepos.toml").read_bytes() == before


def test_tighten_is_idempotent(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    write(tmp_path, "src/legacy.py", _lines(4))
    kepos(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    first = (tmp_path / "kepos.toml").read_bytes()
    code, out, _ = kepos(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    assert code == 0 and "0 change(s); unchanged" in out
    assert (tmp_path / "kepos.toml").read_bytes() == first


def test_dry_run_does_not_write(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    before = (tmp_path / "kepos.toml").read_bytes()
    code, payload = kepos_json(["ratchet", "--init", "--dry-run"], tmp_path, capsys, monkeypatch)
    assert code == 0 and payload["dry_run"] is True and payload["written"] is False
    assert len(payload["changes"]) == 3
    assert (tmp_path / "kepos.toml").read_bytes() == before


def test_allow_increase_requires_reason(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    for args in (["--allow-increase"], ["--allow-increase", "--reason", "   "]):
        code, _, err = kepos(["ratchet", *args], tmp_path, capsys, monkeypatch)
        assert code == 2 and "requires a non-empty --reason" in err


def test_allow_increase_raises_records_and_audits(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    write(tmp_path, "src/legacy.py", _lines(7) + "import os  # noqa\n")
    write(tmp_path, "src/new_part2.py", "y = 1\n")
    reason = 'vendored parser "v2" lands before the split'
    code, payload = kepos_json(["ratchet", "--allow-increase", "--reason", reason], tmp_path, capsys, monkeypatch)
    assert code == 0 and payload["remaining_violations"] == []
    ratchets = _ratchets(tmp_path)
    assert ratchets["files"] == {"src/legacy.py": {"lines": 8}}
    assert ratchets["split_names"] == ["src/legacy_part2.py", "src/new_part2.py"]
    assert ratchets["increases"] == [
        {"category": "files", "key": "src/legacy.py", "metric": "lines", "old": 6, "new": 8, "reason": reason},
        {"category": "split_names", "key": "src/new_part2.py", "metric": "name", "reason": reason},
    ]
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 0
    kepos(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    assert len(_ratchets(tmp_path)["increases"]) == 2


def test_pyproject_tool_kepos_ratchets_round_trip(tmp_path, capsys, monkeypatch) -> None:
    original = "[project]\nname = \"demo\"\n\n[tool.kepos.files]\nmax_lines = 3\n\n[tool.other]\nkeep = true\n"
    write(tmp_path, "pyproject.toml", original)
    write(tmp_path, "big.py", _lines(5))
    assert kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)[0] == 0
    data = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["tool"]["kepos"]["ratchets"] == {"files": {"big.py": {"lines": 5}}}
    assert data["tool"]["other"] == {"keep": True} and data["project"] == {"name": "demo"}
    assert not (tmp_path / "kepos.toml").exists()
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 0
    write(tmp_path, "big.py", _lines(2))
    assert kepos(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)[0] == 0
    data = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["tool"]["kepos"].get("ratchets") in (None, {})


def test_function_and_symbol_keys_with_special_characters(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[python]\nmax_function_lines = 2\nmax_class_symbols = 1\n")
    write(tmp_path, 'odd dir/we"ird.py', "class K:\n    a = 1\n    def m(self):\n        x = 1\n        return x\n")
    assert kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)[0] == 0
    ratchets = _ratchets(tmp_path)
    assert ratchets["functions"] == {'odd dir/we"ird.py::K.m': {"lines": 3}}
    assert ratchets["symbols"] == {'odd dir/we"ird.py::K': {"symbols": 2}}
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 0


def test_text_output_describes_changes(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    code, out, _ = kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert "add files src/legacy.py lines: None -> 6" in out
    assert "add split_names src/legacy_part2.py" in out
    assert "kepos ratchet --init: 3 change(s); wrote" in out


def test_unwritable_policy_directory_is_a_clean_error(tmp_path, capsys, monkeypatch) -> None:
    _legacy(tmp_path)
    before = (tmp_path / "kepos.toml").read_bytes()
    tmp_path.chmod(0o555)
    try:
        code, _, err = kepos(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    finally:
        tmp_path.chmod(0o755)
    assert code == 2 and "cannot write ratchets" in err
    assert (tmp_path / "kepos.toml").read_bytes() == before


def test_context_ratchet_uses_post_stripping_counts(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "kepos.toml", "[context]\nmax_lines = 2\nmax_bytes = 10\n")
    prose = "rule 1\nrule 2\nrule 3\nrule 4\n"
    block = "\n<!-- tool:begin -->\n" + ("stamped line\n" * 10) + "<!-- tool:end -->\n"
    write(tmp_path, "AGENTS.md", prose + block)
    code, payload = kepos_json(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert code == 0 and payload["written"] is True
    assert _ratchets(tmp_path) == {"context": {"AGENTS.md": {"lines": 4, "bytes": len(prose)}}}

    bigger_block = "\n<!-- tool:begin -->\n" + ("stamped line\n" * 30) + "<!-- tool:end -->\n"
    write(tmp_path, "AGENTS.md", prose + bigger_block)
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 0

    write(tmp_path, "AGENTS.md", prose + "rule 5\n" + bigger_block)
    assert kepos(["check"], tmp_path, capsys, monkeypatch)[0] == 1

    write(tmp_path, "AGENTS.md", "r1\nr2\n" + bigger_block)
    code, tightened = kepos_json(["ratchet", "--tighten"], tmp_path, capsys, monkeypatch)
    assert code == 0 and tightened["written"] is True
    assert _ratchets(tmp_path) == {}
