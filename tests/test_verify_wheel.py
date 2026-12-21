"""scripts/verify-wheel.py refuses distribution archives with files that others cannot read."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile

import pytest

from kepos import __version__ as VERSION

ROOT = Path(__file__).resolve().parents[1]
SDIST_FILES = (
    "AGENTS.md", "AGENTS.snippet.md", "CHANGELOG.md", "LICENSE", "README.md", "gardenia.toml", "kepos.toml",
    "pyproject.toml", ".readthedocs.yaml", "plugin.json", "gemini-extension.json",
)
SDIST_FOLDERS = (
    "src/kepos", "tests", "scripts", "skills", "docs",
    ".agents", ".codex-plugin", ".antigravity-plugin", ".claude-plugin",
)


def files_under(folder: Path) -> list[Path]:
    return sorted(
        path for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and "_build" not in path.parts
    )


def make_checkout(tmp_path: Path, private: str) -> Path:
    """Copy the checkout's sources and scripts, with dist/ archives of its files as a build packs them.

    Everyone can read the archives' members except ``private``: a file gets mode 0600, a directory 0700.
    """
    checkout = tmp_path / "checkout"
    for folder in ("src/kepos", "scripts"):
        shutil.copytree(ROOT / folder, checkout / folder, ignore=shutil.ignore_patterns("__pycache__"))
    dist = checkout / "dist"
    dist.mkdir()
    dist_info = f"kepos-{VERSION}.dist-info"
    package = ROOT / "src" / "kepos"
    members = {f"kepos/{path.relative_to(package).as_posix()}": path.read_bytes() for path in files_under(package)}
    members[f"{dist_info}/METADATA"] = f"Metadata-Version: 2.1\nName: kepos\nVersion: {VERSION}\n" \
        "Requires-Python: >=3.11\n".encode()
    members[f"{dist_info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    members[f"{dist_info}/entry_points.txt"] = b"[console_scripts]\nkepos = kepos.cli:main\n"
    members[f"{dist_info}/RECORD"] = "".join(f"{name},,\n" for name in (*members, f"{dist_info}/RECORD")).encode()
    with zipfile.ZipFile(dist / f"kepos-{VERSION}-py3-none-any.whl", "w") as wheel:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (0o100600 if name == private else 0o100644) << 16
            wheel.writestr(info, data)

    def set_mode(member: tarfile.TarInfo) -> tarfile.TarInfo:
        member.mode = 0o600 if member.name == private else 0o755 if member.mode & 0o100 else 0o644
        return member

    prefix = f"kepos-{VERSION}"
    paths = [ROOT / name for name in SDIST_FILES]
    paths += [path for folder in SDIST_FOLDERS for path in files_under(ROOT / folder)]
    with tarfile.open(dist / f"{prefix}.tar.gz", "w:gz") as sdist:
        top = tarfile.TarInfo(prefix)
        top.type = tarfile.DIRTYPE
        top.mode = 0o700 if private == prefix else 0o755
        sdist.addfile(top)
        for path in paths:
            sdist.add(path, arcname=f"{prefix}/{path.relative_to(ROOT).as_posix()}", recursive=False, filter=set_mode)
    return checkout


@pytest.mark.parametrize(("archive", "private", "mode"), [
    pytest.param(f"kepos-{VERSION}-py3-none-any.whl", "kepos/cli.py", "0600", id="wheel"),
    pytest.param(f"kepos-{VERSION}.tar.gz", f"kepos-{VERSION}/README.md", "0600", id="sdist"),
    pytest.param(f"kepos-{VERSION}.tar.gz", f"kepos-{VERSION}", "0700", id="sdist directory"),
])
def test_refuses_archives_with_files_that_others_cannot_read(
    tmp_path: Path, archive: str, private: str, mode: str
) -> None:
    checkout = make_checkout(tmp_path, private)
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    result = subprocess.run([sys.executable, "scripts/verify-wheel.py"], cwd=checkout, env=env,
                            capture_output=True, text=True, check=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Files in {archive} that others cannot read: {private} ({mode})" in result.stderr
