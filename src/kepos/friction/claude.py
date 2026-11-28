"""Claude Code transcripts: ``projects/<workspace slug>/**/*.jsonl``, confined by each record's ``cwd``."""

from __future__ import annotations

from collections.abc import Iterator
import os
import re
from typing import Any

from kepos.friction.signals import Event, ToolCall, ToolResult, UserMessage
from kepos.friction.workspace import Workspace

HOST = "claude"
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
PATH_INPUTS = ("file_path", "path", "notebook_path", "cwd", "workdir")
EXIT_CODE = re.compile(r"^Exit code:? (-?\d+)")
REFUSED = "The user doesn't want to proceed with this tool use"
INTERRUPTED = "[Request interrupted by user"
INJECTED = ("<", "[", "Caveat:", "This session is being continued", "Base directory for this skill:")
MAX_SLUG_DEPTH = 12


def slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _names_directory(directory: str, remainder: str, depth: int = 0) -> bool:
    """Whether ``remainder`` is the slug of an existing directory below ``directory``."""

    if not remainder:
        return True
    if depth >= MAX_SLUG_DEPTH:
        return False
    try:
        with os.scandir(directory) as entries:
            children = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
    except OSError:
        return False
    for name in children:
        part = "-" + slug(name)
        if (remainder == part or remainder.startswith(part + "-")) and _names_directory(
            os.path.join(directory, name), remainder[len(part):], depth + 1
        ):
            return True
    return False


def belongs(project: str, workspace: Workspace) -> bool:
    """Whether a project directory is named for a workspace root or a directory inside one."""

    return any(
        project == slug(root) or project.startswith(slug(root) + "-")
        and _names_directory(root, project[len(slug(root)):])
        for root in workspace.roots
    )


def discover(base: str, workspace: Workspace) -> Iterator[str]:
    """Yield transcripts from this workspace's project directories only; others are never opened."""

    projects = os.path.join(base, "projects")
    try:
        names = sorted(os.listdir(projects))
    except OSError:
        return
    for name in names:
        if not belongs(name, workspace):
            continue
        for directory, subdirectories, files in os.walk(os.path.join(projects, name)):
            subdirectories[:] = sorted(d for d in subdirectories if d != "memory")
            yield from (os.path.join(directory, f) for f in sorted(files) if f.endswith(".jsonl"))


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return ""


def _tool_call(block: dict[str, Any], cwd: str, workspace: Workspace) -> ToolCall | None:
    name, arguments, ident = block.get("name"), block.get("input"), block.get("id")
    if not isinstance(name, str) or not isinstance(arguments, dict) or not isinstance(ident, str):
        return None
    paths = [arguments[k] for k in PATH_INPUTS if isinstance(arguments.get(k), str)]
    if not all(workspace.contains(path, cwd) for path in paths):
        return None
    if name == "Bash":
        command = arguments.get("command")
        if not isinstance(command, str) or workspace.command_leaves(command, cwd):
            return None
        return ToolCall(ident, ident, name, "shell", command=command)
    target = workspace.relative(paths[0], cwd) if paths else None
    return ToolCall(ident, ident, name, "edit" if name in EDIT_TOOLS else "other", target=target)


def _tool_result(block: dict[str, Any]) -> ToolResult:
    output = _text(block.get("content"))
    failed = bool(block.get("is_error"))
    refusal = None
    if failed and output.startswith(REFUSED):
        refusal = "rejected-tool-call"
    elif failed and output.startswith(INTERRUPTED):
        refusal = "interrupt"
    code = EXIT_CODE.match(output)
    return ToolResult(str(block.get("tool_use_id")), not failed, int(code[1]) if code else None, output, refusal)


def _user_message(record: dict[str, Any], text: str) -> UserMessage | None:
    excluded = ("isMeta", "isSidechain", "isCompactSummary", "toolUseResult", "sourceToolUseID")
    if any(record.get(key) for key in excluded):
        return None
    occurrence = str(record.get("uuid") or f"{record.get('sessionId')}:{record.get('timestamp')}")
    if text.startswith(INTERRUPTED):
        return UserMessage(occurrence, "", "interrupt")
    if not text.strip() or text.lstrip().startswith(INJECTED):
        return None
    return UserMessage(occurrence, text)


def events(record: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> list[Event]:
    """Return events from one record, or nothing unless that record ran inside the workspace."""

    kind, message, cwd = record.get("type"), record.get("message"), record.get("cwd")
    if kind not in ("user", "assistant") or not isinstance(message, dict) or not isinstance(cwd, str):
        return []
    if not workspace.contains(cwd):
        return []
    memo["in_scope"] = True
    memo.setdefault("session", str(record.get("sessionId", "")))
    content = message.get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
    found: list[Event | None] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if kind == "assistant" and block.get("type") == "tool_use":
            found.append(_tool_call(block, cwd, workspace))
        elif kind == "user" and block.get("type") == "tool_result":
            found.append(_tool_result(block))
        elif kind == "user" and block.get("type") == "text" and isinstance(block.get("text"), str):
            found.append(_user_message(record, block["text"]))
    return [event for event in found if event is not None]
