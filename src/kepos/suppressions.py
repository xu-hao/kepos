"""Inline escape-hatch detection (``noqa``, ``type: ignore``, ``eslint-disable``, skips, xfails)."""

from __future__ import annotations

import ast
from collections import Counter
import io
import re
import tokenize

COMMENT_PATTERNS: dict[str, re.Pattern[str]] = {
    "noqa": re.compile(r"(?i)\bnoqa\b"),
    "type-ignore": re.compile(r"\btype:\s*ignore\b"),
    "eslint-disable": re.compile(r"\beslint-disable(?:-next-line|-line)?\b"),
    "ts-ignore": re.compile(r"@ts-(?:ignore|expect-error|nocheck)\b"),
}
TEXT_PATTERNS: dict[str, re.Pattern[str]] = {
    **COMMENT_PATTERNS,
    "pytest-skip": re.compile(r"\bpytest\.mark\.skip(?:if)?\b|\bpytest\.skip\(|\bunittest\.skip(?:If|Unless)?\b"),
    "pytest-xfail": re.compile(r"\bpytest\.mark\.xfail\b|\bpytest\.xfail\(|\bunittest\.expectedFailure\b"),
}
SKIP_SUFFIXES = ("mark.skip", "mark.skipif")
SKIP_NAMES = frozenset({"pytest.skip", "unittest.skip", "unittest.skipIf", "unittest.skipUnless"})
XFAIL_NAMES = frozenset({"pytest.xfail", "unittest.expectedFailure"})


def count_text(text: str) -> Counter[str]:
    """Count suppressions in a non-Python source file line by line."""

    counts: Counter[str] = Counter()
    for line in text.splitlines():
        for kind, pattern in TEXT_PATTERNS.items():
            counts[kind] += len(pattern.findall(line))
    return +counts


def _dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _attribute_kind(dotted: str) -> str | None:
    if dotted in SKIP_NAMES or dotted.endswith(SKIP_SUFFIXES):
        return "pytest-skip"
    if dotted in XFAIL_NAMES or dotted.endswith("mark.xfail"):
        return "pytest-xfail"
    return None


def count_python(text: str, tree: ast.Module) -> Counter[str]:
    """Count suppressions in Python: comment tokens plus test skip/xfail attribute uses.

    String literals that merely mention a marker are never counted.
    """

    counts: Counter[str] = Counter()
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                for kind, pattern in COMMENT_PATTERNS.items():
                    counts[kind] += len(pattern.findall(token.string))
    except (tokenize.TokenError, SyntaxError):
        return count_text(text)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            dotted = _dotted(node)
            used = _attribute_kind(dotted) if dotted else None
            if used:
                counts[used] += 1
    return +counts
