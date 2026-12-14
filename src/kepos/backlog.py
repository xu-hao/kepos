"""Worktree-shared smell backlog backed by SQLite in ``<git-common-dir>/kepos/backlog.sqlite3``.

Agents on focused tickets record out-of-scope smells here instead of fixing them
mid-PR. Every linked worktree of a repository resolves the same database, writes
use WAL plus ``BEGIN IMMEDIATE`` so concurrent workers never lose an update, and
recurring sightings of one fingerprint collapse into a single counted row whose
status becomes ``ready`` once it reaches the promotion threshold.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Iterator, Literal, Sequence, overload

from kepos.models import KeposError

BACKLOG_FILENAME = "backlog.sqlite3"
SCHEMA_VERSION = 1
BUSY_TIMEOUT_SECONDS = 30.0

STATUSES = ("buffered", "ready", "promoted", "resolved", "dismissed")
OPEN_STATUSES = ("buffered", "ready", "promoted")
CLOSED_STATUSES = ("resolved", "dismissed")
# Most actionable first: recurring smells awaiting elevation, then tracked, then still buffering.
LIST_ORDER = (
    "ORDER BY CASE status WHEN 'ready' THEN 0 WHEN 'promoted' THEN 1 WHEN 'buffered' THEN 2 "
    "WHEN 'resolved' THEN 3 ELSE 4 END, count DESC, last_seen DESC, id"
)

KIND_PATTERN = re.compile(r"^(?:rule:)?[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_KIND = 80
MAX_TEXT = 500

SCHEMA_SQL = (
    f"""
    CREATE TABLE smells (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fingerprint TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK (kind <> ''),
        key TEXT,
        summary TEXT NOT NULL CHECK (trim(summary) <> ''),
        status TEXT NOT NULL CHECK (status IN ({", ".join(map(repr, STATUSES))})),
        count INTEGER NOT NULL CHECK (count >= 1),
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        closed_at TEXT,
        ref TEXT,
        note TEXT,
        CHECK ((closed_at IS NULL) = (status IN ({", ".join(map(repr, OPEN_STATUSES))})))
    )
    """,
    """
    CREATE TABLE evidence (
        smell_id INTEGER NOT NULL REFERENCES smells(id) ON DELETE CASCADE,
        path TEXT NOT NULL CHECK (path <> ''),
        line INTEGER CHECK (line IS NULL OR line >= 1),
        first_seen TEXT NOT NULL
    )
    """,
    "CREATE UNIQUE INDEX evidence_location ON evidence (smell_id, path, ifnull(line, 0))",
    "CREATE INDEX smells_by_status ON smells (status, last_seen)",
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(".")


def validate_kind(kind: str) -> str:
    if len(kind) > MAX_KIND or not KIND_PATTERN.match(kind):
        raise KeposError(f"--kind must be a lowercase kebab-case slug of at most {MAX_KIND} characters: {kind!r}")
    return kind


@overload
def validate_text(label: str, value: str | None, *, required: Literal[True]) -> str: ...


@overload
def validate_text(label: str, value: str | None, *, required: bool = False) -> str | None: ...


def validate_text(label: str, value: str | None, *, required: bool = False) -> str | None:
    text = None if value is None else " ".join(value.split())
    if not text:
        if required:
            raise KeposError(f"{label} must not be empty")
        return None
    if len(text) > MAX_TEXT:
        raise KeposError(f"{label} must be at most {MAX_TEXT} characters ({len(text)} given)")
    return text


def fingerprint(kind: str, summary: str, key: str | None = None) -> str:
    """Stable identity of a smell pattern: its kind plus the normalized key (or summary)."""

    basis = _normalize(key) if key else _normalize(summary)
    return hashlib.sha256(f"{kind}\0{basis}".encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Evidence:
    """One concrete location where a smell was seen."""

    path: str
    line: int | None = None


def parse_location(raw: str) -> tuple[str, int | None]:
    """Split ``PATH[:LINE]`` into its parts."""

    path, sep, tail = raw.rpartition(":")
    if not sep or not tail.isdigit():
        path, line = raw, None
    else:
        line = int(tail)
        if line < 1:
            raise KeposError(f"--at line numbers start at 1: {raw!r}")
    if not path.strip():
        raise KeposError(f"--at needs a path: {raw!r}")
    return path, line


def relative_evidence(raw: str, cwd: Path, root: Path | None) -> Evidence:
    """Resolve ``PATH[:LINE]`` relative to the worktree root so every worktree records the same path."""

    path, line = parse_location(raw)
    candidate = Path(os.path.normpath(cwd / path))
    base = root if root is not None else cwd
    for target, anchor in ((candidate, base), (candidate.resolve(), base.resolve())):
        try:
            relative = target.relative_to(anchor).as_posix()
        except ValueError:
            continue
        return Evidence(relative or ".", line)
    return Evidence(candidate.as_posix(), line)


@dataclass
class Smell:
    """One deduplicated smell pattern and its recorded evidence."""

    id: int
    fingerprint: str
    kind: str
    key: str | None
    summary: str
    status: str
    count: int
    first_seen: str
    last_seen: str
    closed_at: str | None
    ref: str | None
    note: str | None
    evidence: list[Evidence] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        data = {name: getattr(self, name) for name in (
            "id", "fingerprint", "kind", "key", "summary", "status", "count",
            "first_seen", "last_seen", "closed_at", "ref", "note",
        )}
        data["evidence"] = [{"path": item.path, "line": item.line} for item in self.evidence]
        return data


@dataclass
class AddResult:
    smell: Smell
    created: bool
    previous_status: str | None
    new_evidence: int


@contextmanager
def _immediate(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _create_schema(conn: sqlite3.Connection) -> None:
    for statement in SCHEMA_SQL:
        conn.execute(statement)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _ensure_schema(conn: sqlite3.Connection, path: Path) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    with _immediate(conn):
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            _create_schema(conn)
        elif version != SCHEMA_VERSION:
            raise KeposError(f"{path}: backlog schema version {version} is not supported by this kepos "
                             f"(expected {SCHEMA_VERSION})")


def _publish_new_database(path: Path) -> None:
    """Create ``path`` already in WAL mode with its schema, atomically.

    Concurrent first-time ``journal_mode = WAL`` conversions of one shared file can
    deadlock and fail without honoring the busy timeout, so each racing worker builds a
    private copy and hard-links it into place; every loser discards its copy.
    """

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        os.close(handle)
    except OSError as exc:
        raise KeposError(f"cannot create the backlog database in {path.parent}: {exc}") from exc
    scratch = Path(name)
    try:
        conn = sqlite3.connect(scratch, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = OFF")  # nothing is shared yet; one fsync below suffices
            with _immediate(conn):
                _create_schema(conn)
        finally:
            conn.close()
        handle = os.open(scratch, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
        try:
            os.link(scratch, path)
        except FileExistsError:
            pass
        except OSError as exc:
            raise KeposError(f"cannot publish the backlog database {path}: {exc}") from exc
    finally:
        for leftover in (scratch, Path(f"{scratch}-wal"), Path(f"{scratch}-shm")):
            leftover.unlink(missing_ok=True)


def _keep_wal_on_close(conn: sqlite3.Connection) -> None:
    """Skip the fsync-heavy checkpoint each short-lived CLI run would otherwise pay on close.

    SQLite still checkpoints automatically once the WAL grows, and ``gc`` truncates it.
    ``Connection.setconfig`` exists on Python 3.12+; older versions keep the default.
    """

    option = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)
    setconfig = getattr(conn, "setconfig", None)
    if option is not None and setconfig is not None:
        try:
            setconfig(option, True)
        except sqlite3.Error:
            pass


def _connect(path: Path, create: bool) -> sqlite3.Connection:
    if not path.exists() and create:
        _publish_new_database(path)
    if path.exists():
        conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        _keep_wal_on_close(conn)
    else:
        # An absent backlog behaves as an empty one without writing anything to disk.
        conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        if conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] not in ("wal", "memory"):
            raise KeposError(f"{path}: SQLite could not enable WAL journaling for the backlog")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        _ensure_schema(conn, path)
    except BaseException:
        conn.close()
        raise
    return conn


class SmellBacklog:
    """A connection to one shared smell backlog database."""

    def __init__(self, path: Path, promote_threshold: int, *, create: bool = False) -> None:
        if promote_threshold < 1:
            raise KeposError("promote_threshold must be a positive integer")
        self.path = path
        self.promote_threshold = promote_threshold
        self.conn = _connect(path, create)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> SmellBacklog:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _rebalance(self) -> None:
        """Re-derive ``buffered``/``ready`` from the current threshold."""

        self.conn.execute(
            "UPDATE smells SET status = CASE WHEN count >= ? THEN 'ready' ELSE 'buffered' END "
            "WHERE status IN ('buffered', 'ready') "
            "AND status <> CASE WHEN count >= ? THEN 'ready' ELSE 'buffered' END",
            (self.promote_threshold, self.promote_threshold),
        )

    def _load(self, where: str, params: tuple[Any, ...] = ()) -> list[Smell]:
        rows = self.conn.execute(
            "SELECT id, fingerprint, kind, key, summary, status, count, first_seen, last_seen, closed_at, ref, note "
            f"FROM smells {where}", params,
        ).fetchall()
        smells = [Smell(*row) for row in rows]
        for smell in smells:
            smell.evidence = [Evidence(path, line) for path, line in self.conn.execute(
                "SELECT path, line FROM evidence WHERE smell_id = ? ORDER BY path, ifnull(line, 0)", (smell.id,)
            )]
        return smells

    def _get(self, smell_id: int) -> Smell:
        return self._load("WHERE id = ?", (smell_id,))[0]

    def _open_status(self, count: int) -> str:
        return "ready" if count >= self.promote_threshold else "buffered"

    def add(self, kind: str, summary: str, evidence: Sequence[Evidence] = (), *, key: str | None = None,
            now: datetime | None = None, sightings: int = 1) -> AddResult:
        """Record ``sightings`` of one smell, deduplicating by fingerprint and appending new evidence."""

        if sightings < 1:
            raise KeposError("sightings must be a positive integer")

        kind = validate_kind(kind)
        summary = validate_text("summary", summary, required=True)
        key = validate_text("--key", key)
        ident = fingerprint(kind, summary, key)
        stamp = timestamp(now or utc_now())
        with _immediate(self.conn):
            self._rebalance()
            row = self.conn.execute("SELECT id, status, count FROM smells WHERE fingerprint = ?", (ident,)).fetchone()
            if row is None:
                smell_id = self.conn.execute(
                    "INSERT INTO smells (fingerprint, kind, key, summary, status, count, first_seen, last_seen) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ident, kind, key, summary, self._open_status(sightings), sightings, stamp, stamp),
                ).lastrowid
                previous = None
            else:
                smell_id, previous, count = row
                status = previous if previous in ("promoted", "dismissed") else self._open_status(count + sightings)
                self.conn.execute(
                    "UPDATE smells SET count = count + ?, last_seen = ?, status = ?, "
                    "closed_at = CASE WHEN ? = 'dismissed' THEN closed_at END WHERE id = ?",
                    (sightings, stamp, status, status, smell_id),
                )
            assert smell_id is not None  # a successful INSERT always sets lastrowid
            added = 0
            for item in dict.fromkeys(evidence):
                added += self.conn.execute(
                    "INSERT OR IGNORE INTO evidence (smell_id, path, line, first_seen) VALUES (?, ?, ?, ?)",
                    (smell_id, item.path, item.line, stamp),
                ).rowcount
            smell = self._get(smell_id)
        return AddResult(smell, row is None, previous, added)

    def select(self, statuses: Sequence[str] = OPEN_STATUSES, *, kind: str | None = None,
               limit: int | None = None) -> list[Smell]:
        """Return matching smells, most actionable first."""

        where = f"WHERE status IN ({', '.join('?' for _ in statuses)})"
        params: list[Any] = list(statuses)
        if kind is not None:
            where += " AND kind = ?"
            params.append(kind)
        with _immediate(self.conn):
            self._rebalance()
            return self._load(f"{where} {LIST_ORDER} LIMIT ?", (*params, -1 if limit is None else limit))

    def resolve_refs(self, refs: list[str]) -> list[int]:
        """Map ids or fingerprint prefixes to smell ids, rejecting unknown or ambiguous references."""

        ids: list[int] = []
        for ref in refs:
            text = ref.strip().casefold()
            if text.isdigit() and len(text) != 16:
                rows = self.conn.execute("SELECT id FROM smells WHERE id = ?", (int(text),)).fetchall()
            elif len(text) >= 4 and all(c in "0123456789abcdef" for c in text):
                rows = self.conn.execute(
                    "SELECT id FROM smells WHERE substr(fingerprint, 1, ?) = ?", (len(text), text)
                ).fetchall()
            else:
                raise KeposError(f"not a smell id or fingerprint prefix (4+ hex characters): {ref!r}")
            if len(rows) != 1:
                problem = "no backlog smell matches" if not rows else "ambiguous fingerprint prefix"
                raise KeposError(f"{problem} {ref!r}")
            ids.append(rows[0][0])
        return list(dict.fromkeys(ids))

    def transition(self, refs: list[str], target: str, *, ref: str | None = None, note: str | None = None,
                   force: bool = False, now: datetime | None = None) -> list[Smell]:
        """Move smells to ``promoted``, ``resolved``, or ``dismissed`` atomically (all or none)."""

        if target not in ("promoted", *CLOSED_STATUSES):
            raise KeposError(f"cannot transition a smell to {target!r}")
        ref = validate_text("--ref", ref)
        note = validate_text("--note", note)
        stamp = timestamp(now or utc_now())
        with _immediate(self.conn):
            self._rebalance()
            smells = [self._get(smell_id) for smell_id in self.resolve_refs(refs)]
            for smell in smells:
                _check_transition(smell, target, force)
            for smell in smells:
                closed_at = stamp if target in CLOSED_STATUSES else None
                if smell.status == target:
                    closed_at = smell.closed_at
                self.conn.execute(
                    "UPDATE smells SET status = ?, closed_at = ?, ref = coalesce(?, ref), note = coalesce(?, note) "
                    "WHERE id = ?", (target, closed_at, ref, note, smell.id),
                )
            return [self._get(smell.id) for smell in smells]

    def gc(self, *, closed_days: float, stale_days: float, dry_run: bool = False,
           now: datetime | None = None) -> list[tuple[Smell, str]]:
        """Delete closed smells and never-recurring buffered smells older than the given ages."""

        moment = now or utc_now()
        closed_cutoff = timestamp(moment - timedelta(days=closed_days))
        stale_cutoff = timestamp(moment - timedelta(days=stale_days))
        with _immediate(self.conn):
            self._rebalance()
            doomed = [(smell, "closed") for smell in self._load(
                "WHERE status IN ('resolved', 'dismissed') AND closed_at <= ? ORDER BY id", (closed_cutoff,))]
            doomed += [(smell, "stale") for smell in self._load(
                "WHERE status = 'buffered' AND last_seen <= ? ORDER BY id", (stale_cutoff,))]
            if not dry_run:
                self.conn.executemany("DELETE FROM smells WHERE id = ?", [(smell.id,) for smell, _ in doomed])
        if doomed and not dry_run:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return doomed

    def counts(self) -> dict[str, int]:
        found = dict(self.conn.execute("SELECT status, count(*) FROM smells GROUP BY status").fetchall())
        return {status: found.get(status, 0) for status in STATUSES}


def _check_transition(smell: Smell, target: str, force: bool) -> None:
    if smell.status == target:
        return
    if smell.status == "resolved":
        raise KeposError(f"smell {smell.id} is already resolved; it reopens automatically if it recurs")
    if smell.status == "dismissed":
        raise KeposError(f"smell {smell.id} was dismissed; `kepos backlog gc` forgets it after --closed-days")
    if target == "promoted" and smell.status == "buffered" and not force:
        raise KeposError(f"smell {smell.id} is buffered ({smell.count} sighting(s)); "
                         "wait for it to recur or pass --force")
