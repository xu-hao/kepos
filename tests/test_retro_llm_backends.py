"""Behavioral tests for all 5 LLM backend adapters, empty-cwd confinement, and ordered failover."""

from __future__ import annotations

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import stat
import sys
import threading
import time
from typing import Any

import pytest

from kepos.llm.analyze import response_schema
from kepos.llm.backends import FailoverRunner, LlmRuntimeError, build_backend
from kepos.llm.config import BackendSpec
from kepos.models import KeposError

SCHEMA = response_schema(rules_only=False)
VALID_REPLY: dict[str, Any] = {"rule_hits": [], "proposed_rules": []}


def _make_script(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _start_server(handler_fn: Callable[[str, dict[str, str], dict[str, Any]], tuple[int, str]]
                  ) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw) if raw else {}
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, reply = handler_fn(self.path, headers, body)
            data = reply.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return server, thread, f"http://127.0.0.1:{port}/v1"


def _stop_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


EMPTY_CWD_PREAMBLE = (
    "import json, os, sys\n"
    "cwd = os.getcwd()\n"
    "assert os.listdir(cwd) == [], f'cwd must be empty: {os.listdir(cwd)}'\n"
    "assert not os.path.exists(os.path.join(cwd, '.git'))\n"
    "stdin_text = sys.stdin.read()\n"
)


def test_agy_and_claude_adapters_verify_argv_and_empty_cwd(tmp_path: Path) -> None:
    bin_dir, records = tmp_path / "bin", tmp_path / "records"
    records.mkdir()
    _make_script(
        bin_dir, "agy",
        EMPTY_CWD_PREAMBLE
        + "schema_idx = sys.argv.index('--json-schema') + 1\n"
        + "schema_content = json.loads(open(sys.argv[schema_idx]).read())\n"
        + f"open({str(records / 'agy.json')!r}, 'w').write(json.dumps("
        + "{'argv': sys.argv[1:], 'cwd': cwd, 'stdin': stdin_text, 'schema': schema_content}))\n"
        + "print(json.dumps({'status': 'ok', 'structured_output': {'rule_hits': [], 'proposed_rules': []}}))\n",
    )
    _make_script(
        bin_dir, "claude",
        EMPTY_CWD_PREAMBLE
        + f"open({str(records / 'claude.json')!r}, 'w').write(json.dumps("
        + "{'argv': sys.argv[1:], 'cwd': cwd, 'stdin': stdin_text}))\n"
        + "print(json.dumps({'type': 'result', 'is_error': False, "
        + "'structured_output': {'rule_hits': [], 'proposed_rules': []}}))\n",
    )
    env, workspace = {"PATH": str(bin_dir)}, str(tmp_path)

    agy = build_backend(BackendSpec("agy", model="gem-pro", effort="high"), env)
    assert agy.complete("prompt-agy", SCHEMA) == VALID_REPLY
    agy_rec = json.loads((records / "agy.json").read_text())
    assert agy_rec["argv"][:4] == ["-p", "--output-format", "json", "--json-schema"]
    assert "--disable-slash-commands" in agy_rec["argv"]
    assert agy_rec["argv"][-4:] == ["--model", "gem-pro", "--effort", "high"]
    assert agy_rec["schema"] == SCHEMA and agy_rec["stdin"] == "prompt-agy"
    assert not agy_rec["cwd"].startswith(workspace)

    claude = build_backend(BackendSpec("claude", model="sonnet", effort="medium"), env)
    assert claude.complete("prompt-claude", SCHEMA) == VALID_REPLY
    claude_rec = json.loads((records / "claude.json").read_text())
    assert claude_rec["argv"][:4] == ["-p", "--output-format", "json", "--json-schema"]
    assert json.loads(claude_rec["argv"][4]) == SCHEMA
    assert claude_rec["argv"][5:] == [
        "--no-session-persistence", "--tools", "", "--model", "sonnet", "--effort", "medium",
    ]
    assert claude_rec["stdin"] == "prompt-claude" and not claude_rec["cwd"].startswith(workspace)


def test_codex_and_command_adapters_verify_argv_and_empty_cwd(tmp_path: Path) -> None:
    bin_dir, records = tmp_path / "bin", tmp_path / "records"
    records.mkdir()
    _make_script(
        bin_dir, "codex",
        EMPTY_CWD_PREAMBLE
        + "schema_idx = sys.argv.index('--output-schema') + 1\n"
        + "schema_content = json.loads(open(sys.argv[schema_idx]).read())\n"
        + f"open({str(records / 'codex.json')!r}, 'w').write(json.dumps("
        + "{'argv': sys.argv[1:], 'cwd': cwd, 'stdin': stdin_text, 'schema': schema_content}))\n"
        + "print(json.dumps({'type': 'thread.started'}))\n"
        + "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', "
        + "'text': json.dumps({'rule_hits': [], 'proposed_rules': []})}}))\n",
    )
    cmd_script = _make_script(
        bin_dir, "custom-llm",
        EMPTY_CWD_PREAMBLE
        + "req = json.loads(stdin_text)\n"
        + f"open({str(records / 'command.json')!r}, 'w').write(json.dumps("
        + "{'argv': sys.argv[1:], 'cwd': cwd, 'req': req}))\n"
        + "print(json.dumps({'rule_hits': [], 'proposed_rules': []}))\n",
    )
    env, workspace = {"PATH": str(bin_dir)}, str(tmp_path)

    codex = build_backend(BackendSpec("codex", model="o3", effort="low"), env)
    assert codex.complete("prompt-codex", SCHEMA) == VALID_REPLY
    codex_rec = json.loads((records / "codex.json").read_text())
    assert codex_rec["argv"][:5] == ["exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only"]
    assert "--output-schema" in codex_rec["argv"] and "--json" in codex_rec["argv"]
    assert codex_rec["argv"][-4:] == ["--model", "o3", "-c", "model_reasoning_effort=low"]
    assert codex_rec["schema"] == SCHEMA and codex_rec["stdin"] == "prompt-codex"
    assert not codex_rec["cwd"].startswith(workspace)

    cmd = build_backend(BackendSpec("command", command=(str(cmd_script), "--flag")), env)
    assert cmd.complete("prompt-cmd", SCHEMA) == VALID_REPLY
    cmd_rec = json.loads((records / "command.json").read_text())
    assert cmd_rec["argv"] == ["--flag"]
    assert cmd_rec["req"] == {"format": "kepos-llm-request-v1", "prompt": "prompt-cmd", "json_schema": SCHEMA}
    assert not cmd_rec["cwd"].startswith(workspace)


def test_openai_compat_adapter_uses_http_server_and_bearer_token() -> None:
    seen: list[dict[str, Any]] = []

    def handler(path: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, str]:
        seen.append({"path": path, "auth": headers.get("authorization"), "body": body})
        return 200, json.dumps({"choices": [{"message": {"content": json.dumps(VALID_REPLY)}}]})

    server, thread, base_url = _start_server(handler)
    try:
        spec = BackendSpec("openai-compat", model="gpt-test", base_url=base_url, api_key_env="TEST_OAI_KEY")
        backend = build_backend(spec, {"TEST_OAI_KEY": "tok-value"})
        assert backend.complete("hello prompt", SCHEMA) == VALID_REPLY
        assert seen[0]["path"] == "/v1/chat/completions"
        assert seen[0]["auth"] == "Bearer tok-value"
        assert seen[0]["body"]["model"] == "gpt-test"
        assert seen[0]["body"]["response_format"]["json_schema"]["schema"] == SCHEMA

        # Missing env var raises a failover-eligible runtime error.
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(spec, {}).complete("hello", SCHEMA)
        assert exc.value.reason == "missing_api_key"
    finally:
        _stop_server(server, thread)


@pytest.mark.parametrize(
    ("status", "body", "expected_reason"),
    [
        (429, '{"error": "rate limit exceeded"}', "quota"),
        (401, '{"error": "unauthorized"}', "auth"),
        (403, '{"error": "forbidden"}', "auth"),
        (503, '{"error": "service unavailable"}', "http_5xx"),
        (200, "not-json", "invalid_json"),
    ],
)
def test_openai_compat_error_classification(status: int, body: str, expected_reason: str) -> None:
    server, thread, base_url = _start_server(lambda _p, _h, _b: (status, body))
    try:
        spec = BackendSpec("openai-compat", model="m", base_url=base_url)
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(spec, {}).complete("hello", SCHEMA)
        assert exc.value.reason == expected_reason
    finally:
        _stop_server(server, thread)


def test_failover_across_all_failure_modes_and_sticky_winner(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    calls_log = tmp_path / "calls.log"
    _make_script(
        bin_dir, "quota-cmd",
        f"open({str(calls_log)!r}, 'a').write('quota\\n')\n"
        "import sys\nsys.stderr.write('429 quota exceeded\\n')\nsys.exit(1)\n",
    )
    _make_script(
        bin_dir, "auth-cmd",
        f"open({str(calls_log)!r}, 'a').write('auth\\n')\n"
        "import sys\nsys.stderr.write('not logged in\\n')\nsys.exit(1)\n",
    )
    _make_script(
        bin_dir, "slow-cmd",
        f"open({str(calls_log)!r}, 'a').write('slow\\n')\nimport time\ntime.sleep(5)\n",
    )
    _make_script(
        bin_dir, "badjson-cmd",
        f"open({str(calls_log)!r}, 'a').write('badjson\\n')\nprint('{{not valid')\n",
    )
    _make_script(
        bin_dir, "wrongschema-cmd",
        f"open({str(calls_log)!r}, 'a').write('wrongschema\\n')\nprint('{{\"other\": 1}}')\n",
    )
    _make_script(
        bin_dir, "good-cmd",
        f"open({str(calls_log)!r}, 'a').write('good\\n')\nimport json\n"
        "print(json.dumps({'rule_hits': [], 'proposed_rules': []}))\n",
    )

    server, thread, base_url = _start_server(lambda _p, _h, _b: (502, "bad gateway"))
    try:
        env = {"PATH": str(bin_dir)}
        specs = [
            BackendSpec("command", command=(str(bin_dir / "quota-cmd"),)),
            BackendSpec("agy"),  # missing binary on PATH
            BackendSpec("command", command=(str(bin_dir / "auth-cmd"),)),
            BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="UNSET_VAR"),
            BackendSpec("openai-compat", model="m", base_url=base_url),  # HTTP 502
            BackendSpec("openai-compat", model="m", base_url="http://127.0.0.1:1"),  # network error
            BackendSpec("command", command=(str(bin_dir / "slow-cmd"),), timeout_seconds=0.15),
            BackendSpec("command", command=(str(bin_dir / "badjson-cmd"),)),
            BackendSpec("command", command=(str(bin_dir / "wrongschema-cmd"),)),
            BackendSpec("command", model="winner", command=(str(bin_dir / "good-cmd"),)),
        ]
        runner = FailoverRunner([build_backend(spec, env) for spec in specs])
        assert runner.complete("batch-1", SCHEMA) == VALID_REPLY
        assert runner.complete("batch-2", SCHEMA) == VALID_REPLY
        assert runner.active_spec == specs[-1]
        # Sticky winner: failing backends ran once on batch-1; only good-cmd ran on batch-2!
        assert calls_log.read_text().splitlines() == [
            "quota", "auth", "slow", "badjson", "wrongschema", "good", "good",
        ]
        assert len(runner.attempts) == len(specs)
        assert runner.attempts[-1].status == "ok" and runner.attempts[-1].model == "winner"
        assert all(a.status == "failed" for a in runner.attempts[:-1])
        assert len(runner.notes) == len(specs) - 1
    finally:
        _stop_server(server, thread)


def test_all_backends_failed_raises_kepos_error_listing_every_attempt(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    _make_script(bin_dir, "fail-a", "import sys\nsys.stderr.write('usage limit reached\\n')\nsys.exit(1)\n")
    _make_script(bin_dir, "fail-b", "import sys\nsys.stderr.write('invalid api key\\n')\nsys.exit(1)\n")
    env = {"PATH": str(bin_dir)}
    runner = FailoverRunner([
        build_backend(BackendSpec("command", model="m1", command=(str(bin_dir / "fail-a"),)), env),
        build_backend(BackendSpec("command", model="m2", command=(str(bin_dir / "fail-b"),)), env),
    ])
    with pytest.raises(KeposError) as exc:
        runner.complete("prompt", SCHEMA)
    message = str(exc.value)
    assert "all configured LLM backends failed" in message
    assert "command(m1)" in message and "quota" in message
    assert "command(m2)" in message and "auth" in message


def test_mid_run_failover_switches_backend_on_second_batch(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    state = tmp_path / "b1-calls"
    _make_script(
        bin_dir, "flaky-b1",
        f"p = {str(state)!r}\n"
        "import json, os, sys\n"
        "n = int(open(p).read()) + 1 if os.path.exists(p) else 1\n"
        "open(p, 'w').write(str(n))\n"
        "if n > 1:\n"
        "    sys.stderr.write('429 rate limit exceeded\\n')\n"
        "    sys.exit(1)\n"
        "print(json.dumps({'rule_hits': [], 'proposed_rules': []}))\n",
    )
    _make_script(
        bin_dir, "backup-b2",
        "import json\nprint(json.dumps({'rule_hits': [], 'proposed_rules': []}))\n",
    )
    env = {"PATH": str(bin_dir)}
    specs = [
        BackendSpec("command", model="m1", command=(str(bin_dir / "flaky-b1"),)),
        BackendSpec("command", model="m2", command=(str(bin_dir / "backup-b2"),)),
    ]
    runner = FailoverRunner([build_backend(s, env) for s in specs])
    assert runner.complete("batch-1", SCHEMA) == VALID_REPLY
    assert runner.active_spec == specs[0]
    assert runner.complete("batch-2", SCHEMA) == VALID_REPLY
    assert runner.active_spec == specs[1]
    assert [(a.model, a.status) for a in runner.attempts] == [("m1", "ok"), ("m1", "failed"), ("m2", "ok")]
    assert any("failing over to 'command'" in note for note in runner.notes)


def test_openai_compat_env_file_precedence_parsing_and_failover(tmp_path: Path) -> None:
    seen_auth: list[str | None] = []

    def handler(_p: str, headers: dict[str, str], _b: dict[str, Any]) -> tuple[int, str]:
        seen_auth.append(headers.get("authorization"))
        return 200, json.dumps({"choices": [{"message": {"content": json.dumps(VALID_REPLY)}}]})

    secret_env = "tok-from-env-file-987654321"
    secret_sib = "tok-from-sibling-111222333"
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "# leading comment\n"
        "\n"
        f'export API_TOKEN="{secret_env}"\n'
        "SINGLE_QUOTED = 'single-val'\n"
        "PLAIN_VAL = unquoted-val # trailing comment\n",
        encoding="utf-8",
    )
    sib_file = tmp_path / ".env"
    sib_file.write_text(f"API_TOKEN={secret_sib}\n", encoding="utf-8")

    server, thread, base_url = _start_server(handler)
    try:
        # 1. os.environ takes precedence over both env_file and sibling .env.
        spec_both = BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="API_TOKEN",
                                env_file=str(env_file), fallback_env_file=str(sib_file))
        assert build_backend(spec_both, {"API_TOKEN": "from-environ"}).complete("p", SCHEMA) == VALID_REPLY
        # 2. Explicit env_file supplies export KEY="..." value when env var is unset/empty.
        assert build_backend(spec_both, {"API_TOKEN": "  "}).complete("p", SCHEMA) == VALID_REPLY
        # 3. Single-quoted and inline-commented values parse cleanly.
        spec_single = BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="SINGLE_QUOTED",
                                  env_file=str(env_file))
        assert build_backend(spec_single, {}).complete("p", SCHEMA) == VALID_REPLY
        spec_plain = BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="PLAIN_VAL",
                                 env_file=str(env_file))
        assert build_backend(spec_plain, {}).complete("p", SCHEMA) == VALID_REPLY
        # 4. Sibling .env is used when env_file is omitted.
        spec_sib = BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="API_TOKEN",
                               fallback_env_file=str(sib_file))
        assert build_backend(spec_sib, {}).complete("p", SCHEMA) == VALID_REPLY

        assert seen_auth == [
            "Bearer from-environ", f"Bearer {secret_env}", "Bearer single-val",
            "Bearer unquoted-val", f"Bearer {secret_sib}",
        ]

        # 5. Missing env_file fails over cleanly to the next backend without leaking secrets.
        bin_dir = tmp_path / "bin"
        ok_cmd = _make_script(bin_dir, "ok", "import json\nprint(json.dumps({'rule_hits': [], 'proposed_rules': []}))")
        missing_spec = BackendSpec("openai-compat", model="m1", base_url=base_url, api_key_env="API_TOKEN",
                                   env_file=str(tmp_path / "does-not-exist.env"))
        absent_key_spec = BackendSpec("openai-compat", model="m2", base_url=base_url, api_key_env="MISSING_KEY",
                                      env_file=str(env_file))
        backup_spec = BackendSpec("command", model="backup", command=(str(ok_cmd),))
        runner = FailoverRunner([
            build_backend(missing_spec, {}),
            build_backend(absent_key_spec, {}),
            build_backend(backup_spec, {}),
        ])
        assert runner.complete("prompt", SCHEMA) == VALID_REPLY
        assert [(a.model, a.status) for a in runner.attempts] == [
            ("m1", "failed"), ("m2", "failed"), ("backup", "ok"),
        ]
        # Never leak any secret value from env_file in errors or notes.
        combined = " ".join(str(a.error or "") for a in runner.attempts) + " " + " ".join(runner.notes)
        assert secret_env not in combined and "single-val" not in combined
    finally:
        _stop_server(server, thread)


def test_openai_compat_scrubs_echoed_arbitrary_bearer_token_in_errors_and_failover(tmp_path: Path) -> None:
    token = "my-custom-bearer-val"

    def handler(_p: str, _h: dict[str, str], _b: dict[str, Any]) -> tuple[int, str]:
        return 500, json.dumps({"error": f"upstream rejected {token} on gateway"})

    server, thread, base_url = _start_server(handler)
    try:
        spec = BackendSpec("openai-compat", model="m", base_url=base_url, api_key_env="CUSTOM_TOK")
        env = {"CUSTOM_TOK": token}
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(spec, env).complete("hello", SCHEMA)
        assert token not in str(exc.value) and "<redacted>" in str(exc.value)

        # Also scrubbed across failover attempts, notes, and all-failed KeposError.
        bin_dir = tmp_path / "bin"
        ok_cmd = _make_script(bin_dir, "ok", "import json\nprint(json.dumps({'rule_hits': [], 'proposed_rules': []}))")
        runner = FailoverRunner([
            build_backend(spec, env),
            build_backend(BackendSpec("command", command=(str(ok_cmd),)), {}),
        ])
        assert runner.complete("hello", SCHEMA) == VALID_REPLY
        leaked_text = " ".join(str(a.error or "") for a in runner.attempts) + " " + " ".join(runner.notes)
        assert token not in leaked_text and "<redacted>" in leaked_text

        all_fail = FailoverRunner([build_backend(spec, env)])
        with pytest.raises(KeposError) as kexc:
            all_fail.complete("hello", SCHEMA)
        assert token not in str(kexc.value) and "<redacted>" in str(kexc.value)
    finally:
        _stop_server(server, thread)


def test_openai_compat_handles_http_protocol_exception_and_scrubs_before_truncation(tmp_path: Path) -> None:
    token = "arbitrary-bearer-token-998877"
    prefix = token[:12]

    # 1. Raw TCP socket server emitting a malformed HTTP status line echoing the bearer token
    #    (triggers http.client.BadStatusLine, which is not an OSError/URLError).
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]
    stop_event = threading.Event()

    def serve_raw() -> None:
        listener.settimeout(0.1)
        while not stop_event.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.recv(4096)
                payload = f"MALFORMED_STATUS {'x' * 170}{token} end\r\n\r\n".encode("utf-8")
                conn.sendall(payload)

    raw_thread = threading.Thread(target=serve_raw, daemon=True)
    raw_thread.start()
    try:
        bad_spec = BackendSpec("openai-compat", model="raw-bad", base_url=f"http://127.0.0.1:{port}/v1",
                               api_key_env="RAW_TOK")
        env = {"RAW_TOK": token}
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(bad_spec, env).complete("hello", SCHEMA)
        assert exc.value.reason == "network"
        assert "<redacted>" in str(exc.value)
        assert token not in str(exc.value) and prefix not in str(exc.value)

        bin_dir = tmp_path / "bin"
        ok_cmd = _make_script(bin_dir, "ok", "import json\nprint(json.dumps({'rule_hits': [], 'proposed_rules': []}))")
        runner = FailoverRunner([
            build_backend(bad_spec, env),
            build_backend(BackendSpec("command", model="backup", command=(str(ok_cmd),)), {}),
        ])
        assert runner.complete("hello", SCHEMA) == VALID_REPLY
        assert [(a.model, a.status) for a in runner.attempts] == [("raw-bad", "failed"), ("backup", "ok")]
        leaked = " ".join(str(a.error or "") for a in runner.attempts) + " " + " ".join(runner.notes)
        assert "<redacted>" in leaked and token not in leaked and prefix not in leaked
    finally:
        stop_event.set()
        listener.close()
        raw_thread.join(timeout=5)

    # 2. HTTP 500 echoing the bearer token right across the 240-char truncation boundary.
    boundary_body = f"{'y' * 210}{token} trailing"
    server, thread, base_url = _start_server(lambda _p, _h, _b: (500, boundary_body))
    try:
        spec = BackendSpec("openai-compat", model="b", base_url=base_url, api_key_env="RAW_TOK")
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(spec, {"RAW_TOK": token}).complete("hello", SCHEMA)
        assert "<redacted>" in str(exc.value)
        assert token not in str(exc.value) and prefix not in str(exc.value)
    finally:
        _stop_server(server, thread)


def test_openai_compat_timeout_fails_over() -> None:
    def slow_handler(_p: str, _h: dict[str, str], _b: dict[str, Any]) -> tuple[int, str]:
        time.sleep(0.4)
        return 200, json.dumps({"choices": [{"message": {"content": json.dumps(VALID_REPLY)}}]})

    server, thread, base_url = _start_server(slow_handler)
    try:
        spec = BackendSpec("openai-compat", model="m", base_url=base_url, timeout_seconds=0.05)
        with pytest.raises(LlmRuntimeError) as exc:
            build_backend(spec, {}).complete("prompt", SCHEMA)
        assert exc.value.reason == "timeout"
    finally:
        _stop_server(server, thread)
