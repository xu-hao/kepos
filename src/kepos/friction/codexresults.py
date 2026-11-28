"""Decode Codex tool output (plain text, JSON, or block lists) into exit statuses."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

EXIT_CODE = re.compile(r"(?m)^(?:Process exited with code|Exit code:) (-?\d+)")
PATCH_FAILURE = "apply_patch verification failed"
SCRIPT_FAILURE = "Script failed"
MAX_NESTING = 4


@dataclass(frozen=True)
class CommandResult:
    """One command's outcome. ``exit_code`` is ``None`` while it is still running or unknown."""

    exit_code: int | None
    output: str


def _json(text: str) -> Any:
    if not text.lstrip().startswith(("{", "[")):
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _structured(value: Any, depth: int = 0) -> list[CommandResult]:
    """Find command result objects, looking through settled-promise and list wrappers."""

    if depth > MAX_NESTING:
        return []
    if isinstance(value, list):
        return [r for item in value for r in _structured(item, depth + 1)]
    if not isinstance(value, dict):
        return []
    metadata = value.get("metadata")
    code = metadata.get("exit_code") if isinstance(metadata, dict) else value.get("exit_code")
    if isinstance(code, int) or "chunk_id" in value:
        return [CommandResult(code if isinstance(code, int) else None, str(value.get("output", "")))]
    return [r for key in ("value", "result") for r in _structured(value.get(key), depth + 1)]


def _texts(output: Any) -> list[str]:
    if isinstance(output, str):
        return [output]
    if isinstance(output, list):
        return [str(item.get("text", "")) for item in output if isinstance(item, dict)]
    if isinstance(output, dict):
        return [json.dumps(output)]
    return []


def full_text(output: Any) -> str:
    return "\n".join(_texts(output))


def command_results(output: Any) -> list[CommandResult]:
    """Return one entry per command result found in ``output``, in order."""

    found: list[CommandResult] = []
    for text in _texts(output):
        found.extend(_structured(_json(text)))
    if found:
        return found
    text = full_text(output)
    code = EXIT_CODE.search(text)
    return [CommandResult(int(code[1]), text)] if code else []


def reports_failure(output: Any) -> bool:
    """Whether output without an exit status still says the tool failed."""

    text = full_text(output)
    return text.startswith((SCRIPT_FAILURE, "error:", "Error:", "failed")) or PATCH_FAILURE in text
