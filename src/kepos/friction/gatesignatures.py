"""Parse gate output into runs: failing signatures, passes, reruns, retry markers, and slow checks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re

SESSION_START = re.compile(r"^=+ test session starts =+$")
SLOW_TEST_SECONDS = 10.0
SLOW_RUN_SECONDS = 300.0
MAX_LINE = 2000

Match = re.Match[str]


def _lint(match: Match) -> str:
    return f"lint {match['code']} {match['path']}"


def _mypy(match: Match) -> str:
    rule = match["code"] or re.sub(r"\"[^\"]*\"|\d+", "_", match["message"])[:60]
    return f"mypy {rule} {match['path']}"


# Single-line failure formats. Line and column numbers are left out so signatures survive edits.
FAILURES: tuple[tuple[re.Pattern[str], Callable[[Match], str]], ...] = (
    (re.compile(r"^(?:FAILED|ERROR) (?P<id>[^\s\[]+\.py(?:::[^\s\[]+)?(?:\[.*?\])?)(?: - .*)?$"),
     lambda m: f"pytest {m['id']}"),
    (re.compile(r"^(?:FAIL|ERROR): (?P<name>\w+) \((?P<owner>[\w.]+)\)"),
     lambda m: f"unittest {m['owner'].removesuffix('.' + m['name'])}.{m['name']}"),
    (re.compile(r"^(?P<path>[^\s:()]+\.pyi?):\d+:(?:\d+:)? error: (?P<message>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$"),
     _mypy),
    (re.compile(r"^(?P<path>[^\s:()]+\.\w+):\d+:\d+: (?P<code>[A-Z]{1,5}\d{1,5}) "), _lint),
    (re.compile(r"^\s*(?P<path>[^\s:()]+):\d+:\d+ - error: .*?\((?P<code>report\w+)\)$"),
     lambda m: f"pyright {m['code']} {m['path']}"),
    (re.compile(r"^(?P<path>[^\s:()]+\.[cm]?[jt]sx?)(?:\(\d+,\d+\):|:\d+:\d+ -) error (?P<code>TS\d+)"),
     lambda m: f"tsc {m['code']} {m['path']}"),
    (re.compile(r"^\s*--- FAIL: (?P<name>\S+)"), lambda m: f"go-test {m['name']}"),
    (re.compile(r"^test (?P<name>\S+) \.\.\. FAILED$"), lambda m: f"cargo-test {m['name']}"),
    (re.compile(r"^error\[(?P<code>E\d{4})\]"), lambda m: f"rustc {m['code']}"),
    (re.compile(r"^\s*● (?P<name>.+ › .+)$"), lambda m: f"jest {m['name'].strip()}"),
    (re.compile(r"^VIOLATION (?P<rule>[\w-]+) (?P<path>[^\s:]+(?:::[\w.]+)?)"),
     lambda m: f"kepos {m['rule']} {m['path']}"),
    (re.compile(r"^make(?:\[\d+\])?: \*\*\* \[(?:[^\]:]+:\d+: )?(?P<target>[^\]]+)\] Error \d+"),
     lambda m: f"make {m['target']}"),
)
RUFF_CODE = re.compile(r"^(?P<code>[A-Z]{1,5}\d{2,5}) ")
RUFF_LOCATION = re.compile(r"^\s*--> (?P<path>[^\s:]+):\d+:\d+")
ESLINT_FILE = re.compile(r"^(?P<path>\S+\.[cm]?[jt]sx?)$")
ESLINT_ERROR = re.compile(r"^\s+\d+:\d+\s+error\s+.*?\s{2,}(?P<rule>[@\w/-]+)$")

OUTCOME = re.compile(r"^(?P<id>\S+\.py::\S+) (?P<outcome>PASSED|FAILED|ERROR|RERUN)\b")
XDIST_OUTCOME = re.compile(r"^\[gw\d+\].*?\b(?P<outcome>PASSED|FAILED|ERROR|RERUN) (?P<id>\S+\.py::\S+)")
RERUN_SUMMARY = re.compile(r"^RERUN (?P<id>\S+\.py::\S+)")
GO_PASS = re.compile(r"^\s*--- PASS: (?P<id>\S+)")
DURATION = re.compile(r"^(?P<seconds>\d+(?:\.\d+)?)s (?:call|setup|teardown) +(?P<id>\S+)")
RUN_SUMMARY = re.compile(r"^(?:=+ )?(?P<counts>\d+ (?:passed|failed|errors?|skipped)\b.*?) in "
                         r"(?P<seconds>\d+(?:\.\d+)?)s\b")
RETRY = re.compile(r"(?i)\b(?:retry(?:ing)?|attempt)\b[^\d]{0,24}?(?P<number>\d+)\s*(?:/|of)\s*\d+")


@dataclass
class Run:
    """One gate run. ``failures``, ``reruns``, and ``slow`` map a signature to ``(line, text)``."""

    start: int
    text: list[str] = field(default_factory=list)
    failures: dict[str, tuple[int, str]] = field(default_factory=dict)
    reruns: dict[str, tuple[int, str]] = field(default_factory=dict)
    slow: dict[str, tuple[int, str]] = field(default_factory=dict)
    retries: dict[str, tuple[int, str]] = field(default_factory=dict)
    passed: set[str] = field(default_factory=set)
    succeeded: bool = False

    def flaky(self) -> dict[str, tuple[int, str]]:
        """Tests with a rerun marker, or that both passed and failed within this run."""

        found = dict(self.reruns)
        for signature, where in self.failures.items():
            if signature in self.passed:
                found.setdefault(signature, where)
        return found


class _Reader:
    def __init__(self) -> None:
        self.ruff_code: str | None = None
        self.eslint_file: str | None = None

    def failure(self, line: str) -> str | None:
        for pattern, build in FAILURES:
            match = pattern.match(line)
            if match:
                return build(match)
        return self._multiline(line)

    def _multiline(self, line: str) -> str | None:
        """Formats that name the file and the rule on different lines (ruff, eslint)."""

        location = RUFF_LOCATION.match(line)
        if location and self.ruff_code:
            code, self.ruff_code = self.ruff_code, None
            return f"lint {code} {location['path']}"
        code_line = RUFF_CODE.match(line)
        if code_line:
            self.ruff_code = code_line["code"]
        header = ESLINT_FILE.match(line)
        if header:
            self.eslint_file = header["path"]
        error = ESLINT_ERROR.match(line)
        if error and self.eslint_file:
            return f"eslint {error['rule']} {self.eslint_file}"
        if not line.strip():
            self.eslint_file = None
        return None


def _record_outcome(run: Run, line: str, number: int) -> None:
    match = OUTCOME.match(line) or XDIST_OUTCOME.match(line)
    if match is None:
        rerun = RERUN_SUMMARY.match(line)
        if rerun:
            run.reruns.setdefault(f"pytest {rerun['id']}", (number, line))
        go_pass = GO_PASS.match(line)
        if go_pass:
            run.passed.add(f"go-test {go_pass['id']}")
        return
    signature = f"pytest {match['id']}"
    if match["outcome"] == "PASSED":
        run.passed.add(signature)
    elif match["outcome"] == "RERUN":
        run.reruns.setdefault(signature, (number, line))
    else:
        run.failures.setdefault(signature, (number, line))


def _record_timing(run: Run, line: str, number: int) -> None:
    duration = DURATION.match(line)
    if duration and float(duration["seconds"]) >= SLOW_TEST_SECONDS:
        run.slow.setdefault(f"pytest {duration['id']}", (number, line))
    summary = RUN_SUMMARY.match(line)
    if summary:
        run.succeeded = not re.search(r"\b(?:failed|errors?)\b", summary["counts"])
        if float(summary["seconds"]) >= SLOW_RUN_SECONDS:
            run.slow.setdefault("whole test run", (number, line))
    retry = RETRY.search(line)
    if retry and int(retry["number"]) >= 2:
        run.retries.setdefault(re.sub(r"\d+", "N", " ".join(line.split()))[:120], (number, line))


def parse_runs(lines: list[str], first_line: int) -> list[Run]:
    """Split already ANSI-free ``lines`` at test session headers and extract each run's signals."""

    runs = [Run(first_line)]
    reader = _Reader()
    for number, line in enumerate(lines, first_line):
        # Bounding each line keeps every pattern cheap on minified or hostile output.
        line = line[:MAX_LINE].rstrip()
        if SESSION_START.match(line) and runs[-1].text:
            runs.append(Run(number))
            reader = _Reader()
        run = runs[-1]
        run.text.append(line)
        _record_outcome(run, line, number)
        _record_timing(run, line, number)
        signature = reader.failure(line)
        if signature:
            run.failures.setdefault(signature, (number, line))
    return runs
