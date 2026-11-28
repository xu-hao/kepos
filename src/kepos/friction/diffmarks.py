"""Net inline suppressions introduced by each commit.

Zero-context patches only nominate files. Each nominated file is then counted before and
after with the same counter as ``kepos check``, so string literals (including multi-line
ones) never count in Python and both commands agree on what a suppression is.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

from kepos.friction.gitio import read_blobs
from kepos.measure import count_suppressions
from kepos.suppressions import TEXT_PATTERNS

# One changed file in one commit: ``(sha, path before, path after)``.
Change = tuple[str, str | None, str | None]


class _FileDiff:
    def __init__(self) -> None:
        self.before: str | None = None
        self.after: str | None = None
        self.touched = False
        self.added = False
        self.in_hunk = False

    def header(self, line: str) -> None:
        value = line[4:].rstrip("\t\r\n").strip('"')
        path = None if value == "/dev/null" else value[2:]
        if line.startswith("---"):
            self.before = path
        else:
            self.after = path

    def body(self, line: str) -> None:
        if line[:1] in ("+", "-") and any(pattern.search(line) for pattern in TEXT_PATTERNS.values()):
            self.touched = True
            self.added = self.added or line[0] == "+"


def nominate(lines: Iterable[str], wanted: Callable[[str], bool]) -> list[Change]:
    """Return changed files worth counting from ``git log -p`` output.

    Commit boundaries are lines starting with ``\\x01`` followed by the commit id. A commit
    qualifies when it adds a marker-like line; then every file whose marker-like lines
    changed is returned, so that markers moved between files cancel out.
    """

    commits: dict[str, list[_FileDiff]] = {}
    files: list[_FileDiff] = []
    current = _FileDiff()
    for line in lines:
        if line.startswith("\x01"):
            files = commits.setdefault(line[1:].strip(), [])
            current = _FileDiff()
        elif line.startswith("diff --git "):
            current = _FileDiff()
            files.append(current)
        elif line.startswith("@@"):
            current.in_hunk = True
        elif current.in_hunk:
            current.body(line)
        elif line.startswith(("--- ", "+++ ")):
            current.header(line)
    return [
        (sha, diff.before, diff.after)
        for sha, diffs in commits.items()
        if any(diff.added for diff in diffs)
        for diff in diffs
        if diff.touched and wanted(diff.after or diff.before or "")
    ]


def _count(path: str | None, data: bytes | None) -> Counter[str]:
    if path is None or data is None or b"\0" in data[:8192]:
        return Counter()
    return count_suppressions(path, data.decode("utf-8", errors="replace"))


def suppression_deltas(repo: Path, changes: list[Change]) -> dict[str, Counter[tuple[str, str]]]:
    """Return ``{sha: {(kind, path): count after - count before}}`` for nominated changes."""

    specs: list[str] = []
    for sha, before, after in changes:
        # A newline never names a blob, so it stands for "this side does not exist".
        specs += [f"{sha}^:{before}" if before else "\n", f"{sha}:{after}" if after else "\n"]
    blobs = read_blobs(repo, specs) if specs else []
    deltas: dict[str, Counter[tuple[str, str]]] = {}
    for index, (sha, before, after) in enumerate(changes):
        old, new = _count(before, blobs[2 * index]), _count(after, blobs[2 * index + 1])
        for kind in sorted(set(old) | set(new)):
            deltas.setdefault(sha, Counter())[(kind, after or before or "")] += new[kind] - old[kind]
    return deltas


def net_additions(counts: Counter[tuple[str, str]]) -> list[tuple[str, int, str]]:
    """Return ``(kind, net, heaviest path)`` for kinds whose commit-wide count grew.

    Netting across files means a marker moved between files is not a new suppression.
    """

    found = []
    for kind in sorted({kind for kind, _ in counts}):
        per_file = {path: n for (k, path), n in counts.items() if k == kind}
        total = sum(per_file.values())
        if total > 0:
            heaviest = max(sorted(per_file), key=per_file.__getitem__)
            found.append((kind, total, heaviest))
    return found
