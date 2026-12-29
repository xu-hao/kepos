"""``kepos ratchet``: record, tighten, or explicitly raise the tracked legacy baseline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from typing import Any

from kepos import __version__
from kepos.gate import Report, classify, run_gate, split_finding
from kepos.config import KEPOS_TOML, SCHEMA, Config
from kepos.models import CATEGORIES, CATEGORY_METRICS, RATCHET_FORMAT, Baseline, KeposError
from kepos.records import RECORDS_LAYOUT, Change, Ledger, write_record
from kepos.tomlwrite import insert_first_key, toml_key, toml_value, write_tables, write_verified

MODES = ("init", "tighten", "allow-increase", "migrate")
LAYOUT_LINE = f"layout = {toml_value(RECORDS_LAYOUT)}"
MANAGED_COMMENT = (
    "# Managed by `kepos ratchet`: legacy ceilings only shrink (`kepos ratchet --tighten`);\n"
    '# raising one requires `kepos ratchet --allow-increase --reason "..."`.\n'
)


@dataclass
class RatchetResult:
    mode: str
    report: Report
    baseline: Baseline
    changes: list[dict[str, Any]] = field(default_factory=list)
    remaining: list[dict[str, Any]] = field(default_factory=list)
    path: Path | None = None
    written: bool = False
    dry_run: bool = False
    record: Path | None = None


def _apply_tighten(report: Report, baseline: Baseline) -> tuple[Baseline, list[dict[str, Any]]]:
    entries = dict(baseline.entries)
    split = set(baseline.split_names)
    for change in report.tightenable:
        if change["category"] == "split_names":
            split.discard(change["key"])
            continue
        key = (change["category"], change["key"], change["metric"])
        if change["new"] is None:
            entries.pop(key, None)
        else:
            entries[key] = change["new"]
    return Baseline(entries, frozenset(split), list(baseline.increases)), list(report.tightenable)


def _record_violations(report: Report, baseline: Baseline, reason: str | None) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    split = set(baseline.split_names)
    for item in report.violations:
        if item["category"] == "split_names":
            split.add(item["path"])
            change = {"category": "split_names", "key": item["path"], "metric": "name", "old": None, "new": True}
        else:
            key_name = item["path"] + (f"::{item['symbol']}" if item["symbol"] else "")
            key = (item["category"], key_name, item["metric"])
            change = {"category": item["category"], "key": key_name, "metric": item["metric"],
                      "old": item["baseline"], "new": item["value"]}
            baseline.entries[key] = item["value"]
        change["action"] = "add" if change["old"] is None else "increase"
        changes.append(change)
        if reason is not None:
            audit = {k: change[k] for k in ("category", "key", "metric")}
            if item["value"] is not None:
                audit.update(old=item["limit"], new=item["value"])
            baseline.increases.append({**audit, "reason": reason})
    baseline.split_names = frozenset(split)
    return changes


def plan_ratchet(report: Report, mode: str, reason: str | None) -> tuple[Baseline, list[dict[str, Any]]]:
    """Compute the new baseline and the list of changes for one ratchet mode."""

    if mode == "init":
        if not report.config.baseline.is_empty():
            raise KeposError(
                "a ratchet baseline already exists; use `kepos ratchet --tighten` or "
                '`kepos ratchet --allow-increase --reason "..."`'
            )
        baseline = Baseline(increases=list(report.config.baseline.increases))
        return baseline, _record_violations(report, baseline, None)
    baseline, changes = _apply_tighten(report, report.config.baseline)
    if mode == "allow-increase":
        changes += _record_violations(report, baseline, reason)
    return baseline, changes


def baseline_tables(baseline: Baseline, *, records: bool = False) -> dict[str, Any]:
    """Return the baseline as the nested dict it parses to from TOML."""

    tables: dict[str, Any] = {"layout": RECORDS_LAYOUT} if records else {}
    if baseline.split_names:
        tables["split_names"] = sorted(baseline.split_names)
    if baseline.increases:
        tables["increases"] = [dict(item) for item in baseline.increases]
    for category in CATEGORIES:
        rows: dict[str, dict[str, int]] = {}
        order = CATEGORY_METRICS[category]
        for (entry_category, key, metric), value in sorted(baseline.entries.items()):
            if entry_category == category:
                rows.setdefault(key, {})[metric] = value
        if rows:
            tables[category] = {k: dict(sorted(v.items(), key=lambda kv: order.index(kv[0]))) for k, v in rows.items()}
    return tables


def render_baseline(prefix: tuple[str, ...], tables: dict[str, Any]) -> str:
    head = ".".join(toml_key(part) for part in prefix)
    lines = [f"[{head}]", *([LAYOUT_LINE] if "layout" in tables else []), MANAGED_COMMENT.rstrip("\n")]
    if "split_names" in tables:
        lines.append(f"split_names = {toml_value(tables['split_names'])}")
    if "increases" in tables:
        lines.append("increases = [")
        lines.extend(f"  {toml_value(item)}," for item in tables["increases"])
        lines.append("]")
    for category in CATEGORIES:
        if category in tables:
            lines.extend(["", f"[{head}.{category}]"])
            lines.extend(f"{toml_key(k)} = {toml_value(v)}" for k, v in tables[category].items())
    return "\n".join(lines) + "\n"


def default_template() -> str:
    """Render a fresh ``kepos.toml`` holding the default policy."""

    lines = [
        "# kepos policy: always-loaded context budgets, structural ceilings, and escape-hatch ratchets.",
        "# `kepos gate` reads this file directly from the workspace tree; it never needs `.git`.",
    ]
    for section, keys in SCHEMA.items():
        lines.extend(["", f"[{section}]"])
        lines.extend(f"{key} = {toml_value(list(default) if isinstance(default, tuple) else default)}"
                     for key, (kind, default) in keys.items() if kind != "retro_rules")
    return "\n".join(lines) + "\n"


def _remaining(report: Report, baseline: Baseline) -> list[dict[str, Any]]:
    violations, _ = classify(report.config, report.scan.measurements, baseline)
    violations += [split_finding(p) for p in sorted(report.scan.split_names - baseline.split_names)]
    return violations


def _target(root: Path, config: Config) -> tuple[Path, tuple[str, ...], str]:
    if config.source is not None:
        return config.source, config.ratchets_prefix, config.source.read_text(encoding="utf-8")
    return root / KEPOS_TOML, ("ratchets",), default_template()


def _content(root: Path, path: str) -> bytes:
    try:
        return (root / path).read_bytes()
    except OSError:
        return b""


def plan_changes(report: Report, ledger: Ledger, *, raising: bool) -> list[Change]:
    """Express the current tree as signed changes to the derived overrides."""

    current = {m.baseline_key: m.value for m in report.scan.measurements}
    planned: list[Change] = []

    def target_ceiling(target: tuple[str, str, str]) -> int:
        if target[0] == "split_names":
            return 0
        return report.config.ceiling(target[0], target[2], target[1]) or 0

    def plan(target: tuple[str, str, str], action: str, epoch: int, old: int, new: int,
             ceiling: int | None = None) -> None:
        edit = ledger.edit_id(target, _content(report.root, target[1].partition("::")[0]))
        cap = target_ceiling(target)
        for stale_epoch, value_e, anchor in ledger.stale_epochs(target, epoch)[1]:
            planned.append(Change(*target, "remove", stale_epoch, value_e, anchor, edit, max(cap, anchor)))
        planned.append(Change(*target, action, epoch, old, new, edit, ceiling))

    for item in report.tightenable:
        target = (item["category"], item["key"], item["metric"])
        state = ledger.override(target)
        assert state.value is not None  # only live overrides are tightenable
        ceiling = target_ceiling(target)
        if item["new"] is not None:
            lowered = ceiling if item["new"] <= state.closed_at else None
            plan(target, "tighten", state.epoch, state.value, item["new"], lowered)
            continue
        # Record the measured size, not the ceiling, so concurrent growth still adds up exactly.
        new = min(current.get(target, 0), state.value)
        plan(target, "remove", state.epoch, state.value, new, max(ceiling, new))
    for item in report.violations if raising else ():
        key = item["path"] + (f"::{item['symbol']}" if item["symbol"] else "")
        target = (item["category"], key, item["metric"])
        state = ledger.override(target)
        ceiling, value = (0, 1) if item["value"] is None else (item["ceiling"], item["value"])
        if state.value is not None and state.value > ceiling:
            plan(target, "increase", state.epoch, state.value, value)
        else:
            next_epoch = state.epoch + 1
            carry, _ = ledger.stale_epochs(target, next_epoch)
            plan(target, "add", next_epoch, ceiling - carry, value - carry)
    return planned


def _record(result: RatchetResult, ledger: Ledger, reason: str | None) -> RatchetResult:
    """Store the planned changes as one new record file and leave the policy file untouched."""

    changes = plan_changes(result.report, ledger, raising=result.mode == "allow-increase")
    result.baseline = ledger.extended(changes).baseline()
    result.remaining = _remaining(result.report, result.baseline)
    if changes:
        result.record = write_record(ledger.directory, changes, reason, dry_run=result.dry_run)
        result.written = not result.dry_run
    return result


def _migrate(result: RatchetResult, path: Path, prefix: tuple[str, ...], original: str) -> RatchetResult:
    """Enable the records layout and tighten any slack so the frozen base starts tight."""

    ledger = result.report.config.ledger
    if ledger is not None:
        return _record(result, ledger, None)
    if not result.dry_run:
        if result.changes:
            tables = baseline_tables(result.baseline, records=True)
            write_tables(path, original, prefix, render_baseline(prefix, tables), tables)
        else:
            expected = {"layout": RECORDS_LAYOUT, **_inline_tables(original, prefix)}
            write_verified(path, original, prefix, insert_first_key(original, prefix, LAYOUT_LINE), expected)
        result.written = True
    return result


def _inline_tables(text: str, prefix: tuple[str, ...]) -> dict[str, Any]:
    node = tomllib.loads(text)
    for part in prefix:
        node = node.get(part, {})
    return node


def run_ratchet(root: Path, mode: str, *, reason: str | None = None, config_path: Path | None = None,
                dry_run: bool = False) -> RatchetResult:
    if mode not in MODES:
        raise KeposError(f"unknown ratchet mode {mode!r}")
    if mode == "allow-increase" and not (reason and reason.strip()):
        raise KeposError('--allow-increase requires a non-empty --reason "..."')
    report = run_gate(root, config_path)
    reason = reason.strip() if reason else None
    ledger = report.config.ledger
    path, prefix, original = _target(root, report.config)
    if mode == "migrate":
        baseline, changes = _apply_tighten(report, report.config.baseline)
        migrated = RatchetResult(mode, report, baseline, changes, _remaining(report, baseline), path, dry_run=dry_run)
        return _migrate(migrated, path, prefix, original)
    if mode == "init" and ledger is not None and ledger.history:
        raise KeposError(f"{ledger.directory.name}/ already holds ratchet records; use `kepos ratchet --tighten` or "
                         '`kepos ratchet --allow-increase --reason "..."`')
    baseline, changes = plan_ratchet(report, mode, reason)
    result = RatchetResult(mode, report, baseline, changes, _remaining(report, baseline), path, dry_run=dry_run)
    if ledger is not None and mode != "init":
        return _record(result, ledger, reason)
    if dry_run or not (changes or mode == "init" and report.config.source is None):
        return result
    tables = baseline_tables(baseline, records=ledger is not None)
    write_tables(path, original, prefix, render_baseline(prefix, tables), tables)
    result.written = True
    return result


def ratchet_json(result: RatchetResult) -> dict[str, Any]:
    return {
        "format": RATCHET_FORMAT,
        "version": __version__,
        "mode": result.mode,
        "root": str(result.report.root),
        "config": str(result.path) if result.path else None,
        "layout": "inline" if result.report.config.ledger is None and result.mode != "migrate" else RECORDS_LAYOUT,
        "record": str(result.record) if result.record else None,
        "dry_run": result.dry_run,
        "written": result.written,
        "ok": not result.remaining,
        "exit_code": 0 if not result.remaining else 1,
        "changes": result.changes,
        "remaining_violations": result.remaining,
    }
