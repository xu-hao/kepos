"""Fixture repositories whose branches edit and ratchet independently, then merge with plain Git."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tomllib

import pytest

from conftest import git, kepos_json, write

CEILING = 600
LEGACY = "src/legacy.py"


def lines(count: int, tag: str = "v") -> str:
    return "".join(f"_{tag}{index} = {index}\n" for index in range(count))


class RatchetRepo:
    """Drive ``kepos`` and Git from the outside, exactly as two contributors would."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self._capsys, self._monkeypatch = root, capsys, monkeypatch
        root.mkdir()
        git(["init", "-q", "-b", "main"], root)
        self.write("kepos.toml", f"[files]\nmax_lines = {CEILING}\n")

    def write(self, path: str, content: str) -> None:
        write(self.root, path, content)

    def read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def run(self, *args: str, expect: int = 0) -> dict:
        code, payload = kepos_json(list(args), self.root, self._capsys, self._monkeypatch)
        assert code == expect, payload
        return payload

    def raise_to_current(self, reason: str = "needed") -> dict:
        return self.run("ratchet", "--allow-increase", "--reason", reason)

    def commit(self, message: str = "change") -> None:
        git(["add", "-A"], self.root)
        git(["commit", "-q", "--allow-empty", "-m", message], self.root)

    def switch(self, branch: str, *, create: bool = False) -> None:
        git(["switch", "-q", *(["-c"] if create else []), branch], self.root)

    def merges(self, ours: str, theirs: str) -> bool:
        """Ask ``git merge-tree --write-tree``, the check a forge or merge queue runs, for a verdict."""

        proc = subprocess.run(["git", "merge-tree", "--write-tree", ours, theirs], cwd=self.root,
                              capture_output=True, text=True, check=False)
        assert proc.returncode in (0, 1), proc.stderr
        return proc.returncode == 0

    def merge(self, *branches: str) -> None:
        """Merge ``branches`` in order into a fresh ``merged`` branch, requiring both plain merge paths."""

        self.switch(branches[0])
        self.switch("merged", create=True)
        for branch in branches[1:]:
            assert self.merges("merged", branch)
            git(["merge", "-q", "--no-edit", branch], self.root)

    def ceilings(self) -> dict[str, int]:
        """Effective overrides that currently carry an over-ceiling file, as the gate reports them."""

        report = json.loads(json.dumps(self.gate()))
        return {item["path"]: item["baseline"] for item in report["baselined"] + report["violations"]}

    def gate(self) -> dict:
        return kepos_json(["gate"], self.root, self._capsys, self._monkeypatch)[1]

    def records(self) -> dict[Path, dict]:
        found = sorted((self.root / "kepos.ratchets").glob("*.toml"))
        return {path: tomllib.loads(path.read_text(encoding="utf-8")) for path in found}


def legacy_repo(repo: RatchetRepo, sizes: dict[str, int], *, migrate: bool = True) -> RatchetRepo:
    for path, size in sizes.items():
        repo.write(path, lines(size))
    if any(size > CEILING for size in sizes.values()):
        repo.run("ratchet", "--init")
    if migrate:
        repo.run("ratchet", "--migrate")
    repo.commit("base")
    return repo


def resize(repo: RatchetRepo, path: str, delta: int, *, head: bool, tag: str) -> None:
    """Grow or shrink ``path`` at its head or tail so two branches never touch the same source lines."""

    body = repo.read(path).splitlines(keepends=True)
    if delta >= 0:
        extra = [f"_{tag}{index} = {index}\n" for index in range(delta)]
        body = extra + body if head else body + extra
    else:
        body = body[-delta:] if head else body[:delta]
    repo.write(path, "".join(body))


def ratchet_current(repo: RatchetRepo, reason: str) -> None:
    """Tighten what shrank, and record an audited increase only if the gate still needs one."""

    if repo.gate()["violations"]:
        repo.raise_to_current(reason)
    else:
        repo.run("ratchet", "--tighten")
