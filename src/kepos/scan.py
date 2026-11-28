"""``kepos scan``: incrementally mine new repository activity into ranked friction findings."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any

from kepos import __version__
from kepos.config import Config, load_config
from kepos.friction.clock import iso, parse_window
from kepos.friction.enqueue import enqueue_findings
from kepos.friction.findings import build_findings
from kepos.friction.gatelog import mine_gate_logs, resolve_logs
from kepos.friction.githistory import mine_history
from kepos.friction.gitio import git_output, run_git
from kepos.friction.state import STATE_FILE, ScanState, load_state, locked, save_state
from kepos.friction.transcripts import mine_transcripts
from kepos.friction.workspace import Workspace, discover_workspace
from kepos.models import EXIT_OK, SCAN_FORMAT, KeposError
from kepos.queue import QUEUE_FILENAME
from kepos.store import resolve_kepos_store

DEFAULT_MAX_COMMITS = 5000
DEFAULT_MIN_COUNT = 2


@dataclass
class ScanOptions:
    root: Path
    config_path: Path | None = None
    state_dir: Path | None = None
    full: bool = False
    since: str | None = None
    gate_logs: list[str] = field(default_factory=list)
    transcript_dirs: list[str] = field(default_factory=list)
    use_transcripts: bool = True
    max_commits: int = DEFAULT_MAX_COMMITS
    min_count: int = DEFAULT_MIN_COUNT
    enqueue: bool = False


@dataclass(frozen=True)
class Window:
    """A ``--since`` look-back: its start time and the matching Git revision arguments."""

    start: float
    revisions: list[str]


@dataclass
class ScanReport:
    root: Path
    state_path: Path
    mode: str
    since: str | None
    processed: dict[str, dict[str, int]] = field(default_factory=dict)
    findings: list[dict[str, Any]] = field(default_factory=list)
    enqueued: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)


def resolve_window(workspace: Workspace, value: str, now: float) -> Window:
    """Interpret ``--since`` as a duration, an ISO date or time, or a Git revision."""

    start = parse_window(value, now)
    if start is not None:
        return Window(start, ["HEAD", f"--since={iso(start)}"])
    if workspace.is_git and not value.startswith("-"):
        proc = run_git(["rev-parse", "--verify", "--quiet", f"{value}^{{commit}}"], workspace.root)
        if proc.returncode == 0:
            commit = proc.stdout.strip()
            committed = git_output(["log", "-1", "--format=%ct", commit, "--"], workspace.root)
            return Window(float(committed), [f"{commit}..HEAD"])
    raise KeposError(f"--since expects a duration such as 7d, an ISO date, or a Git revision, not {value!r}")


def _state_directory(options: ScanOptions) -> Path:
    if options.state_dir is not None:
        return options.state_dir.resolve()
    try:
        return resolve_kepos_store(options.root)
    except KeposError as exc:
        raise KeposError(f"{exc}; pass --state-dir DIR to keep scan watermarks outside Git") from exc


@dataclass
class _Run:
    options: ScanOptions
    workspace: Workspace
    config: Config
    state: ScanState
    report: ScanReport
    now: float
    window: Window | None

    def git(self) -> None:
        if not self.workspace.is_git:
            self.report.notes.append("git: not a Git repository; history was not mined")
            return
        revisions = None if self.window is None else self.window.revisions
        result = mine_history(self.workspace, self.config, self.state.git, limit=self.options.max_commits,
                              window=revisions)
        self.state.git = result.cursor
        self.state.ledger.extend(result.observations)
        self.report.notes += result.notes
        self.report.processed["git"] = {"commits": result.commits}

    def gate_logs(self) -> None:
        paths, notes = resolve_logs(self.options.gate_logs, self.config.get("scan", "gate_logs"),
                                    self.options.root, Path.cwd())
        start = None if self.window is None else self.window.start
        result = mine_gate_logs(self.workspace, paths, self.state.gate_logs, since=start)
        self.state.gate_logs = result.cursor
        self.state.ledger.extend(result.observations)
        self.report.notes += notes + result.notes
        self.report.processed["gate_logs"] = {"files": result.files, "lines": result.lines, "runs": result.runs}

    def transcripts(self) -> None:
        if not self.options.use_transcripts:
            return
        start = None if self.window is None else self.window.start
        result = mine_transcripts(self.workspace, self.state.transcripts, now=self.now,
                                  directories=self.options.transcript_dirs or None, since=start)
        self.state.transcripts = result.cursor
        self.state.ledger.extend(result.observations)
        self.report.notes += result.notes
        self.report.processed["transcripts"] = {"files": result.files, "records": result.records}


def _validate(options: ScanOptions) -> None:
    if options.full and options.since is not None:
        raise KeposError("--full and --since cannot be combined")
    if options.enqueue and options.since is not None:
        raise KeposError("--since is a read-only look-back; it cannot be combined with --enqueue")
    if options.min_count < 1 or options.max_commits < 1:
        raise KeposError("--min-count and --max-commits must be at least 1")


def run_scan(options: ScanOptions) -> ScanReport:
    """Mine activity since the stored watermarks and return the cumulative ranked findings.

    ``--full`` rebuilds watermarks and counts. ``--since`` is a read-only look-back: it
    ignores the watermarks, reports only that window, and leaves the stored state alone.
    """

    _validate(options)
    workspace = discover_workspace(options.root)
    directory = _state_directory(options)
    config = load_config(options.root, options.config_path)
    now = time.time()
    window = None if options.since is None else resolve_window(workspace, options.since, now)
    mode = "since" if window else "full" if options.full else "incremental"
    report = ScanReport(options.root, directory / STATE_FILE, mode, options.since)
    with locked(directory):
        state = ScanState(workspace.identity) if window else load_state(
            directory, workspace.identity, reset=options.full)
        run = _Run(options, workspace, config, state, report, now, window)
        run.git()
        run.gate_logs()
        run.transcripts()
        state.ledger.prune()
        report.findings = build_findings(state.ledger, options.min_count, state.git.get("files", {}))
        if window is None:
            save_state(directory, state, iso(now))
        # Counts are committed first: if queueing fails, the unsent occurrences are retried later.
        if options.enqueue:
            _enqueue(directory, state, config, report, iso(now))
    return report


def _enqueue(directory: Path, state: ScanState, config: Config, report: ScanReport, updated_at: str) -> None:
    try:
        report.enqueued = enqueue_findings(directory / QUEUE_FILENAME, report.findings, state.ledger,
                                           state.queued, config.get("queue", "promote_threshold"))
    finally:
        save_state(directory, state, updated_at)


def report_json(report: ScanReport) -> dict[str, Any]:
    return {
        "format": SCAN_FORMAT,
        "version": __version__,
        "root": str(report.root),
        "state": str(report.state_path),
        "mode": report.mode,
        "since": report.since,
        "ok": True,
        "exit_code": EXIT_OK,
        "processed": report.processed,
        "summary": {
            "findings": len(report.findings),
            "with_new_activity": sum(1 for item in report.findings if item["new"]),
        },
        "findings": report.findings,
        "enqueued": report.enqueued,
        "notes": report.notes,
    }


def describe_processed(report: ScanReport) -> str:
    parts = []
    for source, label, unit in (("git", "commit(s)", "commits"), ("gate_logs", "gate log line(s)", "lines"),
                                ("transcripts", "transcript record(s)", "records")):
        if source in report.processed:
            parts.append(f"{report.processed[source][unit]} {label}")
    return ", ".join(parts) or "no sources"
