"""Workspace tree walking and glob matching that never consults ``.git``."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re

DEFAULT_EXCLUDED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", "build", "dist",
        ".tox", ".nox", ".eggs", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    }
)


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        else:
            index = _translate_one(pattern, index, out)
    return re.compile("".join(out) + r"\Z")


def _translate_one(pattern: str, index: int, out: list[str]) -> int:
    char = pattern[index]
    if char == "*":
        out.append("[^/]*")
    elif char == "?":
        out.append("[^/]")
    elif char == "[" and "]" in pattern[index + 2 :]:
        end = pattern.index("]", index + 2)
        body = pattern[index + 1 : end]
        if body.startswith("!"):
            body = "^" + body[1:]
        out.append("[" + body.replace("\\", "\\\\") + "]")
        return end + 1
    else:
        out.append(re.escape(char))
    return index + 1


def glob_match(relpath: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob.

    Patterns without ``/`` match the basename at any depth; ``**`` spans directories.
    """

    pattern = pattern.strip()
    if pattern.startswith("./"):
        pattern = pattern[2:]
    pattern = pattern.lstrip("/").rstrip("/")
    if not pattern:
        return False
    if "/" not in pattern:
        return _compile(pattern).match(relpath.rsplit("/", 1)[-1]) is not None
    return _compile(pattern).match(relpath) is not None


def matches_any(relpath: str, patterns: tuple[str, ...]) -> bool:
    return any(glob_match(relpath, pattern) for pattern in patterns)


@dataclass(frozen=True)
class TreeFile:
    relpath: str
    path: Path
    is_symlink: bool


def _keep_dir(name: str, relpath: str, exclude: tuple[str, ...]) -> bool:
    if name in DEFAULT_EXCLUDED_DIRS or name.endswith(".egg-info"):
        return False
    return not matches_any(relpath, exclude)


def walk_tree(root: Path, exclude: tuple[str, ...]) -> list[TreeFile]:
    """List regular files (and file symlinks) under ``root`` in sorted order."""

    found: list[TreeFile] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        prefix = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = sorted(d for d in dirnames if _keep_dir(d, prefix + d, exclude))
        for name in sorted(filenames):
            relpath = prefix + name
            if matches_any(relpath, exclude):
                continue
            path = Path(dirpath) / name
            if path.is_file():
                found.append(TreeFile(relpath, path, path.is_symlink()))
    return found
