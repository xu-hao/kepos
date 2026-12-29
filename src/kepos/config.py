"""Discover, load, and validate tracked kepos policy (``kepos.toml`` or ``[tool.kepos]``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import tomllib
from typing import Any

from kepos.models import CATEGORIES, CATEGORY_METRICS, SUPPRESSION_KINDS, Baseline, KeposError
from kepos.records import RECORDS_LAYOUT, Ledger, load_ledger, records_directory, reject_orphaned_records

KEPOS_TOML = "kepos.toml"
PYPROJECT_TOML = "pyproject.toml"
RULE_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RULE_SOURCES = ("git", "gate_logs", "transcripts")
RULE_WEIGHTS = ("low", "medium", "high")
RULE_ORIGINS = ("manual", "learned")
RULE_KEYS = frozenset({"id", "description", "sources", "weight", "origin"})

DEFAULT_SOURCE_PATTERNS = (
    "*.py", "*.pyi", "*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.go", "*.rs",
    "*.java", "*.kt", "*.rb", "*.php", "*.c", "*.h", "*.cc", "*.cpp", "*.hpp", "*.cs",
    "*.swift", "*.scala", "*.sh", "*.bash", "*.lua",
)

# Section name -> key -> (kind, default). kind is one of "limit", "count", "patterns", "bool", "kinds",
# or "inside_globs" (patterns that cannot name anything outside the workspace).
SCHEMA: dict[str, dict[str, tuple[str, Any]]] = {
    "context": {
        "files": ("patterns", ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "SKILL.md")),
        "max_lines": ("limit", 200),
        "max_bytes": ("limit", 16384),
        "ignore_managed_blocks": ("bool", True),
    },
    "files": {
        "include": ("patterns", DEFAULT_SOURCE_PATTERNS),
        "exclude": ("patterns", ()),
        "max_lines": ("limit", 600),
        "max_bytes": ("limit", 32768),
    },
    "python": {
        "max_function_lines": ("limit", 80),
        "max_branches": ("limit", 15),
        "max_module_symbols": ("limit", 40),
        "max_class_symbols": ("limit", 30),
    },
    "split_names": {
        "enabled": ("bool", True),
        "allow": ("patterns", ()),
    },
    "suppressions": {
        "kinds": ("kinds", SUPPRESSION_KINDS),
        "max_per_file": ("limit", 0),
    },
    "backlog": {
        "promote_threshold": ("count", 2),
    },
    "retro": {
        "gate_logs": ("inside_globs", ()),
        "rules": ("retro_rules", ()),
    },
}

RATCHETS_SECTION = "ratchets"


@dataclass(frozen=True)
class RetroRule:
    """One tracked natural-language rule evaluated by ``kepos retro --llm``."""

    id: str
    description: str
    sources: tuple[str, ...] = RULE_SOURCES
    weight: str = "medium"
    origin: str = "manual"


@dataclass
class Config:
    """Validated policy plus the effective baseline (derived from ``ledger`` in the records layout)."""

    values: dict[str, dict[str, Any]]
    baseline: Baseline = field(default_factory=Baseline)
    source: Path | None = None
    source_kind: str | None = None
    ledger: Ledger | None = None

    def get(self, section: str, key: str) -> Any:
        return self.values[section][key]

    def ceiling(self, category: str, metric: str, key: str) -> int | None:
        """Return the configured ceiling for a measurement, or ``None`` if disabled."""

        if category in ("context", "files"):
            return self.get(category, f"max_{metric}")
        if category == "functions":
            return self.get("python", "max_function_lines" if metric == "lines" else "max_branches")
        if category == "symbols":
            return self.get("python", "max_class_symbols" if "::" in key else "max_module_symbols")
        if metric not in self.get("suppressions", "kinds"):
            return None
        return self.get("suppressions", "max_per_file")

    @property
    def ratchets_prefix(self) -> tuple[str, ...]:
        if self.source_kind == PYPROJECT_TOML:
            return ("tool", "kepos", RATCHETS_SECTION)
        return (RATCHETS_SECTION,)


def default_values() -> dict[str, dict[str, Any]]:
    return {section: {key: default for key, (_, default) in keys.items()} for section, keys in SCHEMA.items()}


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise KeposError(f"{path}: invalid TOML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise KeposError(f"{path}: cannot read: {exc}") from exc


def _pyproject_table(path: Path) -> dict[str, Any] | None:
    data = _read_toml(path)
    tool = data.get("tool")
    if not isinstance(tool, dict) or "kepos" not in tool:
        return None
    table = tool["kepos"]
    if not isinstance(table, dict):
        raise KeposError(f"{path}: [tool.kepos] must be a table")
    return table


def find_policy(directory: Path) -> tuple[Path, str, dict[str, Any]] | None:
    """Return the policy file, its kind, and its table for one directory, if any."""

    kepos_toml = directory / KEPOS_TOML
    if kepos_toml.is_file():
        return kepos_toml, KEPOS_TOML, _read_toml(kepos_toml)
    pyproject = directory / PYPROJECT_TOML
    if pyproject.is_file():
        table = _pyproject_table(pyproject)
        if table is not None:
            return pyproject, PYPROJECT_TOML, table
    return None


def discover_root(start: Path) -> Path:
    """Walk upward from ``start`` to the nearest directory holding kepos policy."""

    start = start.resolve()
    for directory in (start, *start.parents):
        if (directory / KEPOS_TOML).is_file():
            return directory
        pyproject = directory / PYPROJECT_TOML
        if pyproject.is_file() and _pyproject_table(pyproject) is not None:
            return directory
    return start


# Integer kinds -> (minimum, description). Only a "limit" may be disabled with ``false``.
INTEGER_KINDS = {"limit": (0, "a non-negative integer or false"), "count": (1, "a positive integer")}


def _validate_integer(where: str, kind: str, value: Any) -> int | None:
    if kind == "limit" and value is False:
        return None
    minimum, description = INTEGER_KINDS[kind]
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise KeposError(f"{where} must be {description}")
    return value


def _validate_rule_sources(where: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise KeposError(f"{where}.sources must be a non-empty array of source names")
    unknown = sorted(set(value) - set(RULE_SOURCES))
    if unknown:
        raise KeposError(f"{where}.sources: unknown sources {unknown}; known: {list(RULE_SOURCES)}")
    return tuple(dict.fromkeys(value))


def _parse_retro_rule(where: str, item: Any) -> RetroRule:
    if not isinstance(item, dict):
        raise KeposError(f"{where} must be a table")
    unknown = sorted(set(item) - RULE_KEYS)
    if unknown:
        raise KeposError(f"{where}: unknown keys {unknown}; known: {sorted(RULE_KEYS)}")
    ident = item.get("id")
    if not isinstance(ident, str) or not RULE_ID_PATTERN.match(ident):
        raise KeposError(f"{where}.id must be a lowercase kebab-case slug")
    description = item.get("description")
    if not isinstance(description, str) or not description.strip():
        raise KeposError(f"{where}.description must be a non-empty string")
    sources = _validate_rule_sources(where, item["sources"]) if "sources" in item else RULE_SOURCES
    weight = item.get("weight", "medium")
    if not isinstance(weight, str) or weight not in RULE_WEIGHTS:
        raise KeposError(f"{where}.weight must be one of {list(RULE_WEIGHTS)}")
    origin = item.get("origin", "manual")
    if not isinstance(origin, str) or origin not in RULE_ORIGINS:
        raise KeposError(f"{where}.origin must be one of {list(RULE_ORIGINS)}")
    return RetroRule(ident, description.strip(), sources, weight, origin)


def _parse_retro_rules(where: str, value: Any) -> tuple[RetroRule, ...]:
    if not isinstance(value, list):
        raise KeposError(f"{where} must be an array of tables ([[retro.rules]])")
    rules: list[RetroRule] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        rule = _parse_retro_rule(f"{where}[{index}]", item)
        if rule.id in seen:
            raise KeposError(f"{where}: duplicate rule id {rule.id!r}")
        seen.add(rule.id)
        rules.append(rule)
    return tuple(rules)


def _validate_value(where: str, kind: str, value: Any) -> Any:
    if kind == "retro_rules":
        return _parse_retro_rules(where, value)
    if kind in INTEGER_KINDS:
        return _validate_integer(where, kind, value)
    if kind == "bool":
        if not isinstance(value, bool):
            raise KeposError(f"{where} must be true or false")
        return value
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise KeposError(f"{where} must be an array of non-empty strings")
    _validate_members(where, kind, value)
    return tuple(value)


def _validate_members(where: str, kind: str, value: list[str]) -> None:
    if kind == "kinds":
        unknown = sorted(set(value) - set(SUPPRESSION_KINDS))
        if unknown:
            raise KeposError(f"{where}: unknown suppression kinds {unknown}; known: {list(SUPPRESSION_KINDS)}")
    if kind == "inside_globs":
        outside = [item for item in value if item.startswith(("/", "~")) or ".." in item.split("/")]
        if outside:
            raise KeposError(f"{where} must be relative globs inside the workspace, not {outside}")


def parse_policy(table: dict[str, Any], label: str) -> dict[str, dict[str, Any]]:
    """Validate a policy table and merge it over the defaults."""

    values = default_values()
    for section, body in table.items():
        if section == RATCHETS_SECTION:
            continue
        if section not in SCHEMA:
            raise KeposError(f"{label}: unknown section [{section}]; known: {sorted([*SCHEMA, RATCHETS_SECTION])}")
        if not isinstance(body, dict):
            raise KeposError(f"{label}: [{section}] must be a table")
        for key, value in body.items():
            if key not in SCHEMA[section]:
                raise KeposError(f"{label}: unknown key {section}.{key}; known: {sorted(SCHEMA[section])}")
            values[section][key] = _validate_value(f"{label}: {section}.{key}", SCHEMA[section][key][0], value)
    return values


def _parse_entries(label: str, category: str, body: Any) -> dict[tuple[str, str, str], int]:
    if not isinstance(body, dict):
        raise KeposError(f"{label}: ratchets.{category} must be a table")
    entries: dict[tuple[str, str, str], int] = {}
    allowed = CATEGORY_METRICS[category]
    for key, metrics in body.items():
        if not isinstance(metrics, dict) or not metrics:
            raise KeposError(f"{label}: ratchets.{category}.{key!r} must be a non-empty table of metrics")
        for metric, value in metrics.items():
            if metric not in allowed:
                raise KeposError(
                    f"{label}: ratchets.{category}.{key!r}: unknown metric {metric!r}; known: {list(allowed)}")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise KeposError(f"{label}: ratchets.{category}.{key!r}.{metric} must be a non-negative integer")
            entries[(category, key, metric)] = value
    return entries


def _parse_increases(label: str, value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise KeposError(f"{label}: ratchets.increases must be an array of tables")
    for item in value:
        if not isinstance(item, dict) or not all(
            isinstance(v, (str, int)) and not isinstance(v, bool) for v in item.values()
        ):
            raise KeposError(f"{label}: ratchets.increases entries must be tables of strings and integers")
    return [dict(item) for item in value]


def parse_baseline(table: Any, label: str) -> Baseline:
    """Validate the tracked ``[ratchets]`` baseline table."""

    if table is None:
        return Baseline()
    if not isinstance(table, dict):
        raise KeposError(f"{label}: [ratchets] must be a table")
    baseline = Baseline()
    for name, body in table.items():
        if name in CATEGORIES:
            baseline.entries.update(_parse_entries(label, name, body))
        elif name == "split_names":
            if not isinstance(body, list) or not all(isinstance(item, str) for item in body):
                raise KeposError(f"{label}: ratchets.split_names must be an array of strings")
            baseline.split_names = frozenset(body)
        elif name == "increases":
            baseline.increases = _parse_increases(label, body)
        elif name == "layout":
            if body != RECORDS_LAYOUT:
                raise KeposError(f"{label}: ratchets.layout must be {RECORDS_LAYOUT!r} (omit it for inline tables)")
        else:
            raise KeposError(f"{label}: unknown ratchets key {name!r}")
    return baseline


def resolve_config_path(config_path: Path) -> Path:
    """Resolve an explicit ``--config`` policy file path, following symlinks."""

    try:
        resolved = config_path.resolve(strict=True)
        is_file = resolved.is_file()
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise KeposError(f"config file not found: {config_path}") from exc
    except (OSError, RuntimeError) as exc:
        raise KeposError(f"{config_path}: cannot read: {exc}") from exc
    if not is_file:
        raise KeposError(f"config file not found: {config_path}")
    return resolved


def load_config(root: Path, config_path: Path | None = None) -> Config:
    """Load policy for ``root`` (or an explicit file), falling back to defaults."""

    found: tuple[Path, str, dict[str, Any]] | None
    if config_path is not None:
        resolved = resolve_config_path(config_path)
        if resolved.name == PYPROJECT_TOML:
            table = _pyproject_table(resolved)
            if table is None:
                raise KeposError(f"{config_path}: no [tool.kepos] table")
            found = (resolved, PYPROJECT_TOML, table)
        else:
            found = (resolved, KEPOS_TOML, _read_toml(resolved))
    else:
        found = find_policy(root)
    if found is None:
        reject_orphaned_records(root / KEPOS_TOML)
        return Config(values=parse_policy({}, "defaults"))
    path, kind, table = found
    label = str(path.name)
    config = Config(
        values=parse_policy(table, label),
        baseline=parse_baseline(table.get(RATCHETS_SECTION), label),
        source=path,
        source_kind=kind,
    )
    if "layout" in table.get(RATCHETS_SECTION, {}):
        config.ledger = load_ledger(records_directory(path), config.baseline)
        config.baseline = config.ledger.baseline()
    else:
        reject_orphaned_records(path)
    return config
