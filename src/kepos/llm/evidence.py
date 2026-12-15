"""Collect confined, redacted repository evidence since ``state.llm`` and split into batches."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from kepos.config import Config
from kepos.friction.clock import iso
from kepos.friction.gatelog import mine_gate_logs, resolve_logs
from kepos.friction.githistory import (
    MAX_TIPS, Commit, head_commit, is_test_path, read_commits,
)
from kepos.friction.gitio import git_output, run_git, stream_git
from kepos.friction.redact import redact, safe_text
from kepos.friction.signals import Event, Position, ToolCall, ToolResult, UserMessage, error_line
from kepos.friction.transcripts import mine_transcripts
from kepos.friction.workspace import Workspace
from kepos.tree import matches_any

DEFAULT_MAX_BATCH_BYTES = 64_000
DEFAULT_MAX_BATCHES = 5
MAX_RAW_DIFF_CHARS = 4000
MAX_DIFF_LINES = 16
MAX_DIFF_EXCERPT_CHARS = 1200


@dataclass(frozen=True)
class EvidenceItem:
    """One redacted, confined piece of telemetry with a grounded reference ID."""

    id: str
    source: str
    text: str
    pointer: dict[str, Any]
    at: str | None = None
    occurrence: str = ""


@dataclass(frozen=True)
class EvidenceBatch:
    """One bounded chunk of numbered evidence items ready for prompt rendering."""

    index: int
    items: tuple[EvidenceItem, ...]
    size_bytes: int

    @property
    def sources(self) -> frozenset[str]:
        return frozenset(item.source for item in self.items)

    def by_id(self) -> dict[str, EvidenceItem]:
        return {item.id: item for item in self.items}


@dataclass
class EvidenceBundle:
    """Collected batches, updated LLM cursors, and notes."""

    batches: list[EvidenceBatch] = field(default_factory=list)
    cursors: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    total_items: int = 0


def _source_wanted(config: Config, path: str) -> bool:
    include = config.get("files", "include")
    exclude = config.get("files", "exclude")
    parts = path.split("/")
    excluded = any(matches_any("/".join(parts[: i + 1]), exclude) for i in range(len(parts)))
    return matches_any(path, include) and not excluded


def _existing_commits(workspace: Workspace, shas: list[str]) -> list[str]:
    if not shas:
        return []
    output = git_output(["cat-file", "--batch-check"], workspace.root, "".join(f"{s}\n" for s in shas))
    return [sha for sha, line in zip(shas, output.splitlines(), strict=False) if line.split()[1:2] == ["commit"]]


def _next_tips(workspace: Workspace, head: str, previous: list[str]) -> list[str]:
    kept = [
        tip for tip in previous
        if tip != head and run_git(["merge-base", "--is-ancestor", tip, head], workspace.root).returncode != 0
    ]
    return [head, *kept][:MAX_TIPS]


def _diff_excerpts(workspace: Workspace, revisions: list[str], limit: int,
                   wanted: dict[str, set[str]]) -> dict[str, list[str]]:
    args = [
        "log", "--no-merges", "--reverse", "--date-order", f"--max-count={limit}", "-M", "--no-color",
        "--no-ext-diff", "--no-textconv", *revisions, "-p", "--unified=1", "--src-prefix=a/", "--dst-prefix=b/",
        "--format=%x01%H", "--",
    ]
    raw: dict[str, list[str]] = {}
    sizes: dict[str, int] = {}
    sha, keep = "", False
    for line in stream_git(args, workspace.root):
        if line.startswith("\x01"):
            sha, keep = line[1:].strip(), False
            continue
        if line.startswith("diff --git "):
            keep = False
            continue
        if line.startswith("+++ b/"):
            keep = line[6:].rstrip("\n") in wanted.get(sha, ())
            continue
        if line.startswith("+++ /dev/null"):
            keep = False
            continue
        if not keep or not line.startswith(("@@", "+", "-")) or line.startswith(("+++", "---")):
            continue
        used = sizes.get(sha, 0)
        if used < MAX_RAW_DIFF_CHARS:
            stripped = line.rstrip("\n")
            raw.setdefault(sha, []).append(stripped)
            sizes[sha] = used + len(stripped) + 1
    return raw


def _format_diff(raw_lines: list[str]) -> str:
    if not raw_lines:
        return ""
    # Redact multi-line content first so multi-line secrets (e.g. PEM blocks) cannot leave fragments.
    redacted_block = redact("\n".join(raw_lines))
    cleaned: list[str] = []
    total = 0
    for line in redacted_block.splitlines()[:MAX_DIFF_LINES]:
        piece = safe_text(line, 200)
        if not piece:
            continue
        if total + len(piece) + 1 > MAX_DIFF_EXCERPT_CHARS:
            break
        cleaned.append(piece)
        total += len(piece) + 1
    return "\n".join(cleaned)


def sanitize_pointer(pointer: dict[str, Any]) -> dict[str, Any]:
    """Sanitize and bound every string field of an evidence pointer through ``safe_text``."""

    return {key: safe_text(value, 300) if isinstance(value, str) else value for key, value in pointer.items()}


def _git_item(commit: Commit, sources: list[str], diff_text: str) -> EvidenceItem:
    subject = safe_text(commit.subject, 160)
    shown_files = ", ".join(safe_text(path, 120) for path in sources[:8])
    header = f"[git] {commit.sha[:12]} {subject} | files: {shown_files}"
    text = f"{header}\n{diff_text}" if diff_text else header
    pointer: dict[str, Any] = {"commit": commit.sha[:12], "excerpt": safe_text(commit.subject, 120)}
    if sources:
        pointer["path"] = sources[0]
    return EvidenceItem("", "git", text, sanitize_pointer(pointer), iso(commit.committed), f"git\x1f{commit.identity}")


def collect_git_evidence(workspace: Workspace, config: Config, cursor: dict[str, Any], *, limit: int,
                         window: list[str] | None) -> tuple[list[EvidenceItem], dict[str, Any], list[str]]:
    if not workspace.is_git:
        return [], cursor, []
    head = head_commit(workspace)
    if head is None:
        return [], cursor, []
    recorded = list(cursor.get("tips", []))
    if window is None and recorded[:1] == [head]:
        return [], cursor, []
    tips = _existing_commits(workspace, recorded)
    revisions = window if window is not None else [head, *(["--not", *tips] if tips else [])]
    commits = read_commits(workspace, revisions, limit)
    new_cursor = {"last_commit_sha": head, "tips": _next_tips(workspace, head, tips)}
    if not commits:
        return [], new_cursor, []
    commit_sources: dict[str, list[str]] = {}
    for commit in commits:
        sources = [path for path in commit.files if _source_wanted(config, path) and not is_test_path(path)]
        if sources:
            commit_sources[commit.sha] = sources
    if not commit_sources:
        return [], new_cursor, []
    wanted = {sha: set(paths) for sha, paths in commit_sources.items()}
    diffs = _diff_excerpts(workspace, revisions, limit, wanted)
    items = [
        _git_item(commit, commit_sources[commit.sha], _format_diff(diffs.get(commit.sha, [])))
        for commit in commits if commit.sha in commit_sources
    ]
    return items, new_cursor, []


def collect_gate_evidence(workspace: Workspace, config: Config, flag_logs: list[str], root: Path,
                          cursor: dict[str, Any], since: float | None) -> tuple[
                              list[EvidenceItem], dict[str, Any], list[str]
                          ]:
    paths, _ = resolve_logs(flag_logs, config.get("retro", "gate_logs"), root, Path.cwd())
    result = mine_gate_logs(workspace, paths, cursor, since=since)
    items: list[EvidenceItem] = []
    for obs in result.observations:
        pointer = sanitize_pointer(obs.evidence)
        log = safe_text(str(pointer.get("log", "")), 160)
        line = pointer.get("line", 0)
        excerpt = safe_text(str(pointer.get("excerpt", "")), 240)
        key = safe_text(obs.key, 160)
        text = f"[gate:{obs.kind}] {key} ({log}:{line}) :: {excerpt}"
        items.append(EvidenceItem("", "gate_logs", text, pointer, obs.at, obs.occurrence))
    return items, result.cursor, []


class _TranscriptCollector:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.items: list[EvidenceItem] = []

    def handle(self, event: Event, position: Position, memo: dict[str, Any]) -> None:
        if isinstance(event, ToolCall):
            self._call(event, position)
        elif isinstance(event, ToolResult):
            self._result(event, position, memo)
        else:
            self._user(event, position, memo)

    def _label(self, position: Position) -> str:
        return f"{position.host}:{str(position.session)[:8]}:{position.line}"

    def _call(self, call: ToolCall, position: Position) -> None:
        if call.category != "edit" or not call.target:
            return
        tool = self.workspace.excerpt(call.tool, 60)
        target = self.workspace.excerpt(call.target, 200)
        text = safe_text(f"[transcript:edit] {self._label(position)} {tool} {target}", 320)
        pointer = sanitize_pointer(position.evidence(tool=tool, target=target))
        occ = f"transcript\x1f{position.host}\x1f{call.occurrence}\x1fedit"
        self.items.append(EvidenceItem("", "transcripts", text, pointer, position.at, occ))

    def _result(self, result: ToolResult, position: Position, memo: dict[str, Any]) -> None:
        info = memo.get("pending", {}).get(result.call_id)
        if info is None:
            return
        if result.refusal:
            tool = safe_text(str(info.get("tool", "")), 60)
            text = safe_text(f"[transcript:refusal] {self._label(position)} {tool}: {result.refusal}", 320)
            pointer = sanitize_pointer(position.evidence(tool=tool, excerpt=result.refusal))
            occ = f"transcript\x1f{position.host}\x1f{info['occurrence']}\x1frefusal"
            self.items.append(EvidenceItem("", "transcripts", text, pointer, position.at, occ))
            return
        benign = info.get("predicate") and result.exit_code == 1
        if result.ok or benign:
            return
        err = self.workspace.excerpt(error_line(result.output), 200)
        if info.get("category") == "shell":
            cmd = safe_text(str(info.get("command", "")), 120)
            text = safe_text(
                f"[transcript:failed-command] {self._label(position)} `{cmd}` exit={result.exit_code}: {err}", 360
            )
            pointer = sanitize_pointer(position.evidence(command=cmd, exit_code=result.exit_code, excerpt=err))
            occ = f"transcript\x1f{position.host}\x1f{info['occurrence']}\x1fcommand-failure"
        else:
            tool = safe_text(str(info.get("tool", "")), 60)
            target = safe_text(str(info.get("target", "")), 160)
            where = f"{tool} {target}".strip()
            text = safe_text(f"[transcript:tool-error] {self._label(position)} {where}: {err}", 360)
            pointer = sanitize_pointer(position.evidence(tool=tool, excerpt=err))
            occ = f"transcript\x1f{position.host}\x1f{info['occurrence']}\x1ftool-error"
        self.items.append(EvidenceItem("", "transcripts", text, pointer, position.at, occ))

    def _user(self, message: UserMessage, position: Position, memo: dict[str, Any]) -> None:
        if message.signal is None and memo.get("user_turns", 0) == 0:
            return
        excerpt = self.workspace.excerpt(message.text, 240) if message.text else safe_text(str(message.signal), 120)
        if not excerpt:
            return
        text = safe_text(f"[transcript:user-followup] {self._label(position)}: {excerpt}", 360)
        pointer = sanitize_pointer(position.evidence(excerpt=excerpt))
        occ = f"transcript\x1f{position.host}\x1f{message.occurrence}\x1fuser-followup"
        self.items.append(EvidenceItem("", "transcripts", text, pointer, position.at, occ))


def collect_transcript_evidence(workspace: Workspace, use_transcripts: bool, transcript_dirs: list[str],
                                cursor: dict[str, Any], *, now: float, since: float | None) -> tuple[
                                    list[EvidenceItem], dict[str, Any], list[str]
                                ]:
    if not use_transcripts:
        return [], cursor, []
    collector = _TranscriptCollector(workspace)
    result = mine_transcripts(
        workspace, cursor, now=now, directories=transcript_dirs or None, since=since, on_event=collector.handle,
    )
    items = collector.items
    if since is not None:
        floor = iso(since)
        items = [item for item in items if item.at is not None and item.at >= floor]
    return items, result.cursor, []


def _item_bytes(item: EvidenceItem) -> int:
    return len(f"[{item.id}] {item.text}\n".encode("utf-8"))


def _trim_item(item: EvidenceItem, limit: int) -> EvidenceItem:
    prefix = f"[{item.id}] "
    budget = max(32, limit - len(prefix.encode("utf-8")) - 4)
    encoded = item.text.encode("utf-8")
    if len(encoded) <= budget:
        return item
    trimmed = encoded[:budget].decode("utf-8", errors="ignore").rstrip() + "…"
    return replace(item, text=trimmed)


def chunk_evidence(items: list[EvidenceItem], *, max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES,
                   max_batches: int = DEFAULT_MAX_BATCHES) -> tuple[list[EvidenceBatch], list[str]]:
    """Assign sequential E1..En IDs and pack items into bounded batches."""

    numbered = [replace(item, id=f"E{index}") for index, item in enumerate(items, 1)]
    if not numbered:
        return [], []
    batches: list[EvidenceBatch] = []
    current: list[EvidenceItem] = []
    current_bytes = 0
    included = 0
    for raw_item in numbered:
        item = _trim_item(raw_item, max_batch_bytes)
        size = _item_bytes(item)
        if current and current_bytes + size > max_batch_bytes:
            batches.append(EvidenceBatch(len(batches) + 1, tuple(current), current_bytes))
            if len(batches) >= max_batches:
                break
            current, current_bytes = [], 0
        current.append(item)
        current_bytes += size
        included += 1
    else:
        if current and len(batches) < max_batches:
            batches.append(EvidenceBatch(len(batches) + 1, tuple(current), current_bytes))
    notes: list[str] = []
    if included < len(numbered):
        notes.append(
            f"llm: truncated evidence to {max_batches} batch(es) ({included} of {len(numbered)} evidence item(s))"
        )
    return batches, notes


def collect_evidence(workspace: Workspace, config: Config, llm_state: dict[str, Any], *,
                     root: Path, flag_logs: list[str], use_transcripts: bool, transcript_dirs: list[str],
                     max_commits: int, now: float, window_revisions: list[str] | None,
                     since: float | None, max_batch_bytes: int = DEFAULT_MAX_BATCH_BYTES,
                     max_batches: int = DEFAULT_MAX_BATCHES) -> EvidenceBundle:
    """Collect all new redacted evidence since ``llm_state`` (or ``since``) across all three sources."""

    git_items, git_cursor, git_notes = collect_git_evidence(
        workspace, config, llm_state.get("git", {}), limit=max_commits, window=window_revisions,
    )
    gate_items, gate_cursor, gate_notes = collect_gate_evidence(
        workspace, config, flag_logs, root, llm_state.get("gate_logs", {}), since,
    )
    tx_items, tx_cursor, tx_notes = collect_transcript_evidence(
        workspace, use_transcripts, transcript_dirs, llm_state.get("transcripts", {}), now=now, since=since,
    )
    all_items = [*git_items, *gate_items, *tx_items]
    batches, chunk_notes = chunk_evidence(all_items, max_batch_bytes=max_batch_bytes, max_batches=max_batches)
    cursors = {"git": git_cursor, "gate_logs": gate_cursor, "transcripts": tx_cursor}
    return EvidenceBundle(batches, cursors, [*git_notes, *gate_notes, *tx_notes, *chunk_notes], len(all_items))
