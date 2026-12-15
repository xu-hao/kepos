"""Zero-dependency LLM backend protocol, 5 adapters, confinement guard, and ordered failover."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
from typing import Any, Protocol
import urllib.error
import urllib.request

from kepos.friction.redact import REDACTED, safe_text
from kepos.llm.config import BackendSpec
from kepos.models import KeposError

MAX_HTTP_ERROR_BYTES = 4096

QUOTA_PATTERN = re.compile(
    r"(?i)\b429\b|rate[ _-]?limit|quota|usage[ _-]?limit|insufficient[ _-]?quota|"
    r"out of credits?|credit[s ]+(?:exhausted|limit|insufficient)|capacity|"
    r"overloaded|too many requests|resource[ _-]?exhausted|limit reached|billing"
)
AUTH_PATTERN = re.compile(
    r"(?i)\b40[13]\b|unauthorized|unauthenticated|forbidden|invalid[ _-]?api[ _-]?key|"
    r"not logged in|logged out|login required|authentication|auth(?:orization)? failed|please log in"
)
CODE_FENCE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
EXPORT_PREFIX = re.compile(r"^export\s+")
INLINE_COMMENT = re.compile(r"\s+#.*$")


def _scrub_secret(text: str, secret: str | None) -> str:
    return text.replace(secret, REDACTED) if secret else text


class LlmRuntimeError(Exception):
    """A runtime, transport, quota, auth, or malformed-output backend failure eligible for failover."""

    def __init__(self, reason: str, detail: str, *, secret: str | None = None) -> None:
        self.reason = reason
        self.detail = safe_text(_scrub_secret(detail, secret), 240)
        super().__init__(f"{reason}: {self.detail}")


class LlmBackend(Protocol):
    """Uniform structured-JSON completion protocol implemented by all 5 adapters."""

    @property
    def spec(self) -> BackendSpec: ...

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Run one prompt with a JSON schema and return the parsed JSON object."""


@dataclass(frozen=True)
class Attempt:
    """One recorded backend attempt during ordered failover."""

    backend: str
    model: str | None
    status: str
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"backend": self.backend, "model": self.model, "status": self.status, "error": self.error}


def classify_error_text(text: str, default: str = "process_error") -> str:
    if QUOTA_PATTERN.search(text):
        return "quota"
    if AUTH_PATTERN.search(text):
        return "auth"
    return default


def _parse_json_dict(raw: str, label: str, *, secret: str | None = None) -> dict[str, Any]:
    text = raw.strip()
    fenced = CODE_FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise LlmRuntimeError("invalid_json", f"{label}: response is not valid JSON ({exc})", secret=secret) from exc
    if not isinstance(parsed, dict):
        raise LlmRuntimeError(
            "invalid_json", f"{label}: expected JSON object, got {type(parsed).__name__}", secret=secret,
        )
    return parsed


def _extract_envelope(envelope: dict[str, Any], label: str) -> dict[str, Any]:
    if envelope.get("is_error") is True or envelope.get("status") in ("error", "failed"):
        detail = str(envelope.get("error") or envelope.get("result") or envelope.get("message") or "backend error")
        raise LlmRuntimeError(classify_error_text(detail), f"{label}: {detail}")
    for key in ("structured_output", "result", "response", "output", "text"):
        value = envelope.get(key)
        if isinstance(value, dict):
            return value
        if isinstance(value, str) and value.strip():
            return _parse_json_dict(value, label)
    if "rule_hits" in envelope:
        return envelope
    raise LlmRuntimeError("invalid_json", f"{label}: JSON envelope missing structured output")


def _run_confined(argv: list[str], stdin_text: str, timeout: float, label: str,
                  environ: Mapping[str, str] | None = None) -> str:
    """Spawn a CLI backend with cwd set to a fresh empty temporary directory outside any repo."""

    env = dict(os.environ if environ is None else environ)
    with tempfile.TemporaryDirectory(prefix="kepos-llm-cwd-") as empty_dir:
        try:
            proc = subprocess.run(
                argv, input=stdin_text, cwd=empty_dir, env=env, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
            )
        except FileNotFoundError as exc:
            raise LlmRuntimeError("missing_binary", f"{label}: executable not found ({argv[0]})") from exc
        except PermissionError as exc:
            raise LlmRuntimeError("missing_binary", f"{label}: executable not runnable ({argv[0]})") from exc
        except subprocess.TimeoutExpired as exc:
            raise LlmRuntimeError("timeout", f"{label}: timed out after {timeout:g}s") from exc
        except OSError as exc:
            raise LlmRuntimeError("process_error", f"{label}: cannot spawn {argv[0]}: {exc}") from exc
    if proc.returncode != 0:
        combined = f"{proc.stderr.strip()} {proc.stdout.strip()}".strip() or f"exit status {proc.returncode}"
        raise LlmRuntimeError(classify_error_text(combined), f"{label}: {combined}")
    return proc.stdout


def _extract_codex_jsonl(stdout: str, label: str) -> dict[str, Any]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise LlmRuntimeError("invalid_json", f"{label}: empty stdout")
    if len(lines) == 1:
        single = _parse_json_dict(lines[0], label)
        if single.get("type") not in ("item.completed", "error", "turn.failed"):
            return _extract_envelope(single, label)
    final_text: str | None = None
    for line in lines:
        event = _parse_json_dict(line, label)
        kind = event.get("type")
        if kind in ("error", "turn.failed"):
            detail = str(event.get("message") or event.get("error") or line)
            raise LlmRuntimeError(classify_error_text(detail), f"{label}: {detail}")
        if kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    final_text = text
    if final_text is None:
        raise LlmRuntimeError("invalid_json", f"{label}: no agent_message found in codex JSONL stream")
    return _parse_json_dict(final_text, label)


@dataclass(frozen=True)
class AgyBackend:
    spec: BackendSpec
    environ: Mapping[str, str] | None = None

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="kepos-llm-schema-") as schema_dir:
            schema_file = Path(schema_dir) / "schema.json"
            schema_file.write_text(json.dumps(schema), encoding="utf-8")
            argv = [
                "agy", "-p", "--output-format", "json", "--json-schema", str(schema_file),
                "--disable-slash-commands",
            ]
            if self.spec.model:
                argv += ["--model", self.spec.model]
            if self.spec.effort:
                argv += ["--effort", self.spec.effort]
            stdout = _run_confined(argv, prompt, self.spec.timeout_seconds, "agy", self.environ)
        return _extract_envelope(_parse_json_dict(stdout, "agy"), "agy")


@dataclass(frozen=True)
class ClaudeBackend:
    spec: BackendSpec
    environ: Mapping[str, str] | None = None

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        schema_str = json.dumps(schema, separators=(",", ":"))
        argv = [
            "claude", "-p", "--output-format", "json", "--json-schema", schema_str,
            "--no-session-persistence", "--tools", "",
        ]
        if self.spec.model:
            argv += ["--model", self.spec.model]
        if self.spec.effort:
            argv += ["--effort", self.spec.effort]
        stdout = _run_confined(argv, prompt, self.spec.timeout_seconds, "claude", self.environ)
        return _extract_envelope(_parse_json_dict(stdout, "claude"), "claude")


@dataclass(frozen=True)
class CodexBackend:
    spec: BackendSpec
    environ: Mapping[str, str] | None = None

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="kepos-llm-schema-") as schema_dir:
            schema_file = Path(schema_dir) / "schema.json"
            schema_file.write_text(json.dumps(schema), encoding="utf-8")
            argv = [
                "codex", "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
                "--output-schema", str(schema_file), "--json",
            ]
            if self.spec.model:
                argv += ["--model", self.spec.model]
            if self.spec.effort:
                argv += ["-c", f"model_reasoning_effort={self.spec.effort}"]
            stdout = _run_confined(argv, prompt, self.spec.timeout_seconds, "codex", self.environ)
        return _extract_codex_jsonl(stdout, "codex")


@dataclass(frozen=True)
class CommandBackend:
    spec: BackendSpec
    environ: Mapping[str, str] | None = None

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        request: dict[str, Any] = {"format": "kepos-llm-request-v1", "prompt": prompt, "json_schema": schema}
        if self.spec.model:
            request["model"] = self.spec.model
        if self.spec.effort:
            request["effort"] = self.spec.effort
        stdout = _run_confined(list(self.spec.command), json.dumps(request), self.spec.timeout_seconds,
                               "command", self.environ)
        return _parse_json_dict(stdout, "command")


def _http_error_reason(status: int, body: str) -> str:
    if status == 429:
        return "quota"
    if status in (401, 403):
        return "auth"
    if 500 <= status < 600:
        return "http_5xx"
    return classify_error_text(body, "http_error")


def _extract_openai_content(payload: dict[str, Any], *, secret: str | None = None) -> dict[str, Any]:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise LlmRuntimeError("invalid_json", "openai-compat: response missing choices[0]", secret=secret)
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise LlmRuntimeError("invalid_json", "openai-compat: choices[0] missing message", secret=secret)
    parsed = message.get("parsed")
    if isinstance(parsed, dict):
        return parsed
    content = message.get("content")
    if isinstance(content, list):
        parts = [str(block.get("text", "")) for block in content if isinstance(block, dict)]
        content = "\n".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise LlmRuntimeError("invalid_json", "openai-compat: empty message content", secret=secret)
    return _parse_json_dict(content, "openai-compat", secret=secret)


def _unquote_env_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            return inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return INLINE_COMMENT.sub("", value).strip()


def read_env_file(path: Path) -> dict[str, str]:
    """Read ``KEY=VALUE`` pairs from a ``.env`` file (ignoring blank lines and ``#`` comments)."""

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = EXPORT_PREFIX.sub("", line)
        key, sep, rest = line.partition("=")
        name = key.strip()
        if not sep or not name:
            continue
        values[name] = _unquote_env_value(rest)
    return values


def _resolve_api_key(spec: BackendSpec, environ: Mapping[str, str]) -> str:
    assert spec.api_key_env is not None
    direct = environ.get(spec.api_key_env, "").strip()
    if direct:
        return direct
    target = spec.env_file or spec.fallback_env_file
    if target is None:
        raise LlmRuntimeError("missing_api_key", f"environment variable {spec.api_key_env} is not set")
    label = "env_file" if spec.env_file else "sibling .env"
    try:
        loaded = read_env_file(Path(target))
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else type(exc).__name__
        raise LlmRuntimeError("missing_api_key", f"cannot read {label} for {spec.api_key_env}: {reason}") from exc
    token = loaded.get(spec.api_key_env, "").strip()
    if not token:
        raise LlmRuntimeError("missing_api_key", f"{spec.api_key_env} is not set in environment or {label}")
    return token


@dataclass(frozen=True)
class OpenAICompatBackend:
    spec: BackendSpec
    environ: Mapping[str, str] | None = None

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        env = os.environ if self.environ is None else self.environ
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        token: str | None = None
        if self.spec.api_key_env:
            token = _resolve_api_key(self.spec, env)
            headers["Authorization"] = f"Bearer {token}"
        assert self.spec.base_url is not None
        url = f"{self.spec.base_url.rstrip('/')}/chat/completions"
        body = {
            "model": self.spec.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "kepos_retro_analysis", "strict": True, "schema": schema},
            },
        }
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        raw = self._post(request, token)
        return _extract_openai_content(_parse_json_dict(raw, "openai-compat", secret=token), secret=token)

    def _post(self, request: urllib.request.Request, secret: str | None) -> str:
        try:
            with urllib.request.urlopen(request, timeout=self.spec.timeout_seconds) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read(MAX_HTTP_ERROR_BYTES).decode("utf-8", errors="replace")
            reason = _http_error_reason(exc.code, detail)
            raise LlmRuntimeError(reason, f"HTTP {exc.code}: {detail or exc.reason}", secret=secret) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise LlmRuntimeError("timeout", f"openai-compat timed out after {self.spec.timeout_seconds:g}s") from exc
        except http.client.HTTPException as exc:
            raise LlmRuntimeError("network", f"openai-compat HTTP protocol error: {exc}", secret=secret) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise LlmRuntimeError("timeout", "openai-compat request timed out") from exc
            raise LlmRuntimeError("network", f"openai-compat network error: {exc.reason}", secret=secret) from exc
        except OSError as exc:
            raise LlmRuntimeError("network", f"openai-compat I/O error: {exc}", secret=secret) from exc


def build_backend(spec: BackendSpec, environ: Mapping[str, str] | None = None) -> LlmBackend:
    """Instantiate the concrete backend adapter for ``spec``."""

    if spec.backend == "agy":
        return AgyBackend(spec, environ)
    if spec.backend == "claude":
        return ClaudeBackend(spec, environ)
    if spec.backend == "codex":
        return CodexBackend(spec, environ)
    if spec.backend == "openai-compat":
        return OpenAICompatBackend(spec, environ)
    if spec.backend == "command":
        return CommandBackend(spec, environ)
    raise KeposError(f"unsupported LLM backend: {spec.backend!r}")


def _check_response_shape(payload: dict[str, Any], schema: dict[str, Any], label: str) -> dict[str, Any]:
    props = schema.get("properties")
    for key in schema.get("required", ()):
        if key not in payload:
            raise LlmRuntimeError("invalid_json", f"{label}: response missing required key {key!r}")
        if isinstance(props, dict) and isinstance(props.get(key), dict):
            if props[key].get("type") == "array" and not isinstance(payload[key], list):
                raise LlmRuntimeError("invalid_json", f"{label}: field {key!r} must be an array")
    return payload


@dataclass
class FailoverRunner:
    """Try ordered backends, sticking to the first working backend for remaining batches."""

    backends: list[LlmBackend]
    attempts: list[Attempt] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    active_index: int | None = None

    @property
    def active_spec(self) -> BackendSpec | None:
        return None if self.active_index is None else self.backends[self.active_index].spec

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        start = 0 if self.active_index is None else self.active_index
        for index in range(start, len(self.backends)):
            backend = self.backends[index]
            try:
                result = _check_response_shape(backend.complete(prompt, schema), schema, backend.spec.backend)
            except LlmRuntimeError as exc:
                self.attempts.append(Attempt(backend.spec.backend, backend.spec.model, "failed", str(exc)))
                if index + 1 < len(self.backends):
                    nxt = self.backends[index + 1].spec.backend
                    self.notes.append(f"llm: backend '{backend.spec.backend}' failed ({exc}); failing over to '{nxt}'")
                continue
            if self.active_index != index:
                self.active_index = index
                self.attempts.append(Attempt(backend.spec.backend, backend.spec.model, "ok", None))
            return result
        summary = "; ".join(
            f"{a.backend}" + (f"({a.model})" if a.model else "") + f": {a.error}" for a in self.attempts
        )
        raise KeposError(f"all configured LLM backends failed: {summary}")
