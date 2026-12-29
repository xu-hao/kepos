"""Minimal deterministic TOML emission and in-place table replacement (stdlib only)."""

from __future__ import annotations

from pathlib import Path
import re
import tomllib
from typing import Any

from kepos.models import KeposError
from kepos.store import atomic_write

BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
HEADER = re.compile(r"^\s*\[\[?\s*(?P<name>[^\[\]=]+?)\s*\]\]?\s*(?:#.*)?$")
ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def toml_string(value: str) -> str:
    out = []
    for char in value:
        if char in ESCAPES:
            out.append(ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def toml_key(key: str) -> str:
    return key if BARE_KEY.match(key) else toml_string(key)


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return toml_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        body = ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items())
        return "{ " + body + " }" if body else "{}"
    raise TypeError(f"unsupported TOML value: {value!r}")


def split_dotted(name: str) -> tuple[str, ...]:
    """Split a table header's dotted key into unquoted parts."""

    parts: list[str] = []
    for match in re.finditer(r'\s*("(?:[^"\\]|\\.)*"|\'[^\']*\'|[^.\s]+)\s*(?:\.|$)', name):
        token = match.group(1)
        parts.append(token[1:-1] if token[:1] in "\"'" else token)
    return tuple(parts)


def _in_prefix(parts: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return parts[: len(prefix)] == prefix


def replace_tables(text: str, prefix: tuple[str, ...], block: str) -> str:
    """Remove every table under ``prefix`` and append ``block`` at the end."""

    kept: list[str] = []
    dropping = False
    in_multiline: str | None = None
    for line in text.splitlines(keepends=True):
        if in_multiline is None:
            match = HEADER.match(line)
            if match:
                dropping = _in_prefix(split_dotted(match.group("name")), prefix)
        for quote in ('"""', "'''"):
            if line.count(quote) % 2 == 1 and in_multiline in (None, quote):
                in_multiline = None if in_multiline == quote else quote
        if not dropping:
            kept.append(line)
    body = "".join(kept).rstrip("\n")
    return (body + "\n\n" if body else "") + block


def insert_first_key(text: str, prefix: tuple[str, ...], line: str) -> str:
    """Add ``line`` directly under the ``prefix`` table header, or append that table when it has no header."""

    lines = text.splitlines(keepends=True)
    for index, current in enumerate(lines):
        match = HEADER.match(current)
        if match and split_dotted(match.group("name")) == prefix:
            return "".join([*lines[:index], current.rstrip("\n") + "\n", line + "\n", *lines[index + 1:]])
    body = text.rstrip("\n")
    return (body + "\n\n" if body else "") + f"[{'.'.join(toml_key(part) for part in prefix)}]\n{line}\n"


def _strip_prefix(data: dict[str, Any], prefix: tuple[str, ...]) -> tuple[dict[str, Any], Any]:
    copy = dict(data)
    node = copy
    for part in prefix[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            return copy, None
        child = dict(child)
        node[part] = child
        node = child
    return copy, node.pop(prefix[-1], None)


def write_tables(path: Path, original: str, prefix: tuple[str, ...], block: str, expected: dict[str, Any]) -> str:
    """Replace the ``prefix`` tables in ``path`` atomically after verifying the result parses."""

    return write_verified(path, original, prefix, replace_tables(original, prefix, block), expected)


def write_verified(path: Path, original: str, prefix: tuple[str, ...], updated: str, expected: dict[str, Any]) -> str:
    """Write ``updated`` only if its ``prefix`` table is ``expected`` and nothing else changed."""

    try:
        before, _ = _strip_prefix(tomllib.loads(original), prefix)
        after, written = _strip_prefix(tomllib.loads(updated), prefix)
    except tomllib.TOMLDecodeError as exc:
        raise KeposError(f"{path}: refusing to write ratchets; result would be invalid TOML: {exc}") from exc
    if before != after or written != expected:
        raise KeposError(f"{path}: refusing to write ratchets; could not isolate the [{'.'.join(prefix)}] tables")
    try:
        atomic_write(path, updated)
    except OSError as exc:
        raise KeposError(f"{path}: cannot write ratchets: {exc}") from exc
    return updated
