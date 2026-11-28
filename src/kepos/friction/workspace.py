"""The target repository's real paths, and the strict confinement checks built on them."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from kepos.friction.commands import directory_changes, path_tokens
from kepos.friction.gitio import git_output
from kepos.friction.redact import safe_text
from kepos.models import KeposError

URL = re.compile(r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}://[^\s'\"<>)]+", re.IGNORECASE)
REMOTE = re.compile(r"(?<![\w.-])[\w.-]+@[\w.-]+:[\w./-]+")
ABSOLUTE = re.compile(r"(?:(?<![\w.~/-])|(?<=-[ILF]))(?:~(?=/))?/[\w.@+~-]+(?:/[\w.@+~-]+)*/?")
PARENT = re.compile(r"(?<![\w./-])\.\./[\w.@+~/-]*")


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def common_dir_of(directory: str) -> str | None:
    """Return the Git common directory named by ``directory/.git`` without running Git."""

    dot_git = Path(directory) / ".git"
    try:
        if dot_git.is_dir():
            return os.path.realpath(dot_git)
        if not dot_git.is_file():
            return None
        first = dot_git.read_text(encoding="utf-8", errors="replace").partition("\n")[0]
        git_dir = Path(directory) / first.removeprefix("gitdir:").strip()
        pointer = git_dir / "commondir"
        if pointer.is_file():
            git_dir = git_dir / pointer.read_text(encoding="utf-8").strip()
        return os.path.realpath(git_dir)
    except OSError:
        return "unreadable"


@dataclass(frozen=True)
class Workspace:
    """One repository: every worktree sharing a Git common directory, or one plain directory."""

    root: Path
    roots: tuple[str, ...]
    common_dir: str | None

    @property
    def identity(self) -> str:
        return self.common_dir or self.roots[0]

    @property
    def is_git(self) -> bool:
        return self.common_dir is not None

    def resolve(self, path: str, base: str | None = None) -> str | None:
        """Return the real absolute form of ``path``, relative paths being joined to ``base``."""

        if not path or "\0" in path:
            return None
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            if base is None:
                return None
            path = os.path.join(base, path)
        return os.path.realpath(path)

    def _root_of(self, real: str) -> str | None:
        return next((root for root in self.roots if _inside(real, root)), None)

    def contains(self, path: str, base: str | None = None) -> bool:
        """Whether ``path`` is in this repository and not in another one nested inside it."""

        real = self.resolve(path, base)
        if real is None:
            return False
        root = self._root_of(real)
        if root is None:
            return False
        while real != root:
            owner = common_dir_of(real)
            if owner is not None and owner != self.common_dir:
                return False
            real = os.path.dirname(real)
        return True

    def relative(self, path: str, base: str | None = None) -> str | None:
        real = self.resolve(path, base)
        if real is None or not self.contains(path, base):
            return None
        root = self._root_of(real)
        return None if root is None else os.path.relpath(real, root).replace(os.sep, "/")

    def in_foreign_repository(self, real: str) -> bool:
        """Whether ``real`` lies inside some other Git repository."""

        if self.contains(real):
            return False
        current = real
        while True:
            owner = common_dir_of(current)
            if owner is not None:
                return owner != self.common_dir
            parent = os.path.dirname(current)
            if parent == current:
                return False
            current = parent

    def command_leaves(self, command: str, cwd: str) -> bool:
        """Whether a command run from ``cwd`` may act on something outside this repository.

        Any directory change out of the workspace (or to a target that cannot be resolved)
        and any operand inside another repository disqualifies the whole command.
        """

        current = cwd
        for target in directory_changes(command):
            resolved = None if target is None else self.resolve(target, current)
            if resolved is None or not self.contains(resolved):
                return True
            current = resolved
        # The raw text also covers what tokenizing drops or hides: heredoc bodies and inline scripts.
        text = command[:20000]
        operands = {*path_tokens(command), *ABSOLUTE.findall(text), *PARENT.findall(text)}
        resolved_operands = (self.resolve(operand, cwd) for operand in sorted(operands))
        return any(real is not None and self.in_foreign_repository(real) for real in resolved_operands)

    def _scrub_path(self, match: re.Match[str]) -> str:
        found = match.group(0)
        tail = found[len(found.rstrip("./")):]
        relative = self.relative(found.rstrip("./") or "/")
        return ("<path>" if relative is None else relative) + tail

    def scrub(self, text: str) -> str:
        """Relativize in-workspace paths and drop external paths, URLs, and remote addresses."""

        text = REMOTE.sub("<remote>", URL.sub("<url>", text))
        return PARENT.sub("<path>", ABSOLUTE.sub(self._scrub_path, text))

    def excerpt(self, text: str, limit: int = 160) -> str:
        """Render untrusted text safely for findings: scrubbed, redacted, bounded."""

        return safe_text(self.scrub(text[:2000]), limit)


def _worktree_roots(root: Path, common: str) -> list[str]:
    listing = git_output(["worktree", "list", "--porcelain", "-z"], root)
    roots = []
    for record in listing.split("\0\0"):
        fields = record.split("\0")
        if "bare" in fields:
            continue
        for item in fields:
            if item.startswith("worktree "):
                real = os.path.realpath(item.removeprefix("worktree "))
                # A removed worktree's path may since have been reused by another repository.
                if common_dir_of(real) in (None, common):
                    roots.append(real)
    return roots


def discover_workspace(root: Path) -> Workspace:
    """Describe the repository containing ``root``; outside Git, ``root`` alone is the workspace."""

    try:
        output = git_output(["rev-parse", "--show-toplevel", "--git-common-dir"], root)
    except KeposError:
        return Workspace(root, (os.path.realpath(root),), None)
    toplevel, common = output.strip().split("\n")[:2]
    common = os.path.realpath(common if os.path.isabs(common) else os.path.join(root, common))
    roots = {os.path.realpath(toplevel), *_worktree_roots(root, common)}
    return Workspace(root, tuple(sorted(roots, key=lambda r: (-len(r), r))), common)
