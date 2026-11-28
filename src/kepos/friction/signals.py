"""Host-neutral friction signals from one agent session's tool calls, results, and user messages.

Session memory persists between scans, so it holds only hashes and sanitized excerpts,
never raw commands or output.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Any

from kepos.friction.commands import expected_failure, signature, strip_heredocs
from kepos.friction.ledger import Observation, digest
from kepos.friction.redact import ANSI
from kepos.friction.workspace import Workspace

LOOP_LENGTH = 3
MAX_PENDING = 200
MAX_FAILED = 100
MAX_CORRECTION_CHARS = 600

BOILERPLATE = re.compile(
    r"(?i)^(?:exit code:? -?\d+|chunk id:.*|wall time:?.*|process exited with code.*|output:|created at:.*|"
    r"completed at:.*|script (?:completed|failed).*|total output lines:.*|(?:the )?command (?:completed|failed).*|"
    r"(?:\d+: )?command exited with code.*)$"
)
ERRORISH = re.compile(r"(?i)error|fail|fatal|denied|not found|no such|refus|cannot|can't|invalid|traceback|abort")
TOOL_ERROR_TAG = re.compile(r"</?tool_use_error>")

# Ordered: the most specific category wins.
CORRECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("revert-request", re.compile(r"(?i)\b(?:revert|undo|roll ?back)\s+(?:that|this|it|your|the|those|these)\b")),
    ("not-what-was-asked", re.compile(
        r"(?i)\bi (?:did not|didn'?t) (?:ask|say|want|mean)\b|\bnot what i (?:asked|meant|wanted|said)\b")),
    ("repeated-instruction", re.compile(
        r"(?i)\bi (?:already |just )?(?:told|asked) you\b|\bas i (?:already )?said\b|\bi already said\b")),
    ("still-broken", re.compile(
        r"(?i)\bstill (?:broken|failing|fails|wrong|not (?:working|fixed|passing))\b|"
        r"\b(?:that|it) (?:didn'?t|doesn'?t|does not|did not) (?:work|fix)\b")),
    ("wrong-result", re.compile(
        r"(?i)^(?:no[,.!]|nope\b|wrong\b)|\b(?:that'?s|that is|this is|you'?re|you are) "
        r"(?:wrong|incorrect|not (?:right|correct))\b")),
    ("stop-request", re.compile(r"(?i)^(?:stop\b|don'?t\b|do not\b|please (?:stop|don'?t)\b)|\bstop doing\b")),
)


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    occurrence: str
    tool: str
    category: str
    command: str | None = None
    target: str | None = None


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    ok: bool
    exit_code: int | None = None
    output: str = ""
    refusal: str | None = None


@dataclass(frozen=True)
class UserMessage:
    occurrence: str
    text: str
    signal: str | None = None


Event = ToolCall | ToolResult | UserMessage


@dataclass(frozen=True)
class Position:
    """Where an event was read: the evidence pointer shared by its observations."""

    host: str
    transcript: str
    session: str
    line: int
    at: str | None

    def evidence(self, **extra: Any) -> dict[str, Any]:
        pointer = {"host": self.host, "transcript": self.transcript, "session": self.session, "line": self.line}
        return {**pointer, **{k: v for k, v in extra.items() if v not in (None, "")}}


def classify_correction(text: str) -> str | None:
    """Return the correction category of a short user follow-up, if it reads as one."""

    stripped = text.strip()
    if not stripped or len(stripped) > MAX_CORRECTION_CHARS:
        return None
    return next((name for name, pattern in CORRECTIONS if pattern.search(stripped)), None)


def error_line(output: str) -> str:
    """Pick the most informative line of failed tool output."""

    text = TOOL_ERROR_TAG.sub("", ANSI.sub("", output[:20000]))
    stripped = (line.strip()[:2000] for line in text.splitlines())
    lines = [line for line in stripped if line and not BOILERPLATE.match(line)]
    return next((line for line in lines if ERRORISH.search(line)), lines[0] if lines else "")


def error_class(excerpt: str) -> str:
    """Generalize an already sanitized error line so repeats cluster together."""

    text = re.sub(r"([\"'`]).*?\1", "…", excerpt)
    return re.sub(r"\d+", "N", text)[:80] or "unspecified error"


class SessionTracker:
    """Turn one session's event stream into observations, updating its persisted ``memo``."""

    def __init__(self, workspace: Workspace, memo: dict[str, Any]) -> None:
        self.workspace = workspace
        self.pending: dict[str, Any] = memo.setdefault("pending", {})
        self.failed: dict[str, str] = memo.setdefault("failed", {})
        self.streak: list[str] = memo.setdefault("streak", [])
        self.memo = memo

    def handle(self, event: Event, position: Position) -> list[Observation]:
        if isinstance(event, ToolCall):
            return self._call(event, position)
        if isinstance(event, ToolResult):
            return self._result(event, position)
        return self._user(event, position)

    def _observe(self, kind: str, key: str, occurrence: str, position: Position, **evidence: Any) -> Observation:
        return Observation("transcript", kind, key, f"{position.host}\x1f{occurrence}\x1f{kind}",
                           position.evidence(**evidence), position.at)

    def _call(self, call: ToolCall, position: Position) -> list[Observation]:
        info: dict[str, Any] = {"tool": call.tool, "category": call.category, "occurrence": call.occurrence}
        found = []
        if call.category == "shell":
            command = call.command or ""
            name = signature(command)
            if name is None:
                return []
            excerpt = self.workspace.excerpt(strip_heredocs(command), 120)
            info.update(sig=self.workspace.excerpt(name, 80), hash=digest(" ".join(command.split())),
                        command=excerpt, predicate=expected_failure(command, 1))
            if info["hash"] in self.failed:
                found.append(self._observe("command-retry", info["sig"], call.occurrence, position, command=excerpt))
        elif call.target:
            info["target"] = self.workspace.excerpt(call.target, 200)
        self.pending[call.call_id] = info
        while len(self.pending) > MAX_PENDING:
            del self.pending[next(iter(self.pending))]
        return found

    def _result(self, result: ToolResult, position: Position) -> list[Observation]:
        info = self.pending.pop(result.call_id, None)
        if info is None:
            return []
        if result.refusal:
            return [self._observe("user-correction", result.refusal, info["occurrence"], position,
                                  tool=info["tool"])]
        benign = info.get("predicate") and result.exit_code == 1
        if result.ok or benign:
            self.streak.clear()
            self.failed.pop(info.get("hash", ""), None)
            return []
        return [self._failure(info, result, position), *self._loop(info, position)]

    def _failure(self, info: dict[str, Any], result: ToolResult, position: Position) -> Observation:
        excerpt = self.workspace.excerpt(error_line(result.output))
        occurrence = info["occurrence"]
        if info["category"] == "shell":
            self.failed[info["hash"]] = info["sig"]
            while len(self.failed) > MAX_FAILED:
                del self.failed[next(iter(self.failed))]
            return self._observe("command-failure", info["sig"], occurrence, position, command=info["command"],
                                 exit_code=result.exit_code, excerpt=excerpt)
        tool = self.workspace.excerpt(info["tool"], 60)
        if info["category"] == "edit":
            return self._observe("edit-retry", info.get("target") or tool, occurrence, position, tool=tool,
                                 excerpt=excerpt)
        return self._observe("tool-error", f"{tool}: {error_class(excerpt)}", occurrence, position, excerpt=excerpt)

    def _loop(self, info: dict[str, Any], position: Position) -> list[Observation]:
        self.streak.append(info.get("sig") or self.workspace.excerpt(info["tool"], 60))
        if len(self.streak) != LOOP_LENGTH:
            del self.streak[LOOP_LENGTH + 1:]
            return []
        dominant = Counter(self.streak).most_common(1)[0][0]
        return [self._observe("tool-error-loop", dominant, info["occurrence"], position,
                              excerpt=f"{LOOP_LENGTH} consecutive failed tool calls: {', '.join(self.streak)}")]

    def _user(self, message: UserMessage, position: Position) -> list[Observation]:
        turns = self.memo.get("user_turns", 0)
        category = message.signal
        if category is None:
            self.memo["user_turns"] = turns + 1
            # The opening message states the task; only follow-ups can correct the agent.
            category = classify_correction(message.text) if turns else None
        if category is None:
            return []
        excerpt = "" if message.signal else self.workspace.excerpt(message.text, 120)
        return [self._observe("user-correction", category, message.occurrence, position, excerpt=excerpt)]
