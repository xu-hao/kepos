"""Collect context, structural, split-name, and suppression measurements from a workspace."""

from __future__ import annotations

import ast
from collections import Counter
import os
from pathlib import Path
import re
import warnings

from kepos.config import Config
from kepos.models import Measurement, Scan
from kepos.pyast import python_measurements
from kepos.suppressions import count_python, count_text
from kepos.tree import TreeFile, matches_any, walk_tree

PYTHON_SUFFIXES = (".py", ".pyi")
SPLIT_SUFFIX = re.compile(
    r"(?i)(?:^|[_\-.])(?:part|pt|utils?|helpers?|misc|common|extras?|more|cont(?:inued)?)[_\-]?\d+$"
)
NUMBERED_STEM = re.compile(r"^(?P<base>.*?[A-Za-z])[_\-]?(?P<number>\d+)$")
LINE_RE = re.compile(rb"[^\n]*\n|[^\n]+")
MARKER_RE = re.compile(rb"[ \t]*<!--[ \t]*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*):(?P<kind>begin|end)[ \t]*-->[ \t]*")
OPEN_FENCE_RE = re.compile(rb"[ \t]*(?:`{3,}[^`]*|~{3,}.*)")


def measure_size(data: bytes) -> tuple[int, int]:
    """Return ``(lines, bytes)``; a trailing partial line counts as a line."""

    lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    return lines, len(data)


def _strip_eol(line: bytes) -> bytes:
    if line.endswith(b"\r\n"):
        return line[:-2]
    return line[:-1] if line.endswith(b"\n") else line


def _is_blank(line: bytes) -> bool:
    return _strip_eol(line).strip(b" \t") == b""


def _update_fence(content: bytes, fence: tuple[bytes, int] | None) -> tuple[bytes, int] | None:
    if fence is None:
        if OPEN_FENCE_RE.fullmatch(content) is None:
            return None
        stripped = content.lstrip(b" \t")
        char = stripped[:1]
        return (char, len(stripped) - len(stripped.lstrip(char)))
    char, min_len = fence
    stripped = content.strip(b" \t")
    if len(stripped) >= min_len and not stripped.strip(char):
        return None
    return fence


def _managed_spans(lines: list[bytes]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    fence: tuple[bytes, int] | None = None
    open_marker: tuple[int, str] | None = None
    for index, line in enumerate(lines):
        content = _strip_eol(line)
        next_fence = _update_fence(content, fence)
        if fence is not None or next_fence is not None:
            fence = next_fence
            continue
        match = MARKER_RE.fullmatch(content)
        if match is None:
            continue
        name = match.group("name").decode("ascii")
        if match.group("kind") == b"begin":
            open_marker = (index, name)
        elif open_marker is not None and open_marker[1] == name:
            spans.append((open_marker[0], index))
            open_marker = None
        else:
            open_marker = None
    return spans


def strip_managed_blocks(data: bytes) -> bytes:
    """Strip well-formed, non-nested ``<!-- <name>:begin/end -->`` blocks and one adjacent blank line."""

    if b"<!--" not in data:
        return data
    lines = LINE_RE.findall(data)
    spans = _managed_spans(lines)
    if not spans:
        return data
    removed = [False] * len(lines)
    for start, end in spans:
        removed[start : end + 1] = [True] * (end - start + 1)
        if end + 1 < len(lines):
            if _is_blank(lines[end + 1]):
                removed[end + 1] = True
        else:
            prev = next((i for i in range(start - 1, -1, -1) if not removed[i]), None)
            if prev is not None and _is_blank(lines[prev]):
                removed[prev] = True
    return b"".join(line for index, line in enumerate(lines) if not removed[index])


def is_split_name(relpath: str, existing: set[str]) -> bool:
    """Detect shallow split names such as ``*_part2.py`` or ``cli2.py`` beside ``cli.py``."""

    directory, _, name = relpath.rpartition("/")
    stem, dot, suffix = name.partition(".")
    if SPLIT_SUFFIX.search(stem):
        return True
    match = NUMBERED_STEM.match(stem)
    if match is None or int(match.group("number")) < 2:
        return False
    sibling = f"{match.group('base')}{dot}{suffix}"
    return (f"{directory}/{sibling}" if directory else sibling) in existing


def _read(tree_file: TreeFile) -> bytes | None:
    try:
        data = tree_file.path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data[:8192] else data


def _scan_context(
    scan: Scan,
    files: list[TreeFile],
    patterns: tuple[str, ...],
    *,
    ignore_managed_blocks: bool = True,
) -> None:
    seen: set[str] = set()
    for tree_file in sorted(files, key=lambda f: (f.is_symlink, f.relpath)):
        if not matches_any(tree_file.relpath, patterns):
            continue
        real = os.path.realpath(tree_file.path)
        data = _read(tree_file)
        if real in seen or data is None:
            continue
        seen.add(real)
        measured = strip_managed_blocks(data) if ignore_managed_blocks else data
        lines, size = measure_size(measured)
        scan.context_files.append(tree_file.relpath)
        scan.measurements.append(Measurement("context", tree_file.relpath, "lines", lines, tree_file.relpath))
        scan.measurements.append(Measurement("context", tree_file.relpath, "bytes", size, tree_file.relpath))


def _syntax_tree(relpath: str, text: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(text, filename=relpath)


def _parse_python(scan: Scan, relpath: str, text: str) -> ast.Module | None:
    try:
        return _syntax_tree(relpath, text)
    except (SyntaxError, ValueError) as exc:
        scan.notes.append(f"{relpath}: Python parse error, AST checks skipped: {exc}")
        return None


def count_suppressions(relpath: str, text: str) -> Counter[str]:
    """Count one source file's inline suppressions exactly as ``kepos check`` does."""

    if relpath.endswith(PYTHON_SUFFIXES):
        try:
            return count_python(text, _syntax_tree(relpath, text))
        except (SyntaxError, ValueError, RecursionError):
            pass
    return count_text(text)


def _scan_source(scan: Scan, tree_file: TreeFile, data: bytes) -> None:
    relpath = tree_file.relpath
    lines, size = measure_size(data)
    scan.measurements.append(Measurement("files", relpath, "lines", lines, relpath))
    scan.measurements.append(Measurement("files", relpath, "bytes", size, relpath))
    text = data.decode("utf-8", errors="replace")
    module = _parse_python(scan, relpath, text) if relpath.endswith(PYTHON_SUFFIXES) else None
    if module is not None:
        scan.measurements.extend(python_measurements(relpath, module))
        counts = count_python(text, module)
    else:
        counts = count_text(text)
    for kind, count in sorted(counts.items()):
        scan.measurements.append(Measurement("suppressions", relpath, kind, count, relpath))


def scan_tree(root: Path, config: Config) -> Scan:
    """Measure every policy-relevant file under ``root`` without consulting ``.git``."""

    scan = Scan()
    files = walk_tree(root, config.get("files", "exclude"))
    _scan_context(
        scan,
        files,
        config.get("context", "files"),
        ignore_managed_blocks=config.get("context", "ignore_managed_blocks"),
    )
    include = config.get("files", "include")
    sources = [f for f in files if not f.is_symlink and matches_any(f.relpath, include)]
    existing = {f.relpath for f in sources}
    allow = config.get("split_names", "allow")
    for tree_file in sources:
        data = _read(tree_file)
        if data is None:
            continue
        scan.files_scanned += 1
        _scan_source(scan, tree_file, data)
        if (
            config.get("split_names", "enabled")
            and is_split_name(tree_file.relpath, existing)
            and not matches_any(tree_file.relpath, allow)
        ):
            scan.split_names.add(tree_file.relpath)
    return scan
