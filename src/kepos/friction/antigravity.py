"""Antigravity conversations, confined by the workspace recorded in its prompt history.

Transcript records carry no working directory, so a conversation is read only when every
workspace recorded for it lies inside this repository. Unmapped conversations are skipped.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
import re
from typing import Any

from kepos.friction.signals import Event, ToolCall, ToolResult, UserMessage
from kepos.friction.workspace import Workspace

HOST = "antigravity"
TRANSCRIPT = os.path.join(".system_generated", "logs", "transcript.jsonl")
CONVERSATION = re.compile(r"^[A-Za-z0-9][\w-]{0,80}$")
SHELL_TOOLS = frozenset({"run_command"})
EDIT_TOOLS = frozenset({
    "edit_file", "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content",
})
PATH_ARGUMENTS = ("Path", "TargetFile", "AbsolutePath", "DirectoryPath", "SearchPath", "SearchDirectory", "Cwd")
EXIT_CODE = re.compile(r"(?mi)^[ \t]*(?:\d+: )?(?:the )?command exited with code:? (-?\d+)")
REQUEST = re.compile(r"<USER_REQUEST>(.*?)(?:</USER_REQUEST>|\Z)", re.DOTALL)


def _lines(path: str) -> Iterator[dict[str, Any]]:
    try:
        with open(path, "rb") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _local_path(value: str) -> str:
    """Return the local path a value names; a ``file://`` URI with a host part names none."""

    path = value.removeprefix("file://")
    return path if path == value or path.startswith("/") else ""


def conversation_workspaces(base: str) -> dict[str, set[str]]:
    """Map conversation ids to every workspace the host recorded for them."""

    found: dict[str, set[str]] = {}
    for record in _lines(os.path.join(base, "history.jsonl")):
        ident, workspace = record.get("conversationId"), record.get("workspace")
        if isinstance(ident, str) and isinstance(workspace, str) and workspace:
            found.setdefault(ident, set()).add(_local_path(workspace))
    try:
        with open(os.path.join(base, "cache", "last_conversations.json"), "rb") as handle:
            latest = json.load(handle)
    except (OSError, ValueError, RecursionError):
        latest = {}
    for workspace, ident in latest.items() if isinstance(latest, dict) else ():
        if isinstance(ident, str):
            found.setdefault(ident, set()).add(_local_path(workspace))
    return found


def confined(mapping: dict[str, set[str]], conversation: str, workspace: Workspace) -> str | None:
    """Return the conversation's working directory when all its workspaces are in scope."""

    recorded = sorted(mapping.get(conversation, ()))
    if recorded and all(os.path.isabs(path) and workspace.contains(path) for path in recorded):
        return recorded[0]
    return None


def transcript_path(base: str, conversation: str) -> str:
    return os.path.join(base, "brain", conversation, TRANSCRIPT)


def discover(base: str, workspace: Workspace) -> Iterator[str]:
    """Yield only the transcripts of conversations mapped into this workspace."""

    mapping = conversation_workspaces(base)
    for conversation in sorted(mapping):
        if CONVERSATION.match(conversation) and confined(mapping, conversation, workspace):
            path = transcript_path(base, conversation)
            if os.path.isfile(path):
                yield path


def locate(path: str) -> tuple[str, str] | None:
    """Split a transcript path into ``(host data directory, conversation id)``."""

    if not path.endswith(os.sep + TRANSCRIPT):
        return None
    brain, conversation = os.path.split(path[: -len(TRANSCRIPT) - 1])
    base, name = os.path.split(brain)
    return (base, conversation) if name == "brain" else None


def _decode(value: Any) -> Any:
    """Arguments are often JSON-encoded a second time."""

    if isinstance(value, str) and len(value) > 1 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _tool_call(call: dict[str, Any], ident: str, cwd: str, workspace: Workspace) -> ToolCall | None:
    name, raw = call.get("name"), call.get("args")
    if not isinstance(name, str) or not isinstance(raw, dict):
        return None
    arguments = {key: _decode(value) for key, value in raw.items()}
    paths = {key: _local_path(arguments[key]) for key in PATH_ARGUMENTS if isinstance(arguments.get(key), str)}
    if not all(workspace.contains(path, cwd) for path in paths.values()):
        return None
    if name in SHELL_TOOLS:
        command = arguments.get("CommandLine")
        # The command is analyzed from the very path the containment check accepted.
        directory = workspace.resolve(paths.get("Cwd", cwd), cwd)
        if not isinstance(command, str) or directory is None or workspace.command_leaves(command, directory):
            return None
        return ToolCall(ident, ident, name, "shell", command=command)
    target = workspace.relative(next(iter(paths.values())), cwd) if paths else None
    return ToolCall(ident, ident, name, "edit" if name in EDIT_TOOLS else "other", target=target)


def _planned(record: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> list[Event]:
    """Queue the response's tool calls; their results follow as records in the same order."""

    calls = record.get("tool_calls") or []
    queue: list[list[str] | None] = []
    found: list[Event] = []
    for index, call in enumerate(calls if isinstance(calls, list) else []):
        ident = f"{memo['session']}:{record.get('step_index')}:{index}"
        event = _tool_call(call, ident, memo["cwd"], workspace) if isinstance(call, dict) else None
        queue.append([ident, event.category] if event else None)
        if event:
            found.append(event)
    memo["queue"] = queue
    return found


def _outcome(record: dict[str, Any], memo: dict[str, Any]) -> list[Event]:
    queue = memo.get("queue") or []
    slot = queue.pop(0) if queue else None
    if slot is None:
        return []
    ident, category = slot
    errored = record.get("status") == "ERROR"
    output = str(record.get("error") or "") if errored else str(record.get("content") or "")
    match = EXIT_CODE.search(output) if category == "shell" else None
    code = int(match[1]) if match else None
    return [ToolResult(ident, not errored and code in (None, 0), code, output)]


def events(record: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> list[Event]:
    """Return events from one record of a conversation already confined to ``memo['cwd']``."""

    if not memo.get("cwd"):
        return []
    memo["in_scope"] = True
    source, kind = record.get("source"), record.get("type")
    if source == "USER_EXPLICIT" and kind == "USER_INPUT":
        content = str(record.get("content") or "")
        request = REQUEST.search(content)
        text = (request[1] if request else content).strip()
        return [UserMessage(f"{memo['session']}:{record.get('step_index')}", text)] if text else []
    if source != "MODEL":
        return []
    return _planned(record, memo, workspace) if kind == "PLANNER_RESPONSE" else _outcome(record, memo)
