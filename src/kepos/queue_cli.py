"""``kepos queue``: argument parsing and rendering for the worktree-shared smell queue."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable

from kepos import __version__
from kepos.config import discover_root, load_config
from kepos.models import QUEUE_FORMAT, KeposError
from kepos.queue import (
    CLOSED_STATUSES, OPEN_STATUSES, QUEUE_FILENAME, STATUSES, AddResult, Smell, SmellQueue, relative_evidence,
)
from kepos.store import resolve_kepos_store, resolve_worktree_root

EVIDENCE_SHOWN = 5


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer: {text!r}")
    return value


def _days(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if not value >= 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative number of days: {text!r}")
    return value


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state-dir", type=Path, default=None,
                        help=f"Directory holding {QUEUE_FILENAME} (default: <git-common-dir>/kepos).")
    common.add_argument("--promote-threshold", type=_positive_int, default=None, metavar="N",
                        help="Sightings before a buffered smell becomes ready (default: [queue].promote_threshold).")
    common.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    return common


def add_queue_parser(commands: Any) -> None:
    """Register ``kepos queue`` and its subcommands on the top-level subparsers."""

    common = _common()
    queue = commands.add_parser("queue", help="Buffer out-of-scope smells in a queue shared by every worktree.")
    actions = queue.add_subparsers(dest="queue_command", metavar="{add,list,promote,resolve,gc}", required=True)

    add = actions.add_parser("add", parents=[common], help="Record one sighting of a smell (deduplicated).")
    add.add_argument("summary", help="One-line description of the smell pattern.")
    add.add_argument("--kind", default="smell", help="Kebab-case category, e.g. duplicate-helper (default: smell).")
    add.add_argument("--key", default=None, help="Stable pattern name to deduplicate differently worded summaries.")
    add.add_argument("--at", dest="evidence", action="append", default=[], metavar="PATH[:LINE]",
                     help="Concrete evidence location (repeatable); stored relative to the worktree root.")

    listing = actions.add_parser("list", parents=[common], help="Show queued smells, most actionable first.")
    listing.add_argument("--status", action="append", choices=STATUSES, default=None,
                         help="Only these statuses (repeatable; default: buffered, ready, promoted).")
    listing.add_argument("--all", action="store_true", help="Include resolved and dismissed smells.")
    listing.add_argument("--kind", default=None, help="Only this kind.")
    listing.add_argument("--limit", type=_positive_int, default=None, help="Show at most N smells.")

    promote = actions.add_parser("promote", parents=[common], help="Mark ready smells as promoted (tracked).")
    promote.add_argument("smells", nargs="+", metavar="SMELL", help="Smell id or fingerprint prefix.")
    promote.add_argument("--ref", default=None, help="Where it was elevated, e.g. an issue like '#12'.")
    promote.add_argument("--note", default=None, help="Free-form note.")
    promote.add_argument("--force", action="store_true", help="Also promote smells that are still buffered.")

    resolve = actions.add_parser("resolve", parents=[common], help="Close smells as resolved (or dismissed).")
    resolve.add_argument("smells", nargs="+", metavar="SMELL", help="Smell id or fingerprint prefix.")
    resolve.add_argument("--dismiss", action="store_true", help="Close as dismissed (not worth fixing).")
    resolve.add_argument("--ref", default=None, help="The change that resolved it, e.g. '#14'.")
    resolve.add_argument("--note", default=None, help="Free-form note.")

    gc = actions.add_parser("gc", parents=[common], help="Forget old closed smells and stale buffered sightings.")
    gc.add_argument("--closed-days", type=_days, default=30.0,
                    help="Delete resolved/dismissed smells closed at least this many days ago (default: 30).")
    gc.add_argument("--stale-days", type=_days, default=90.0,
                    help="Delete buffered smells last seen at least this many days ago (default: 90).")
    gc.add_argument("--dry-run", action="store_true", help="Show what would be deleted without deleting.")


def _threshold(args: argparse.Namespace) -> int:
    if args.promote_threshold is not None:
        return args.promote_threshold
    return load_config(discover_root(Path.cwd())).get("queue", "promote_threshold")


def _database(args: argparse.Namespace, create: bool) -> Path:
    if args.state_dir is not None:
        return args.state_dir.expanduser().resolve() / QUEUE_FILENAME
    return resolve_kepos_store(Path.cwd(), create=create) / QUEUE_FILENAME


def _payload(args: argparse.Namespace, queue: SmellQueue, **fields: Any) -> dict[str, Any]:
    return {"format": QUEUE_FORMAT, "version": __version__, "action": args.queue_command, "ok": True,
            "exit_code": 0, "database": str(queue.path), "promote_threshold": queue.promote_threshold, **fields}


def _line(smell: Smell, threshold: int) -> str:
    seen = f"{smell.count}/{threshold}" if smell.status == "buffered" else f"{smell.count}x"
    extra = f" -> {smell.ref}" if smell.ref else ""
    return f"#{smell.id} {smell.status:<9} {seen:>4} [{smell.kind}] {smell.summary}{extra} ({smell.fingerprint[:8]})"


def _evidence_lines(smell: Smell) -> list[str]:
    shown = [f"    {item.path}" + (f":{item.line}" if item.line else "") for item in smell.evidence[:EVIDENCE_SHOWN]]
    hidden = len(smell.evidence) - EVIDENCE_SHOWN
    return shown + ([f"    ... {hidden} more location(s)"] if hidden > 0 else [])


def _add(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    threshold = _threshold(args)
    cwd = Path.cwd()
    root = resolve_worktree_root(cwd) if args.evidence else None
    evidence = [relative_evidence(raw, cwd, root) for raw in args.evidence]
    with SmellQueue(_database(args, create=True), threshold, create=True) as queue:
        result: AddResult = queue.add(args.kind, args.summary, evidence, key=args.key)
        payload = _payload(args, queue, created=result.created, previous_status=result.previous_status,
                           new_evidence=result.new_evidence, item=result.smell.to_json())
    smell = result.smell
    lines = [f"kepos queue: {'recorded' if result.created else 'recurred'} {_line(smell, threshold)}"]
    if smell.status == "ready" and result.previous_status != "ready":
        lines.append(f"hint: recurring smell; elevate it with the harden skill, then "
                     f"`kepos queue promote {smell.id} --ref '#N'`")
    return payload, lines


def _list(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    statuses = STATUSES if args.all else tuple(args.status or OPEN_STATUSES)
    with SmellQueue(_database(args, create=False), _threshold(args)) as queue:
        smells = queue.select(statuses, kind=args.kind, limit=args.limit)
        counts = queue.counts()
        payload = _payload(args, queue, counts=counts, items=[smell.to_json() for smell in smells])
    lines: list[str] = []
    for smell in smells:
        lines.append(_line(smell, queue.promote_threshold))
        lines.extend(_evidence_lines(smell))
    summary = ", ".join(f"{counts[status]} {status}" for status in STATUSES)
    lines.append(f"kepos queue: {summary} (threshold {queue.promote_threshold}) in {queue.path}")
    return payload, lines


def _transition(args: argparse.Namespace, target: str, force: bool = False) -> tuple[dict[str, Any], list[str]]:
    with SmellQueue(_database(args, create=False), _threshold(args)) as queue:
        smells = queue.transition(args.smells, target, ref=args.ref, note=args.note, force=force)
        payload = _payload(args, queue, items=[smell.to_json() for smell in smells])
    return payload, [f"kepos queue: {_line(smell, queue.promote_threshold)}" for smell in smells]


def _promote(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    return _transition(args, "promoted", force=args.force)


def _resolve(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    return _transition(args, CLOSED_STATUSES[1] if args.dismiss else CLOSED_STATUSES[0])


def _gc(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    with SmellQueue(_database(args, create=False), _threshold(args)) as queue:
        doomed = queue.gc(closed_days=args.closed_days, stale_days=args.stale_days, dry_run=args.dry_run)
        remaining = sum(queue.counts().values())
        removed = [{**smell.to_json(), "reason": reason} for smell, reason in doomed]
        payload = _payload(args, queue, dry_run=args.dry_run, removed=removed, remaining=remaining)
    verb = "would remove" if args.dry_run else "removed"
    lines = [f"{verb} ({reason}) {_line(smell, queue.promote_threshold)}" for smell, reason in doomed]
    lines.append(f"kepos queue gc: {verb} {len(doomed)} smell(s); {remaining} remain in {queue.path}")
    return payload, lines


ACTIONS: dict[str, Callable[[argparse.Namespace], tuple[dict[str, Any], list[str]]]] = {
    "add": _add, "list": _list, "promote": _promote, "resolve": _resolve, "gc": _gc,
}


def cmd_queue(args: argparse.Namespace) -> int:
    try:
        payload, lines = ACTIONS[args.queue_command](args)
    except sqlite3.Error as exc:
        raise KeposError(f"queue database error: {exc}") from exc
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print("\n".join(lines))
    return 0
