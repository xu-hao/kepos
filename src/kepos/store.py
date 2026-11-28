"""Resolve the machine-local kepos state store under ``<git-common-dir>/kepos/``.

Only stateful subcommands use this; ``kepos check`` never consults Git.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

from kepos.models import KeposError

STORE_DIRNAME = "kepos"


def _rev_parse(cwd: Path, flag: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", flag],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise KeposError("git is required to resolve the kepos state store but was not found on PATH") from exc
    except NotADirectoryError as exc:
        raise KeposError(f"not a directory: {cwd}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or "git rev-parse failed"
        raise KeposError(f"cannot resolve the kepos state store outside a Git repository ({cwd}): {detail}")
    return proc.stdout.strip()


def resolve_kepos_store(start: Path | None = None, *, create: bool = False) -> Path:
    """Return ``<git-common-dir>/kepos`` for the repository containing ``start``.

    Linked worktrees share the store of their common Git directory.
    """

    cwd = Path.cwd() if start is None else Path(start)
    common = Path(_rev_parse(cwd, "--git-common-dir"))
    if not common.is_absolute():
        common = cwd / common
    store = common.resolve() / STORE_DIRNAME
    if create:
        store.mkdir(parents=True, exist_ok=True)
    return store


def resolve_worktree_root(start: Path | None = None) -> Path | None:
    """Return the top level of the worktree containing ``start``, or ``None`` outside one."""

    cwd = Path.cwd() if start is None else Path(start)
    try:
        return Path(_rev_parse(cwd, "--show-toplevel")).resolve()
    except KeposError:
        return None


def atomic_write(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` atomically, preserving an existing file's permissions."""

    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        if path.exists():
            os.chmod(temp_name, path.stat().st_mode & 0o7777)
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
