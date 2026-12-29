"""Policy discovery and validation (kepos.toml and [tool.kepos])."""

from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from conftest import init_repo, kepos, kepos_json, write
from kepos.config import load_config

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


def _lines(count: int) -> str:
    return "".join(f"v{index} = {index}\n" for index in range(count))


def test_symlinked_config_reads_target_records_and_preserves_record_symlink_rejection(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    real = tmp_path / "real"
    policy = write(real, "strict.toml", "[files]\nmax_lines = 4\n")
    write(real, "src/legacy.py", _lines(6))
    for args in (["--init"], ["--migrate"]):
        assert kepos(["ratchet", *args, "--config", str(policy)], tmp_path, capsys, monkeypatch)[0] == 0
    write(real, "src/legacy.py", _lines(8))
    assert kepos(["ratchet", "--allow-increase", "--reason", "grow", "--config", str(policy)],
                 tmp_path, capsys, monkeypatch)[0] == 0

    links = tmp_path / "links"
    links.mkdir()
    link = links / "link.toml"
    link.symlink_to("../real/strict.toml")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    for extra in ([], ["--root", str(real)]):
        code, payload = kepos_json(["gate", *extra, "--config", str(link)], elsewhere, capsys, monkeypatch)
        assert code == 0, payload
        assert payload["root"] == str(real.resolve())
        assert payload["config"] == str(policy.resolve())
        assert [item["baseline"] for item in payload["baselined"]] == [8]
    assert load_config(real, link).source == policy.resolve()

    migrated_text = policy.read_text(encoding="utf-8")
    policy.write_text(migrated_text.replace('layout = "records"\n', ""), encoding="utf-8")
    code, _, err = kepos(["gate", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 2 and "strict.ratchets/ holds ratchet records" in err
    policy.write_text(migrated_text, encoding="utf-8")

    [record_file] = list((real / "strict.ratchets").glob("*.toml"))
    moved = real / "payload.toml"
    record_file.rename(moved)
    record_file.symlink_to("../payload.toml")
    code, _, err = kepos(["gate", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 2 and "not a ratchet record" in err
    record_file.unlink()
    moved.rename(record_file)

    moved_dir = real / "real_ratchets"
    (real / "strict.ratchets").rename(moved_dir)
    (real / "strict.ratchets").symlink_to("real_ratchets")
    code, _, err = kepos(["gate", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 2 and "must be a directory" in err


def test_symlinked_config_ratchet_lifecycle_updates_target_and_target_records(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    real = tmp_path / "real"
    policy = write(real, "strict.toml", "[files]\nmax_lines = 4\n")
    write(real, "src/legacy.py", _lines(6))
    links = tmp_path / "links"
    links.mkdir()
    link = links / "link.toml"
    link.symlink_to("../real/strict.toml")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    code, init_payload = kepos_json(["ratchet", "--init", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 0 and link.is_symlink()
    assert init_payload["root"] == str(real.resolve()) and init_payload["config"] == str(policy.resolve())
    assert tomllib.loads(policy.read_text(encoding="utf-8"))["ratchets"]["files"] == {"src/legacy.py": {"lines": 6}}

    code, mig_payload = kepos_json(["ratchet", "--migrate", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 0 and link.is_symlink() and mig_payload["layout"] == "records"
    assert tomllib.loads(policy.read_text(encoding="utf-8"))["ratchets"]["layout"] == "records"

    write(real, "src/legacy.py", _lines(8))
    code, inc_payload = kepos_json(
        ["ratchet", "--allow-increase", "--reason", "grow", "--config", str(link)], elsewhere, capsys, monkeypatch
    )
    assert code == 0 and inc_payload["config"] == str(policy.resolve())
    assert Path(inc_payload["record"]).parent == (real / "strict.ratchets").resolve()
    assert not (links / "link.ratchets").exists()
    assert kepos(["gate", "--config", str(link)], elsewhere, capsys, monkeypatch)[0] == 0

    write(real, "src/legacy.py", _lines(5))
    assert kepos(["gate", "--config", str(link)], elsewhere, capsys, monkeypatch)[0] == 1
    code, tight_payload = kepos_json(["ratchet", "--tighten", "--config", str(link)], elsewhere, capsys, monkeypatch)
    assert code == 0 and Path(tight_payload["record"]).parent == (real / "strict.ratchets").resolve()

    write(real, "src/legacy.py", _lines(4))
    code, close_payload = kepos_json(
        ["ratchet", "--tighten", "--root", str(real), "--config", str(link)], elsewhere, capsys, monkeypatch
    )
    assert code == 0 and Path(close_payload["record"]).parent == (real / "strict.ratchets").resolve()
    assert not (links / "link.ratchets").exists()
    assert kepos(["gate", "--root", str(real), "--config", str(link)], elsewhere, capsys, monkeypatch)[0] == 0


def test_symlinked_pyproject_config_resolves_target_kind_and_kepos_ratchets(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    real = tmp_path / "real"
    pyproject = write(real, "pyproject.toml", "[project]\nname = 'demo'\n\n[tool.kepos.files]\nmax_lines = 4\n")
    write(real, "big.py", _lines(6))
    links = tmp_path / "links"
    links.mkdir()
    second = links / "second.toml"
    second.symlink_to("../real/pyproject.toml")
    first = links / "first.toml"
    first.symlink_to("second.toml")

    for args in (["--init"], ["--migrate"]):
        assert kepos(["ratchet", *args, "--config", str(first)], tmp_path, capsys, monkeypatch)[0] == 0
    assert first.is_symlink() and second.is_symlink()
    write(real, "big.py", _lines(7))
    code, payload = kepos_json(
        ["ratchet", "--allow-increase", "--reason", "grow", "--config", str(first)], tmp_path, capsys, monkeypatch
    )
    assert code == 0 and Path(payload["record"]).parent == (real / "kepos.ratchets").resolve()
    assert not (links / "first.ratchets").exists() and not (real / "pyproject.ratchets").exists()
    parsed = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert parsed["project"] == {"name": "demo"}
    assert parsed["tool"]["kepos"]["ratchets"]["layout"] == "records"
    code, gate_payload = kepos_json(["gate", "--config", str(first)], tmp_path, capsys, monkeypatch)
    assert code == 0 and gate_payload["config"] == str(pyproject.resolve())


def test_symlinked_config_retro_resolves_root_and_target_records(tmp_path: Path, capsys, monkeypatch) -> None:
    real = init_repo(tmp_path / "real")
    write(real, "strict.toml", '[retro]\ngate_logs = ["logs/*.log"]\n\n[ratchets]\nlayout = "records"\n')
    write(real, "logs/check.log", "FAILED tests/test_a.py::test_one - AssertionError\n= 1 failed in 0.10s =\n")
    links = tmp_path / "links"
    links.mkdir()
    link = links / "link.toml"
    link.symlink_to("../real/strict.toml")

    code, payload = kepos_json(
        ["retro", "--config", str(link), "--no-transcripts", "--min-count", "1"], tmp_path, capsys, monkeypatch
    )
    assert code == 0 and payload["root"] == str(real.resolve())
    assert payload["processed"]["gate_logs"]["files"] == 1

    write(real, "strict.ratchets/notes.toml", "x = 1\n")
    code, _, err = kepos(["retro", "--config", str(link), "--no-transcripts"], tmp_path, capsys, monkeypatch)
    assert code == 2 and "not a ratchet record" in err


def test_broken_or_non_file_symlinked_config_exits_two(tmp_path: Path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "dangling.toml").symlink_to("missing.toml")
    (bad_dir / "deep_dangling.toml").symlink_to("missing_dir/strict.toml")
    (bad_dir / "loop.toml").symlink_to("loop.toml")
    subdir = bad_dir / "subdir"
    subdir.mkdir()
    (bad_dir / "dir_link.toml").symlink_to("subdir")

    commands = (["gate"], ["ratchet", "--tighten"], ["retro", "--no-transcripts"])
    bad_links = [bad_dir / name for name in ("dangling.toml", "deep_dangling.toml", "loop.toml", "dir_link.toml")]
    for bad in bad_links:
        for cmd in commands:
            for extra in ([], ["--root", str(repo)]):
                code, payload = kepos_json([*cmd, *extra, "--config", str(bad)], tmp_path, capsys, monkeypatch)
                assert code == 2, (bad.name, cmd, extra, payload)
                assert payload["ok"] is False and payload["exit_code"] == 2
                expected = "cannot read" if bad.name == "loop.toml" else "config file not found"
                assert expected in payload["error"], (bad.name, cmd, extra, payload)


def test_symlinked_config_with_distinct_workspace_root_isolates_workspace_from_target_and_link(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    policies = tmp_path / "policies"
    policy = write(policies, "strict.toml", "[files]\nmax_lines = 4\n")
    write(policies, "decoy.py", "x = 1\n")
    links = tmp_path / "links"
    write(links, "decoy.py", "x = 1\n")
    link = links / "link.toml"
    link.symlink_to("../policies/strict.toml")
    workspace = tmp_path / "workspace"
    write(workspace, "src/app.py", _lines(6))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    scope = ["--root", str(workspace), "--config", str(link)]

    code, first_gate = kepos_json(["gate", *scope], elsewhere, capsys, monkeypatch)
    assert code == 1 and [item["path"] for item in first_gate["violations"]] == ["src/app.py"]
    assert first_gate["root"] == str(workspace.resolve()) and first_gate["config"] == str(policy.resolve())

    for args in (["--init"], ["--migrate"]):
        assert kepos(["ratchet", *args, *scope], elsewhere, capsys, monkeypatch)[0] == 0
    assert link.is_symlink() and not (workspace / "kepos.toml").exists()

    write(workspace, "src/app.py", _lines(8))
    code, inc = kepos_json(["ratchet", "--allow-increase", "--reason", "grow", *scope], elsewhere, capsys, monkeypatch)
    assert code == 0 and inc["root"] == str(workspace.resolve())
    assert Path(inc["record"]).parent == (policies / "strict.ratchets").resolve()
    assert not (workspace / "strict.ratchets").exists() and not (links / "link.ratchets").exists()

    code, gated = kepos_json(["gate", *scope], elsewhere, capsys, monkeypatch)
    assert code == 0 and [(b["path"], b["baseline"]) for b in gated["baselined"]] == [("src/app.py", 8)]

    write(workspace, "src/app.py", _lines(5))
    code, tight = kepos_json(["ratchet", "--tighten", *scope], elsewhere, capsys, monkeypatch)
    assert code == 0 and Path(tight["record"]).parent == (policies / "strict.ratchets").resolve()
    code, final_gate = kepos_json(["gate", *scope], elsewhere, capsys, monkeypatch)
    assert code == 0 and [(b["path"], b["baseline"]) for b in final_gate["baselined"]] == [("src/app.py", 5)]


def test_same_directory_symlink_alias_with_different_stem_uses_target_stem_records(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    same = tmp_path / "same"
    policy = write(same, "strict.toml", "[files]\nmax_lines = 4\n")
    write(same, "src/app.py", _lines(6))
    alias = same / "alias.toml"
    alias.symlink_to("strict.toml")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    for args in (["--init"], ["--migrate"]):
        assert kepos(["ratchet", *args, "--config", str(alias)], elsewhere, capsys, monkeypatch)[0] == 0
    assert alias.is_symlink()

    write(same, "src/app.py", _lines(8))
    code, inc = kepos_json(
        ["ratchet", "--allow-increase", "--reason", "grow", "--config", str(alias)], elsewhere, capsys, monkeypatch
    )
    assert code == 0 and inc["root"] == str(same.resolve()) and inc["config"] == str(policy.resolve())
    assert Path(inc["record"]).parent == (same / "strict.ratchets").resolve()
    assert not (same / "alias.ratchets").exists()

    write(same, "src/app.py", _lines(5))
    code, tight = kepos_json(["ratchet", "--tighten", "--config", str(alias)], elsewhere, capsys, monkeypatch)
    assert code == 0 and Path(tight["record"]).parent == (same / "strict.ratchets").resolve()
    assert not (same / "alias.ratchets").exists()
    code, gated = kepos_json(["gate", "--config", str(alias)], elsewhere, capsys, monkeypatch)
    assert code == 0 and [(b["path"], b["baseline"]) for b in gated["baselined"]] == [("src/app.py", 5)]
