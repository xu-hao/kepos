"""Cumulative friction clusters: stable fingerprints, once-only counting, and deterministic ranking."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
from typing import Any

# Objective repository telemetry (git, gate) outranks transcript-derived signals at equal counts.
KIND_WEIGHTS: dict[str, int] = {
    "gate-failure": 10,
    "gate-flaky": 10,
    "gate-retry": 7,
    "gate-slow": 5,
    "fix-hotspot": 9,
    "fixup-burst": 7,
    "suppression-added": 8,
    "co-change": 3,
    "tool-error-loop": 6,
    "user-correction": 6,
    "command-failure": 5,
    "command-retry": 5,
    "edit-retry": 4,
    "tool-error": 3,
}
SCORE_COUNT_CAP = 25
RULE_WEIGHT_SCORES: dict[str, int] = {"low": 4, "medium": 7, "high": 10}
LLM_RULE_SOURCE = "llm-rule"
MAX_EVIDENCE = 5
MAX_SEEN = 400
MAX_CLUSTERS = 20000


def digest(*parts: object, length: int = 16) -> str:
    joined = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8", errors="replace")).hexdigest()[:length]


def fingerprint(source: str, kind: str, key: str) -> str:
    """Return the stable identifier of a friction class."""

    return "kr-" + digest(source, kind, key)


@dataclass(frozen=True)
class Observation:
    """One occurrence of a friction class. ``occurrence`` identifies it for once-only counting."""

    source: str
    kind: str
    key: str
    occurrence: str
    evidence: dict[str, Any]
    at: str | None = None
    amount: int = 1
    tags: tuple[str, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Ledger:
    """JSON-serializable clusters plus the counts added during the current run."""

    clusters: dict[str, dict[str, Any]] = field(default_factory=dict)
    new: Counter[str] = field(default_factory=Counter)

    def add(self, observation: Observation) -> bool:
        """Count an observation unless the same occurrence was already counted."""

        ident = fingerprint(observation.source, observation.kind, observation.key)
        cluster = self.clusters.get(ident)
        if cluster is None:
            cluster = self.clusters[ident] = {
                "source": observation.source, "kind": observation.kind, "key": observation.key, "count": 0,
                "first_seen": None, "last_seen": None, "metrics": {}, "evidence": [], "seen": [],
            }
        seen = digest(observation.occurrence)
        if seen in cluster["seen"]:
            return False
        cluster["seen"] = [*cluster["seen"][-(MAX_SEEN - 1):], seen]
        cluster["count"] += observation.amount
        self.new[ident] += observation.amount
        for tag in observation.tags:
            cluster["metrics"][tag] = cluster["metrics"].get(tag, 0) + 1
        if observation.meta:
            cluster.setdefault("meta", {}).update(observation.meta)
        _stamp(cluster, observation.at)
        cluster["evidence"] = [*cluster["evidence"], observation.evidence][-MAX_EVIDENCE:]
        return True

    def extend(self, observations: list[Observation]) -> None:
        for observation in observations:
            self.add(observation)

    def prune(self, limit: int = MAX_CLUSTERS) -> None:
        """Bound the state file by forgetting the stalest one-off clusters first."""

        excess = len(self.clusters) - limit
        if excess <= 0:
            return
        order = sorted(self.clusters, key=lambda i: (self.clusters[i]["count"], self.clusters[i]["last_seen"] or ""))
        for ident in order[:excess]:
            del self.clusters[ident]

    def ranked(self, min_count: int) -> list[tuple[str, dict[str, Any]]]:
        """Return ``(id, cluster)`` pairs recurring at least ``min_count`` times, highest score first."""

        chosen = [
            (i, c) for i, c in self.clusters.items()
            if c["count"] >= (1 if c["source"] == LLM_RULE_SOURCE else min_count)
        ]
        chosen.sort(key=lambda item: item[0])
        chosen.sort(key=lambda item: item[1]["last_seen"] or "", reverse=True)
        chosen.sort(key=lambda item: (score(item[1]), item[1]["count"]), reverse=True)
        return chosen


def score(cluster: dict[str, Any]) -> int:
    if cluster["source"] == LLM_RULE_SOURCE:
        weight = RULE_WEIGHT_SCORES.get(cluster.get("meta", {}).get("weight", "medium"), 7)
        return weight * min(cluster["count"], SCORE_COUNT_CAP)
    return KIND_WEIGHTS.get(cluster["kind"], 1) * min(cluster["count"], SCORE_COUNT_CAP)


def _stamp(cluster: dict[str, Any], at: str | None) -> None:
    if at is None:
        return
    if cluster["first_seen"] is None or at < cluster["first_seen"]:
        cluster["first_seen"] = at
    if cluster["last_seen"] is None or at > cluster["last_seen"]:
        cluster["last_seen"] = at
