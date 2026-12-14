"""Persistent retro state in ``watermarks.json``: per-source cursors plus the cumulative ledger.

Cursors and counts live in one file and are replaced atomically, so a cursor can never
advance without the observations it covers (or the reverse).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from kepos.friction.ledger import Ledger
from kepos.models import KeposError
from kepos.store import atomic_write

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts run without cross-process locking
    HAS_FCNTL = False
else:
    HAS_FCNTL = True

STATE_FORMAT = "kepos-retro-state-v1"
STATE_FILE = "watermarks.json"
LOCK_FILE = "retro.lock"
SECTIONS = ("git", "gate_logs", "transcripts", "backlog", "llm")


@dataclass
class RetroState:
    """Watermarks for each source and the clusters accumulated so far."""

    workspace: str
    git: dict[str, Any] = field(default_factory=dict)
    gate_logs: dict[str, Any] = field(default_factory=dict)
    transcripts: dict[str, Any] = field(default_factory=dict)
    backlog: dict[str, list[str]] = field(default_factory=dict)
    llm: dict[str, Any] = field(default_factory=dict)
    ledger: Ledger = field(default_factory=Ledger)

    def payload(self, updated_at: str) -> dict[str, Any]:
        return {
            "format": STATE_FORMAT, "workspace": self.workspace, "updated_at": updated_at,
            **{name: getattr(self, name) for name in SECTIONS},
            "clusters": self.ledger.clusters,
        }


def _read_state(path: Path, workspace: str) -> RetroState:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KeposError(f"{path}: cannot read retro state ({exc}); run `kepos retro --full` to rebuild it") from exc
    if not isinstance(data, dict) or data.get("format") != STATE_FORMAT:
        raise KeposError(f"{path}: not a {STATE_FORMAT} file; run `kepos retro --full` to rebuild it")
    if data.get("workspace") != workspace:
        raise KeposError(
            f"{path}: retro state belongs to a different workspace; use another --state-dir "
            "(sharing one would mix findings across projects) or reset it with `kepos retro --full`"
        )
    sections = {name: data.get(name) or {} for name in SECTIONS}
    return RetroState(workspace, **sections, ledger=Ledger(clusters=data.get("clusters") or {}))


def load_state(directory: Path, workspace: str, *, reset: bool = False) -> RetroState:
    """Load the state for ``workspace``; ``reset`` (``--full``) discards watermarks and counts.

    A reset keeps the record of what was already sent to the backlog: the backlog still
    holds those sightings, so rebuilding the counts must not send them again.
    """

    path = directory / STATE_FILE
    if not path.exists():
        return RetroState(workspace)
    if not reset:
        return _read_state(path, workspace)
    try:
        return RetroState(workspace, backlog=_read_state(path, workspace).backlog)
    except KeposError:
        return RetroState(workspace)


def save_state(directory: Path, state: RetroState, updated_at: str) -> Path:
    path = directory / STATE_FILE
    try:
        atomic_write(path, json.dumps(state.payload(updated_at), separators=(",", ":"), sort_keys=True) + "\n")
    except OSError as exc:
        raise KeposError(f"{path}: cannot write retro state: {exc}") from exc
    return path


@contextmanager
def locked(directory: Path) -> Iterator[None]:
    """Serialize retrospectives sharing one state directory (linked worktrees share the Git store)."""

    try:
        directory.mkdir(parents=True, exist_ok=True)
        handle = (directory / LOCK_FILE).open("a", encoding="utf-8")
    except OSError as exc:
        raise KeposError(f"cannot use state directory {directory}: {exc}") from exc
    with handle:
        if HAS_FCNTL:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
