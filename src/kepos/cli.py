"""Command-line interface for kepos."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from kepos import __version__
from kepos.backlog_cli import add_backlog_parser, cmd_backlog
from kepos.config import discover_root, resolve_config_path
from kepos.friction.findings import pointer, table
from kepos.gate import describe, report_json, run_gate
from kepos.llm.analyze import ProposedRule, format_proposed_toml
from kepos.models import (
    BACKLOG_FORMAT, EXIT_USAGE, GATE_FORMAT, RATCHET_FORMAT, RETRO_FORMAT, STORE_FORMAT, KeposError,
)
from kepos.ratchet import ratchet_json, run_ratchet
from kepos.retro import DEFAULT_MAX_COMMITS, DEFAULT_MIN_COUNT, RetroOptions, describe_processed, run_retro
from kepos.retro import report_json as retro_json
from kepos.store import resolve_kepos_store


def _add_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root", type=Path, default=None,
        help="Workspace root (default: nearest ancestor with kepos policy, else the current directory).")
    parser.add_argument("--config", type=Path, default=None,
                        help="Explicit policy file (kepos.toml, or pyproject.toml with [tool.kepos]).")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")


def _add_retro(commands: argparse._SubParsersAction) -> None:
    retro = commands.add_parser(
        "retro",
        help="Mine past Git history, gate logs, and this workspace's agent transcripts for recurring friction.",
    )
    _add_scope(retro)
    retro.add_argument("--state-dir", type=Path, default=None,
                       help="Where watermarks live (default: <git-common-dir>/kepos; required outside Git).")
    window = retro.add_mutually_exclusive_group()
    window.add_argument("--full", action="store_true", help="Discard watermarks and counts, then rebuild from scratch.")
    window.add_argument("--since", default=None, metavar="WHEN",
                        help="Read-only look-back from a duration (7d), ISO date, or Git revision.")
    retro.add_argument("--gate-log", action="append", default=[], metavar="PATH", dest="gate_logs",
                       help="Gate or test log file, directory, or glob (repeatable; adds to [retro].gate_logs).")
    sessions = retro.add_mutually_exclusive_group()
    sessions.add_argument("--transcripts", action="append", default=[], metavar="DIR", dest="transcript_dirs",
                          help="Read JSONL transcripts from DIR instead of the host defaults (repeatable).")
    sessions.add_argument("--no-transcripts", action="store_true", help="Do not read any agent transcripts.")
    retro.add_argument("--max-commits", type=int, default=DEFAULT_MAX_COMMITS,
                       help=f"Newest commits mined in one run (default: {DEFAULT_MAX_COMMITS}).")
    retro.add_argument("--min-count", type=int, default=DEFAULT_MIN_COUNT,
                       help=f"Recurrences needed to report a finding (default: {DEFAULT_MIN_COUNT}).")
    retro.add_argument("--limit", type=int, default=25, help="Rows in the terminal table (default: 25).")
    retro.add_argument("--backlog", action="store_true",
                       help="Record new occurrences of reported findings in the shared `kepos backlog`.")
    retro.add_argument("--llm", action="store_true",
                       help="Opt in to LLM evaluation of [[retro.rules]] and candidate-rule discovery.")
    retro.add_argument("--rules-only", action="store_true",
                       help="Evaluate configured [[retro.rules]] only; skip proposing new rules (requires --llm).")
    retro.add_argument("--llm-dry-run", action="store_true",
                       help="Print redacted LLM batches and prompts without calling a backend or advancing watermarks.")
    retro.add_argument("--llm-config", type=Path, default=None, metavar="PATH",
                       help="Machine-local LLM backend config TOML (overrides KEPOS_LLM_CONFIG and XDG default).")
    retro.add_argument("--llm-backend", default=None, metavar="NAME",
                       help="Override LLM backend (agy, claude, codex, openai-compat, command).")
    retro.add_argument("--llm-model", default=None, metavar="MODEL", help="Override LLM model name.")
    retro.add_argument("--llm-effort", default=None, metavar="EFFORT", help="Override LLM reasoning effort.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kepos",
        description="Quality gates, one-way ratchets, retrospective mining, and a shared backlog for coding agents.",
    )
    parser.add_argument("--version", action="version", version=f"kepos {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="{gate,ratchet,retro,store,backlog}")

    gate = commands.add_parser("gate", help="Check the workspace tree against tracked policy (never needs .git).")
    _add_scope(gate)

    ratchet = commands.add_parser("ratchet", help="Record, tighten, or explicitly raise the tracked baseline.")
    _add_scope(ratchet)
    mode = ratchet.add_mutually_exclusive_group(required=True)
    mode.add_argument("--init", dest="mode", action="store_const", const="init",
                      help="Record the first baseline for every current legacy excess.")
    mode.add_argument("--tighten", dest="mode", action="store_const", const="tighten",
                      help="Lower or drop baseline entries that shrank; never raises anything.")
    mode.add_argument("--allow-increase", dest="mode", action="store_const", const="allow-increase",
                      help="Also raise or add entries for current violations (requires --reason).")
    mode.add_argument("--migrate", dest="mode", action="store_const", const="migrate",
                      help="Store later changes as one file each under kepos.ratchets/ so branches merge cleanly.")
    ratchet.add_argument("--reason", default=None, help="Audited justification recorded for --allow-increase.")
    ratchet.add_argument("--dry-run", action="store_true", help="Show the planned changes without writing.")

    _add_retro(commands)

    store = commands.add_parser("store", help="Print the local state store path (<git-common-dir>/kepos).")
    store.add_argument("--create", action="store_true", help="Create the store directory if missing.")
    store.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    add_backlog_parser(commands)
    return parser


def _scope(args: argparse.Namespace) -> tuple[Path, Path | None]:
    root: Path | None = None
    if args.root is not None:
        root = args.root.resolve()
        if not root.is_dir():
            raise KeposError(f"--root is not a directory: {args.root}")
    config = None if args.config is None else resolve_config_path(args.config)
    if root is not None:
        return root, config
    if config is not None:
        return config.parent, config
    return discover_root(Path.cwd()), None


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def _describe_change(change: dict[str, Any]) -> str:
    where = f"{change['category']} {change['key']}"
    if change["category"] == "split_names":
        return f"{change['action']} {where}"
    return f"{change['action']} {where} {change['metric']}: {change['old']} -> {change['new']}"


def cmd_gate(args: argparse.Namespace) -> int:
    root, config = _scope(args)
    report = run_gate(root, config)
    if args.json:
        _emit(report_json(report))
        return report.exit_code
    for item in report.violations:
        print(f"VIOLATION {describe(item)}")
    if report.config.ledger is not None:
        for change in report.tightenable:
            print(f"TIGHTENABLE {_describe_change(change)}")
    for note in report.scan.notes:
        print(f"note: {note}")
    status = "OK" if report.ok else "FAILED"
    print(
        f"kepos gate: {status}: {len(report.violations)} violation(s), {len(report.baselined)} baselined, "
        f"{len(report.tightenable)} tightenable; {report.scan.files_scanned} source file(s) scanned in {root}"
    )
    if report.tightenable:
        print("hint: run `kepos ratchet --tighten` to lock in the shrinkage")
    return report.exit_code


def cmd_ratchet(args: argparse.Namespace) -> int:
    if args.reason is not None and args.mode != "allow-increase":
        raise KeposError("--reason is only valid with --allow-increase")
    root, config = _scope(args)
    result = run_ratchet(root, args.mode, reason=args.reason, config_path=config, dry_run=args.dry_run)
    payload = ratchet_json(result)
    if args.json:
        _emit(payload)
        return payload["exit_code"]
    for change in result.changes:
        print(_describe_change(change))
    for item in result.remaining:
        print(f"VIOLATION {describe(item)}")
    action = "would write" if result.dry_run else ("wrote" if result.written else "unchanged")
    print(f"kepos ratchet --{result.mode}: {len(result.changes)} change(s); {action} {result.record or result.path}")
    if result.remaining:
        print('hint: shrink the offenders, or run `kepos ratchet --allow-increase --reason "..."`')
    return payload["exit_code"]


def _print_proposed_rules(proposed: list[ProposedRule]) -> None:
    if not proposed:
        return
    print(f"\nProposed rules ({len(proposed)}) — review and paste into kepos.toml:")
    for rule in proposed:
        ev = ", ".join(pointer(item) for item in rule.evidence[:3])
        if ev:
            print(f"# evidence: {ev}")
        print(format_proposed_toml(rule))
        print()


def _print_llm_dry_run(dry_run: dict[str, Any]) -> None:
    batches = dry_run.get("batches", [])
    total = len(batches)
    for batch in batches:
        print(f"=== LLM dry-run batch {batch['index']}/{total} "
              f"({batch['bytes']} bytes, {len(batch['evidence'])} evidence item(s)) ===")
        print(batch["prompt"])


def cmd_retro(args: argparse.Namespace) -> int:
    if args.limit < 0:
        raise KeposError("--limit must not be negative")
    root, config = _scope(args)
    options = RetroOptions(
        root=root, config_path=config, state_dir=args.state_dir, full=args.full, since=args.since,
        gate_logs=args.gate_logs, transcript_dirs=args.transcript_dirs,
        use_transcripts=not args.no_transcripts, max_commits=args.max_commits, min_count=args.min_count,
        backlog=args.backlog, llm=args.llm, rules_only=args.rules_only, llm_dry_run=args.llm_dry_run,
        llm_config=args.llm_config, llm_backend=args.llm_backend, llm_model=args.llm_model,
        llm_effort=args.llm_effort,
    )
    report = run_retro(options)
    if args.json:
        _emit(retro_json(report))
        return 0
    for line in table(report.findings, args.limit):
        print(line)
    _print_proposed_rules(report.proposed_rules)
    if report.llm_dry_run is not None:
        _print_llm_dry_run(report.llm_dry_run)
    for note in report.notes:
        print(f"note: {note}")
    print(f"kepos retro ({report.mode}): processed {describe_processed(report)}; "
          f"{len(report.findings)} recurring finding(s) with count >= {args.min_count}")
    if report.backlog:
        print("backlog: {sightings} new sighting(s) ({created} new and {recurred} recurring smell(s)) "
              "into {database}".format(**report.backlog))
    if report.mode == "since":
        print("watermarks unchanged (--since is a read-only look-back)")
    elif report.llm_dry_run is not None:
        print("watermarks unchanged (--llm-dry-run)")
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


ERROR_FORMATS = {"gate": GATE_FORMAT, "ratchet": RATCHET_FORMAT, "retro": RETRO_FORMAT, "store": STORE_FORMAT,
                 "backlog": BACKLOG_FORMAT}
COMMANDS = {"gate": cmd_gate, "ratchet": cmd_ratchet, "retro": cmd_retro, "store": cmd_store, "backlog": cmd_backlog}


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
