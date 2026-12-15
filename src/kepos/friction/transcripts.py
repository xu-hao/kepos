"""Discover workspace-confined agent transcripts and read only what is new in each.

Every file keeps a ``(byte offset, anchor digest)`` cursor. Files that never produced an
in-scope record leave no trace in the state, and unmodified ones are not even reopened.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
import hashlib
import json
import os
from typing import Any

from kepos.friction import antigravity, claude, codex
from kepos.friction.clock import iso, normalize
from kepos.friction.ledger import Observation
from kepos.friction.redact import safe_text
from kepos.friction.signals import Event, Position, SessionTracker
from kepos.friction.workspace import Workspace
from kepos.models import KeposError

ADAPTERS = {adapter.HOST: adapter for adapter in (claude, codex, antigravity)}
ANCHOR_BYTES = 256
MAX_RECORD_BYTES = 8 * 1024 * 1024
SNIFF_RECORDS = 100
MTIME_SLACK_SECONDS = 5


@dataclass
class TranscriptResult:
    observations: list[Observation] = field(default_factory=list)
    files: int = 0
    records: int = 0
    cursor: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def host_bases(environ: dict[str, str]) -> list[tuple[str, str]]:
    """Return ``(host, data directory)`` pairs for the default transcript locations."""

    home = environ.get("HOME") or os.path.expanduser("~")
    claude_home = environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    codex_home = environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    gemini = os.path.join(home, ".gemini")
    return [
        (claude.HOST, claude_home), (codex.HOST, codex_home),
        (antigravity.HOST, os.path.join(gemini, "antigravity-cli")),
        (antigravity.HOST, os.path.join(gemini, "antigravity")),
    ]


def _sniff(path: str) -> str | None:
    """Identify which host wrote a file found in an explicit ``--transcripts`` directory."""

    try:
        with open(path, "rb") as handle:
            for _ in range(SNIFF_RECORDS):
                record = _decode(handle.readline(MAX_RECORD_BYTES))
                if record is None:
                    continue
                if record.get("type") == "session_meta":
                    return codex.HOST
                if "step_index" in record and "source" in record:
                    return antigravity.HOST
                if "sessionId" in record and "cwd" in record:
                    return claude.HOST
    except OSError:
        return None
    return None


def _walk_jsonl(directory: str) -> Iterator[str]:
    for current, subdirectories, files in os.walk(directory):
        subdirectories[:] = sorted(d for d in subdirectories if d not in ("chunks", "memory"))
        yield from (os.path.join(current, name) for name in sorted(files)
                    if name.endswith(".jsonl") and name not in ("history.jsonl", "transcript_full.jsonl"))


def _decode(line: bytes) -> dict[str, Any] | None:
    if len(line) >= MAX_RECORD_BYTES:
        return None
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _anchor(handle: Any, offset: int) -> str:
    start = max(0, offset - ANCHOR_BYTES)
    handle.seek(start)
    return hashlib.sha256(handle.read(offset - start)).hexdigest()


def _display(path: str, workspace: Workspace) -> str:
    relative = workspace.relative(path)
    if relative is not None:
        return relative
    home = os.path.realpath(os.path.expanduser("~"))
    return safe_text("~" + path[len(home):] if path.startswith(home + os.sep) else path, 300)


def _already_examined(path: str, modified: float, watermark: float | None) -> bool:
    """Whether an untracked file cannot have changed what an earlier scan learned from it.

    That holds when the file's own content decides its scope. An Antigravity transcript is
    scoped by prompt history, which may record its workspace after the last write.
    """

    if watermark is None or antigravity.locate(path) is not None:
        return False
    return modified < watermark - MTIME_SLACK_SECONDS


class _Scanner:
    def __init__(self, workspace: Workspace, cursor: dict[str, Any], since: float | None,
                 on_event: Callable[[Event, Position, dict[str, Any]], None] | None = None) -> None:
        self.workspace = workspace
        self.since = since
        self.on_event = on_event
        self.files: dict[str, Any] = dict(cursor.get("files", {}))
        self.discovered: dict[str, float] = dict(cursor.get("discovered", {}))
        # A newly added worktree can bring older transcripts into scope: look at everything again.
        if not set(workspace.roots) <= set(cursor.get("roots", [])):
            self.discovered = {}
        self.result = TranscriptResult()
        self.mappings: dict[str, dict[str, set[str]]] = {}

    def _memo(self, host: str, path: str) -> dict[str, Any] | None:
        """Return fresh session memory, or ``None`` when the file cannot be confined."""

        if host != antigravity.HOST:
            return {}
        located = antigravity.locate(path)
        if located is None:
            return None
        base, conversation = located
        if base not in self.mappings:
            self.mappings[base] = antigravity.conversation_workspaces(base)
        cwd = antigravity.confined(self.mappings[base], conversation, self.workspace)
        return None if cwd is None else {"cwd": cwd, "session": conversation}

    def visit(self, path: str, host_of: Callable[[str], str | None], watermark: float | None) -> None:
        try:
            status = os.stat(path)
        except OSError:
            return
        cursor = self.files.get(path)
        if cursor is None and _already_examined(path, status.st_mtime, watermark):
            return
        if self.since is not None and status.st_mtime < self.since:
            return
        if cursor and (cursor["offset"], cursor["mtime_ns"]) == (status.st_size, status.st_mtime_ns):
            return
        host = cursor["host"] if cursor else host_of(path)
        if host is None:
            return
        fresh = self._memo(host, path)
        if fresh is None:
            return
        try:
            self._read(path, host, cursor, fresh, status.st_mtime_ns)
        except OSError as exc:
            self.result.notes.append(f"transcripts: cannot read a {host} transcript: {exc.strerror}")

    def _read(self, path: str, host: str, cursor: dict[str, Any] | None, fresh: dict[str, Any],
              modified_ns: int) -> None:
        with open(path, "rb") as handle:
            offset, lines, memo = 0, 0, fresh
            if cursor and cursor["offset"] <= os.fstat(handle.fileno()).st_size \
                    and _anchor(handle, cursor["offset"]) == cursor["anchor"]:
                offset, lines, memo = cursor["offset"], cursor["lines"], {**cursor["memo"], **fresh}
            handle.seek(offset)
            consumed, count = self._consume(handle, host, path, memo, lines)
            offset += consumed
            if not memo.get("in_scope"):
                self.files.pop(path, None)
                return
            self.files[path] = {"host": host, "offset": offset, "anchor": _anchor(handle, offset),
                                "lines": lines + count, "mtime_ns": modified_ns, "memo": memo}
        if count:
            self.result.files += 1
            self.result.records += count

    def _consume(self, handle: Any, host: str, path: str, memo: dict[str, Any], first: int) -> tuple[int, int]:
        """Feed complete new lines to the host adapter; return ``(bytes, lines)`` consumed."""

        adapter, tracker = ADAPTERS[host], SessionTracker(self.workspace, memo)
        shown: str | None = None
        consumed = count = 0
        for line in handle:
            if not line.endswith(b"\n"):
                break
            consumed += len(line)
            count += 1
            record = _decode(line)
            if record is None:
                continue
            events = adapter.events(record, memo, self.workspace)
            if events:
                shown = shown or _display(path, self.workspace)
                at = normalize(record.get("timestamp") or record.get("created_at"))
                position = Position(host, shown, str(memo.get("session", "")), first + count, at)
                for event in events:
                    if self.on_event is not None:
                        self.on_event(event, position, memo)
                    self.result.observations += tracker.handle(event, position)
            # Nothing past an out-of-scope rollout's opening record is ever parsed.
            if host == codex.HOST and not memo.get("in_scope"):
                break
        return consumed, count


def _fixed_host(host: str) -> Callable[[str], str | None]:
    return lambda _path: host


def _sources(directories: list[str] | None, environ: dict[str, str],
             workspace: Workspace) -> Iterator[tuple[str, Iterator[str], Callable[[str], str | None]]]:
    """Yield ``(source key, candidate paths, host resolver)`` for each place to look."""

    if directories:
        for directory in directories:
            real = os.path.realpath(os.path.expanduser(directory))
            if not os.path.isdir(real):
                raise KeposError(f"--transcripts is not a directory: {directory}")
            yield real, _walk_jsonl(real), _sniff
        return
    for host, base in host_bases(environ):
        real = os.path.realpath(base)
        yield f"{host}:{real}", ADAPTERS[host].discover(real, workspace), _fixed_host(host)


def mine_transcripts(workspace: Workspace, cursor: dict[str, Any], *, now: float,
                     directories: list[str] | None = None, environ: dict[str, str] | None = None,
                     since: float | None = None,
                     on_event: Callable[[Event, Position, dict[str, Any]], None] | None = None) -> TranscriptResult:
    """Scan default host locations, or only ``directories``; both are confined to ``workspace``."""

    scanner = _Scanner(workspace, cursor, since, on_event=on_event)
    for key, paths, host_of in _sources(directories, dict(os.environ if environ is None else environ), workspace):
        watermark = scanner.discovered.get(key)
        for path in paths:
            scanner.visit(path, host_of, watermark)
        scanner.discovered[key] = now
    result = scanner.result
    if since is not None:
        floor = iso(since)
        result.observations = [o for o in result.observations if o.at is not None and o.at >= floor]
    result.cursor = {"files": scanner.files, "discovered": scanner.discovered, "roots": list(workspace.roots)}
    return result
