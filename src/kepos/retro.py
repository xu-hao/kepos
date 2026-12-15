"""``kepos retro``: incrementally mine past repository activity into ranked friction findings."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any

from kepos import __version__
from kepos.backlog import BACKLOG_FILENAME
from kepos.config import Config, load_config
from kepos.friction.backlog import backlog_findings
from kepos.friction.clock import iso, parse_window
from kepos.friction.findings import build_findings
from kepos.friction.gatelog import mine_gate_logs, resolve_logs
from kepos.friction.githistory import mine_history
from kepos.friction.gitio import git_output, run_git
from kepos.friction.state import STATE_FILE, RetroState, load_state, locked, save_state
from kepos.friction.transcripts import mine_transcripts
from kepos.friction.workspace import Workspace, discover_workspace
from kepos.llm.analyze import ProposedRule, run_llm_analysis
from kepos.llm.config import BackendSpec, LlmOverrides, load_llm_backends
from kepos.llm.evidence import DEFAULT_MAX_BATCH_BYTES, DEFAULT_MAX_BATCHES, collect_evidence
from kepos.models import EXIT_OK, RETRO_FORMAT, KeposError
from kepos.store import resolve_kepos_store

DEFAULT_MAX_COMMITS = 5000
DEFAULT_MIN_COUNT = 2


@dataclass
class RetroOptions:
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
    backlog: bool = False
    llm: bool = False
    rules_only: bool = False
    llm_dry_run: bool = False
    llm_config: Path | None = None
    llm_backend: str | None = None
    llm_model: str | None = None
    llm_effort: str | None = None
    max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES
    max_batches: int = DEFAULT_MAX_BATCHES


@dataclass(frozen=True)
class Window:
    """A ``--since`` look-back: its start time and the matching Git revision arguments."""

    start: float
    revisions: list[str]


@dataclass
class RetroReport:
    root: Path
    state_path: Path
    mode: str
    since: str | None
    processed: dict[str, dict[str, Any]] = field(default_factory=dict)
    findings: list[dict[str, Any]] = field(default_factory=list)
    proposed_rules: list[ProposedRule] = field(default_factory=list)
    llm_dry_run: dict[str, Any] | None = None
    backlog: dict[str, Any] | None = None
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


def _state_directory(options: RetroOptions) -> Path:
    if options.state_dir is not None:
        return options.state_dir.resolve()
    try:
        return resolve_kepos_store(options.root)
    except KeposError as exc:
        raise KeposError(f"{exc}; pass --state-dir DIR to keep retro watermarks outside Git") from exc


@dataclass
class _Run:
    options: RetroOptions
    workspace: Workspace
    config: Config
    state: RetroState
    report: RetroReport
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
        paths, notes = resolve_logs(self.options.gate_logs, self.config.get("retro", "gate_logs"),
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

    def llm(self, specs: list[BackendSpec]) -> None:
        if not self.options.llm:
            return
        start = None if self.window is None else self.window.start
        revisions = None if self.window is None else self.window.revisions
        bundle = collect_evidence(
            self.workspace, self.config, self.state.llm, root=self.options.root,
            flag_logs=self.options.gate_logs, use_transcripts=self.options.use_transcripts,
            transcript_dirs=self.options.transcript_dirs, max_commits=self.options.max_commits,
            now=self.now, window_revisions=revisions, since=start,
            max_batch_bytes=self.options.max_batch_bytes, max_batches=self.options.max_batches,
        )
        rules = self.config.get("retro", "rules")
        analysis = run_llm_analysis(
            bundle, rules, specs, rules_only=self.options.rules_only, dry_run=self.options.llm_dry_run,
        )
        if not self.options.llm_dry_run:
            self.state.ledger.extend(analysis.observations)
            self.state.llm = bundle.cursors
        self.report.proposed_rules = analysis.proposed_rules
        self.report.llm_dry_run = analysis.dry_run_payload
        self.report.processed["llm"] = analysis.processed
        self.report.notes += analysis.notes


def _validate(options: RetroOptions) -> None:
    if options.full and options.since is not None:
        raise KeposError("--full and --since cannot be combined")
    if options.backlog and options.since is not None:
        raise KeposError("--since is a read-only look-back; it cannot be combined with --backlog")
    if options.min_count < 1 or options.max_commits < 1:
        raise KeposError("--min-count and --max-commits must be at least 1")
    llm_extras = (
        options.rules_only or options.llm_dry_run or options.llm_config is not None
        or options.llm_backend is not None or options.llm_model is not None or options.llm_effort is not None
    )
    if llm_extras and not options.llm:
        raise KeposError("--rules-only, --llm-dry-run, and --llm-* options require --llm")
    if options.llm_dry_run and options.backlog:
        raise KeposError("--llm-dry-run cannot be combined with --backlog")


def _resolve_llm_specs(options: RetroOptions) -> list[BackendSpec]:
    if not options.llm:
        return []
    overrides = LlmOverrides(options.llm_config, options.llm_backend, options.llm_model, options.llm_effort)
    try:
        return load_llm_backends(overrides)
    except KeposError as exc:
        if options.llm_dry_run and "no LLM backend configured" in str(exc):
            return []
        raise


def run_retro(options: RetroOptions) -> RetroReport:
    """Mine activity since the stored watermarks and return the cumulative ranked findings.

    ``--full`` rebuilds watermarks and counts. ``--since`` is a read-only look-back: it
    ignores the watermarks, reports only that window, and leaves the stored state alone.
    """

    _validate(options)
    llm_specs = _resolve_llm_specs(options)
    workspace = discover_workspace(options.root)
    directory = _state_directory(options)
    config = load_config(options.root, options.config_path)
    now = time.time()
    window = None if options.since is None else resolve_window(workspace, options.since, now)
    mode = "since" if window else "full" if options.full else "incremental"
    report = RetroReport(options.root, directory / STATE_FILE, mode, options.since)
    with locked(directory):
        state = RetroState(workspace.identity) if window else load_state(
            directory, workspace.identity, reset=options.full)
        run = _Run(options, workspace, config, state, report, now, window)
        run.git()
        run.gate_logs()
        run.transcripts()
        run.llm(llm_specs)
        state.ledger.prune()
        report.findings = build_findings(state.ledger, options.min_count, state.git.get("files", {}))
        if window is None and not options.llm_dry_run:
            save_state(directory, state, iso(now))
        # Counts are committed first: if writing to the backlog fails, unsent occurrences are retried later.
        if options.backlog:
            _record_backlog(directory, state, config, report, iso(now))
    return report


def _record_backlog(directory: Path, state: RetroState, config: Config, report: RetroReport, updated_at: str) -> None:
    try:
        report.backlog = backlog_findings(
            directory / BACKLOG_FILENAME, report.findings, state.ledger,
            state.backlog, config.get("backlog", "promote_threshold"), report.proposed_rules,
        )
    finally:
        save_state(directory, state, updated_at)


def report_json(report: RetroReport) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "format": RETRO_FORMAT,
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
        "proposed_rules": [rule.to_json() for rule in report.proposed_rules],
        "backlog": report.backlog,
        "notes": report.notes,
    }
    if report.llm_dry_run is not None:
        payload["llm_dry_run"] = report.llm_dry_run
    return payload


def describe_processed(report: RetroReport) -> str:
    parts = []
    for source, label, unit in (("git", "commit(s)", "commits"), ("gate_logs", "gate log line(s)", "lines"),
                                ("transcripts", "transcript record(s)", "records")):
        if source in report.processed:
            parts.append(f"{report.processed[source][unit]} {label}")
    if "llm" in report.processed:
        llm = report.processed["llm"]
        backend = f" via {llm['backend']}" if llm.get("backend") else ""
        parts.append(f"{llm['batches']} LLM batch(es){backend}")
    return ", ".join(parts) or "no sources"
