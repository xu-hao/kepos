"""Exercise the release verifier with crafted distribution archives."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import zipfile

import pytest

from conftest import git
from kepos import __version__ as VERSION

ROOT = Path(__file__).resolve().parents[1]
WHEEL = f"kepos-{VERSION}-py3-none-any.whl"
PREFIX = f"kepos-{VERSION}"
SDIST = f"{PREFIX}.tar.gz"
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


def copy_sdist_tree(target: Path, root: Path = ROOT) -> list[Path]:
    """Copy the sdist payload from ``root`` into ``target`` with normalized modes."""
    paths = [root / name for name in SDIST_FILES]
    paths += [path for folder in SDIST_FOLDERS for path in files_under(root / folder)]
    for path in paths:
        destination = target / path.relative_to(root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(path.read_bytes())
        destination.chmod(0o755 if path == root / "scripts/check" else 0o644)
    (target / "CLAUDE.md").symlink_to("AGENTS.md")
    return [path.relative_to(root) for path in paths]


def make_checkout(
    tmp_path: Path, archive_name: str, member_name: str, mode: int, *, target: str | None = None,
) -> Path:
    """Create a Git index and matching archives, with one deliberate discrepancy."""
    checkout = tmp_path / "checkout"
    relative_paths = copy_sdist_tree(checkout)
    subprocess.run(["git", "init", "--quiet"], cwd=checkout, check=True)
    subprocess.run(["git", "-c", "core.fileMode=true", "add", "."], cwd=checkout, check=True)

    dist = checkout / "dist"
    dist.mkdir()
    wheel_fault = member_name if archive_name == WHEEL else None
    sdist_fault = member_name if archive_name == SDIST else None
    write_wheel(dist / WHEEL, checkout, wheel_fault, mode)
    write_sdist(dist / SDIST, checkout, relative_paths, sdist_fault, mode, target)
    return checkout


def write_wheel(path: Path, checkout: Path, faulty: str | None, mode: int) -> None:
    dist_info = f"kepos-{VERSION}.dist-info"
    package = checkout / "src" / "kepos"
    members = {f"kepos/{path.relative_to(package).as_posix()}": path.read_bytes() for path in files_under(package)}
    members[f"{dist_info}/METADATA"] = f"Metadata-Version: 2.1\nName: kepos\nVersion: {VERSION}\n" \
        "Requires-Python: >=3.11\n".encode()
    members[f"{dist_info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    members[f"{dist_info}/entry_points.txt"] = b"[console_scripts]\nkepos = kepos.cli:main\n"
    if faulty is not None:
        members.setdefault(faulty, b"extra wheel data\n")
    members[f"{dist_info}/RECORD"] = "".join(f"{name},,\n" for name in (*members, f"{dist_info}/RECORD")).encode()
    with zipfile.ZipFile(path, "w") as wheel:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | (mode if name == faulty else 0o644)) << 16
            wheel.writestr(info, data)


def write_sdist(
    path: Path, checkout: Path, files: list[Path], faulty: str | None, mode: int, target: str | None,
) -> None:
    def set_mode(member: tarfile.TarInfo) -> tarfile.TarInfo:
        executable = member.name == f"{PREFIX}/scripts/check" or member.issym()
        member.mode = mode if member.name == faulty else (0o755 if executable else 0o644)
        if member.name == faulty and target is not None:
            member.linkname = target
        return member

    paths = [*files, Path("CLAUDE.md")]
    if faulty is not None and faulty != PREFIX:
        relative = Path(faulty.removeprefix(f"{PREFIX}/"))
        if relative not in paths:
            (checkout / relative).write_text("extra source data\n", encoding="utf-8")
            paths.append(relative)
    with tarfile.open(path, "w:gz") as sdist:
        top = tarfile.TarInfo(PREFIX)
        top.type = tarfile.DIRTYPE
        top.mode = mode if faulty == PREFIX else 0o755
        sdist.addfile(top)
        for relative in paths:
            sdist.add(checkout / relative, arcname=f"{PREFIX}/{relative.as_posix()}", recursive=False, filter=set_mode)


@pytest.mark.parametrize(("archive", "member", "mode", "problem", "target"), [
    pytest.param(WHEEL, "kepos/cli.py", 0o600, "0600, expected 0644", None, id="wheel-private"),
    pytest.param(SDIST, f"{PREFIX}/README.md", 0o600, "0600, expected 0644", None, id="sdist-private"),
    pytest.param(SDIST, PREFIX, 0o744, "0744 directory, expected 0755 directory", None, id="directory-no-search"),
    pytest.param(WHEEL, "kepos/cli.py", 0o2644, "02644, expected 0644", None, id="special-bit"),
    pytest.param(SDIST, f"{PREFIX}/scripts/check", 0o644, "0644, expected 0755", None, id="missing-exec"),
    pytest.param(SDIST, f"{PREFIX}/README.md", 0o755, "0755, expected 0644", None, id="unexpected-exec"),
    pytest.param(WHEEL, "kepos/extra.pyc", 0o644, "0644, expected a Git-tracked path", None, id="wheel-untracked"),
    pytest.param(SDIST, f"{PREFIX}/docs/editor-backup", 0o644, "0644, expected a Git-tracked path", None,
                 id="sdist-untracked"),
    pytest.param(
        SDIST, f"{PREFIX}/CLAUDE.md", 0o755, "0755 symlink to 'LICENSE', expected 0755 symlink to 'AGENTS.md'",
        "LICENSE", id="wrong-symlink-target",
    ),
])
def test_refuses_invalid_archive_members(
    tmp_path: Path, archive: str, member: str, mode: int, problem: str, target: str | None,
) -> None:
    checkout = make_checkout(tmp_path, archive, member, mode, target=target)
    result = verify_checkout(checkout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Invalid members in {archive}: {member} ({problem})" in result.stderr


def verify_checkout(checkout: Path, *, umask: int = -1) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    return subprocess.run([sys.executable, "scripts/verify-wheel.py"], cwd=checkout, env=env, umask=umask,
                          capture_output=True, text=True, check=False)


def test_accepts_a_symlink_with_its_tracked_target(tmp_path: Path) -> None:
    checkout = make_checkout(tmp_path, SDIST, f"{PREFIX}/CLAUDE.md", 0o755)
    result = verify_checkout(checkout)
    assert result.returncode == 0, result.stdout + result.stderr


def source_repo(tmp_path: Path, root: Path = ROOT) -> Path:
    """Return a Git repo to clone: ``root`` when ``.git`` is present, else a committed staging repo."""
    if (root / ".git").exists():
        return root
    origin = tmp_path / "origin"
    copy_sdist_tree(origin, root)
    git(["init", "--quiet"], origin)
    git(["-c", "core.fileMode=true", "add", "."], origin)
    git(["commit", "-q", "-m", "init"], origin)
    return origin


def _assert_flit_build_preserves_git_modes(source: Path, checkout: Path) -> None:
    subprocess.run(["git", "clone", "--no-local", "--quiet", str(source), str(checkout)], check=True, umask=0o077)
    source_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source)
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout) == source_head
    assert stat.S_IMODE((checkout / "src/kepos/__init__.py").stat().st_mode) == 0o600
    assert stat.S_IMODE((checkout / "scripts/check").stat().st_mode) == 0o700

    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    subprocess.run([sys.executable, "-m", "build", "--no-isolation"], cwd=checkout, env=env, check=True, umask=0o077)
    result = verify_checkout(checkout, umask=0o077)
    assert result.returncode == 0, result.stdout + result.stderr

    mode_by_index = {b"100644": 0o644, b"100755": 0o755, b"120000": 0o755}
    listing = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=checkout)
    expected = {}
    for entry in listing.rstrip(b"\0").split(b"\0"):
        fields, index_path = entry.split(b"\t", maxsplit=1)
        expected[os.fsdecode(index_path)] = mode_by_index[fields.split()[0]]

    with tarfile.open(checkout / "dist" / SDIST) as sdist:
        assert sdist.getmember(f"{PREFIX}/scripts/check").mode == 0o755
        for member in sdist.getmembers():
            name = member.name.removeprefix(f"{PREFIX}/")
            wanted = 0o755 if member.isdir() else 0o644 if name == "PKG-INFO" else expected[name]
            assert member.mode == wanted, member.name
    with zipfile.ZipFile(checkout / "dist" / WHEEL) as wheel:
        for info in wheel.infolist():
            if info.is_dir():
                wanted = 0o755
            elif info.filename.startswith("kepos/"):
                wanted = expected[f"src/{info.filename}"]
            else:
                wanted = 0o644
            assert stat.S_IMODE(info.external_attr >> 16) == wanted, info.filename


def test_flit_build_preserves_git_modes_under_private_umask(tmp_path: Path) -> None:
    _assert_flit_build_preserves_git_modes(source_repo(tmp_path), tmp_path / "clone")


def test_flit_build_preserves_git_modes_from_gitless_tree(tmp_path: Path) -> None:
    export = tmp_path / "export"
    copy_sdist_tree(export)
    assert not (export / ".git").exists()
    _assert_flit_build_preserves_git_modes(source_repo(tmp_path, export), tmp_path / "clone")
