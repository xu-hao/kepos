"""Synthetic repositories and host transcripts for ``kepos retro`` tests, all under pytest temp dirs."""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import re
from typing import Any

import pytest

from conftest import git, kepos_json, write

_ids = itertools.count(1)
STAMP = "2026-03-01T10:00:00Z"


def commit(repo: Path, subject: str, files: dict[str, str], monkeypatch: pytest.MonkeyPatch,
           at: str = STAMP) -> str:
    """Commit ``files`` with a fixed author and committer date."""

    for relpath, content in files.items():
        write(repo, relpath, content)
        git(["add", relpath], repo)
    monkeypatch.setenv("GIT_AUTHOR_DATE", at)
    monkeypatch.setenv("GIT_COMMITTER_DATE", at)
    git(["commit", "-q", "-m", subject], repo)
    return git(["rev-parse", "HEAD"], repo)


def retro(repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
          *args: str) -> dict[str, Any]:
    code, payload = kepos_json(["retro", *args], repo, capsys, monkeypatch)
    assert code == 0, payload
    return payload


def backlogged(repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
               *args: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Return every smell in ``kepos backlog`` keyed by ``(kind, key)``."""

    code, payload = kepos_json(["backlog", "list", "--all", *args], repo, capsys, monkeypatch)
    assert code == 0, payload
    return {(item["kind"], item["key"]): item for item in payload["items"]}


def by_kind(payload: dict[str, Any], kind: str) -> dict[str, dict[str, Any]]:
    return {item["key"]: item for item in payload["findings"] if item["kind"] == kind}


def counts(payload: dict[str, Any]) -> dict[tuple[str, str], int]:
    return {(item["kind"], item["key"]): item["count"] for item in payload["findings"]}


def jsonl(path: Path, records: list[dict[str, Any]], *, append: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a" if append else "w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(record) + "\n" for record in records)
    return path


def home() -> Path:
    return Path(os.environ["HOME"])


class Claude:
    """Records shaped like Claude Code's project transcripts."""

    def __init__(self, cwd: Path | str, session: str = "session-a") -> None:
        self.cwd = str(cwd)
        self.session = session

    def path(self, project: Path | str | None = None) -> Path:
        slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(project or self.cwd))
        return home() / ".claude" / "projects" / slug / f"{self.session}.jsonl"

    def record(self, kind: str, content: Any, **extra: Any) -> dict[str, Any]:
        return {"type": kind, "cwd": self.cwd, "sessionId": self.session, "timestamp": STAMP,
                "uuid": f"uuid-{next(_ids)}", "message": {"role": kind, "content": content}, **extra}

    def user(self, text: str, **extra: Any) -> dict[str, Any]:
        return self.record("user", text, **extra)

    def tool(self, name: str, arguments: dict[str, Any], output: str = "ok", *, error: bool = False,
             **extra: Any) -> list[dict[str, Any]]:
        ident = f"toolu_{next(_ids)}"
        use = {"type": "tool_use", "id": ident, "name": name, "input": arguments}
        result = {"type": "tool_result", "tool_use_id": ident, "content": output, "is_error": error}
        return [self.record("assistant", [use], **extra), self.record("user", [result], **extra)]

    def bash(self, command: str, code: int = 0, output: str = "", **extra: Any) -> list[dict[str, Any]]:
        text = f"Exit code {code}\n{output}" if code else output
        return self.tool("Bash", {"command": command}, text, error=bool(code), **extra)


class Codex:
    """Records shaped like Codex rollout files."""

    def __init__(self, cwd: Path | str, session: str = "codex-a") -> None:
        self.cwd = str(cwd)
        self.session = session

    def path(self) -> Path:
        return home() / ".codex" / "sessions" / "2026" / "03" / "01" / f"rollout-{self.session}.jsonl"

    def record(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"timestamp": STAMP, "type": kind, "payload": payload}

    def meta(self, **extra: Any) -> dict[str, Any]:
        return self.record("session_meta", {"id": self.session, "cwd": self.cwd, **extra})

    def turn(self, cwd: Path | str) -> dict[str, Any]:
        return self.record("turn_context", {"cwd": str(cwd)})

    def user(self, text: str) -> dict[str, Any]:
        content = [{"type": "input_text", "text": text}]
        return self.record("response_item", {"type": "message", "role": "user", "content": content})

    def item(self, **payload: Any) -> dict[str, Any]:
        return self.record("response_item", payload)

    def shell(self, command: str, code: int = 0, output: str = "", **arguments: Any) -> list[dict[str, Any]]:
        ident = f"call_{next(_ids)}"
        text = f"Chunk ID: abc\nWall time: 0.1 seconds\nProcess exited with code {code}\nOutput:\n{output}"
        return [
            self.item(type="function_call", name="exec_command", call_id=ident,
                      arguments=json.dumps({"cmd": command, **arguments})),
            self.item(type="function_call_output", call_id=ident, output=text),
        ]

    def script(self, source: str, results: list[tuple[int, str]],
               header: str = "Script completed") -> list[dict[str, Any]]:
        ident = f"call_{next(_ids)}"
        blocks = [{"type": "input_text", "text": f"{header}\nWall time 0.2 seconds\nOutput:\n"}]
        blocks += [
            {"type": "input_text", "text": json.dumps({"chunk_id": "c", "exit_code": code, "output": text})}
            for code, text in results
        ]
        return [
            self.item(type="custom_tool_call", name="exec", call_id=ident, input=source),
            self.item(type="custom_tool_call_output", call_id=ident, output=blocks),
        ]


class Antigravity:
    """Conversations shaped like Antigravity's brain transcripts plus prompt history."""

    def __init__(self, base: Path | None = None) -> None:
        self.base = base or home() / ".gemini" / "antigravity-cli"
        self.step = itertools.count()

    def map(self, conversation: str, workspace: Path | str) -> None:
        entry = {"conversationId": conversation, "workspace": str(workspace), "display": "x", "timestamp": 1}
        jsonl(self.base / "history.jsonl", [entry], append=True)

    def path(self, conversation: str) -> Path:
        return self.base / "brain" / conversation / ".system_generated" / "logs" / "transcript.jsonl"

    def record(self, source: str, kind: str, status: str = "DONE", **extra: Any) -> dict[str, Any]:
        return {"step_index": next(self.step), "source": source, "type": kind, "status": status,
                "created_at": STAMP, **extra}

    def user(self, text: str) -> dict[str, Any]:
        content = f"<USER_REQUEST>\n{text}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nx\n</ADDITIONAL_METADATA>"
        return self.record("USER_EXPLICIT", "USER_INPUT", content=content)

    def command(self, command: str, code: int = 0, output: str = "", **arguments: str) -> list[dict[str, Any]]:
        encoded = {name: json.dumps(value) for name, value in {"CommandLine": command, **arguments}.items()}
        call = {"name": "run_command", "args": encoded}
        content = f"Created At: {STAMP}\nCommand exited with code {code}\nOutput:\n{output}"
        return [
            self.record("MODEL", "PLANNER_RESPONSE", tool_calls=[call]),
            self.record("MODEL", "GENERIC", content=content),
        ]
