"""Tracked ``[[retro.rules]]`` validation, ratchet preservation, and machine-local LLM config loading."""

from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from conftest import kepos, kepos_json, write
from kepos.config import RetroRule, load_config
from kepos.llm.config import BackendSpec, LlmOverrides, load_llm_backends
from kepos.models import KeposError


def test_retro_rules_loaded_with_defaults_and_explicit_fields(tmp_path: Path) -> None:
    write(
        tmp_path,
        "kepos.toml",
        """
[[retro.rules]]
id = "no-silent-fallback"
description = "Do not swallow errors silently."

[[retro.rules]]
id = "update-docs"
description = "Update docs when CLI flags change."
sources = ["git", "transcripts", "git"]
weight = "high"
origin = "learned"
""",
    )
    config = load_config(tmp_path)
    assert config.get("retro", "rules") == (
        RetroRule("no-silent-fallback", "Do not swallow errors silently.",
                  ("git", "gate_logs", "transcripts"), "medium", "manual"),
        RetroRule("update-docs", "Update docs when CLI flags change.",
                  ("git", "transcripts"), "high", "learned"),
    )


def test_pyproject_retro_rules_loaded(tmp_path: Path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        """
[project]
name = "sample"

[[tool.kepos.retro.rules]]
id = "check-migrations"
description = "Use locks on schema migrations."
sources = ["git", "gate_logs"]
weight = "low"
origin = "learned"
""",
    )
    config = load_config(tmp_path)
    assert config.get("retro", "rules") == (
        RetroRule("check-migrations", "Use locks on schema migrations.", ("git", "gate_logs"), "low", "learned"),
    )


@pytest.mark.parametrize(
    ("toml", "needle"),
    [
        ("[[retro.rules]]\nid = 'Bad_ID'\ndescription = 'x'\n", "kebab-case"),
        ("[[retro.rules]]\ndescription = 'missing id'\n", "kebab-case"),
        ("[[retro.rules]]\nid = 'a'\ndescription = '   '\n", "non-empty string"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\nsources = []\n", "non-empty array"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\nsources = ['ci']\n", "unknown sources"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\nweight = 'urgent'\n", "weight must be one of"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\norigin = 'auto'\n", "origin must be one of"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\nextra = 1\n", "unknown keys"),
        (
            "[[retro.rules]]\nid = 'dup'\ndescription = 'first'\n"
            "[[retro.rules]]\nid = 'dup'\ndescription = 'second'\n",
            "duplicate rule id 'dup'",
        ),
        ("[retro]\nrules = ['not-a-table']\n", "must be a table"),
        ("[retro]\nrules = 'not-a-list'\n", "array of tables"),
        ("[retro.llm]\nbackend = 'claude'\n", "unknown key retro.llm"),
        ("[[retro.llm.backends]]\nbackend = 'command'\ncommand = ['sh']\n", "unknown key retro.llm"),
        ("[retro]\nbase_url = 'https://api.example.com'\n", "unknown key retro.base_url"),
        ("[retro]\napi_key = 'secret'\n", "unknown key retro.api_key"),
        ("[retro]\nenv_file = '.env'\n", "unknown key retro.env_file"),
        ("[[retro.rules]]\nid = 'a'\ndescription = 'x'\nenv_file = '.env'\n", "unknown keys"),
        ("[llm]\nbackend = 'agy'\n", "unknown section [llm]"),
    ],
)
def test_invalid_retro_rules_or_tracked_llm_keys_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, toml: str, needle: str
) -> None:
    write(tmp_path, "kepos.toml", toml)
    code, _, err = kepos(["gate"], tmp_path, capsys, monkeypatch)
    assert code == 2 and needle in err


def test_ratchet_preserves_retro_rules_in_kepos_and_pyproject(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    kepos_dir = tmp_path / "kepos-case"
    write(
        kepos_dir,
        "kepos.toml",
        '''[files]
max_lines = 2

[[retro.rules]]
id = "before-ratchets"
description = """
Keep [ratchets] intact even when mentioned in a multiline description.
"""
sources = ["git"]
weight = "high"
origin = "learned"

[[retro.rules]]
id = "second-rule"
description = "Watch gate logs."
sources = ["gate_logs"]
''',
    )
    write(kepos_dir, "src/big.py", "a = 1\nb = 2\nc = 3\nd = 4\n")
    code, _ = kepos_json(["ratchet", "--init"], kepos_dir, capsys, monkeypatch)
    assert code == 0
    write(kepos_dir, "src/big.py", "a = 1\nb = 2\nc = 3\n")
    code, _ = kepos_json(["ratchet", "--tighten"], kepos_dir, capsys, monkeypatch)
    assert code == 0
    assert [r.id for r in load_config(kepos_dir).get("retro", "rules")] == ["before-ratchets", "second-rule"]

    py_dir = tmp_path / "pyproject-case"
    write(
        py_dir,
        "pyproject.toml",
        """[project]
name = "demo"

[tool.kepos.files]
max_lines = 2

[[tool.kepos.retro.rules]]
id = "py-rule"
description = "Keep pyproject rules."
origin = "learned"
""",
    )
    write(py_dir, "src/big.py", "a = 1\nb = 2\nc = 3\n")
    code, _ = kepos_json(["ratchet", "--init"], py_dir, capsys, monkeypatch)
    assert code == 0
    assert [r.id for r in load_config(py_dir).get("retro", "rules")] == ["py-rule"]


def test_fresh_ratchet_init_allows_appending_retro_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path, "src/a.py", "x = 1\n")
    code, _ = kepos_json(["ratchet", "--init"], tmp_path, capsys, monkeypatch)
    assert code == 0
    policy = tmp_path / "kepos.toml"
    updated = policy.read_text(encoding="utf-8") + '\n[[retro.rules]]\nid = "added"\ndescription = "Works."\n'
    policy.write_text(updated, encoding="utf-8")
    assert tomllib.loads(updated)["retro"]["rules"][0]["id"] == "added"
    assert load_config(tmp_path).get("retro", "rules")[0].id == "added"


def test_machine_local_config_precedence_and_shorthand(tmp_path: Path) -> None:
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    write(home, ".config/kepos/config.toml", "[retro.llm]\nbackend = 'codex'\nmodel = 'home-m'\n")
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(xdg)}
    assert load_llm_backends(environ=env) == [BackendSpec("codex", model="home-m")]

    write(xdg, "kepos/config.toml", "[retro.llm]\nbackend = 'claude'\nmodel = 'xdg-m'\n")
    assert load_llm_backends(environ=env) == [BackendSpec("claude", model="xdg-m")]

    env_cfg = write(tmp_path, "env.toml", "[[retro.llm.backends]]\nbackend = 'agy'\nmodel = 'env-m'\n")
    env["KEPOS_LLM_CONFIG"] = str(env_cfg)
    assert load_llm_backends(environ=env) == [BackendSpec("agy", model="env-m")]

    cli_cfg = write(
        tmp_path,
        "cli.toml",
        """
[[retro.llm.backends]]
backend = "agy"
model = "m1"
effort = "high"
timeout_seconds = 45

[[retro.llm.backends]]
backend = "openai-compat"
base_url = "https://api.example.com/v1"
model = "m2"
api_key_env = "OPENAI_API_KEY"
""",
    )
    specs = load_llm_backends(LlmOverrides(config_path=cli_cfg), environ=env)
    assert specs == [
        BackendSpec("agy", model="m1", effort="high", timeout_seconds=45.0),
        BackendSpec("openai-compat", model="m2", base_url="https://api.example.com/v1",
                    api_key_env="OPENAI_API_KEY", timeout_seconds=120.0),
    ]


def test_env_and_cli_overrides_take_precedence(tmp_path: Path) -> None:
    cfg = write(
        tmp_path,
        "llm.toml",
        """
[[retro.llm.backends]]
backend = "agy"
model = "cfg-agy"

[[retro.llm.backends]]
backend = "openai-compat"
base_url = "https://cfg.example.com/v1"
model = "cfg-oai"
api_key_env = "CFG_KEY"
""",
    )
    env = {
        "KEPOS_LLM_BACKEND": "openai-compat",
        "KEPOS_LLM_MODEL": "env-model",
        "KEPOS_LLM_EFFORT": "low",
        "KEPOS_LLM_BASE_URL": "https://env.example.com/v1",
        "KEPOS_LLM_API_KEY_ENV": "ENV_KEY",
    }
    specs = load_llm_backends(LlmOverrides(config_path=cfg, model="cli-model", effort="high"), environ=env)
    assert specs == [
        BackendSpec("openai-compat", model="cli-model", effort="high",
                    base_url="https://env.example.com/v1", api_key_env="ENV_KEY"),
    ]
    # Pure env + CLI without any config file works for openai-compat and CLI backends.
    pure = load_llm_backends(LlmOverrides(backend="claude", model="sonnet"), environ={"HOME": str(tmp_path)})
    assert pure == [BackendSpec("claude", model="sonnet")]


@pytest.mark.parametrize(
    ("toml", "needle"),
    [
        ("[retro.llm]\nbackend = 'unknown'\n", "backend must be one of"),
        ("[retro.llm]\nbackend = 'command'\n", "requires a non-empty 'command'"),
        ("[retro.llm]\nbackend = 'command'\ncommand = []\n", "non-empty array"),
        ("[retro.llm]\nbackend = 'agy'\ncommand = ['echo']\n", "only valid when backend = 'command'"),
        ("[retro.llm]\nbackend = 'openai-compat'\nmodel = 'm'\n", "requires 'base_url'"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\n", "requires 'model'"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://u:p@a.test/v1'\nmodel = 'm'\n",
         "must not embed credentials"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'ftp://a.test'\nmodel = 'm'\n", "http:// or https://"),
        ("[retro.llm]\nbackend = 'claude'\nbase_url = 'https://a.test/v1'\n",
         "only valid when backend = 'openai-compat'"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\napi_key = 'sk-1234'\n",
         "literal secret key"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\n"
         "api_key_env = 'sk-1234567890abcdef12345'\n", "not a literal secret"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\n"
         "api_key_env = 'ghp_1234567890abcdef123456'\n", "not a literal secret"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\n"
         "api_key_env = 'AIzaSyDummyKey123456789012345678901234'\n", "not a literal secret"),
        ("[retro.llm]\nbackend = 'agy'\ntimeout_seconds = 0\n", "positive number"),
        ("[retro.llm]\nbackend = 'agy'\ntimeout_seconds = true\n", "positive number"),
        ("[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\nenv_file = '   '\n",
         "non-empty string"),
        ("[retro.llm]\nbackend = 'agy'\n[[retro.llm.backends]]\nbackend = 'claude'\n", "cannot combine"),
        ("[other]\nx = 1\n", "unknown top-level"),
    ],
)
def test_invalid_machine_local_config_is_rejected(tmp_path: Path, toml: str, needle: str) -> None:
    cfg = write(tmp_path, "bad.toml", toml)
    with pytest.raises(KeposError, match=needle):
        load_llm_backends(LlmOverrides(config_path=cfg), environ={"HOME": str(tmp_path)})


def test_missing_config_and_secret_env_override_rejected(tmp_path: Path) -> None:
    with pytest.raises(KeposError, match="not found"):
        load_llm_backends(LlmOverrides(config_path=tmp_path / "missing.toml"), environ={})
    with pytest.raises(KeposError, match="KEPOS_LLM_CONFIG"):
        load_llm_backends(environ={"KEPOS_LLM_CONFIG": str(tmp_path / "missing.toml")})
    with pytest.raises(KeposError, match="no LLM backend configured"):
        load_llm_backends(environ={"HOME": str(tmp_path)})
    with pytest.raises(KeposError, match="not a literal secret"):
        load_llm_backends(LlmOverrides(backend="agy"), environ={"KEPOS_LLM_API_KEY_ENV": "sk-live-secret1234567890"})


def test_env_file_relative_tilde_inheritance_and_sibling_discovery(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cfg_dir = tmp_path / "conf"
    cfg = write(
        cfg_dir,
        "config.toml",
        """
[retro.llm]
env_file = "secrets/.env"

[[retro.llm.backends]]
backend = "openai-compat"
base_url = "https://api.example.com/v1"
model = "m1"
api_key_env = "KEY_ONE"

[[retro.llm.backends]]
backend = "openai-compat"
base_url = "https://api.example.com/v1"
model = "m2"
api_key_env = "KEY_TWO"
env_file = "~/custom.env"
""",
    )
    specs = load_llm_backends(LlmOverrides(config_path=cfg), environ={"HOME": str(home)})
    assert specs[0].env_file == str((cfg_dir / "secrets" / ".env").resolve())
    assert specs[1].env_file == str(home / "custom.env")

    # KEPOS_LLM_ENV_FILE overrides configured env_file.
    override_env = str(tmp_path / "override.env")
    overridden = load_llm_backends(LlmOverrides(config_path=cfg),
                                   environ={"HOME": str(home), "KEPOS_LLM_ENV_FILE": override_env})
    assert [s.env_file for s in overridden] == [override_env, override_env]

    # Sibling .env next to config.toml is discovered automatically when env_file is omitted.
    sib_dir = tmp_path / "sib"
    sib_cfg = write(
        sib_dir,
        "config.toml",
        "[retro.llm]\nbackend = 'openai-compat'\nbase_url = 'https://a.test/v1'\nmodel = 'm'\napi_key_env = 'K'\n",
    )
    sib_env = write(sib_dir, ".env", "K=val\n")
    [spec] = load_llm_backends(LlmOverrides(config_path=sib_cfg), environ={"HOME": str(home)})
    assert spec.env_file is None and spec.fallback_env_file == str(sib_env)
