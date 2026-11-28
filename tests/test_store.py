"""`<git-common-dir>/kepos/` store resolution for stateful subcommands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import git, init_repo, isolated_env, kepos, run_module
from kepos.models import KeposError
from kepos.store import resolve_kepos_store


def test_store_lives_under_the_git_dir(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    assert resolve_kepos_store(sub) == (repo / ".git" / "kepos").resolve()
    assert not (repo / ".git" / "kepos").exists()


def test_linked_worktree_shares_the_common_store(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    worktree = tmp_path / "wt"
    git(["worktree", "add", "-q", "-b", "side", str(worktree)], repo)
    expected = (repo / ".git" / "kepos").resolve()
    assert resolve_kepos_store(worktree) == expected
    assert resolve_kepos_store(worktree, create=True).is_dir()


def test_outside_a_repository_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(KeposError, match="outside a Git repository"):
        resolve_kepos_store(plain)


def test_missing_git_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    with pytest.raises(KeposError, match="git is required"):
        resolve_kepos_store(tmp_path)


def test_store_command_json_and_create(tmp_path, capsys, monkeypatch) -> None:
    repo = init_repo(tmp_path / "repo")
    code, out, _ = kepos(["store", "--create", "--json"], repo, capsys, monkeypatch)
    assert code == 0
    payload = json.loads(out)
    assert payload["format"] == "kepos-store-v1"
    assert payload["path"] == str((repo / ".git" / "kepos").resolve()) and payload["exists"] is True


def test_store_command_without_git_exits_two(tmp_path: Path) -> None:
    proc = run_module(["store"], tmp_path, isolated_env(tmp_path, with_git=False))
    assert proc.returncode == 2
    assert "git is required" in proc.stderr
