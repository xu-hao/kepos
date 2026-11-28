"""Command-line interface for kepos."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from kepos import __version__
from kepos.check import describe, report_json, run_check
from kepos.config import discover_root
from kepos.friction.findings import table
from kepos.models import CHECK_FORMAT, EXIT_USAGE, QUEUE_FORMAT, RATCHET_FORMAT, SCAN_FORMAT, STORE_FORMAT, KeposError
from kepos.queue_cli import add_queue_parser, cmd_queue
from kepos.ratchet import ratchet_json, run_ratchet
from kepos.scan import DEFAULT_MAX_COMMITS, DEFAULT_MIN_COUNT, ScanOptions, describe_processed, run_scan
from kepos.scan import report_json as scan_json
from kepos.store import resolve_kepos_store


def _add_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", type=Path, default=None,
                        help="Workspace root (default: nearest ancestor with kepos policy, else the current directory).")
    parser.add_argument("--config", type=Path, default=None,
                        help="Explicit policy file (kepos.toml, or pyproject.toml with [tool.kepos]).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")


def _add_scan(commands: argparse._SubParsersAction) -> None:
    scan = commands.add_parser(
        "scan", help="Mine new Git history, gate logs, and this workspace's agent transcripts for recurring friction.")
    _add_scope(scan)
    scan.add_argument("--state-dir", type=Path, default=None,
                      help="Where watermarks live (default: <git-common-dir>/kepos; required outside Git).")
    window = scan.add_mutually_exclusive_group()
    window.add_argument("--full", action="store_true", help="Discard watermarks and counts, then rescan everything.")
    window.add_argument("--since", default=None, metavar="WHEN",
                        help="Read-only look-back from a duration (7d), ISO date, or Git revision.")
    scan.add_argument("--gate-log", action="append", default=[], metavar="PATH", dest="gate_logs",
                      help="Gate or test log file, directory, or glob (repeatable; adds to [scan].gate_logs).")
    sessions = scan.add_mutually_exclusive_group()
    sessions.add_argument("--transcripts", action="append", default=[], metavar="DIR", dest="transcript_dirs",
                          help="Read JSONL transcripts from DIR instead of the host defaults (repeatable).")
    sessions.add_argument("--no-transcripts", action="store_true", help="Do not read any agent transcripts.")
    scan.add_argument("--max-commits", type=int, default=DEFAULT_MAX_COMMITS,
                      help=f"Newest commits mined in one run (default: {DEFAULT_MAX_COMMITS}).")
    scan.add_argument("--min-count", type=int, default=DEFAULT_MIN_COUNT,
                      help=f"Recurrences needed to report a finding (default: {DEFAULT_MIN_COUNT}).")
    scan.add_argument("--limit", type=int, default=25, help="Rows in the terminal table (default: 25).")
    scan.add_argument("--enqueue", action="store_true",
                      help="Record new occurrences of reported findings in the shared `kepos queue`.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kepos",
        description="Context budgets, structural ceilings, and escape-hatch ratchets for coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"kepos {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="{check,ratchet,scan,store,queue}")

    check = commands.add_parser("check", help="Check the workspace tree against tracked policy (never needs .git).")
    _add_scope(check)

    ratchet = commands.add_parser("ratchet", help="Record, tighten, or explicitly raise the tracked baseline.")
    _add_scope(ratchet)
    mode = ratchet.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", dest="mode", action="store_const", const="init",
                      help="Record the first baseline for every current legacy excess.")
    mode.add_argument("--tighten", dest="mode", action="store_const", const="tighten",
                      help="Lower or drop baseline entries that shrank; never raises anything.")
    mode.add_argument("--allow-increase", dest="mode", action="store_const", const="allow-increase",
                      help="Also raise or add entries for current violations (requires --reason).")
    ratchet.add_argument("--reason", default=None, help="Audited justification recorded for --allow-increase.")
    ratchet.add_argument("--dry-run", action="store_true", help="Show the planned changes without writing.")

    _add_scan(commands)

    store = commands.add_parser("store", help="Print the local state store path (<git-common-dir>/kepos).")
    store.add_argument("--create", action="store_true", help="Create the store directory if missing.")
    store.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    add_queue_parser(commands)
    return parser


def _root(args: argparse.Namespace) -> Path:
    if args.root is not None:
        root = args.root.resolve()
        if not root.is_dir():
            raise KeposError(f"--root is not a directory: {args.root}")
        return root
    if args.config is not None:
        return args.config.resolve().parent
    return discover_root(Path.cwd())


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def cmd_check(args: argparse.Namespace) -> int:
    root = _root(args)
    report = run_check(root, args.config)
    if args.json:
        _emit(report_json(report))
        return report.exit_code
    for item in report.violations:
        print(f"VIOLATION {describe(item)}")
    for note in report.scan.notes:
        print(f"note: {note}")
    status = "OK" if report.ok else "FAILED"
    print(
        f"kepos check: {status}: {len(report.violations)} violation(s), {len(report.baselined)} baselined, "
        f"{len(report.tightenable)} tightenable; {report.scan.files_scanned} source file(s) scanned in {root}"
    )
    if report.tightenable:
        print("hint: run `kepos ratchet --tighten` to lock in the shrinkage")
    return report.exit_code


def _describe_change(change: dict[str, Any]) -> str:
    where = f"{change['category']} {change['key']}"
    if change["category"] == "split_names":
        return f"{change['action']} {where}"
    return f"{change['action']} {where} {change['metric']}: {change['old']} -> {change['new']}"


def cmd_ratchet(args: argparse.Namespace) -> int:
    if args.reason is not None and args.mode != "allow-increase":
        raise KeposError("--reason is only valid with --allow-increase")
    root = _root(args)
    result = run_ratchet(root, args.mode, reason=args.reason, config_path=args.config, dry_run=args.dry_run)
    payload = ratchet_json(result)
    if args.json:
        _emit(payload)
        return payload["exit_code"]
    for change in result.changes:
        print(_describe_change(change))
    for item in result.remaining:
        print(f"VIOLATION {describe(item)}")
    action = "would write" if result.dry_run else ("wrote" if result.written else "unchanged")
    print(f"kepos ratchet --{result.mode}: {len(result.changes)} change(s); {action} {result.path}")
    if result.remaining:
        print('hint: shrink the offenders, or run `kepos ratchet --allow-increase --reason "..."`')
    return payload["exit_code"]


def cmd_scan(args: argparse.Namespace) -> int:
    if args.limit < 0:
        raise KeposError("--limit must not be negative")
    options = ScanOptions(
        root=_root(args), config_path=args.config, state_dir=args.state_dir, full=args.full, since=args.since,
        gate_logs=args.gate_logs, transcript_dirs=args.transcript_dirs,
        use_transcripts=not args.no_transcripts, max_commits=args.max_commits, min_count=args.min_count,
        enqueue=args.enqueue,
    )
    report = run_scan(options)
    if args.json:
        _emit(scan_json(report))
        return 0
    for line in table(report.findings, args.limit):
        print(line)
    for note in report.notes:
        print(f"note: {note}")
    print(f"kepos scan ({report.mode}): processed {describe_processed(report)}; "
          f"{len(report.findings)} recurring finding(s) with count >= {args.min_count}")
    if report.enqueued:
        print("enqueued: {sightings} new sighting(s) ({created} new and {recurred} recurring smell(s)) "
              "into {database}".format(**report.enqueued))
    if report.mode == "since":
        print("watermarks unchanged (--since is a read-only look-back)")
    else:
        print(f"watermarks: {report.state_path}")
    return 0


def cmd_store(args: argparse.Namespace) -> int:
    store = resolve_kepos_store(Path.cwd(), create=args.create)
    if args.json:
        _emit({"format": STORE_FORMAT, "version": __version__, "path": str(store), "exists": store.is_dir()})
    else:
        print(store)
    return 0


ERROR_FORMATS = {"check": CHECK_FORMAT, "ratchet": RATCHET_FORMAT, "scan": SCAN_FORMAT, "store": STORE_FORMAT,
                 "queue": QUEUE_FORMAT}
COMMANDS = {"check": cmd_check, "ratchet": cmd_ratchet, "scan": cmd_scan, "store": cmd_store, "queue": cmd_queue}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    try:
        return COMMANDS[args.command](args)
    except KeposError as exc:
        if getattr(args, "json", False):
            _emit({"format": ERROR_FORMATS[args.command], "version": __version__, "ok": False,
                   "exit_code": EXIT_USAGE, "error": str(exc)})
        print(f"kepos {args.command}: error: {exc}", file=sys.stderr)
        return EXIT_USAGE
