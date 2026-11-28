"""Render ledger clusters as ``kepos-scan-v1`` findings, a terminal table, and queue records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kepos.friction.ledger import Ledger, score
from kepos.friction.redact import safe_text
from kepos.friction.state import locked
from kepos.models import SCAN_FORMAT, KeposError
from kepos.store import atomic_write

QUEUE_FILE = "findings.jsonl"
QUEUE_LOCK = "findings.lock"
TITLE_WIDTH = 78

TITLES = {
    "fix-hotspot": "{key}: {count} fix/revert commits",
    "fixup-burst": "{key}: {count} fixes within 24h of a previous change",
    "co-change": "{key}: {count} commits couple distant modules",
    "suppression-added": "{count} net inline {key} suppression(s) added by commits",
    "gate-failure": "{key} failed in {count} gate runs",
    "gate-flaky": "{key} was flaky in {count} gate runs",
    "gate-slow": "{key} was slow in {count} gate runs",
    "gate-retry": "{key} ({count} retries)",
    "command-failure": "`{key}` exited non-zero {count} times in agent sessions",
    "command-retry": "`{key}` was re-run unchanged after failing {count} times",
    "edit-retry": "edits to {key} failed {count} times",
    "tool-error": "{count} repeats of tool error {key}",
    "tool-error-loop": "{count} loops of consecutive tool failures, mostly {key}",
    "user-correction": "{count} user corrections of type {key}",
}


def finding(ident: str, cluster: dict[str, Any], new: int, file_stats: dict[str, list[int]]) -> dict[str, Any]:
    key = safe_text(cluster["key"], 300)
    title = TITLES.get(cluster["kind"], "{key}: {count} occurrences").format(key=key, count=cluster["count"])
    metrics = dict(cluster["metrics"])
    if cluster["kind"] == "fix-hotspot" and cluster["key"] in file_stats:
        touches = max(file_stats[cluster["key"]][0], cluster["count"])
        metrics.update(touches=touches, density=round(cluster["count"] / touches, 2))
        title += f" of {touches} touching it ({cluster['count'] * 100 // touches}%)"
    evidence = [
        {name: safe_text(v, 300) if isinstance(v, str) else v for name, v in item.items()}
        for item in cluster["evidence"]
    ]
    return {
        "id": ident, "source": cluster["source"], "kind": cluster["kind"], "key": key, "title": title,
        "count": cluster["count"], "new": new, "score": score(cluster),
        "first_seen": cluster["first_seen"], "last_seen": cluster["last_seen"],
        "metrics": metrics, "evidence": evidence,
    }


def build_findings(ledger: Ledger, min_count: int, file_stats: dict[str, list[int]]) -> list[dict[str, Any]]:
    return [finding(ident, cluster, ledger.new[ident], file_stats) for ident, cluster in ledger.ranked(min_count)]


def pointer(evidence: dict[str, Any]) -> str:
    """Compress the latest evidence into a table cell; ``--json`` keeps the full pointer."""

    if "commit" in evidence:
        return " ".join(filter(None, (evidence["commit"], evidence.get("path"))))
    if "log" in evidence:
        return f"{evidence['log']}:{evidence['line']}"
    return f"{evidence.get('host')}:{str(evidence.get('session'))[:8]}:{evidence.get('line')}"


def table(findings: list[dict[str, Any]], limit: int) -> list[str]:
    if not findings:
        return []
    lines = [f"{'COUNT':>5} {'NEW':>4}  {'KIND':<17} {'ID':<19}  FINDING"]
    for item in findings[:limit]:
        title = item["title"] if len(item["title"]) <= TITLE_WIDTH else item["title"][: TITLE_WIDTH - 1] + "…"
        lines.append(f"{item['count']:>5} {item['new']:>4}  {item['kind']:<17} {item['id']:<19}  {title}")
        if item["evidence"]:
            lines.append(f"{'':>51}↳ {pointer(item['evidence'][-1])}")
    if len(findings) > limit:
        lines.append(f"… {len(findings) - limit} more (use --limit or --json)")
    return lines


def _merge(old: dict[str, Any], record: dict[str, Any], window: bool) -> dict[str, Any]:
    """Refresh scan-owned fields, keeping the status and anything another tool added."""

    merged = {**old, **record, "status": old.get("status", record["status"])}
    if window:
        # A look-back window sees only part of the history, so it must never shrink a record.
        merged["count"] = max(old.get("count", 0), record["count"])
        merged["first_seen"] = min(filter(None, (old.get("first_seen"), record["first_seen"])), default=None)
        merged["last_seen"] = max(filter(None, (old.get("last_seen"), record["last_seen"])), default=None)
    return merged


def _parse(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) and isinstance(value.get("id"), str) else None


def enqueue(directory: Path, findings: list[dict[str, Any]], *, window: bool = False) -> dict[str, Any]:
    """Upsert findings by fingerprint into ``findings.jsonl``; unrelated lines are preserved."""

    path = directory / QUEUE_FILE
    records = {
        item["id"]: {"format": SCAN_FORMAT, "origin": "scan", "status": "open",
                     **{k: v for k, v in item.items() if k != "new"}}
        for item in findings
    }
    added, updated, output = len(records), 0, []
    with locked(directory, QUEUE_LOCK):
        try:
            existing = path.read_text(encoding="utf-8").split("\n") if path.exists() else []
            for line in filter(str.strip, existing):
                old = _parse(line)
                record = records.pop(old["id"], None) if old else None
                if record is None:
                    output.append(line)
                    continue
                merged = _merge(old, record, window)
                added, updated = added - 1, updated + (merged != old)
                output.append(json.dumps(merged, sort_keys=True))
            output += [json.dumps(record, sort_keys=True) for record in records.values()]
            atomic_write(path, "".join(f"{line}\n" for line in output))
        except (OSError, UnicodeDecodeError) as exc:
            raise KeposError(f"{path}: cannot update the findings queue: {exc}") from exc
    return {"path": str(path), "added": added, "updated": updated}
