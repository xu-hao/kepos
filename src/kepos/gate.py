"""Evaluate measurements against configured ceilings and the tracked ratchet baseline."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kepos import __version__
from kepos.config import Config, load_config
from kepos.models import EXIT_OK, EXIT_VIOLATION, GATE_FORMAT, Baseline, BaselineKey, Measurement, Scan, rule_id
from kepos.measure import scan_tree

UNITS = {"lines": "lines", "bytes": "bytes", "branches": "branches", "symbols": "symbols"}


@dataclass
class Report:
    """Outcome of ``kepos gate`` for one workspace."""

    root: Path
    config: Config
    scan: Scan
    violations: list[dict[str, Any]] = field(default_factory=list)
    baselined: list[dict[str, Any]] = field(default_factory=list)
    tightenable: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations and not (self.config.ledger is not None and self.tightenable)

    @property
    def exit_code(self) -> int:
        return EXIT_OK if self.ok else EXIT_VIOLATION


def finding(measurement: Measurement, ceiling: int, baseline: int | None) -> dict[str, Any]:
    limit = ceiling if baseline is None else max(ceiling, baseline)
    return {
        "rule": rule_id(measurement.category, measurement.metric, measurement.key),
        "category": measurement.category,
        "path": measurement.path,
        "symbol": measurement.symbol,
        "line": measurement.line,
        "metric": measurement.metric,
        "value": measurement.value,
        "ceiling": ceiling,
        "baseline": baseline,
        "limit": limit,
    }


def split_finding(path: str) -> dict[str, Any]:
    return {"rule": "split-name", "category": "split_names", "path": path, "symbol": None, "line": None,
            "metric": "name", "value": None, "ceiling": None, "baseline": None, "limit": None}


def tighten_entry(key: BaselineKey, old: int, new: int | None) -> dict[str, Any]:
    category, item, metric = key
    return {"category": category, "key": item, "metric": metric, "old": old, "new": new,
            "action": "remove" if new is None else "tighten"}


def classify(config: Config, measurements: list[Measurement], baseline: Baseline) -> tuple[list, list]:
    """Return ``(violations, baselined)`` findings for numeric measurements."""

    violations: list[dict[str, Any]] = []
    baselined: list[dict[str, Any]] = []
    for measurement in measurements:
        ceiling = config.ceiling(measurement.category, measurement.metric, measurement.key)
        if ceiling is None or measurement.value <= ceiling:
            continue
        recorded = baseline.entries.get(measurement.baseline_key)
        item = finding(measurement, ceiling, recorded)
        (violations if measurement.value > item["limit"] else baselined).append(item)
    return violations, baselined


def tighten_plan(config: Config, scan: Scan, baseline: Baseline) -> list[dict[str, Any]]:
    """Return the baseline entries that can shrink or be removed for the current tree."""

    current = {m.baseline_key: m.value for m in scan.measurements}
    plan: list[dict[str, Any]] = []
    for key, old in sorted(baseline.entries.items()):
        category, item, metric = key
        ceiling = config.ceiling(category, metric, item)
        value = current.get(key, 0 if category == "suppressions" else None)
        if ceiling is None or value is None or value <= ceiling:
            plan.append(tighten_entry(key, old, None))
        elif value < old:
            plan.append(tighten_entry(key, old, value))
    for path in sorted(baseline.split_names - scan.split_names):
        plan.append({"category": "split_names", "key": path, "metric": "name", "old": True, "new": None,
                     "action": "remove"})
    return plan


def evaluate(root: Path, config: Config, scan: Scan) -> Report:
    report = Report(root=root, config=config, scan=scan)
    report.violations, report.baselined = classify(config, scan.measurements, config.baseline)
    for path in sorted(scan.split_names):
        target = report.baselined if path in config.baseline.split_names else report.violations
        target.append(split_finding(path))
    report.tightenable = tighten_plan(config, scan, config.baseline)
    return report


def run_gate(root: Path, config_path: Path | None = None) -> Report:
    config = load_config(root, config_path)
    return evaluate(root, config, scan_tree(root, config))


def describe(item: dict[str, Any]) -> str:
    """Human-readable one-line description of a finding."""

    where = item["path"] + (f"::{item['symbol']}" if item["symbol"] else "")
    if item["line"] and item["category"] in ("functions", "symbols") and item["symbol"]:
        where += f" (line {item['line']})"
    if item["rule"] == "split-name":
        return f"{item['rule']} {where}: shallow split name; merge it or extract a cohesive module"
    unit = UNITS.get(item["metric"], f"{item['metric']} suppression(s)")
    detail = f"{item['value']} {unit} > limit {item['limit']}"
    if item["baseline"] is not None:
        detail += f" (ceiling {item['ceiling']}, ratchet {item['baseline']})"
    return f"{item['rule']} {where}: {detail}"


def report_json(report: Report) -> dict[str, Any]:
    config = report.config
    return {
        "format": GATE_FORMAT,
        "version": __version__,
        "root": str(report.root),
        "config": None if config.source is None else str(config.source),
        "ok": report.ok,
        "exit_code": report.exit_code,
        "summary": {
            "files_scanned": report.scan.files_scanned,
            "context_files": len(report.scan.context_files),
            "violations": len(report.violations),
            "baselined": len(report.baselined),
            "tightenable": len(report.tightenable),
        },
        "violations": report.violations,
        "baselined": report.baselined,
        "tightenable": report.tightenable,
        "notes": report.scan.notes,
    }
