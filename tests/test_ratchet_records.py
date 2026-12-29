"""The records layout in one checkout: migration, audit invariants, and rejection of altered records."""

from __future__ import annotations

import hashlib
import tomllib

import pytest

from conftest import kepos, write
from ratchet_repo import CEILING, LEGACY, RatchetRepo, legacy_repo, resize


@pytest.fixture
def repo(tmp_path, capsys, monkeypatch) -> RatchetRepo:
    return RatchetRepo(tmp_path / "repo", capsys, monkeypatch)


def _raised(repo: RatchetRepo, delta: int = 10) -> RatchetRepo:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, delta, head=False, tag="grown")
    repo.raise_to_current("vendored parser")
    return repo


def _store(repo: RatchetRepo, text: str) -> None:
    """Add a record whose name matches its content, as a careful hand edit would."""

    name = hashlib.sha256(text.encode()).hexdigest()[:32] + ".toml"
    repo.write(f"kepos.ratchets/{name}", text)


def test_migration_adds_one_line_and_preserves_ceilings_and_audit(repo) -> None:
    legacy_repo(repo, {LEGACY: 900, "src/z.py": 700}, migrate=False)
    resize(repo, LEGACY, 10, head=False, tag="grown")
    repo.raise_to_current("old audit entry")
    before, ceilings = repo.read("kepos.toml"), repo.ceilings()
    assert repo.run("ratchet", "--migrate", "--dry-run")["written"] is False
    assert repo.read("kepos.toml") == before
    payload = repo.run("ratchet", "--migrate")
    assert payload["written"] is True and payload["layout"] == "records" and payload["changes"] == []
    after = repo.read("kepos.toml")
    assert after.replace('layout = "records"\n', "", 1) == before
    assert repo.ceilings() == ceilings == {LEGACY: 910, "src/z.py": 700}
    assert repo.run("ratchet", "--migrate")["written"] is False
    assert repo.read("kepos.toml") == after


def test_records_layout_gate_fails_on_slack_with_tighten_hint_while_inline_stays_a_hint(
    repo, capsys, monkeypatch
) -> None:
    legacy_repo(repo, {LEGACY: 900}, migrate=False)
    resize(repo, LEGACY, -20, head=False, tag="")
    code, out, _ = kepos(["gate"], repo.root, capsys, monkeypatch)
    assert code == 0 and "kepos ratchet --tighten" in out
    repo.run("ratchet", "--tighten")
    repo.run("ratchet", "--migrate")
    resize(repo, LEGACY, -20, head=False, tag="")
    code, out, _ = kepos(["gate"], repo.root, capsys, monkeypatch)
    assert code == 1 and "FAILED" in out and LEGACY in out and "kepos ratchet --tighten" in out
    report = repo.run("gate", expect=1)
    assert report["ok"] is False and report["violations"] == []
    assert [(item["old"], item["new"]) for item in report["tightenable"]] == [(880, 860)]
    repo.run("ratchet", "--tighten")
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {LEGACY: 860}


def test_migrate_tightens_slack_before_freezing_the_inline_base(repo) -> None:
    legacy_repo(repo, {"src/x.py": 900, "src/y.py": 900, "src/gone.py": 650}, migrate=False)
    resize(repo, "src/y.py", 5, head=False, tag="audit")
    repo.raise_to_current("keep audit")
    resize(repo, "src/x.py", -20, head=False, tag="")
    (repo.root / "src/gone.py").unlink()
    before = repo.read("kepos.toml")
    preview = repo.run("ratchet", "--migrate", "--dry-run")
    assert preview["written"] is False and len(preview["changes"]) == 2 and repo.read("kepos.toml") == before
    payload = repo.run("ratchet", "--migrate")
    assert payload["written"] is True and payload["record"] is None and len(payload["changes"]) == 2
    assert repo.records() == {} and "keep audit" in repo.read("kepos.toml")
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {"src/x.py": 880, "src/y.py": 905}
    resize(repo, "src/x.py", -10, head=False, tag="")
    again = repo.run("ratchet", "--migrate")
    assert again["written"] is True and again["record"] is not None
    assert repo.run("gate")["tightenable"] == [] and repo.ceilings() == {"src/x.py": 870, "src/y.py": 905}


def test_recording_never_touches_the_policy_file(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    before = repo.read("kepos.toml")
    resize(repo, LEGACY, 10, head=False, tag="grown")
    preview = repo.run("ratchet", "--allow-increase", "--reason", "r", "--dry-run")
    assert preview["written"] is False and repo.records() == {}
    payload = repo.run("ratchet", "--allow-increase", "--reason", "r")
    [(path, record)] = repo.records().items()
    assert payload["record"] == preview["record"] == str(path) and payload["written"] is True
    assert path.stat().st_mode & 0o777 == 0o644
    assert record["reason"] == "r"
    [change] = record["changes"]
    assert (change["action"], change["epoch"], change["old"], change["new"]) == ("increase", 0, 900, 910)
    assert repo.read("kepos.toml") == before


def test_tighten_is_reasonless_keeps_earlier_reasons_and_is_idempotent(repo) -> None:
    _raised(repo)
    resize(repo, LEGACY, -500, head=False, tag="")
    assert repo.run("ratchet", "--tighten")["written"] is True
    assert [r.get("reason") for r in repo.records().values()].count("vendored parser") == 1
    assert repo.run("gate")["summary"] | {"files_scanned": 0} == {
        "files_scanned": 0, "context_files": 0, "violations": 0, "baselined": 0, "tightenable": 0}
    assert repo.run("ratchet", "--tighten")["written"] is False
    assert len(repo.records()) == 2


def test_growth_still_fails_until_an_audited_increase(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, 1, head=False, tag="grown")
    repo.run("gate", expect=1)
    assert repo.run("ratchet", "--tighten", expect=1)["written"] is False
    repo.run("ratchet", "--allow-increase", "--reason", "  ", expect=2)
    assert repo.records() == {}


def test_closed_override_does_not_return_when_the_ceiling_is_lowered(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, -310, head=False, tag="")
    repo.run("ratchet", "--tighten")
    repo.write("kepos.toml", repo.read("kepos.toml").replace(f"max_lines = {CEILING}", "max_lines = 500"))
    [violation] = repo.run("gate", expect=1)["violations"]
    assert (violation["value"], violation["limit"], violation["baseline"]) == (590, 500, None)


def test_tighten_after_lowering_ceiling_below_an_overruled_close_keeps_override(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    repo.switch("a", create=True)
    resize(repo, LEGACY, -310, head=True, tag="")
    repo.run("ratchet", "--tighten")
    repo.commit("a")
    repo.switch("main")
    repo.switch("b", create=True)
    resize(repo, LEGACY, 20, head=False, tag="b")
    repo.raise_to_current("b")
    repo.commit("b")
    repo.merge("a", "b")
    assert repo.ceilings() == {LEGACY: 610}
    repo.write("kepos.toml", repo.read("kepos.toml").replace(f"max_lines = {CEILING}", "max_lines = 500"))
    resize(repo, LEGACY, -20, head=False, tag="")
    assert repo.run("ratchet", "--tighten")["written"] is True
    assert repo.run("gate")["ok"] is True and repo.ceilings() == {LEGACY: 590}
    resize(repo, LEGACY, 1, head=False, tag="extra")
    repo.run("gate", expect=1)
    resize(repo, LEGACY, -101, head=False, tag="")
    repo.run("ratchet", "--tighten")
    repo.write("kepos.toml", repo.read("kepos.toml").replace("max_lines = 500", "max_lines = 450"))
    assert repo.run("gate", expect=1)["violations"][0]["baseline"] is None


def test_deleted_file_and_disabled_check_close_overrides(repo) -> None:
    legacy_repo(repo, {LEGACY: 900, "src/z.py": 700})
    (repo.root / "src/z.py").unlink()
    repo.run("ratchet", "--tighten")
    enabled = repo.read("kepos.toml")
    repo.write("kepos.toml", enabled.replace(f"max_lines = {CEILING}", "max_lines = false"))
    repo.run("ratchet", "--tighten")
    repo.write("kepos.toml", enabled)
    assert repo.run("gate", expect=1)["violations"][0]["baseline"] is None
    repo.raise_to_current("check enabled again")
    assert repo.ceilings() == {LEGACY: 900}


def test_init_writes_the_inline_base_once(repo) -> None:
    repo.run("ratchet", "--migrate")
    repo.write(LEGACY, "".join(f"_v{i} = 1\n" for i in range(700)))
    assert repo.run("ratchet", "--init")["record"] is None
    assert tomllib.loads(repo.read("kepos.toml"))["ratchets"] == {
        "layout": "records", "files": {LEGACY: {"lines": 700}}}
    repo.run("gate")
    resize(repo, LEGACY, -200, head=False, tag="")
    repo.run("ratchet", "--tighten")
    assert "already holds ratchet records" in repo.run("ratchet", "--init", expect=2)["error"]


def test_edited_record_is_rejected(repo) -> None:
    [(path, _)] = _raised(repo).records().items()
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("new = 910", "new = 990"), encoding="utf-8")
    for args in (["gate"], ["ratchet", "--tighten"], ["ratchet", "--allow-increase", "--reason", "x"]):
        assert "content does not match its name" in repo.run(*args, expect=2)["error"]
    path.write_bytes(original.replace("\n", "\r\n").encode())  # a line-ending conversion is not an edit
    repo.run("gate")


@pytest.mark.parametrize(
    ("old", "new", "needle"),
    [
        ('reason = "vendored parser"\n', "", "needs a non-empty reason"),
        ('reason = "vendored parser"', 'reason = "  "', "reason must be a non-empty string"),
        ('action = "increase"', 'action = "tighten"', "tighten does not match"),
        ('action = "increase"', 'action = "add"', "add does not match epoch 0"),
        ('action = "increase"', 'action = "grant"', "unknown action"),
        ('action = "increase"', 'action = "remove"\nceiling = 600', "remove does not match"),
        ('action = "increase"', 'action = "increase"\nceiling = 9', "must have exactly the keys"),
        ("new = 910", "new = true", "non-negative integers"),
        ("new = 910", "new = -5", "non-negative integers"),
        ('metric = "lines"', 'metric = "branches"', "unknown target"),
        ('category = "files"', 'category = "mystery"', "unknown target"),
        ('key = "src/legacy.py"', "key = 3", "non-empty strings"),
        ("epoch = 0\n", "", "must have exactly the keys"),
        ('edit = "', 'edit = "z', "16 hexadecimal digits"),
        ("record-v1", "record-v9", "format must be"),
        ("[[changes]]", "extra = 1\n[[changes]]", "unknown keys"),
        ("[[changes]]", "[[changes", "invalid TOML"),
        ("[[changes]]", "[other]", "unknown keys"),
        ("[[changes]]", "[[changes.nested]]", "non-empty array of tables"),
    ],
)
def test_malformed_record_is_a_config_error(repo, old, new, needle) -> None:
    [(path, _)] = _raised(repo).records().items()
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.unlink()
    _store(repo, text.replace(old, new, 1))
    assert needle in repo.run("gate", expect=2)["error"]


def test_dotfile_and_renamed_dotfile_records_are_rejected(repo) -> None:
    [(record_path, _)] = _raised(repo).records().items()
    repo.write("kepos.ratchets/.gitkeep", "")
    assert "not a ratchet record" in repo.run("gate", expect=2)["error"]
    (repo.root / "kepos.ratchets/.gitkeep").unlink()
    repo.write("kepos.ratchets/notes.toml", "x = 1\n")
    assert "not a ratchet record" in repo.run("gate", expect=2)["error"]
    (repo.root / "kepos.ratchets/notes.toml").unlink()
    hidden = record_path.parent / f".{record_path.name}"
    record_path.rename(hidden)
    assert "not a ratchet record" in repo.run("gate", expect=2)["error"]


def test_dangling_records_symlink_is_rejected(repo) -> None:
    [(record_path, _)] = _raised(repo).records().items()
    record_path.unlink()
    (repo.root / "kepos.ratchets").rmdir()
    (repo.root / "kepos.ratchets").symlink_to("missing-target")
    assert "must be a directory" in repo.run("gate", expect=2)["error"]
    repo.write("kepos.toml", repo.read("kepos.toml").replace('layout = "records"\n', ""))
    assert "must be a directory" in repo.run("gate", expect=2)["error"]


def test_symlinked_record_file_is_rejected(repo) -> None:
    [(record_path, _)] = _raised(repo).records().items()
    payload = repo.root / "payload.toml"
    record_path.rename(payload)
    record_path.symlink_to("../payload.toml")
    assert "not a ratchet record" in repo.run("gate", expect=2)["error"]
    repo.write("kepos.toml", repo.read("kepos.toml").replace('layout = "records"\n', ""))
    assert "not a ratchet record" in repo.run("gate", expect=2)["error"]


def test_symlinked_records_directory_is_rejected(repo) -> None:
    _raised(repo)
    target = repo.root / "real_ratchets"
    (repo.root / "kepos.ratchets").rename(target)
    (repo.root / "kepos.ratchets").symlink_to("real_ratchets")
    assert "must be a directory" in repo.run("gate", expect=2)["error"]
    repo.write("kepos.toml", repo.read("kepos.toml").replace('layout = "records"\n', ""))
    assert "must be a directory" in repo.run("gate", expect=2)["error"]


def test_records_without_the_layout_line_are_rejected(repo) -> None:
    _raised(repo)
    repo.write("kepos.toml", repo.read("kepos.toml").replace('layout = "records"\n', ""))
    assert "restore that line" in repo.run("gate", expect=2)["error"]
    (repo.root / "kepos.toml").unlink()
    assert "restore that line" in repo.run("gate", expect=2)["error"]


def test_records_path_that_is_a_file_and_unknown_layout_are_rejected(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    repo.write("kepos.ratchets", "")
    assert "must be a directory" in repo.run("gate", expect=2)["error"]
    repo.write("kepos.toml", '[ratchets]\nlayout = "sharded"\n')
    assert "ratchets.layout must be 'records'" in repo.run("gate", expect=2)["error"]


def test_unwritable_directory_is_a_clean_error(repo) -> None:
    legacy_repo(repo, {LEGACY: 900})
    resize(repo, LEGACY, 1, head=False, tag="grown")
    repo.root.chmod(0o555)
    try:
        payload = repo.run("ratchet", "--allow-increase", "--reason", "r", expect=2)
    finally:
        repo.root.chmod(0o755)
    assert "cannot write ratchets" in payload["error"]


def test_pyproject_policy_uses_the_same_directory(tmp_path, capsys, monkeypatch) -> None:
    write(tmp_path, "pyproject.toml", "[tool.kepos.files]\nmax_lines = 3\n\n[tool.other]\nkeep = true\n")
    write(tmp_path, "big.py", "a = 1\nb = 1\nc = 1\nd = 1\n")
    for args in (["--init"], ["--migrate"]):
        assert kepos(["ratchet", *args], tmp_path, capsys, monkeypatch)[0] == 0
    write(tmp_path, "big.py", "a = 1\nb = 1\nc = 1\nd = 1\ne = 1\n")
    code, out, _ = kepos(["ratchet", "--allow-increase", "--reason", "r"], tmp_path, capsys, monkeypatch)
    assert code == 0 and "wrote" in out and "kepos.ratchets" in out
    assert len(list((tmp_path / "kepos.ratchets").glob("*.toml"))) == 1
    data = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    assert data["kepos"]["ratchets"] == {"layout": "records", "files": {"big.py": {"lines": 4}}}
    assert data["other"] == {"keep": True}
    assert kepos(["gate"], tmp_path, capsys, monkeypatch)[0] == 0


def test_migrate_without_a_policy_file_creates_one(tmp_path, capsys, monkeypatch) -> None:
    root = tmp_path / "fresh"
    root.mkdir()
    assert kepos(["ratchet", "--migrate"], root, capsys, monkeypatch)[0] == 0
    data = tomllib.loads((root / "kepos.toml").read_text(encoding="utf-8"))
    assert data["files"]["max_lines"] == 600 and data["ratchets"] == {"layout": "records"}
