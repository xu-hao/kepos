"""Verify built kepos distributions at the packaging boundary."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

sys.path.insert(0, str(Path("src").resolve()))
from kepos import __version__ as expected  # the version under test, read from the source tree

wheel = Path("dist") / f"kepos-{expected}-py3-none-any.whl"
sdist = Path("dist") / f"kepos-{expected}.tar.gz"
MODULES = (
    "__init__.py", "__main__.py", "backlog.py", "backlog_cli.py", "cli.py", "config.py", "gate.py", "measure.py",
    "models.py", "pyast.py", "ratchet.py", "retro.py", "store.py", "suppressions.py", "tomlwrite.py", "tree.py",
    *(f"friction/{name}.py" for name in (
        "__init__", "antigravity", "backlog", "claude", "clock", "codex", "codexresults", "commands", "diffmarks",
        "findings", "gatelog", "gatesignatures", "githistory", "gitio", "ledger", "redact", "signals",
        "state", "transcripts", "workspace",
    )),
)

assert wheel.is_file(), f"Missing wheel: {wheel}"
assert sdist.is_file(), f"Missing sdist: {sdist}"

with zipfile.ZipFile(wheel) as archive:
    names = archive.namelist()
    for module in MODULES:
        assert f"kepos/{module}" in names, f"Missing module in wheel: {module}"
    for forbidden in ("tests/", "scripts/", "docs/"):
        assert not any(name.startswith(forbidden) for name in names), f"{forbidden} must not be inside wheel"
    metadata = archive.read(f"kepos-{expected}.dist-info/METADATA").decode("utf-8")
    assert "Name: kepos\n" in metadata
    assert f"Version: {expected}\n" in metadata
    assert "Requires-Python: >=3.11\n" in metadata
    runtime_deps = [
        line for line in metadata.splitlines() if line.startswith("Requires-Dist:") and "; extra ==" not in line
    ]
    assert runtime_deps == [], f"kepos must have zero runtime dependencies: {runtime_deps}"
    entrypoints = archive.read(f"kepos-{expected}.dist-info/entry_points.txt").decode("utf-8")
    scripts = [line.strip() for line in entrypoints.splitlines() if "=" in line]
    assert scripts == ["kepos = kepos.cli:main"], f"Unexpected console scripts: {scripts}"

with tarfile.open(sdist) as archive:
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
    retro_args = [str(kepos_bin), "retro", "--json", "--state-dir", str(root / "retro-state"),
                  "--gate-log", str(root / "gate.log"), "--no-transcripts"]
    retro = json.loads(subprocess.check_output(retro_args, cwd=workspace, env={**env, "HOME": str(root)}))
    assert retro["format"] == "kepos-retro-v1" and retro["processed"]["gate_logs"]["lines"] == 1, retro

    # `retro --backlog` hands findings to the backlog that `backlog list` reads from the same state directory.
    sent = json.loads(subprocess.check_output([*retro_args, "--backlog", "--min-count", "1"], cwd=workspace,
                                              env={**env, "HOME": str(root)}))["backlog"]
    assert sent["sightings"] == 1 and sent["created"] == 1, sent
    listed = json.loads(subprocess.check_output(
        [str(kepos_bin), "backlog", "list", "--json", "--state-dir", str(root / "retro-state")], cwd=workspace,
        env=env))
    assert [(smell["kind"], smell["count"]) for smell in listed["items"]] == [("gate-failure", 1)], listed

print(f"Verified kepos {expected} sdist and clean installed wheel")
