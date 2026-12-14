"""Validate the kepos plugin payloads for Codex, Claude Code, Antigravity, and Gemini CLI.

Structural checks always run: every manifest and marketplace catalog must agree with
the package version and with each other, and both skills need valid front matter.

Native checks run for each host CLI found on PATH. Every call gets throwaway home and
config directories, so real host configuration is neither read nor changed:

* Claude Code: ``claude plugin validate --strict`` on the marketplace and the plugin.
* Antigravity: ``agy plugin validate`` on the checkout, ``--strict`` on the exact
  Antigravity payload, and ``agy``'s conversion of the Gemini CLI payload.
* Codex has no validate command, so its portable and ``.codex-plugin`` payloads are
  installed into a throwaway ``CODEX_HOME``, and ``codex debug prompt-input`` (which
  calls no model) must show the model both skills.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from typing import Any

SKILLS = ("harden", "refine")
SKILL_IDS = {f"kepos:{name}" for name in SKILLS}
PORTABLE = "plugin.json"
CODEX_NATIVE = ".codex-plugin/plugin.json"
CLAUDE = ".claude-plugin/plugin.json"
ANTIGRAVITY = ".antigravity-plugin/plugin.json"
GEMINI = "gemini-extension.json"
PLUGIN_MANIFESTS = (PORTABLE, CODEX_NATIVE, CLAUDE, ANTIGRAVITY)
CLAUDE_CATALOG = ".claude-plugin/marketplace.json"
CODEX_CATALOG = ".agents/plugins/marketplace.json"
CREDIT_FIELDS = ("author", "repository", "license")
MAX_SKILL_DESCRIPTION = 1024  # Longer skill descriptions are rejected or truncated by hosts.
TIMEOUT_SECONDS = 180
SHARED_FILES = ("skills", "README.md", "LICENSE")
CODEX_PAYLOADS = {
    # A checkout carries every manifest; Codex prefers the portable root plugin.json.
    "codex-checkout": (PORTABLE, ".codex-plugin", ".claude-plugin", ".agents", ".antigravity-plugin", GEMINI),
    "codex-native": (".codex-plugin", ".agents"),
}


class PayloadError(Exception):
    """A host rejected a payload or did not load both skills."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise PayloadError(message)


def _load(root: Path, relpath: str, problems: list[str]) -> dict[str, Any]:
    try:
        data = json.loads((root / relpath).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{relpath}: cannot read JSON: {exc}")
        return {}
    if not isinstance(data, dict):
        problems.append(f"{relpath}: must be a JSON object")
        return {}
    return data


def _expect(problems: list[str], relpath: str, field: str, actual: object, wanted: object) -> None:
    if actual != wanted:
        problems.append(f"{relpath}: {field} must be {wanted!r}, not {actual!r}")


def _check_manifests(root: Path, version: str, problems: list[str]) -> object:
    """Every manifest repeats one identity; the portable manifest is the reference."""

    manifests = {path: _load(root, path, problems) for path in (*PLUGIN_MANIFESTS, GEMINI)}
    reference = manifests[PORTABLE]
    description = reference.get("description")
    if not isinstance(description, str) or not description.strip():
        problems.append(f"{PORTABLE}: description must be a non-empty string")
    for path, manifest in manifests.items():
        _expect(problems, path, "name", manifest.get("name"), "kepos")
        _expect(problems, path, "version", manifest.get("version"), version)
        _expect(problems, path, "description", manifest.get("description"), description)
    for path in PLUGIN_MANIFESTS:
        for field in CREDIT_FIELDS:
            _expect(problems, path, field, manifests[path].get(field), reference.get(field))
    _expect(problems, CODEX_NATIVE, "skills", manifests[CODEX_NATIVE].get("skills"), "./skills/")
    return description


def _check_catalogs(root: Path, description: object, problems: list[str]) -> None:
    claude = _load(root, CLAUDE_CATALOG, problems)
    _expect(problems, CLAUDE_CATALOG, "name", claude.get("name"), "kepos")
    _expect(problems, CLAUDE_CATALOG, "description", claude.get("description"), description)
    _expect(problems, CLAUDE_CATALOG, "plugins", claude.get("plugins"),
            [{"name": "kepos", "source": "./", "description": description}])
    codex = _load(root, CODEX_CATALOG, problems)
    _expect(problems, CODEX_CATALOG, "name", codex.get("name"), "kepos")
    entries = [(entry.get("name"), entry.get("source")) for entry in codex.get("plugins") or []
               if isinstance(entry, dict)]
    _expect(problems, CODEX_CATALOG, "plugins (name, source)", entries,
            [("kepos", {"source": "local", "path": "./"})])


def _front_matter(text: str) -> dict[str, str] | None:
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    pairs = (line.partition(":") for line in lines[1 : lines.index("---", 1)])
    return {key.strip(): value.strip() for key, separator, value in pairs if separator}


def _check_skill(root: Path, name: str, problems: list[str]) -> None:
    relpath = f"skills/{name}/SKILL.md"
    path = root / relpath
    fields = _front_matter(path.read_text(encoding="utf-8")) if path.is_file() else None
    if fields is None:
        problems.append(f"{relpath}: missing file or YAML front matter")
        return
    _expect(problems, relpath, "name", fields.get("name"), name)
    description = fields.get("description", "")
    if not 0 < len(description) <= MAX_SKILL_DESCRIPTION or description[0] in ">|":
        problems.append(f"{relpath}: description must be one line of at most {MAX_SKILL_DESCRIPTION} characters")
    elif description[0] not in "'\"" and (": " in description or " #" in description):
        problems.append(f"{relpath}: quote the description or drop ': ' and ' #' (invalid or truncated YAML)")


def structural_problems(root: Path, version: str) -> list[str]:
    """Every manifest, catalog, and skill problem that needs no host CLI to detect."""

    problems: list[str] = []
    description = _check_manifests(root, version, problems)
    _check_catalogs(root, description, problems)
    found = sorted(path.name for path in (root / "skills").glob("*") if path.is_dir())
    _expect(problems, "skills/", "directories", found, sorted(SKILLS))
    for name in SKILLS:
        _check_skill(root, name, problems)
    snippet = root / "AGENTS.snippet.md"
    if not snippet.is_file() or not snippet.read_text(encoding="utf-8").strip():
        problems.append("AGENTS.snippet.md: missing or empty")
    return problems


def copy_payload(root: Path, target: Path, entries: tuple[str, ...]) -> Path:
    """Copy exactly ``entries`` of the checkout into a new payload directory."""

    for entry in entries:
        source, destination = root / entry, target / entry
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    return target


class Sandbox:
    """Run one host CLI with every home, config, cache, and temp directory redirected."""

    DIRECTORIES = {
        "HOME": "home", "TMPDIR": "tmp", "CODEX_HOME": "codex", "CLAUDE_CONFIG_DIR": "claude",
        "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache", "XDG_DATA_HOME": "data",
        "XDG_STATE_HOME": "state",
    }

    def __init__(self, base: Path) -> None:
        # Nothing else from the caller's environment (credentials, config overrides) is passed on.
        self.env = {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                    "NO_COLOR": "1", "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        for variable, leaf in self.DIRECTORIES.items():
            (base / leaf).mkdir(parents=True)
            self.env[variable] = str(base / leaf)
        self.cwd = base / "home"  # empty: no project instructions leak into the checks

    def run(self, *command: str) -> str:
        shown = " ".join(command)
        print(f"$ {shown}", flush=True)
        try:
            result = subprocess.run(command, cwd=self.cwd, env=self.env, capture_output=True, text=True,
                                    timeout=TIMEOUT_SECONDS, check=False)
        except subprocess.TimeoutExpired as exc:
            raise PayloadError(f"timed out after {TIMEOUT_SECONDS}s: {shown}") from exc
        require(result.returncode == 0, f"exit {result.returncode}: {shown}\n{result.stdout}{result.stderr}")
        return result.stdout

    def run_json(self, *command: str) -> Any:
        output = self.run(*command)
        try:
            return json.loads(output)
        except ValueError as exc:
            raise PayloadError(f"expected JSON from: {' '.join(command)}\n{output}") from exc


def validate_claude(root: Path, work: Path, version: str) -> None:
    for label, target in (("marketplace", root), ("plugin", root / CLAUDE)):
        sandbox = Sandbox(work / f"claude-{label}")
        report = sandbox.run_json("claude", "plugin", "validate", str(target), "--strict", "--json")
        provided = set(report.get("provides", {}).get("skills", []))
        require(report.get("success") and provided == SKILL_IDS, f"claude {label}: {json.dumps(report)}")


def _agy_validate(sandbox: Sandbox, target: Path, *flags: str) -> None:
    report = sandbox.run_json("agy", "plugin", "validate", str(target), *flags, "--json")
    errors = [item for item in report.get("findings", []) if item.get("severity") == "error"]
    loaded = report.get("components", {}).get("skills")
    require(report.get("manifest") == ANTIGRAVITY and not errors and loaded == len(SKILLS),
            f"agy {target}: {json.dumps(report)}")


def validate_agy(root: Path, work: Path, version: str) -> None:
    # The multi-host checkout has files Antigravity ignores with a warning (contributor
    # AGENTS.md, the portable plugin.json), so only the exact payload is checked strictly.
    _agy_validate(Sandbox(work / "agy-checkout"), root)
    payload = copy_payload(root, work / "antigravity-payload",
                           (".antigravity-plugin", "AGENTS.snippet.md", *SHARED_FILES))
    _agy_validate(Sandbox(work / "agy-strict"), payload, "--strict")
    gemini = copy_payload(root, work / "gemini-payload", (GEMINI, *SHARED_FILES))
    sandbox = Sandbox(work / "agy-gemini")
    sandbox.run("agy", "plugin", "install", str(gemini))
    listed = sandbox.run_json("agy", "plugin", "list", "--json")
    installed = [(item.get("name"), item.get("version"), sorted(item.get("skills", []))) for item in listed]
    require(installed == [("kepos", version, sorted(SKILLS))], f"agy Gemini conversion: {json.dumps(listed)}")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def model_visible_skills(prompt: Any) -> set[str]:
    """Return the ``kepos:`` skills listed in a ``codex debug prompt-input`` document."""

    return set(re.findall(r"^- (kepos:[a-z0-9-]+):", "\n".join(_strings(prompt)), re.MULTILINE))


def validate_codex(root: Path, work: Path, version: str) -> None:
    for label, manifests in CODEX_PAYLOADS.items():
        payload = copy_payload(root, work / f"{label}-payload", (*manifests, *SHARED_FILES))
        sandbox = Sandbox(work / label)
        sandbox.run("codex", "plugin", "marketplace", "add", str(payload))
        sandbox.run("codex", "plugin", "add", "kepos@kepos")
        listed = sandbox.run_json("codex", "plugin", "list", "--json").get("installed", [])
        require([(item.get("pluginId"), item.get("version")) for item in listed] == [("kepos@kepos", version)],
                f"codex {label}: unexpected installed plugins {json.dumps(listed)}")
        seen = model_visible_skills(sandbox.run_json("codex", "debug", "prompt-input", "hello"))
        require(seen == SKILL_IDS, f"codex {label}: the model sees {sorted(seen)}, not {sorted(SKILL_IDS)}")


NATIVE: tuple[tuple[str, Callable[[Path, Path, str], None]], ...] = (
    ("claude", validate_claude), ("agy", validate_agy), ("codex", validate_codex),
)


def run_native(root: Path, version: str) -> int:
    validated, skipped = [], []
    with tempfile.TemporaryDirectory(prefix="kepos-plugins-") as directory:
        for cli, validate in NATIVE:
            if shutil.which(cli) is None:
                skipped.append(cli)
                continue
            try:
                validate(root, Path(directory), version)
            except PayloadError as exc:
                print(f"FAIL {exc}")
                return 1
            validated.append(cli)
    print(f"check-plugins: OK; native validation: {', '.join(validated) or 'none'}; "
          f"not on PATH: {', '.join(skipped) or 'none'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the kepos plugin payloads without touching host state.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="Checkout to validate (default: this repository).")
    parser.add_argument("--no-native", action="store_true", help="Run only the structural checks; call no host CLI.")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    version = runpy.run_path(str(root / "src" / "kepos" / "__init__.py"))["__version__"]
    problems = structural_problems(root, version)
    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        return 1
    print(f"structural: manifests, marketplace catalogs, and the {' and '.join(SKILLS)} skills agree "
          f"for kepos {version}")
    if args.no_native:
        print("check-plugins: OK; native validation skipped (--no-native)")
        return 0
    return run_native(root, version)


if __name__ == "__main__":
    sys.exit(main())
