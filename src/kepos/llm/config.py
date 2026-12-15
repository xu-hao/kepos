"""Load and validate machine-local LLM backend configuration for ``kepos retro --llm``.

Backend configuration never lives in tracked ``kepos.toml``: it is loaded strictly from
machine-local files, environment variables, and CLI overrides, and rejects literal secrets.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import math
import os
from pathlib import Path
import re
import tomllib
from typing import Any
from urllib.parse import urlparse

from kepos.friction.redact import TOKEN_PATTERNS, URL_CREDENTIALS, redact
from kepos.models import KeposError

VALID_BACKENDS = ("agy", "claude", "codex", "openai-compat", "command")
DEFAULT_TIMEOUT_SECONDS = 120.0

ENV_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SECRET_KEY_NAMES = frozenset({
    "api_key", "apikey", "token", "access_token", "secret", "secret_key",
    "password", "passwd", "authorization", "bearer", "key", "credential", "credentials",
})
SECRET_PREFIXES = (
    "sk-", "sk_", "pk_", "rk_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
    "github_pat_", "glpat-", "aiza", "akia", "asia", "ya29.", "xox", "npm_", "pypi-", "bearer ",
)
ENTRY_KEYS = frozenset({
    "backend", "model", "effort", "base_url", "api_key_env", "env_file", "command", "timeout_seconds",
})
SHORTHAND_ONLY_KEYS = ENTRY_KEYS - {"timeout_seconds", "env_file"}


@dataclass(frozen=True)
class BackendSpec:
    """Validated specification for one ordered LLM backend."""

    backend: str
    model: str | None = None
    effort: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    env_file: str | None = None
    fallback_env_file: str | None = None
    command: tuple[str, ...] = ()
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class LlmOverrides:
    """CLI-level overrides for ``kepos retro --llm``."""

    config_path: Path | None = None
    backend: str | None = None
    model: str | None = None
    effort: str | None = None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise KeposError(f"{path}: invalid TOML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise KeposError(f"{path}: cannot read LLM config: {exc}") from exc


def _expand_home(raw: str, environ: Mapping[str, str]) -> str:
    if raw == "~" or raw.startswith("~/"):
        home = environ.get("HOME")
        if home:
            return home + raw[1:]
    return os.path.expanduser(raw)


def _resolve_env_file(where: str, value: Any, base_dir: Path | None, environ: Mapping[str, str]) -> str:
    text = _validate_opt_str(where, value)
    if text is None:
        raise KeposError(f"{where} must be a non-empty path string")
    expanded = Path(_expand_home(text, environ))
    if not expanded.is_absolute() and base_dir is not None:
        return str((base_dir / expanded).resolve())
    return str(expanded)


def _default_config_dir(environ: Mapping[str, str]) -> Path:
    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(_expand_home(xdg, environ)) / "kepos"
    home = environ.get("HOME") or os.path.expanduser("~")
    return Path(home) / ".config" / "kepos"


def find_llm_config(config_path: Path | None, environ: Mapping[str, str]) -> Path | None:
    """Locate the machine-local LLM config file in strict precedence order."""

    if config_path is not None:
        resolved = Path(_expand_home(str(config_path), environ))
        if not resolved.is_file():
            raise KeposError(f"--llm-config file not found: {config_path}")
        return resolved
    env_path = environ.get("KEPOS_LLM_CONFIG", "").strip()
    if env_path:
        resolved = Path(_expand_home(env_path, environ))
        if not resolved.is_file():
            raise KeposError(f"KEPOS_LLM_CONFIG file not found: {env_path}")
        return resolved
    candidates: list[Path] = []
    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        candidates.append(Path(_expand_home(xdg, environ)) / "kepos" / "config.toml")
    home = environ.get("HOME") or os.path.expanduser("~")
    candidates.append(Path(home) / ".config" / "kepos" / "config.toml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _reject_secret_keys(where: str, table: Mapping[str, Any]) -> None:
    for key in sorted(table):
        if key.lower() in SECRET_KEY_NAMES:
            raise KeposError(
                f"{where}: literal secret key {key!r} is forbidden; use 'api_key_env' naming an environment variable"
            )


def _looks_like_secret(value: str) -> bool:
    lowered = value.lower()
    if lowered.startswith(SECRET_PREFIXES):
        return True
    if any(pattern.search(value) for pattern in TOKEN_PATTERNS):
        return True
    return redact(value) != value


def validate_api_key_env(where: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise KeposError(f"{where} must be a non-empty environment variable name")
    name = value.strip()
    if _looks_like_secret(name) or not ENV_IDENTIFIER.match(name):
        raise KeposError(
            f"{where} must be an environment variable identifier (e.g. OPENAI_API_KEY), not a literal secret"
        )
    return name


def _validate_base_url(where: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise KeposError(f"{where} must be a non-empty http(s) URL")
    url = value.strip()
    if URL_CREDENTIALS.search(url):
        raise KeposError(f"{where} must not embed credentials in the URL; use 'api_key_env'")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise KeposError(f"{where} must be a valid http:// or https:// URL")
    return url


def _validate_timeout(where: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KeposError(f"{where} must be a positive number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise KeposError(f"{where} must be a positive number")
    return number


def _validate_opt_str(where: str, value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise KeposError(f"{where} must be a non-empty string")
    return value.strip()


def _validate_command(where: str, value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(part, str) and part for part in value):
        raise KeposError(f"{where} must be a non-empty array of non-empty strings")
    return tuple(value)


def _validate_backend_fields(where: str, spec: BackendSpec) -> BackendSpec:
    if spec.backend not in VALID_BACKENDS:
        raise KeposError(f"{where}.backend must be one of {list(VALID_BACKENDS)}, not {spec.backend!r}")
    if spec.backend == "command":
        if not spec.command:
            raise KeposError(f"{where}: backend 'command' requires a non-empty 'command' list")
    elif spec.command:
        raise KeposError(f"{where}: 'command' is only valid when backend = 'command'")
    if spec.backend == "openai-compat":
        if not spec.base_url:
            raise KeposError(f"{where}: backend 'openai-compat' requires 'base_url'")
        if not spec.model:
            raise KeposError(f"{where}: backend 'openai-compat' requires 'model'")
    else:
        if spec.base_url is not None:
            raise KeposError(f"{where}: 'base_url' is only valid when backend = 'openai-compat'")
        if spec.api_key_env is not None:
            raise KeposError(f"{where}: 'api_key_env' is only valid when backend = 'openai-compat'")
    return spec


def _parse_entry(where: str, raw: Any, default_timeout: float, default_env_file: str | None,
                 base_dir: Path, environ: Mapping[str, str]) -> BackendSpec:
    if not isinstance(raw, dict):
        raise KeposError(f"{where} must be a table")
    _reject_secret_keys(where, raw)
    unknown = sorted(set(raw) - ENTRY_KEYS)
    if unknown:
        raise KeposError(f"{where}: unknown keys {unknown}; known: {sorted(ENTRY_KEYS)}")
    backend = raw.get("backend")
    if not isinstance(backend, str) or not backend.strip():
        raise KeposError(f"{where}.backend is required")
    model = _validate_opt_str(f"{where}.model", raw.get("model"))
    effort = _validate_opt_str(f"{where}.effort", raw.get("effort"))
    base_url = _validate_base_url(f"{where}.base_url", raw["base_url"]) if "base_url" in raw else None
    api_key_env = validate_api_key_env(f"{where}.api_key_env", raw["api_key_env"]) if "api_key_env" in raw else None
    env_file = (
        _resolve_env_file(f"{where}.env_file", raw["env_file"], base_dir, environ)
        if "env_file" in raw else default_env_file
    )
    command = _validate_command(f"{where}.command", raw["command"]) if "command" in raw else ()
    timeout = _validate_timeout(f"{where}.timeout_seconds", raw["timeout_seconds"]) if "timeout_seconds" in raw else (
        default_timeout
    )
    spec = BackendSpec(backend.strip(), model, effort, base_url, api_key_env, env_file, None, command, timeout)
    return _validate_backend_fields(where, spec)


def _parse_config_file(path: Path, environ: Mapping[str, str]) -> list[BackendSpec]:
    data = _read_toml(path)
    label = str(path)
    _reject_secret_keys(label, data)
    unknown_top = sorted(set(data) - {"retro"})
    if unknown_top:
        raise KeposError(f"{label}: unknown top-level section(s) {unknown_top}; expected [retro.llm]")
    retro = data.get("retro")
    if retro is None:
        return []
    if not isinstance(retro, dict):
        raise KeposError(f"{label}: [retro] must be a table")
    _reject_secret_keys(f"{label}: [retro]", retro)
    unknown_retro = sorted(set(retro) - {"llm"})
    if unknown_retro:
        raise KeposError(f"{label}: unknown [retro] key(s) {unknown_retro}; expected [retro.llm]")
    llm = retro.get("llm")
    if llm is None:
        return []
    if not isinstance(llm, dict):
        raise KeposError(f"{label}: [retro.llm] must be a table")
    return _parse_llm_section(f"{label}: [retro.llm]", llm, path.parent, environ)


def _parse_llm_section(where: str, llm: dict[str, Any], base_dir: Path,
                       environ: Mapping[str, str]) -> list[BackendSpec]:
    _reject_secret_keys(where, llm)
    unknown = sorted(set(llm) - (ENTRY_KEYS | {"backends"}))
    if unknown:
        raise KeposError(f"{where}: unknown key(s) {unknown}")
    default_timeout = _validate_timeout(f"{where}.timeout_seconds", llm["timeout_seconds"]) if (
        "timeout_seconds" in llm
    ) else DEFAULT_TIMEOUT_SECONDS
    default_env_file = (
        _resolve_env_file(f"{where}.env_file", llm["env_file"], base_dir, environ) if "env_file" in llm else None
    )
    if "backends" in llm:
        conflict = sorted(set(llm) & SHORTHAND_ONLY_KEYS)
        if conflict:
            raise KeposError(f"{where}: cannot combine [[retro.llm.backends]] with shorthand key(s) {conflict}")
        items = llm["backends"]
        if not isinstance(items, list) or not items:
            raise KeposError(f"{where}.backends must be a non-empty array of tables ([[retro.llm.backends]])")
        return [
            _parse_entry(f"{where}.backends[{idx}]", item, default_timeout, default_env_file, base_dir, environ)
            for idx, item in enumerate(items)
        ]
    if not llm:
        return []
    return [_parse_entry(where, llm, DEFAULT_TIMEOUT_SECONDS, None, base_dir, environ)]


def _read_overrides(overrides: LlmOverrides, environ: Mapping[str, str]) -> dict[str, str | None]:
    raw_backend = overrides.backend if overrides.backend is not None else environ.get("KEPOS_LLM_BACKEND")
    raw_model = overrides.model if overrides.model is not None else environ.get("KEPOS_LLM_MODEL")
    raw_effort = overrides.effort if overrides.effort is not None else environ.get("KEPOS_LLM_EFFORT")
    raw_url = environ.get("KEPOS_LLM_BASE_URL")
    raw_key_env = environ.get("KEPOS_LLM_API_KEY_ENV")
    raw_env_file = environ.get("KEPOS_LLM_ENV_FILE")
    backend = _validate_opt_str("backend override", raw_backend) if raw_backend not in (None, "") else None
    if backend is not None and backend not in VALID_BACKENDS:
        raise KeposError(f"unknown LLM backend {backend!r}; known: {list(VALID_BACKENDS)}")
    model = _validate_opt_str("model override", raw_model) if raw_model not in (None, "") else None
    effort = _validate_opt_str("effort override", raw_effort) if raw_effort not in (None, "") else None
    base_url = _validate_base_url("KEPOS_LLM_BASE_URL", raw_url) if raw_url not in (None, "") else None
    api_key_env = validate_api_key_env("KEPOS_LLM_API_KEY_ENV", raw_key_env) if raw_key_env not in (None, "") else None
    env_file = (
        _resolve_env_file("KEPOS_LLM_ENV_FILE", raw_env_file, None, environ)
        if raw_env_file not in (None, "") else None
    )
    return {
        "backend": backend, "model": model, "effort": effort,
        "base_url": base_url, "api_key_env": api_key_env, "env_file": env_file,
    }


def _apply_override(spec: BackendSpec, values: Mapping[str, str | None], sibling_env: str | None) -> BackendSpec:
    updates: dict[str, Any] = {}
    if values["model"] is not None:
        updates["model"] = values["model"]
    if values["effort"] is not None:
        updates["effort"] = values["effort"]
    if values["env_file"] is not None:
        updates["env_file"] = values["env_file"]
    if spec.backend == "openai-compat":
        if values["base_url"] is not None:
            updates["base_url"] = values["base_url"]
        if values["api_key_env"] is not None:
            updates["api_key_env"] = values["api_key_env"]
        if updates.get("env_file", spec.env_file) is None and sibling_env is not None:
            updates["fallback_env_file"] = sibling_env
    return _validate_backend_fields(f"backend '{spec.backend}'", replace(spec, **updates))


def load_llm_backends(overrides: LlmOverrides | None = None,
                      environ: Mapping[str, str] | None = None) -> list[BackendSpec]:
    """Resolve and validate the ordered list of LLM backends to attempt."""

    opts = overrides or LlmOverrides()
    env = os.environ if environ is None else environ
    values = _read_overrides(opts, env)
    config_file = find_llm_config(opts.config_path, env)
    configured = _parse_config_file(config_file, env) if config_file is not None else []
    config_dir = config_file.parent if config_file is not None else _default_config_dir(env)
    sibling = config_dir / ".env"
    sibling_env = str(sibling) if sibling.is_file() else None
    target = values["backend"]
    if target is not None:
        matched = [spec for spec in configured if spec.backend == target]
        if matched:
            return [_apply_override(spec, values, sibling_env) for spec in matched]
        fresh = BackendSpec(
            backend=target,
            model=values["model"],
            effort=values["effort"],
            base_url=values["base_url"] if target == "openai-compat" else None,
            api_key_env=values["api_key_env"] if target == "openai-compat" else None,
            env_file=values["env_file"],
            fallback_env_file=sibling_env if target == "openai-compat" and values["env_file"] is None else None,
        )
        return [_validate_backend_fields(f"backend '{target}'", fresh)]
    if not configured:
        raise KeposError(
            "no LLM backend configured; add [retro.llm] or [[retro.llm.backends]] to "
            "~/.config/kepos/config.toml (or pass --llm-config / --llm-backend)"
        )
    return [_apply_override(spec, values, sibling_env) for spec in configured]
