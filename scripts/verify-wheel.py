"""Verify built kepos distributions at the packaging boundary."""

from __future__ import annotations

import configparser
from collections.abc import Iterable
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import NamedTuple
import zipfile

sys.path.insert(0, str(Path("src").resolve()))
from kepos import __version__ as expected  # the version under test, read from the source tree

wheel = Path("dist") / f"kepos-{expected}-py3-none-any.whl"
sdist = Path("dist") / f"kepos-{expected}.tar.gz"
MODULES = (
    "__init__.py", "__main__.py", "backlog.py", "backlog_cli.py", "cli.py", "config.py", "gate.py", "measure.py",
    "models.py", "pyast.py", "ratchet.py", "records.py", "retro.py", "store.py", "suppressions.py", "tomlwrite.py",
    "tree.py",
    *(f"friction/{name}.py" for name in (
        "__init__", "antigravity", "backlog", "claude", "clock", "codex", "codexresults", "commands", "diffmarks",
        "findings", "gatelog", "gatesignatures", "githistory", "gitio", "ledger", "redact", "signals",
        "state", "transcripts", "workspace",
    )),
    *(f"llm/{name}.py" for name in ("__init__", "analyze", "backends", "config", "evidence")),
)


class EntryPointsParser(configparser.ConfigParser):
    def optionxform(self, optionstr: str) -> str:
        return optionstr


class MemberMode(NamedTuple):
    permissions: int
    kind: str = "file"
    target: str = ""

    def describe(self) -> str:
        mode = f"0{self.permissions:03o}"
        if self.kind == "symlink":
            return f"{mode} symlink to {self.target!r}"
        return mode if self.kind == "file" else f"{mode} {self.kind}"


DIRECTORY = MemberMode(0o755, "directory")


def tracked_modes() -> dict[str, MemberMode]:
    listing = subprocess.check_output(["git", "ls-files", "--stage", "-z"])
    modes = {}
    for entry in listing.split(b"\0")[:-1]:
        fields, path = entry.split(b"\t", maxsplit=1)
        mode, oid, stage = fields.split()
        name = os.fsdecode(path)
        assert stage == b"0", f"Unmerged path in Git index: {name}"
        if mode == b"120000":
            target = subprocess.check_output(["git", "cat-file", "blob", os.fsdecode(oid)])
            modes[name] = MemberMode(0o755, "symlink", os.fsdecode(target))
        elif mode in (b"100644", b"100755"):
            modes[name] = MemberMode(0o755 if mode == b"100755" else 0o644)
    return modes


def with_directories(files: dict[str, MemberMode]) -> dict[str, MemberMode]:
    directories = {
        parent.as_posix(): DIRECTORY
        for name in files for parent in PurePosixPath(name).parents
        if parent != PurePosixPath(".")
    }
    return directories | files


def wheel_modes(archive: zipfile.ZipFile) -> Iterable[tuple[str, MemberMode]]:
    kinds = {stat.S_IFREG: "file", stat.S_IFDIR: "directory", stat.S_IFLNK: "symlink"}
    for member in archive.infolist():
        stored = member.external_attr >> 16
        file_type = stat.S_IFMT(stored)
        if file_type == 0:
            file_type = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
        kind = kinds.get(file_type, "special file")
        target = os.fsdecode(archive.read(member)) if kind == "symlink" else ""
        yield member.filename, MemberMode(stat.S_IMODE(stored), kind, target)


def sdist_modes(archive: tarfile.TarFile) -> Iterable[tuple[str, MemberMode]]:
    for member in archive.getmembers():
        if member.issym():
            yield member.name, MemberMode(member.mode, "symlink", member.linkname)
        elif member.isdir():
            yield member.name, MemberMode(member.mode, "directory")
        else:
            kind = "file" if member.isfile() else "special file"
            yield member.name, MemberMode(member.mode, kind)


def verify_member_modes(
    archive: str, members: Iterable[tuple[str, MemberMode]], expected_modes: dict[str, MemberMode],
    *, tracked_prefix: str = "",
) -> None:
    problems = []
    for name, stored in members:
        path = name.removesuffix("/") if stored.kind == "directory" else name
        wanted = expected_modes.get(path)
        if wanted is None:
            if name.startswith(tracked_prefix) or stored.kind == "symlink":
                problems.append(f"{name} ({stored.describe()}, expected a Git-tracked path)")
                continue
            # Wheel entries outside the package still need normalized modes.
            file_mode = 0o755 if stored.permissions & stat.S_IXUSR else 0o644
            wanted = DIRECTORY if stored.kind == "directory" else MemberMode(file_mode)
        if stored != wanted:
            problems.append(f"{name} ({stored.describe()}, expected {wanted.describe()})")
    assert not problems, f"Invalid members in {archive}: {', '.join(problems)}"


assert wheel.is_file(), f"Missing wheel: {wheel}"
assert sdist.is_file(), f"Missing sdist: {sdist}"

tracked = tracked_modes()
dist_info = f"kepos-{expected}.dist-info"
wheel_expected = {
    f"{dist_info}/{name}": MemberMode(0o644)
    for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "licenses/LICENSE")
}
wheel_expected.update({
    name.removeprefix("src/") if name.startswith("src/kepos/") else name: mode
    for name, mode in tracked.items()
})
with zipfile.ZipFile(wheel) as wheel_archive:
    verify_member_modes(
        wheel.name, wheel_modes(wheel_archive), with_directories(wheel_expected), tracked_prefix="kepos/",
    )
    names = wheel_archive.namelist()
    for module in MODULES:
        assert f"kepos/{module}" in names, f"Missing module in wheel: {module}"
    for forbidden in ("tests/", "scripts/", "docs/"):
        assert not any(name.startswith(forbidden) for name in names), f"{forbidden} must not be inside wheel"
    metadata = wheel_archive.read(f"{dist_info}/METADATA").decode("utf-8")
    assert "Name: kepos\n" in metadata
    assert f"Version: {expected}\n" in metadata
    assert "Requires-Python: >=3.11\n" in metadata
    runtime_deps = [
        line for line in metadata.splitlines() if line.startswith("Requires-Dist:") and "; extra ==" not in line
    ]
    assert runtime_deps == [], f"kepos must have zero runtime dependencies: {runtime_deps}"
    entrypoints = wheel_archive.read(f"{dist_info}/entry_points.txt").decode("utf-8")
    # Every INI section, including [DEFAULT], is an entry point group.
    parser = EntryPointsParser(delimiters=("=",), interpolation=None, default_section="")
    parser.read_string(entrypoints)
    groups = {group: dict(parser[group]) for group in parser.sections()}
    assert groups == {"console_scripts": {"kepos": "kepos.cli:main"}}, f"Unexpected entry points: {groups}"

sdist_expected = {f"kepos-{expected}/PKG-INFO": MemberMode(0o644)}
sdist_expected.update({f"kepos-{expected}/{name}": mode for name, mode in tracked.items()})
with tarfile.open(sdist) as archive:
    verify_member_modes(sdist.name, sdist_modes(archive), with_directories(sdist_expected))
    sdist_names = set(archive.getnames())
    for required in (
        "README.md", "LICENSE", "CHANGELOG.md", "AGENTS.md", "gardenia.toml", "kepos.toml", "pyproject.toml",
        "scripts/check", "scripts/verify-wheel.py", "tests/conftest.py", "src/kepos/__init__.py",
        "skills/harden/SKILL.md", "skills/refine/SKILL.md", "AGENTS.snippet.md", "scripts/check-plugins.py",
        "plugin.json", "gemini-extension.json", ".agents/plugins/marketplace.json", ".codex-plugin/plugin.json",
        ".antigravity-plugin/plugin.json", ".claude-plugin/plugin.json", ".claude-plugin/marketplace.json",
        ".readthedocs.yaml", "docs/conf.py", "docs/index.md", "docs/quickstart.md", "docs/skills.md",
        "docs/cli.md", "docs/configuration.md", "docs/reference.md", "docs/changelog.md",
    ):
        assert f"kepos-{expected}/{required}" in sdist_names, f"Missing from sdist: {required}"
    assert not any(name.startswith(f"kepos-{expected}/docs/_build") for name in sdist_names), "built docs in sdist"

# The sdist alone must carry a self-consistent plugin payload.
with tempfile.TemporaryDirectory(prefix="kepos-sdist-") as tmpdir:
    with tarfile.open(sdist) as archive:
        if hasattr(tarfile, "data_filter"):
            archive.extractall(tmpdir, filter="data")
        else:
            archive.extractall(tmpdir)
    unpacked = Path(tmpdir) / f"kepos-{expected}"
    subprocess.run([sys.executable, "scripts/check-plugins.py", "--root", str(unpacked), "--no-native"], check=True)

# Install the wheel into a clean virtual environment outside the checkout and exercise the CLI.
with tempfile.TemporaryDirectory(prefix="kepos-wheel-") as tmpdir:
    root = Path(tmpdir)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    subprocess.run([sys.executable, "-m", "venv", str(root / "venv")], check=True)
    venv_python = root / "venv" / "bin" / "python"
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "--quiet", "--no-deps", "--no-index", str(wheel.resolve())],
        cwd=root, env=env, check=True,
    )
    kepos_bin = root / "venv" / "bin" / "kepos"
    version = subprocess.check_output([str(kepos_bin), "--version"], cwd=root, env=env, text=True).strip()
    assert version == f"kepos {expected}", version

    workspace = root / "workspace"
    (workspace / "src").mkdir(parents=True)
    (workspace / "kepos.toml").write_text("[files]\nmax_lines = 2\n", encoding="utf-8")
    (workspace / "src" / "big.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    failing = subprocess.run([str(kepos_bin), "gate", "--json"], cwd=workspace, env=env,
                             capture_output=True, text=True, check=False)
    assert failing.returncode == 1, failing.stderr
    payload = json.loads(failing.stdout)
    assert payload["format"] == "kepos-gate-v1" and payload["violations"][0]["rule"] == "file-lines"
    subprocess.run([str(venv_python), "-m", "kepos", "ratchet", "--init"], cwd=workspace, env=env,
                   check=True, capture_output=True)
    subprocess.run([str(kepos_bin), "gate"], cwd=workspace, env=env, check=True, capture_output=True)

    state = root / "state"
    for _ in range(2):
        recorded = subprocess.run([str(kepos_bin), "backlog", "add", "duplicated helper", "--state-dir", str(state),
                                   "--at", "src/big.py:2", "--json"], cwd=workspace, env=env,
                                  capture_output=True, text=True, check=True)
    item = json.loads(recorded.stdout)["item"]
    assert item["status"] == "ready" and item["count"] == 2, item
    assert item["evidence"] == [{"path": "src/big.py", "line": 2}], item

    # The installed retro command works outside Git with an explicit state directory and an isolated HOME.
    (root / "gate.log").write_text("FAILED tests/test_a.py::test_x - boom\n", encoding="utf-8")
    retro_env = {**env, "HOME": str(root), "XDG_CONFIG_HOME": str(root / ".config")}
    retro_args = [str(kepos_bin), "retro", "--json", "--state-dir", str(root / "retro-state"),
                  "--gate-log", str(root / "gate.log"), "--no-transcripts"]
    retro = json.loads(subprocess.check_output(retro_args, cwd=workspace, env=retro_env))
    assert retro["format"] == "kepos-retro-v1" and retro["processed"]["gate_logs"]["lines"] == 1, retro

    # `retro --backlog` hands findings to the backlog that `backlog list` reads from the same state directory.
    sent = json.loads(subprocess.check_output([*retro_args, "--backlog", "--min-count", "1"], cwd=workspace,
                                              env=retro_env))["backlog"]
    assert sent["sightings"] == 1 and sent["created"] == 1, sent
    listed = json.loads(subprocess.check_output(
        [str(kepos_bin), "backlog", "list", "--json", "--state-dir", str(root / "retro-state")], cwd=workspace,
        env=env))
    assert [(smell["kind"], smell["count"]) for smell in listed["items"]] == [("gate-failure", 1)], listed

    # Opt-in `kepos retro --llm` works from the installed wheel via a local mock `command` backend.
    (workspace / "kepos.toml").write_text(
        '[files]\nmax_lines = 2\n\n[[retro.rules]]\nid = "check-boom"\n'
        'description = "Flag test failures mentioning boom."\nsources = ["gate_logs"]\nweight = "high"\n',
        encoding="utf-8",
    )
    mock_backend = root / "mock_llm.py"
    mock_backend.write_text(
        "import json, sys\n"
        "req = json.load(sys.stdin)\n"
        "assert req['format'] == 'kepos-llm-request-v1'\n"
        "print(json.dumps({\n"
        "    'rule_hits': [{'rule_id': 'check-boom', 'summary': 'boom seen', 'evidence_ids': ['E1']}],\n"
        "    'proposed_rules': [{'id': 'guard-boom', 'description': 'Prevent boom errors.',\n"
        "                        'sources': ['gate_logs'], 'weight': 'medium', 'evidence_ids': ['E1']}],\n"
        "}))\n",
        encoding="utf-8",
    )
    llm_cfg = root / "llm.toml"
    llm_cfg.write_text(
        f"[retro.llm]\nbackend = 'command'\ncommand = [{str(venv_python)!r}, {str(mock_backend)!r}]\n",
        encoding="utf-8",
    )
    llm_retro = json.loads(subprocess.check_output(
        [*retro_args, "--llm", "--llm-config", str(llm_cfg)], cwd=workspace, env=retro_env,
    ))
    assert llm_retro["processed"]["llm"]["backend"] == "command", llm_retro
    assert llm_retro["processed"]["llm"]["batches"] == 1, llm_retro
    rule_findings = [f for f in llm_retro["findings"] if f["source"] == "llm-rule"]
    assert [(f["kind"], f["key"], f["origin"], f["count"]) for f in rule_findings] == [
        ("rule:check-boom", "check-boom", "manual", 1)
    ], rule_findings
    assert [(p["id"], p["origin"]) for p in llm_retro["proposed_rules"]] == [("guard-boom", "learned")], llm_retro

print(f"Verified kepos {expected} sdist and clean installed wheel")
