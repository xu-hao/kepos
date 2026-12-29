"""Drop-in ratchet records: one immutable file per change, with overrides derived as base + deltas.

Two branches never write the same path, so plain Git merges take the union of their records. The derivation
depends only on that set, never on an order. See ``docs/ratchet-records.md`` for the full argument.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import tomllib
from typing import Any

from kepos.models import CATEGORY_METRICS, Baseline, BaselineKey, KeposError
from kepos.store import atomic_write
from kepos.tomlwrite import toml_value

RECORDS_LAYOUT = "records"
RECORD_FORMAT = "kepos-ratchet-record-v1"
RECORD_NAME = re.compile(r"^[0-9a-f]{32}\.toml$")
EDIT_PATTERN = re.compile(r"^[0-9a-f]{16}$")
HEADER = "# Written by `kepos ratchet`. Never edit: the file name is a hash of this content.\n"
SPLIT_METRIC = "name"
TARGET_METRICS = {**CATEGORY_METRICS, "split_names": (SPLIT_METRIC,)}
ACTIONS = ("add", "increase", "tighten", "remove")
COUNTS = ("epoch", "old", "new")
CHANGE_KEYS = frozenset({"category", "key", "metric", "action", "edit", *COUNTS})


@dataclass(frozen=True)
class Change:
    """One signed movement of one override. Equal changes are the same edit and count once."""

    category: str
    key: str
    metric: str
    action: str
    epoch: int
    old: int
    new: int
    edit: str
    ceiling: int | None = None  # on "remove" (or "tighten" after a ceiling drop): closed at or below this

    @property
    def target(self) -> BaselineKey:
        return (self.category, self.key, self.metric)

    def as_table(self) -> dict[str, Any]:
        return {name: value for name, value in vars(self).items() if value is not None}


@dataclass(frozen=True)
class Override:
    """The derived state of one target; ``value`` is ``None`` when no override applies."""

    epoch: int
    value: int | None
    closed_at: int = 0


@dataclass
class Ledger:
    """The frozen inline baseline plus every recorded change, grouped by target."""

    directory: Path
    inline: Baseline
    history: dict[BaselineKey, frozenset[Change]] = field(default_factory=dict)

    def extended(self, changes: Iterable[Change]) -> Ledger:
        history = dict(self.history)
        for change in changes:
            history[change.target] = history.get(change.target, frozenset()) | {change}
        return Ledger(self.directory, self.inline, history)

    def _inline_value(self, target: BaselineKey) -> int | None:
        category, key, _ = target
        if category == "split_names":
            return 1 if key in self.inline.split_names else None
        return self.inline.entries.get(target)

    def _stale_base(self, target: BaselineKey, epoch: int, in_epoch: list[Change]) -> int:
        if epoch == 0:
            inline = self._inline_value(target)
            return 0 if inline is None else inline
        adds = [change.old for change in in_epoch if change.action == "add"]
        return min(adds) if adds else max(change.old for change in in_epoch)

    def stale_epochs(self, target: BaselineKey, stop_epoch: int) -> tuple[int, list[tuple[int, int, int]]]:
        """Return ``(carry, surpluses)`` across epochs ``< stop_epoch``.

        ``carry`` (``<= 0``) preserves tightenings from earlier epochs after another branch closed and
        reopened the target; ``surpluses`` lists ignored raises ``(epoch, value, anchor)`` to drain on write.
        """

        changes = self.history.get(target, frozenset())
        carry = 0
        surpluses: list[tuple[int, int, int]] = []
        for current_epoch in range(stop_epoch):
            in_epoch = [change for change in changes if change.epoch == current_epoch]
            if not in_epoch:
                continue
            base = self._stale_base(target, current_epoch, in_epoch)
            value = base + sum(change.new - change.old for change in in_epoch) + carry
            removes = [change.new for change in in_epoch if change.action == "remove"]
            anchor = max(removes) if removes else max([base, *(c.new for c in in_epoch if c.new > c.old)])
            if value > anchor:
                surpluses.append((current_epoch, value, anchor))
            carry = min(0, value - anchor)
        return carry, surpluses

    def override(self, target: BaselineKey) -> Override:
        """Derive one target: the newest epoch's base plus its deltas and any earlier tightening carry."""

        changes = self.history.get(target, frozenset())
        epoch = max((change.epoch for change in changes), default=0)
        carry, _ = self.stale_epochs(target, epoch)
        current = [change for change in changes if change.epoch == epoch]
        base = self._inline_value(target) if epoch == 0 else min(
            (change.old for change in current if change.action == "add"), default=None)
        if base is None:
            return Override(epoch, None)
        if not current:
            return Override(0, base)
        value = base + sum(change.new - change.old for change in current) + carry
        ceilings = [change.ceiling for change in current if change.ceiling is not None]
        closed_at = min(ceilings) if ceilings else 0
        return Override(epoch, value if value > closed_at else None, closed_at)

    def baseline(self) -> Baseline:
        """Return the effective baseline that ``kepos gate`` enforces."""

        entries = dict(self.inline.entries)
        split = set(self.inline.split_names)
        for target in self.history:
            value = self.override(target).value
            if target[0] == "split_names":
                (split.discard if value is None else split.add)(target[1])
            elif value is None:
                entries.pop(target, None)
            else:
                entries[target] = value
        return Baseline(entries, frozenset(split), list(self.inline.increases))

    def edit_id(self, target: BaselineKey, content: bytes) -> str:
        """Fingerprint an edit by the records it started from and the file content it produced."""

        prior = sorted(json.dumps(change.as_table(), sort_keys=True) for change in self.history.get(target, ()))
        digest = hashlib.sha256(json.dumps(prior).encode("utf-8"))
        digest.update(hashlib.sha256(content).digest())
        return digest.hexdigest()[:16]


def records_directory(policy: Path) -> Path:
    """``kepos.toml`` and ``pyproject.toml`` use ``kepos.ratchets/``; ``other.toml`` uses ``other.ratchets/``."""

    stem = "kepos" if policy.name == "pyproject.toml" else policy.stem
    return policy.parent / f"{stem}.ratchets"


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_shape(where: str, item: Any) -> None:
    if not isinstance(item, dict):
        raise KeposError(f"{where} must be a table")
    action = item.get("action")
    allow_ceiling = action == "remove" or (action == "tighten" and "ceiling" in item)
    expected = CHANGE_KEYS | {"ceiling"} if allow_ceiling else CHANGE_KEYS
    if set(item) != expected:
        raise KeposError(f"{where} must have exactly the keys {sorted(expected)}")
    counts = [name for name in (*COUNTS, "ceiling") if name in item and not _is_count(item[name])]
    if counts:
        raise KeposError(f"{where}: {counts} must be non-negative integers")
    texts = [name for name in ("category", "key", "metric", "action", "edit")
             if not isinstance(item[name], str) or not item[name]]
    if texts:
        raise KeposError(f"{where}: {texts} must be non-empty strings")


def _parse_change(where: str, item: Any) -> Change:
    _check_shape(where, item)
    change = Change(**item)
    if change.metric not in TARGET_METRICS.get(change.category, ()):
        raise KeposError(f"{where}: unknown target {change.category}.{change.metric}")
    if change.action not in ACTIONS:
        raise KeposError(f"{where}: unknown action {change.action!r}; known: {list(ACTIONS)}")
    if not EDIT_PATTERN.match(change.edit):
        raise KeposError(f"{where}: edit must be 16 hexadecimal digits")
    consistent = {
        "add": change.new > change.old and change.epoch >= 1,
        "increase": change.new > change.old,
        "tighten": change.new < change.old and (change.ceiling is None or change.ceiling < change.new),
        "remove": change.new <= change.old and change.new <= (change.ceiling or 0),
    }[change.action]
    if not consistent:
        raise KeposError(f"{where}: {change.action} does not match epoch {change.epoch}, "
                         f"{change.old} -> {change.new}")
    return change


def parse_record(text: str, label: str) -> list[Change]:
    """Validate one record. Any change that raises an override needs the record's audited reason."""

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise KeposError(f"{label}: invalid TOML: {exc}") from exc
    if data.get("format") != RECORD_FORMAT:
        raise KeposError(f"{label}: format must be {RECORD_FORMAT!r}")
    unknown = sorted(set(data) - {"format", "reason", "changes"})
    if unknown:
        raise KeposError(f"{label}: unknown keys {unknown}")
    items = data.get("changes")
    if not isinstance(items, list) or not items:
        raise KeposError(f"{label}: changes must be a non-empty array of tables")
    changes = [_parse_change(f"{label}: changes[{index}]", item) for index, item in enumerate(items)]
    reason = data.get("reason")
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise KeposError(f"{label}: reason must be a non-empty string")
    if reason is None and any(change.new > change.old for change in changes):
        raise KeposError(f"{label}: a record that raises an override needs a non-empty reason")
    return changes


def render_record(changes: list[Change], reason: str | None) -> str:
    lines = [f"format = {toml_value(RECORD_FORMAT)}"]
    if reason is not None:
        lines.append(f"reason = {toml_value(reason)}")
    for change in changes:
        lines.extend(["", "[[changes]]"])
        lines.extend(f"{name} = {toml_value(value)}" for name, value in change.as_table().items())
    return HEADER + "\n".join(lines) + "\n"


def record_name(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32] + ".toml"


def _record_files(directory: Path) -> list[Path]:
    """List record files; any non-directory, symlink, or unexpected file (including dotfiles) is an error."""

    if not directory.exists() and not directory.is_symlink():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise KeposError(f"{directory}: must be a directory of ratchet records")
    try:
        files = sorted(directory.iterdir())
    except OSError as exc:
        raise KeposError(f"{directory}: cannot read: {exc}") from exc
    for path in files:
        if path.is_symlink() or not RECORD_NAME.match(path.name) or not path.is_file():
            raise KeposError(f"{directory.name}/{path.name}: not a ratchet record written by `kepos ratchet`")
    return files


def load_ledger(directory: Path, inline: Baseline) -> Ledger:
    """Read every record beside the policy file, rejecting edited or malformed ones."""

    changes: list[Change] = []
    for path in _record_files(directory):
        label = f"{directory.name}/{path.name}"
        try:
            # Checkouts may convert line endings; the content hash is defined over LF.
            text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError) as exc:
            raise KeposError(f"{label}: cannot read: {exc}") from exc
        if record_name(text) != path.name:
            raise KeposError(f"{label}: content does not match its name; records are immutable, so restore the "
                             "file and record a new change with `kepos ratchet`")
        changes.extend(parse_record(text, label))
    return Ledger(directory, inline).extended(changes)


def reject_orphaned_records(policy: Path) -> None:
    """Fail when records exist but the policy does not enable them, so they are never silently ignored."""

    directory = records_directory(policy)
    if _record_files(directory):
        raise KeposError(f"{directory.name}/ holds ratchet records but {policy.name} does not set "
                         f"layout = \"{RECORDS_LAYOUT}\" under its ratchets table; restore that line")


def write_record(directory: Path, changes: list[Change], reason: str | None, *, dry_run: bool) -> Path:
    """Write one new record after checking that it reads back as the same changes."""

    text = render_record(changes, reason)
    path = directory / record_name(text)
    if parse_record(text, path.name) != changes:
        raise KeposError(f"{path}: refusing to write a record that does not round-trip")
    if not dry_run:
        try:
            directory.mkdir(exist_ok=True)
            atomic_write(path, text)
            path.chmod(0o644)  # tracked policy: a container or CI user must be able to read it
        except OSError as exc:
            raise KeposError(f"{path}: cannot write ratchets: {exc}") from exc
    return path
