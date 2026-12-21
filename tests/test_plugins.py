"""``scripts/check-plugins.py``: payload drift fails, and host CLIs only ever see a throwaway home."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-plugins.py"
MANIFESTS = ("plugin.json", ".codex-plugin/plugin.json", ".claude-plugin/plugin.json",
             ".antigravity-plugin/plugin.json", "gemini-extension.json")
PAYLOAD = ("plugin.json", ".codex-plugin", ".claude-plugin", ".agents", ".antigravity-plugin",
           "gemini-extension.json", "skills", "AGENTS.snippet.md", "README.md", "LICENSE", "src/kepos/__init__.py")
REDIRECTED = ("HOME", "TMPDIR", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
              "XDG_DATA_HOME", "XDG_STATE_HOME")

# Stands in for claude, agy, and codex: logs what it was given and answers like a host that
# loaded both skills (or only the ones listed in a ``visible`` file beside it).
FAKE_HOST = """\
import json, os, sys
from pathlib import Path

here, name, args = Path(sys.argv[0]).parent, Path(sys.argv[0]).name, sys.argv[1:]
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"cli": name, "args": args, "env": dict(os.environ)}) + "\\n")
visible = here / "visible"
skills = visible.read_text().split() if visible.exists() else ["harden", "refine"]
if name == "claude":
    print(json.dumps({"success": True, "provides": {"skills": [f"kepos:{s}" for s in skills]}}))
elif name == "agy" and args[1] == "validate":
    print(json.dumps({"manifest": ".antigravity-plugin/plugin.json", "components": {"skills": len(skills)},
                      "findings": []}))
elif name == "agy" and args[1] == "list":
    print(json.dumps([{"name": "kepos", "version": "0.3.1", "skills": skills}]))
elif args[:2] == ["plugin", "list"]:
    print(json.dumps({"installed": [{"pluginId": "kepos@kepos", "version": "0.3.1"}]}))
elif args[:1] == ["debug"]:
    print(json.dumps([{"content": [{"text": "".join(f"- kepos:{s}: text\\n" for s in skills)}]}]))
"""


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    for entry in PAYLOAD:
        target = root / entry
        target.parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / entry).is_dir():
            shutil.copytree(ROOT / entry, target)
        else:
            shutil.copy2(ROOT / entry, target)
    return root


def check(root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), *args],
                          capture_output=True, text=True, check=False, env=env)


def edit_json(path: Path, change: Callable[[dict[str, Any]], object]) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_repository_payloads_agree() -> None:
    result = check(ROOT, "--no-native")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("manifest", MANIFESTS)
def test_version_drift_fails_and_names_the_manifest(checkout: Path, manifest: str) -> None:
    edit_json(checkout / manifest, lambda data: data.update(version="9.9.9"))
    result = check(checkout, "--no-native")
    assert result.returncode == 1
    assert f"FAIL {manifest}: version must be '0.3.1', not '9.9.9'" in result.stdout


def test_package_version_bump_flags_every_manifest(checkout: Path) -> None:
    (checkout / "src" / "kepos" / "__init__.py").write_text('__version__ = "0.4.0"\n', encoding="utf-8")
    result = check(checkout, "--no-native")
    assert result.returncode == 1
    assert result.stdout.count("version must be '0.4.0'") == len(MANIFESTS)


def _drop_refine(root: Path) -> None:
    (root / "skills" / "refine" / "SKILL.md").unlink()


def _add_skill(root: Path) -> None:
    (root / "skills" / "extra").mkdir()


DRIFT: dict[str, tuple[Callable[[Path], object], str]] = {
    "claude-catalog": (lambda root: edit_json(root / ".claude-plugin/marketplace.json",
                                              lambda data: data["plugins"][0].update(description="other")),
                       ".claude-plugin/marketplace.json: plugins must be"),
    "codex-catalog": (lambda root: edit_json(root / ".agents/plugins/marketplace.json",
                                             lambda data: data["plugins"][0]["source"].update(path="./plugin")),
                      ".agents/plugins/marketplace.json: plugins (name, source) must be"),
    "codex-skills-path": (lambda root: edit_json(root / ".codex-plugin/plugin.json",
                                                 lambda data: data.update(skills="./skill/")),
                          ".codex-plugin/plugin.json: skills must be './skills/'"),
    "credit": (lambda root: edit_json(root / ".antigravity-plugin/plugin.json",
                                      lambda data: data.update(license="Apache-2.0")),
               ".antigravity-plugin/plugin.json: license must be 'MIT'"),
    "invalid-json": (lambda root: (root / "plugin.json").write_text("{", encoding="utf-8"),
                     "plugin.json: cannot read JSON"),
    "skill-name": (lambda root: replace(root / "skills/refine/SKILL.md", "name: refine", "name: refiner"),
                   "skills/refine/SKILL.md: name must be 'refine'"),
    "missing-skill": (_drop_refine, "skills/refine/SKILL.md: missing file"),
    "extra-skill": (_add_skill, "skills/: directories must be ['harden', 'refine']"),
    "yaml-colon": (lambda root: replace(root / "skills/refine/SKILL.md", "description: Use", "description: Use: "),
                   "skills/refine/SKILL.md: quote the description"),
    "long-description": (lambda root: replace(root / "skills/refine/SKILL.md", "description: Use",
                                              "description: Use " + "x" * 1024),
                         "skills/refine/SKILL.md: description must be one line"),
    "missing-snippet": (lambda root: (root / "AGENTS.snippet.md").unlink(), "AGENTS.snippet.md: missing or empty"),
}


@pytest.mark.parametrize("case", DRIFT)
def test_payload_drift_fails_with_the_offending_file(checkout: Path, case: str) -> None:
    mutate, message = DRIFT[case]
    mutate(checkout)
    result = check(checkout, "--no-native")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"FAIL {message}" in result.stdout


def fake_hosts(directory: Path) -> Path:
    directory.mkdir()
    for name in ("claude", "agy", "codex"):
        script = directory / name
        script.write_text(f"#!{sys.executable}\n{FAKE_HOST}", encoding="utf-8")
        script.chmod(0o755)
    return directory


def caller_env(tmp_path: Path, bin_dir: Path) -> dict[str, str]:
    (tmp_path / "scratch").mkdir()
    caller = {name: str(tmp_path / "caller" / name.lower()) for name in REDIRECTED if name != "TMPDIR"}
    return {**caller, "PATH": str(bin_dir), "TMPDIR": str(tmp_path / "scratch"),
            "ANTHROPIC_API_KEY": "caller-secret", "OPENAI_API_KEY": "caller-secret"}


def test_native_checks_run_only_in_throwaway_homes(checkout: Path, tmp_path: Path) -> None:
    bin_dir = fake_hosts(tmp_path / "bin")
    env = caller_env(tmp_path, bin_dir)
    result = check(checkout, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native validation: claude, agy, codex; not on PATH: none" in result.stdout
    calls = [json.loads(line) for line in (bin_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {call["cli"] for call in calls} == {"claude", "agy", "codex"}
    scratch = str(tmp_path / "scratch") + "/"
    for call in calls:
        assert all(call["env"][name].startswith(scratch) for name in REDIRECTED), call
        assert not {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"} & set(call["env"])
    assert not (tmp_path / "caller").exists()
    assert list((tmp_path / "scratch").iterdir()) == []


@pytest.mark.parametrize("hosts", [["claude"], ["agy"], ["codex"]], ids=lambda only: only[0])
def test_a_host_that_loads_only_one_skill_fails(checkout: Path, tmp_path: Path, hosts: list[str]) -> None:
    bin_dir = fake_hosts(tmp_path / "bin")
    for name in {"claude", "agy", "codex"} - set(hosts):
        (bin_dir / name).unlink()
    (bin_dir / "visible").write_text("harden", encoding="utf-8")
    result = check(checkout, env=caller_env(tmp_path, bin_dir))
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"FAIL {hosts[0]}" in result.stdout


def test_hosts_missing_from_path_are_reported_as_skipped(checkout: Path, tmp_path: Path) -> None:
    empty = tmp_path / "bin"
    empty.mkdir()
    result = check(checkout, env=caller_env(tmp_path, empty))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native validation: none; not on PATH: claude, agy, codex" in result.stdout
