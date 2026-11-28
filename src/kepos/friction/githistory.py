"""Mine commit history: fix/revert hotspots, fixup bursts, distant co-change, and added suppressions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import combinations
import re
from typing import Any

from kepos.config import Config
from kepos.friction.clock import iso
from kepos.friction.diffmarks import net_additions, nominate, suppression_deltas
from kepos.friction.gitio import git_output, run_git, stream_git
from kepos.friction.ledger import Observation
from kepos.friction.redact import safe_text
from kepos.friction.workspace import Workspace
from kepos.tree import matches_any

FIXUP = re.compile(r"^(?:fixup|squash|amend)!\s")
REVERT = re.compile(r"(?i)^revert\b")
FIX = re.compile(r"(?i)^(?:fix|bugfix|hotfix)(?:\([^)]*\))?!?:|\b(?:fix(?:es|ed|ing)?|bug-?fix|hot-?fix|regression)\b")
TEST_NAME = re.compile(r"^(?:test_.*\.py|.*_test\.(?:py|go|rb)|.*\.(?:test|spec)\.[cm]?[jt]sx?|conftest\.py)$")
TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testing"})
CONTAINERS = frozenset({"src", "lib", "libs", "packages", "apps", "services", "crates", "pkg", "internal", "cmd"})

BURST_WINDOW_SECONDS = 24 * 3600
MAX_COUPLED_FILES = 12
MAX_TIPS = 20


@dataclass
class Commit:
    sha: str
    committed: int
    authored: int
    subject: str
    files: list[str] = field(default_factory=list)

    @property
    def identity(self) -> str:
        """Stable across rebases and cherry-picks, so rewritten history is not counted twice."""

        return "\x1f".join([str(self.authored), self.subject, *sorted(self.files)])


@dataclass
class HistoryResult:
    observations: list[Observation] = field(default_factory=list)
    commits: int = 0
    cursor: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


def classify_subject(subject: str) -> str | None:
    """Return ``fixup``, ``revert``, ``fix``, or ``None`` for a commit subject."""

    if FIXUP.match(subject):
        return "fixup"
    if REVERT.match(subject):
        return "revert"
    return "fix" if FIX.search(subject) else None


def is_test_path(path: str) -> bool:
    *directories, name = path.split("/")
    return bool(TEST_NAME.match(name)) or not TEST_DIRS.isdisjoint(directories)


def _module(path: str) -> list[str]:
    parts = path.split("/")[:-1]
    return parts[1:] if parts and parts[0] in CONTAINERS else parts


def distant(first: str, second: str) -> bool:
    """Whether two files sit in separate module trees that share at most one directory level."""

    left, right = _module(first), _module(second)
    shared = 0
    for one, other in zip(left, right, strict=False):  # stops at the shorter module path
        if one != other:
            break
        shared += 1
    # Ancestor directories (including the same directory) are one module.
    return shared < min(len(left), len(right)) and shared <= 1


def _source_filter(config: Config) -> Callable[[str], bool]:
    include = config.get("files", "include")
    exclude = config.get("files", "exclude")

    def wanted(path: str) -> bool:
        parts = path.split("/")
        excluded = any(matches_any("/".join(parts[: i + 1]), exclude) for i in range(len(parts)))
        return matches_any(path, include) and not excluded

    return wanted


def _log_args(revisions: list[str], limit: int) -> list[str]:
    return ["log", "--no-merges", "--reverse", "--date-order", f"--max-count={limit}", "-M", "--no-color",
            "--no-ext-diff", "--no-textconv", *revisions]


def read_commits(workspace: Workspace, revisions: list[str], limit: int) -> list[Commit]:
    arguments = _log_args(revisions, limit) + ["--name-only", "-z", "--format=%x01%H%x00%ct%x00%at%x00%s%x00", "--"]
    commits = []
    for chunk in git_output(arguments, workspace.root).split("\x01")[1:]:
        sha, committed, authored, subject, *names = chunk.split("\0")
        files = [name.lstrip("\n") for name in names if name.strip("\n")]
        commits.append(Commit(sha, int(committed), int(authored), subject, files))
    return commits


def _evidence(commit: Commit, path: str | None) -> dict[str, Any]:
    evidence: dict[str, Any] = {"commit": commit.sha[:12], "excerpt": safe_text(commit.subject, 120)}
    if path is not None:
        evidence["path"] = path
    return evidence


def _observe(commit: Commit, kind: str, key: str, path: str | None, *, amount: int = 1,
             tags: tuple[str, ...] = ()) -> Observation:
    return Observation("git", kind, key, f"{kind}\x1f{key}\x1f{commit.identity}", _evidence(commit, path),
                       iso(commit.committed), amount, tags)


def _churn(commit: Commit, sources: list[str], stats: dict[str, list[int]]) -> list[Observation]:
    """Update per-file touch statistics and report fix-class churn."""

    category = classify_subject(commit.subject)
    found = []
    for path in sources:
        touches, last = stats.get(path) or (0, None)
        if category is not None:
            found.append(_observe(commit, "fix-hotspot", path, path, tags=(category,)))
            if last is not None and 0 <= commit.committed - last <= BURST_WINDOW_SECONDS:
                found.append(_observe(commit, "fixup-burst", path, path))
        stats[path] = [touches + 1, commit.committed]
    return found


def _coupling(commit: Commit, sources: list[str]) -> list[Observation]:
    if not 2 <= len(sources) <= MAX_COUPLED_FILES:
        return []
    return [
        _observe(commit, "co-change", f"{first} <-> {second}", first)
        for first, second in combinations(sorted(sources), 2)
        if distant(first, second)
    ]


def _suppressions(commit: Commit, counts: Counter[tuple[str, str]], kinds: tuple[str, ...]) -> list[Observation]:
    return [
        _observe(commit, "suppression-added", kind, path, amount=net)
        for kind, net, path in net_additions(counts)
        if kind in kinds
    ]


def _existing(workspace: Workspace, shas: list[str]) -> list[str]:
    if not shas:
        return []
    output = git_output(["cat-file", "--batch-check"], workspace.root, "".join(f"{s}\n" for s in shas))
    return [sha for sha, line in zip(shas, output.splitlines(), strict=False) if line.split()[1:2] == ["commit"]]


def _next_tips(workspace: Workspace, head: str, previous: list[str]) -> list[str]:
    """Remember scanned heads, dropping any already reachable from the new one."""

    kept = [
        tip for tip in previous
        if tip != head and run_git(["merge-base", "--is-ancestor", tip, head], workspace.root).returncode != 0
    ]
    return [head, *kept][:MAX_TIPS]


def head_commit(workspace: Workspace) -> str | None:
    proc = run_git(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], workspace.root)
    return proc.stdout.strip() if proc.returncode == 0 else None


def mine_history(workspace: Workspace, config: Config, cursor: dict[str, Any], *, limit: int,
                 window: list[str] | None = None) -> HistoryResult:
    """Mine commits not reachable from any previously scanned head (or exactly ``window``)."""

    head = head_commit(workspace)
    if head is None:
        return HistoryResult(cursor=cursor, notes=["git: no commits yet"])
    recorded = list(cursor.get("tips", []))
    if window is None and recorded[:1] == [head]:
        return HistoryResult(cursor=cursor)
    tips = _existing(workspace, recorded)
    result = HistoryResult()
    if len(tips) < len(recorded):
        result.notes.append("git: a previously scanned commit no longer exists (history was rewritten)")
    revisions = window if window is not None else [head, *(["--not", *tips] if tips else [])]
    commits = read_commits(workspace, revisions, limit)
    if len(commits) == limit:
        result.notes.append(f"git: mined the newest {limit} commits only (--max-commits)")
    stats = {path: list(value) for path, value in cursor.get("files", {}).items()}
    _mine(workspace, config, commits, (revisions, limit), stats, result)
    result.cursor = {"last_commit_sha": head, "tips": _next_tips(workspace, head, tips), "files": stats}
    return result


def _mine(workspace: Workspace, config: Config, commits: list[Commit], selection: tuple[list[str], int],
          stats: dict[str, list[int]], result: HistoryResult) -> None:
    result.commits = len(commits)
    if not commits:
        return
    wanted = _source_filter(config)
    arguments = _log_args(*selection) + ["-p", "--unified=0", "--src-prefix=a/", "--dst-prefix=b/",
                                         "--format=%x01%H", "--"]
    changes = nominate(stream_git(arguments, workspace.root), wanted)
    marks = suppression_deltas(workspace.root, changes)
    kinds = config.get("suppressions", "kinds")
    for commit in commits:
        sources = [path for path in commit.files if wanted(path) and not is_test_path(path)]
        result.observations += _churn(commit, sources, stats)
        result.observations += _coupling(commit, sources)
        result.observations += _suppressions(commit, marks.get(commit.sha, Counter()), kinds)
