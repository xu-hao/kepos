"""Shared data models, exit codes, and rule identifiers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

GATE_FORMAT = "kepos-gate-v1"
RATCHET_FORMAT = "kepos-ratchet-v1"
STORE_FORMAT = "kepos-store-v1"
BACKLOG_FORMAT = "kepos-backlog-v1"
RETRO_FORMAT = "kepos-retro-v1"

EXIT_OK = 0
EXIT_VIOLATION = 1
EXIT_USAGE = 2

CATEGORIES = ("context", "files", "functions", "symbols", "suppressions")
SUPPRESSION_KINDS = ("noqa", "type-ignore", "eslint-disable", "ts-ignore", "pytest-skip", "pytest-xfail")
CATEGORY_METRICS: dict[str, tuple[str, ...]] = {
    "context": ("lines", "bytes"),
    "files": ("lines", "bytes"),
    "functions": ("lines", "branches"),
    "symbols": ("symbols",),
    "suppressions": SUPPRESSION_KINDS,
}

BaselineKey = tuple[str, str, str]


class KeposError(Exception):
    """A usage or configuration error (exit code 2)."""


@dataclass(frozen=True)
class Measurement:
    """One measured value for a file or symbol, compared against a ceiling."""

    category: str
    key: str
    metric: str
    value: int
    path: str
    line: int | None = None

    @property
    def baseline_key(self) -> BaselineKey:
        return (self.category, self.key, self.metric)

    @property
    def symbol(self) -> str | None:
        _, sep, symbol = self.key.partition("::")
        return symbol if sep else None


def rule_id(category: str, metric: str, key: str) -> str:
    """Return the stable rule identifier reported for a measurement."""

    if category == "context":
        return f"context-{metric}"
    if category == "files":
        return f"file-{metric}"
    if category == "functions":
        return f"function-{metric}"
    if category == "symbols":
        return "class-symbols" if "::" in key else "module-symbols"
    return f"suppression-{metric}"


@dataclass
class Baseline:
    """Tracked legacy ceilings recorded in the ``[ratchets]`` table."""

    entries: dict[BaselineKey, int] = field(default_factory=dict)
    split_names: frozenset[str] = frozenset()
    increases: list[dict[str, Any]] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.entries and not self.split_names


@dataclass
class Scan:
    """Raw measurements collected from a workspace tree."""

    measurements: list[Measurement] = field(default_factory=list)
    split_names: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)
    files_scanned: int = 0
    context_files: list[str] = field(default_factory=list)
