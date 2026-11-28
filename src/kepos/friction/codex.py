"""Codex rollouts, confined by the session, turn, and per-command working directories."""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
import re
import shlex
from typing import Any

from kepos.friction.codexresults import PATCH_FAILURE, SCRIPT_FAILURE, CommandResult, command_results
from kepos.friction.codexresults import full_text, reports_failure
from kepos.friction.ledger import digest
from kepos.friction.signals import Event, ToolCall, ToolResult, UserMessage
from kepos.friction.workspace import Workspace

HOST = "codex"
SHELL_TOOLS = frozenset({"exec_command", "shell", "shell_command", "container.exec", "local_shell"})
IGNORED_TOOLS = frozenset({"write_stdin", "wait", "update_plan"})
PATH_INPUTS = ("path", "file_path", "workdir", "cwd")
PATCH_TARGET = re.compile(r"(?m)^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$")
WRAPPED_CALL = re.compile(r"tools\.exec_command\(")
LITERAL = r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`)"""
FIELD_NAME = r"""(?:"(?:cmd|workdir)"|'(?:cmd|workdir)'|(?<![\w$.])(?:cmd|workdir))"""
# Strings and comments are consumed whole, so nothing inside them is mistaken for syntax.
JS_TOKEN = re.compile(
    rf"(?P<key>{FIELD_NAME})\s*:\s*(?P<value>{LITERAL}(?=\s*(?:[,}}]|/[/*])))?"
    rf"|(?P<skipped>{LITERAL}|//[^\n]*|/\*(?:[^*]|\*(?!/))*(?:\*/|\Z))"
    r"|(?<=[{,])\s*(?P<short>cmd|workdir)(?=\s*[,}])"
    r"|(?P<spread>\.\.\.)"
    r"|(?P<brace>[{}])"
)
MAX_OBJECT = 20000
INJECTED = ("<", "# AGENTS.md", "# Context from")
MAX_WRAPPERS = 50


def discover(base: str, workspace: Workspace) -> Iterator[str]:
    """Yield rollout files; each is scoped by its ``session_meta`` before anything else is read."""

    for top in ("sessions", "archived_sessions"):
        for directory, subdirectories, files in os.walk(os.path.join(base, top)):
            subdirectories.sort()
            yield from (os.path.join(directory, f) for f in sorted(files) if f.endswith(".jsonl"))


def _literal_value(raw: str | None) -> str | None:
    if raw is None or raw.startswith("`") and "${" in raw:
        return None
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), raw[1:-1])


def _object_fields(source: str) -> dict[str, str | None]:
    """Read ``cmd`` and ``workdir`` from the object literal that opens ``source``.

    A present field is ``None`` when its value cannot be known: computed, shorthand,
    repeated with different values, or (for ``workdir``) possibly supplied by a spread.
    An argument that is not an object literal yields no fields at all.
    """

    fields: dict[str, str | None] = {}
    if not source.lstrip().startswith("{"):
        return fields
    depth, spread = 0, False
    for token in JS_TOKEN.finditer(source[:MAX_OBJECT]):
        if token["brace"]:
            depth += 1 if token["brace"] == "{" else -1
            if depth == 0:
                break
        elif token["spread"]:
            spread = True
        elif depth == 1 and (token["key"] or token["short"]):
            name = (token["key"] or token["short"]).strip("\"'")
            value = _literal_value(token["value"])
            fields[name] = value if fields.get(name, value) == value else None
    if spread:
        fields["workdir"] = None
    return fields


def _shell_call(ident: str, command: Any, workdir: Any, cwd: str, workspace: Workspace) -> ToolCall | None:
    if isinstance(command, list) and all(isinstance(part, str) for part in command):
        wrapped = len(command) >= 3 and command[1] in ("-lc", "-c")
        command = command[2] if wrapped else shlex.join(command)
    if not isinstance(command, str):
        return None
    directory: str | None = cwd
    if workdir:
        if not isinstance(workdir, str) or not workspace.contains(workdir, cwd):
            return None
        directory = workspace.resolve(workdir, cwd)
    if directory is None or workspace.command_leaves(command, directory):
        return None
    return ToolCall(ident, ident, "shell", "shell", command=command)


def _patch_call(ident: str, patch: str, cwd: str, workspace: Workspace) -> ToolCall | None:
    targets = [first or moved for first, moved in PATCH_TARGET.findall(patch)]
    if not targets or not all(workspace.contains(t, cwd) for t in targets):
        return None
    return ToolCall(ident, ident, "apply_patch", "edit", target=workspace.relative(targets[0], cwd))


def _wrapper_calls(ident: str, script: str, memo: dict[str, Any], workspace: Workspace) -> list[ToolCall]:
    """Expand an ``exec`` script into the shell commands (and patch) it runs.

    A command whose text or ``workdir`` is not a literal cannot be confined, so it keeps its
    position (for result alignment) but is never reported.
    """

    slots: list[str | None] = []
    calls: list[ToolCall] = []
    for index, segment in enumerate(WRAPPED_CALL.split(script)[1:]):
        fields = _object_fields(segment)
        command, workdir = fields.get("cmd"), fields.get("workdir")
        call = None
        if command is not None and (workdir is not None or "workdir" not in fields):
            call = _shell_call(f"{ident}#{index}", command, workdir, memo["cwd"], workspace)
        slots.append(call.call_id if call else None)
        if call:
            calls.append(call)
    patch = "tools.apply_patch(" in script
    if patch:
        body = script.replace("\\n", "\n")
        edit = _patch_call(f"{ident}#patch", body, memo["cwd"], workspace)
        patch = edit is not None
        calls.extend([edit] if edit else [])
    wrappers = memo.setdefault("wrappers", {})
    wrappers[ident] = {"slots": slots, "patch": patch}
    while len(wrappers) > MAX_WRAPPERS:
        del wrappers[next(iter(wrappers))]
    return calls


def _function_call(payload: dict[str, Any], ident: str, memo: dict[str, Any], workspace: Workspace) -> list[Any]:
    name = str(payload.get("name") or "local_shell")
    try:
        arguments = json.loads(payload.get("arguments") or "{}")
    except (ValueError, TypeError, RecursionError):
        arguments = {}
    if isinstance(payload.get("action"), dict):
        arguments = payload["action"]
    if not isinstance(arguments, dict) or name in IGNORED_TOOLS:
        return []
    cwd = memo["cwd"]
    if name in SHELL_TOOLS:
        command = arguments.get("cmd") or arguments.get("command")
        workdir = arguments.get("workdir") or arguments.get("working_directory")
        return [_shell_call(ident, command, workdir, cwd, workspace)]
    if name == "apply_patch":
        return [_patch_call(ident, str(arguments.get("input") or arguments.get("patch") or ""), cwd, workspace)]
    paths = [arguments[k] for k in PATH_INPUTS if isinstance(arguments.get(k), str)]
    inside = all(workspace.contains(path, cwd) for path in paths)
    return [ToolCall(ident, ident, name, "other")] if inside else []


def _custom_call(payload: dict[str, Any], ident: str, memo: dict[str, Any], workspace: Workspace) -> list[Any]:
    name, text = str(payload.get("name")), str(payload.get("input") or "")
    if name == "exec":
        return _wrapper_calls(ident, text, memo, workspace)
    if name == "apply_patch":
        return [_patch_call(ident, text, memo["cwd"], workspace)]
    return [ToolCall(ident, ident, name, "other")]


def _command_event(ident: str, result: CommandResult) -> ToolResult:
    # A still-running command resolves as successful: there is no failure to report yet.
    return ToolResult(ident, result.exit_code in (None, 0), result.exit_code, result.output)


def _wrapper_results(wrapper: dict[str, Any], ident: str, output: Any) -> list[Event]:
    slots, results = wrapper["slots"], command_results(output)
    found: list[Event] = []
    if len(slots) == len(results):
        found = [_command_event(slot, result) for slot, result in zip(slots, results, strict=True) if slot]
    elif len(slots) == 1 and slots[0] and results:
        found = [_command_event(slots[0], results[-1])]
    if wrapper["patch"]:
        text = full_text(output)
        failed = PATCH_FAILURE in text or text.startswith(SCRIPT_FAILURE) and not slots
        found.append(ToolResult(f"{ident}#patch", not failed, None, text))
    return found


def _output(payload: dict[str, Any], ident: str, memo: dict[str, Any]) -> list[Event]:
    output = payload.get("output")
    wrapper = memo.get("wrappers", {}).pop(ident, None)
    if wrapper is not None:
        return _wrapper_results(wrapper, ident, output)
    results = command_results(output)
    if results:
        return [_command_event(ident, results[-1])]
    return [ToolResult(ident, not reports_failure(output), None, full_text(output))]


def _user_message(payload: dict[str, Any], record: dict[str, Any], memo: dict[str, Any]) -> list[Event]:
    content = payload.get("content")
    if memo.get("subagent") or not isinstance(content, list):
        return []
    texts = [str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "input_text"]
    text = "\n".join(t for t in texts if t.strip() and not t.lstrip().startswith(INJECTED))
    if not text:
        return []
    return [UserMessage(f"{memo['session']}:{record.get('timestamp')}:{digest(text)}", text)]


def _item(payload: dict[str, Any], record: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> list[Any]:
    kind = payload.get("type")
    if kind == "message":
        return _user_message(payload, record, memo) if payload.get("role") == "user" else []
    ident = payload.get("call_id")
    if not isinstance(ident, str):
        return []
    if kind in ("function_call", "local_shell_call"):
        return _function_call(payload, ident, memo, workspace)
    if kind == "custom_tool_call":
        return _custom_call(payload, ident, memo, workspace)
    if kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
        return _output(payload, ident, memo)
    return []


def _session_meta(payload: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> None:
    cwd = payload.get("cwd")
    memo["cwd"] = cwd if isinstance(cwd, str) else None
    if "session" in memo:
        return
    memo["session"] = str(payload.get("id", ""))
    source = payload.get("source")
    memo["subagent"] = isinstance(source, dict) and "subagent" in source or payload.get("thread_source") == "subagent"
    if isinstance(cwd, str) and workspace.contains(cwd):
        memo["in_scope"] = True


def events(record: dict[str, Any], memo: dict[str, Any], workspace: Workspace) -> list[Event]:
    """Return events from one rollout record while the session and current turn are in scope."""

    payload = record.get("payload")
    if not isinstance(payload, dict):
        return []
    kind = record.get("type")
    if kind == "session_meta":
        _session_meta(payload, memo, workspace)
        return []
    if kind == "turn_context" and isinstance(payload.get("cwd"), str):
        memo["cwd"] = payload["cwd"]
    cwd = memo.get("cwd")
    if not memo.get("in_scope") or not cwd or not workspace.contains(cwd):
        return []
    if kind == "response_item":
        return [event for event in _item(payload, record, memo, workspace) if event is not None]
    if kind == "event_msg" and payload.get("type") == "turn_aborted" and not memo.get("subagent"):
        return [UserMessage(f"{memo['session']}:{record.get('timestamp')}:aborted", "", "interrupt")]
    return []
