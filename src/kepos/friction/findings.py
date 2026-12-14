"""Render ledger clusters as ``kepos-retro-v1`` findings and a terminal table."""

from __future__ import annotations

from typing import Any

from kepos.friction.ledger import LLM_RULE_SOURCE, Ledger, score
from kepos.friction.redact import safe_text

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


def _rule_title(key: str, cluster: dict[str, Any]) -> str:
    description = cluster.get("meta", {}).get("description")
    count = cluster["count"]
    if isinstance(description, str) and description:
        return f"{key}: {safe_text(description, 120)} ({count} hit(s))"
    return f"{key}: {count} rule hit(s)"


def finding(ident: str, cluster: dict[str, Any], new: int, file_stats: dict[str, list[int]]) -> dict[str, Any]:
    key = safe_text(cluster["key"], 300)
    if cluster["source"] == LLM_RULE_SOURCE:
        title = _rule_title(key, cluster)
    else:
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
    item: dict[str, Any] = {
        "id": ident, "source": cluster["source"], "kind": cluster["kind"], "key": key, "title": title,
        "count": cluster["count"], "new": new, "score": score(cluster),
        "first_seen": cluster["first_seen"], "last_seen": cluster["last_seen"],
        "metrics": metrics, "evidence": evidence,
    }
    if cluster["source"] == LLM_RULE_SOURCE:
        meta = cluster.get("meta", {})
        item["origin"] = meta.get("origin", "manual")
    return item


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
