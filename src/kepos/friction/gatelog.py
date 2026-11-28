"""Incrementally read opted-in gate logs and turn their runs into friction observations.

Each log keeps a ``(byte offset, prefix digest)`` cursor: appended logs are read from the
offset, rewritten logs from the start, and exact copies of an already scanned log are skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import glob
import hashlib
import os
from pathlib import Path
import re
import time
from typing import Any

from kepos.friction.clock import iso
from kepos.friction.gatesignatures import Run, parse_runs
from kepos.friction.ledger import Observation, digest
from kepos.friction.redact import ANSI, safe_text
from kepos.friction.workspace import Workspace
from kepos.models import KeposError

SETTLED_SECONDS = 60
MAX_DIGESTS = 500
GLOB_CHARS = re.compile(r"[*?\[]")
EXTERNAL_PATH = re.compile(r"(?<![\w.~/-])/(?:[\w.@+~-]+/)+[\w.@+~-]+")


@dataclass
class GateResult:
    observations: list[Observation] = field(default_factory=list)
    files: int = 0
    lines: int = 0
    runs: int = 0
    cursor: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def _expand(pattern: str) -> list[str]:
    """Return a file, a directory's files, or glob matches (existing paths are taken literally)."""

    if os.path.isdir(pattern):
        return [entry.path for entry in os.scandir(pattern) if entry.is_file()]
    if os.path.isfile(pattern):
        return [pattern]
    return [path for path in glob.glob(pattern, recursive=True) if os.path.isfile(path)]


def resolve_logs(flags: list[str], configured: tuple[str, ...], root: Path, cwd: Path) -> tuple[list[str], list[str]]:
    """Expand ``--gate-log`` values and configured globs into unique real file paths.

    Flags may point anywhere (the caller chose them). Tracked configuration is confined to
    the workspace, so a repository cannot make a scan read files elsewhere on the machine.
    """

    found: set[str] = set()
    notes: list[str] = []
    for flag in flags:
        pattern = os.path.join(cwd, os.path.expanduser(flag))
        matches = _expand(pattern)
        if not matches and not GLOB_CHARS.search(flag) and not os.path.isdir(pattern):
            raise KeposError(f"--gate-log not found: {flag}")
        if not matches:
            notes.append(f"gate-log: nothing matched {flag}")
        found.update(os.path.realpath(path) for path in matches)
    base = os.path.realpath(root)
    for entry in configured:
        literal = os.path.join(base, entry)
        for path in _expand(literal if os.path.exists(literal) else os.path.join(glob.escape(base), entry)):
            real = os.path.realpath(path)
            if real.startswith(base + os.sep):
                found.add(real)
            else:
                notes.append(f"gate-log: skipped {entry} match that resolves outside the workspace")
    return sorted(found), notes


def _signature(workspace: Workspace, raw: str) -> str:
    """Make a failure signature portable: relative inside the workspace, shortened outside."""

    def shorten(match: re.Match[str]) -> str:
        relative = workspace.relative(match.group(0))
        return relative if relative is not None else "…/" + "/".join(match.group(0).split("/")[-2:])

    text = EXTERNAL_PATH.sub(shorten, raw)
    text = re.sub(r"0x[0-9a-fA-F]{4,}", "0x_", text)
    text = re.sub(r"pytest-of-[\w.-]+/pytest-\d+", "pytest-tmp", text)
    return safe_text(text, 200)


@dataclass(frozen=True)
class _Source:
    workspace: Workspace
    path: str
    shown: str
    modified_ns: int

    def observe(self, run: Run, kind: str, key: str, where: tuple[int, str]) -> Observation:
        run_id = digest(self.path, self.modified_ns, run.start, "\n".join(run.text))
        evidence = {"log": self.shown, "line": where[0], "excerpt": self.workspace.excerpt(where[1])}
        occurrence = f"{kind}\x1f{key}\x1f{run_id}"
        return Observation("gate", kind, key, occurrence, evidence, iso(self.modified_ns / 1e9))


def _run_observations(source: _Source, run: Run) -> list[Observation]:
    found = []
    flaky = run.flaky()
    for kind, signals in (("gate-failure", run.failures), ("gate-flaky", flaky), ("gate-slow", run.slow),
                          ("gate-retry", run.retries)):
        for raw, where in signals.items():
            found.append(source.observe(run, kind, _signature(source.workspace, raw), where))
    return found


def _repeat_observation(source: _Source, run: Run, state: dict[str, Any]) -> list[Observation]:
    """Report a run re-executed after failing with exactly the same signatures."""

    if not run.failures:
        if run.succeeded or run.passed:
            state.pop("last_failures", None)
        return []
    names = sorted(_signature(source.workspace, raw) for raw in run.failures)
    current = digest(*names)
    previous, state["last_failures"] = state.get("last_failures"), current
    if previous != current:
        return []
    more = f" (+{len(names) - 1} more)" if len(names) > 1 else ""
    key = f"unchanged failures re-run: {names[0]}{more} #{current[:6]}"
    return [source.observe(run, "gate-retry", key, next(iter(run.failures.values())))]


def _read_new(path: str, cursor: dict[str, Any] | None) -> tuple[bytes, int, dict[str, Any], str] | None:
    """Return ``(new bytes, first line number, new cursor, prefix digest)``, or ``None`` if unchanged."""

    status = os.stat(path)
    if cursor and cursor.get("mtime_ns") == status.st_mtime_ns and cursor.get("offset") == status.st_size:
        return None
    data = Path(path).read_bytes()
    offset, lines = 0, 0
    if cursor and cursor.get("offset", 0) <= len(data):
        if hashlib.sha256(data[: cursor["offset"]]).hexdigest() == cursor.get("digest"):
            offset, lines = cursor["offset"], cursor.get("lines", 0)
    # Leave a partial last line for the next scan unless the writer has clearly finished.
    settled = time.time() - status.st_mtime > SETTLED_SECONDS
    end = len(data) if settled else max(data.rfind(b"\n") + 1, offset)
    chunk = data[offset:end]
    prefix = hashlib.sha256(data[:end]).hexdigest()
    updated = {"offset": end, "digest": prefix, "lines": lines + chunk.count(b"\n"),
               "mtime_ns": status.st_mtime_ns if end == len(data) else None}
    return chunk, lines + 1, updated, prefix


def _scan_log(workspace: Workspace, path: str, cursor: dict[str, Any], result: GateResult) -> None:
    update = _read_new(path, cursor["files"].get(path))
    if update is None:
        return
    chunk, first_line, new_cursor, prefix = update
    previous = cursor["files"].get(path)
    cursor["files"][path] = new_cursor
    seen = cursor["digests"]
    # A never-seen path holding already scanned bytes is a copy or rotation. A known path
    # rewritten to earlier content is a new run: the failure came back.
    if not chunk or (previous is None and prefix in seen):
        return
    cursor["digests"] = [*seen[-(MAX_DIGESTS - 1):], prefix]
    lines = ANSI.sub("", chunk.decode("utf-8", errors="replace")).splitlines()
    result.files += 1
    result.lines += len(lines)
    shown = workspace.relative(path) or safe_text(path, 300)
    source = _Source(workspace, path, shown, os.stat(path).st_mtime_ns)
    for run in parse_runs(lines, first_line):
        result.runs += 1
        result.observations += _run_observations(source, run)
        result.observations += _repeat_observation(source, run, cursor)


def mine_gate_logs(workspace: Workspace, paths: list[str], cursor: dict[str, Any],
                   since: float | None = None) -> GateResult:
    """Parse what is new in each log, oldest first so reruns are compared in execution order."""

    updated = {"files": dict(cursor.get("files", {})), "digests": list(cursor.get("digests", []))}
    if "last_failures" in cursor:
        updated["last_failures"] = cursor["last_failures"]
    result = GateResult(cursor=updated)
    dated = []
    for path in paths:
        try:
            dated.append((os.stat(path).st_mtime, path))
        except OSError as exc:
            result.notes.append(f"gate-log: cannot read a log: {exc.strerror}")
    for modified, path in sorted(dated):
        if since is not None and modified < since:
            continue
        try:
            _scan_log(workspace, path, updated, result)
        except OSError as exc:
            result.notes.append(f"gate-log: cannot read a log: {exc.strerror}")
    return result
