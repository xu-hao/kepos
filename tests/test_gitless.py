"""`kepos check` is .git-independent: identical results with, without, and beside Git."""

from __future__ import annotations

import json
from pathlib import Path
import sys

from conftest import git, init_repo, isolated_env, run_module, write

POLICY = "[files]\nmax_lines = 3\n"


def _populate(root: Path) -> None:
    write(root, "kepos.toml", POLICY)
    write(root, "src/ok.py", "x = 1\n")
    write(root, "src/big.py", "a = 1\nb = 2\nc = 3\nd = 4\n")


def _check(root: Path, env: dict[str, str]) -> tuple[int, dict]:
    proc = run_module(["check", "--json"], root, env)
    assert proc.returncode in (0, 1), proc.stderr
    return proc.returncode, json.loads(proc.stdout)


def test_check_runs_without_git_on_path_and_without_dot_git(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    _populate(root)
    assert not (root / ".git").exists()
    code, payload = _check(root, isolated_env(tmp_path, with_git=False))
    assert code == 1
    assert [v["path"] for v in payload["violations"]] == ["src/big.py"]


def test_check_never_invokes_git(tmp_path: Path) -> None:
    root = init_repo(tmp_path / "repo")
    _populate(root)
    env = isolated_env(tmp_path, with_git=False)
    log = tmp_path / "git-calls.log"
    shim = Path(env["PATH"]) / "git"
    shim.write_text(f"#!{sys.executable}\nimport sys\nopen({str(log)!r}, 'a').write(' '.join(sys.argv) + '\\n')\n"
                    "sys.exit(128)\n", encoding="utf-8")
    shim.chmod(0o755)
    code, payload = _check(root, env)
    assert code == 1
    assert not log.exists(), log.read_text()


def test_results_match_across_plain_dir_repo_and_linked_worktree(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    _populate(plain)
    repo = init_repo(tmp_path / "repo")
    _populate(repo)
    git(["add", "-A"], repo)
    git(["commit", "-q", "-m", "policy"], repo)
    worktree = tmp_path / "wt"
    git(["worktree", "add", "-q", "-b", "feature", str(worktree)], repo)
    assert (worktree / ".git").is_file()
    env = isolated_env(tmp_path, with_git=True)
    results = [_check(root, env) for root in (plain, repo, worktree)]
    findings = [(code, payload["violations"], payload["summary"]) for code, payload in results]
    assert findings[0] == findings[1] == findings[2]


def test_untracked_files_are_checked_because_git_is_ignored(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo")
    _populate(repo)
    write(repo, ".gitignore", "src/big.py\n")
    code, payload = _check(repo, isolated_env(tmp_path, with_git=True))
    assert code == 1
    assert [v["path"] for v in payload["violations"]] == ["src/big.py"]


def test_dot_git_contents_and_tool_dirs_are_never_scanned(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    write(root, "kepos.toml", POLICY)
    big = "a = 1\n" * 10
    for relpath in (".git/hooks/x.py", ".venv/lib/x.py", "node_modules/m/x.js", "pkg.egg-info/x.py",
                    "build/lib/x.py", "__pycache__/x.py"):
        write(root, relpath, big)
    code, payload = _check(root, isolated_env(tmp_path, with_git=False))
    assert code == 0, payload["violations"]
    assert payload["summary"]["files_scanned"] == 0
