"""Hermetic fixtures for kepos tests (never touches real HOME or host state)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

from kepos.cli import main

SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    # Host transcript and LLM env locations must resolve under isolated paths, never the real home.
    for name in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
        "KEPOS_LLM_CONFIG", "KEPOS_LLM_BACKEND", "KEPOS_LLM_MODEL", "KEPOS_LLM_EFFORT",
        "KEPOS_LLM_BASE_URL", "KEPOS_LLM_API_KEY_ENV", "KEPOS_LLM_ENV_FILE",
    ):
        monkeypatch.delenv(name, raising=False)


def write(root: Path, relpath: str, content: str | bytes) -> Path:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def kepos(
    args: list[str], cwd: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> tuple[int, str, str]:
    """Run the CLI in-process from ``cwd`` and return ``(exit_code, stdout, stderr)``."""

    monkeypatch.chdir(cwd)
    capsys.readouterr()
    code = main(args)
    out, err = capsys.readouterr()
    return code, out, err


def kepos_json(
    args: list[str], cwd: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> tuple[int, dict[str, Any]]:
    code, out, _ = kepos([*args, "--json"], cwd, capsys, monkeypatch)
    return code, json.loads(out)


def isolated_env(tmp_path: Path, *, with_git: bool) -> dict[str, str]:
    """Environment for subprocess runs whose PATH exposes only (optionally) git."""

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    if with_git:
        git = shutil.which("git")
        assert git is not None, "git must be installed on the test machine"
        link = bin_dir / "git"
        if not link.exists():
            link.symlink_to(git)
    home = Path(os.environ["HOME"])
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "PATH": str(bin_dir),
        "PYTHONPATH": str(SRC),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(home / ".gitconfig"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def run_module(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "kepos", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


def git(args: list[str], cwd: Path) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    git(["init", "-q", "-b", "main"], path)
    write(path, "README.md", "# sample\n")
    git(["add", "README.md"], path)
    git(["commit", "-q", "-m", "init"], path)
    return path


def long_function(name: str, body_lines: int) -> str:
    body = "\n".join(f"    value_{i} = {i}" for i in range(body_lines))
    return f"def {name}():\n{body}\n    return 0\n"


def branchy_function(name: str, branches: int) -> str:
    body = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(branches))
    return f"def {name}(x):\n{body}\n    return -1\n"
