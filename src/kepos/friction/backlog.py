"""``kepos retro --backlog``: record recurring findings in the worktree-shared ``kepos backlog``.

The backlog counts every sighting it is given, so each mined occurrence is sent exactly
once. The ids already sent are tracked by identity, which keeps them valid when
``--full`` rebuilds the counts. A resolved smell therefore reopens only when it
actually happens again.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import sqlite3
from typing import Any

from kepos.backlog import Evidence, SmellBacklog
from kepos.friction.ledger import MAX_SEEN, Ledger, digest, fingerprint
from kepos.friction.redact import safe_text
from kepos.models import KeposError

# Count-free wording: the backlog keeps a smell's first summary and tracks the count itself.
SUMMARIES = {
    "fix-hotspot": "recurring fix and revert commits in {key}",
    "fixup-burst": "follow-up fixes land within a day of changes to {key}",
    "co-change": "distant modules keep changing together: {key}",
    "suppression-added": "commits keep adding inline {key} suppressions",
    "gate-failure": "recurring gate failure: {key}",
    "gate-flaky": "flaky check: {key}",
    "gate-slow": "slow check: {key}",
    "gate-retry": "gate retry churn: {key}",
    "command-failure": "agent sessions repeatedly fail running {key}",
    "command-retry": "agent sessions re-run a failing command unchanged: {key}",
    "edit-retry": "agent edits repeatedly fail in {key}",
    "tool-error": "repeated agent tool error: {key}",
    "tool-error-loop": "agent tool-failure loops, mostly {key}",
    "user-correction": "users keep correcting agents: {key}",
}


def _location(pointer: dict[str, Any]) -> Evidence | None:
    """Map an evidence pointer to the backlog's ``path[:line]``; a bare commit has no location."""

    if "commit" in pointer:
        return Evidence(pointer["path"]) if pointer.get("path") else None
    path = pointer.get("log") or pointer.get("transcript")
    return Evidence(path, pointer.get("line")) if path else None


def _summary(item: dict[str, Any], cluster: dict[str, Any]) -> str:
    if item["kind"].startswith("rule:"):
        description = cluster.get("meta", {}).get("description")
        if isinstance(description, str) and description:
            return safe_text(f"rule {item['key']}: {description}", 480)
        return safe_text(f"learned rule hit: {item['key']}", 480)
    return SUMMARIES.get(item["kind"], "recurring friction: {key}").format(key=item["key"])


def _record(backlog: SmellBacklog, item: dict[str, Any], cluster: dict[str, Any], sightings: int) -> bool:
    """Add one finding's new sightings and return whether the smell is new to the backlog."""

    summary = _summary(item, cluster)
    locations = [where for where in map(_location, item["evidence"]) if where is not None]
    return backlog.add(item["kind"], summary, locations, key=item["key"], sightings=sightings).created


def _pending_proposed(proposed_rules: Sequence[Any], sent: dict[str, list[str]]) -> list[tuple[Any, str, str]]:
    pending: list[tuple[Any, str, str]] = []
    for prop in proposed_rules:
        track_id = fingerprint("llm-candidate", "candidate-rule", prop.id)
        occ_source = "\x1f".join(sorted(prop.occurrence_keys)) if prop.occurrence_keys else prop.description
        occ_id = digest(f"candidate-rule\x1f{prop.id}\x1f{occ_source}")
        if occ_id not in set(sent.get(track_id, ())):
            pending.append((prop, track_id, occ_id))
    return pending


def backlog_findings(database: Path, findings: list[dict[str, Any]], ledger: Ledger,
                     sent: dict[str, list[str]], threshold: int,
                     proposed_rules: Sequence[Any] = ()) -> dict[str, Any]:
    """Send the occurrences of ``findings`` and ``proposed_rules`` not sent before to the backlog."""

    totals: dict[str, Any] = {"database": str(database), "created": 0, "recurred": 0, "sightings": 0}
    pending = []
    for item in findings:
        already = set(sent.get(item["id"], ()))
        fresh = [ident for ident in ledger.clusters[item["id"]]["seen"] if ident not in already]
        if fresh:
            pending.append((item, fresh))
    pending_props = _pending_proposed(proposed_rules, sent)
    if not pending and not pending_props:
        return totals
    try:
        with SmellBacklog(database, threshold, create=True) as backlog:
            for item, fresh in pending:
                created = _record(backlog, item, ledger.clusters[item["id"]], len(fresh))
                sent[item["id"]] = [*sent.get(item["id"], []), *fresh][-MAX_SEEN:]
                totals["created" if created else "recurred"] += 1
                totals["sightings"] += len(fresh)
            for prop, track_id, occ_id in pending_props:
                summary = safe_text(f"candidate rule {prop.id}: {prop.description}", 480)
                locations = [where for where in map(_location, prop.evidence) if where is not None]
                created = backlog.add("candidate-rule", summary, locations, key=prop.id, sightings=1).created
                sent[track_id] = [*sent.get(track_id, []), occ_id][-MAX_SEEN:]
                totals["created" if created else "recurred"] += 1
                totals["sightings"] += 1
    except (sqlite3.Error, OSError) as exc:
        raise KeposError(f"{database}: cannot record findings in backlog: {exc}") from exc
    return totals
