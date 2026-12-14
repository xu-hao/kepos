"""Read-only Git invocation for ``kepos retro``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import subprocess

from kepos.models import KeposError


def _command(args: list[str]) -> list[str]:
    return ["git", "-c", "core.quotepath=off", *args]


def run_git(args: list[str], cwd: Path, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            _command(args), cwd=cwd, input=stdin, capture_output=True,
            encoding="utf-8", errors="replace", check=False,
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise KeposError(f"cannot run git in {cwd}: {exc}") from exc


def git_output(args: list[str], cwd: Path, stdin: str | None = None) -> str:
    """Return stdout, raising :class:`KeposError` when Git fails."""

    proc = run_git(args, cwd, stdin)
    if proc.returncode != 0:
        raise KeposError(f"git {args[0]} failed in {cwd}: {proc.stderr.strip() or proc.returncode}")
    return proc.stdout


def read_blobs(cwd: Path, specs: list[str]) -> list[bytes | None]:
    """Return each ``<commit>:<path>`` blob in one batch; missing objects are ``None``.

    A spec containing a newline cannot be expressed in the batch protocol and is ``None``.
    """

    asked = [spec for spec in specs if "\n" not in spec]
    request = "".join(f"{spec}\n" for spec in asked).encode("utf-8", errors="surrogateescape")
    proc = subprocess.run(_command(["cat-file", "--batch"]), cwd=cwd, input=request, capture_output=True,
                          check=False)
    if proc.returncode != 0:
        raise KeposError(f"git cat-file failed in {cwd} with status {proc.returncode}")
    output, at, found = proc.stdout, 0, {}
    for spec in asked:
        end = output.index(b"\n", at)
        header, at = output[at:end].split(), end + 1
        if len(header) == 3 and header[2].isdigit():
            size = int(header[2])
            found[spec] = output[at : at + size] if header[1] == b"blob" else None
            at += size + 1
    return [found.get(spec) for spec in specs]


def stream_git(args: list[str], cwd: Path) -> Iterator[str]:
    """Yield stdout lines without buffering the whole output (patches can be large)."""

    with subprocess.Popen(
        _command(args), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", errors="replace",
    ) as proc:
        assert proc.stdout is not None  # stdout=PIPE always provides a stream
        yield from proc.stdout
    if proc.returncode != 0:
        raise KeposError(f"git {args[0]} failed in {cwd} with status {proc.returncode}")
