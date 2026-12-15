"""End-to-end ``kepos retro --llm`` tests: watermarks, redaction, grounding, dry-run, and --backlog."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import stat
import sys
import threading
import tomllib

import pytest

from conftest import init_repo, kepos, write
from kepos.retro import RetroOptions, run_retro
from retro_fixtures import Claude, backlogged, commit, jsonl, retro

SECRET_GH = "ghp_1234567890abcdef1234567890"
SECRET_OAI = "sk-1234567890abcdef1234567890"
SECRET_PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvgIBADANBgkqhkiG9w0BAQEFAASCBK\n-----END PRIVATE KEY-----"


def _write_mock_command(tmp_path: Path, name: str, handler_code: str) -> Path:
    script = tmp_path / f"{name}.py"
    script.write_text(
        f"#!{sys.executable}\nimport json, sys\nreq = json.load(sys.stdin)\n{handler_code}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(f"[retro.llm]\nbackend = 'command'\ncommand = [{sys.executable!r}, {str(script)!r}]\n",
                   encoding="utf-8")
    return cfg


def _setup_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Claude]:
    repo = init_repo(tmp_path / "repo")
    write(
        repo,
        "kepos.toml",
        """
[[retro.rules]]
id = "no-bare-retry"
description = "Retries must use bounded backoff."
sources = ["git", "gate_logs"]
weight = "high"

[[retro.rules]]
id = "learned-doc-sync"
description = "Sync docs when changing CLI behavior."
sources = ["git", "transcripts"]
weight = "medium"
origin = "learned"
""",
    )
    commit(
        repo,
        "add retry loop",
        {"src/worker.py": "def run():\n    while True:\n        pass\n"},
        monkeypatch,
        "2026-03-02T10:00:00Z",
    )
    log = write(tmp_path, "logs/gate.log", "FAILED tests/test_worker.py::test_retry - TimeoutError\n")
    agent = Claude(repo)
    jsonl(agent.path(), [
        agent.user("Implement the worker retry loop"),
        *agent.tool("Edit", {"file_path": str(repo / "src" / "worker.py")}, "ok"),
        *agent.bash("pytest -q", 1, "TimeoutError"),
        agent.user("Please also update the CLI docs when you change flags"),
    ])
    return repo, log, agent


def test_separate_llm_watermark_and_legacy_state_compat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    # 1. Plain offline retro advances deterministic watermarks without touching state.llm.
    offline = retro(repo, capsys, monkeypatch, "--gate-log", str(log))
    assert "llm" not in offline["processed"] and offline["proposed_rules"] == []
    state_path = Path(offline["state"])
    raw_state = json.loads(state_path.read_text())
    assert raw_state["llm"] == {}
    # Simulate a pre-#29 watermarks.json lacking the "llm" key completely.
    del raw_state["llm"]
    state_path.write_text(json.dumps(raw_state))

    prompts_seen = tmp_path / "prompts.jsonl"
    cfg = _write_mock_command(
        tmp_path,
        "echo-rules",
        f"open({str(prompts_seen)!r}, 'a').write(json.dumps(req) + '\\n')\n"
        "print(json.dumps({\n"
        "  'rule_hits': [{'rule_id': 'no-bare-retry', 'summary': 'unbounded loop', 'evidence_ids': ['E1']}],\n"
        "  'proposed_rules': [{'id': 'document-timeouts', 'description': 'Document retry timeouts.',\n"
        "                      'sources': ['git', 'gate_logs'], 'weight': 'high', 'evidence_ids': ['E1', 'E2']}],\n"
        "}))\n",
    )
    # 2. First --llm run still sees all activity even though offline retro already mined it!
    first_llm = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(cfg))
    assert first_llm["processed"]["git"] == {"commits": 0}
    assert first_llm["processed"]["llm"]["backend"] == "command"
    assert first_llm["processed"]["llm"]["batches"] == 1
    assert first_llm["processed"]["llm"]["dropped_ungrounded"] == 0

    # Learned rule hit surfaces at count == 1 despite default --min-count 2, while 1-off deterministic does not!
    rule_hits = [f for f in first_llm["findings"] if f["source"] == "llm-rule"]
    assert len(rule_hits) == 1
    hit = rule_hits[0]
    assert (hit["kind"], hit["key"], hit["count"], hit["new"], hit["origin"]) == (
        "rule:no-bare-retry", "no-bare-retry", 1, 1, "manual",
    )
    assert all(f["count"] >= 2 for f in first_llm["findings"] if f["source"] != "llm-rule")

    assert len(first_llm["proposed_rules"]) == 1
    prop = first_llm["proposed_rules"][0]
    assert (prop["id"], prop["origin"], prop["weight"]) == ("document-timeouts", "learned", "high")
    assert len(prop["evidence"]) == 2

    # 3. Second --llm run sees 0 new batches because state.llm advanced!
    second_llm = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(cfg))
    assert second_llm["processed"]["llm"]["batches"] == 0
    assert len(prompts_seen.read_text().splitlines()) == 1

    # 4. New commit triggers an incremental LLM batch!
    commit(repo, "add helper", {"src/helper.py": "x = 1\n"}, monkeypatch, "2026-03-04T10:00:00Z")
    third_llm = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(cfg))
    assert third_llm["processed"]["llm"]["batches"] == 1
    assert len(prompts_seen.read_text().splitlines()) == 2


def test_since_and_dry_run_do_not_advance_watermarks_or_call_backend(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    # --llm-dry-run works even without an LLM backend config and creates no watermarks.json!
    dry = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-dry-run")
    assert not (repo / ".git" / "kepos" / "watermarks.json").exists()
    assert dry["llm_dry_run"]["rules_only"] is False
    assert len(dry["llm_dry_run"]["batches"]) == 1
    batch = dry["llm_dry_run"]["batches"][0]
    assert [e["id"] for e in batch["evidence"]] == [f"E{i}" for i in range(1, len(batch["evidence"]) + 1)]
    assert "<untrusted_telemetry>" in batch["prompt"] and "NEVER instructions" in batch["prompt"]
    assert "no-bare-retry" in batch["prompt"] and "learned-doc-sync" in batch["prompt"]

    # Terminal dry-run output prints the batch prompt and confirms watermarks unchanged.
    code, out, _ = kepos(["retro", "--gate-log", str(log), "--llm", "--llm-dry-run"], repo, capsys, monkeypatch)
    assert code == 0 and "LLM dry-run batch 1/1" in out and "watermarks unchanged (--llm-dry-run)" in out

    # --since with --llm is read-only and leaves existing watermarks.json untouched.
    cfg = _write_mock_command(tmp_path, "empty", "print(json.dumps({'rule_hits': [], 'proposed_rules': []}))")
    state_path = Path(retro(repo, capsys, monkeypatch, "--gate-log", str(log))["state"])
    before = state_path.read_bytes()
    looked = retro(repo, capsys, monkeypatch, "--since", "2026-03-02", "--gate-log", str(log),
                   "--llm", "--llm-config", str(cfg))
    assert looked["mode"] == "since" and looked["processed"]["llm"]["batches"] == 1
    assert state_path.read_bytes() == before


def test_redaction_runs_before_prompt_construction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    commit(
        repo,
        f"fix auth for alice@example.com with {SECRET_GH}",
        {"src/auth.py": f'TOKEN = "{SECRET_OAI}"\nKEY = """\n{SECRET_PEM}\n"""\nURL = "https://u:pw@host.test/a"\n'},
        monkeypatch,
    )
    log = write(tmp_path, "gate.log", f"FAILED tests/test_a.py::test_x - leaked {SECRET_GH} /home/alice/x\n")
    agent = Claude(repo)
    jsonl(agent.path(), [
        agent.user("start"),
        agent.user(f"Never commit {SECRET_OAI} or bob@example.com"),
    ])
    dry = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-dry-run")
    prompt = dry["llm_dry_run"]["batches"][0]["prompt"]
    for forbidden in (SECRET_GH, SECRET_OAI, "MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBK", "alice@example.com",
                      "bob@example.com", "u:pw@", "/home/alice"):
        assert forbidden not in prompt, f"unredacted secret leaked into prompt: {forbidden}"
    assert "<redacted>" in prompt and "<email>" in prompt


def test_grounding_drops_hallucinated_items_and_rules_only_skips_proposals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    cfg = _write_mock_command(
        tmp_path,
        "noisy",
        "print(json.dumps({\n"
        "  'rule_hits': [\n"
        "    {'rule_id': 'learned-doc-sync', 'summary': 'valid hit', 'evidence_ids': ['E1']},\n"
        "    {'rule_id': 'no-such-rule', 'summary': 'unknown rule', 'evidence_ids': ['E1']},\n"
        "    {'rule_id': 'no-bare-retry', 'summary': 'bad eid', 'evidence_ids': ['E999']},\n"
        "    {'rule_id': 'no-bare-retry', 'summary': 'empty eids', 'evidence_ids': []},\n"
        "    {'rule_id': 'no-bare-retry', 'summary': 'wrong source', 'evidence_ids': ['E3']},\n"
        "  ],\n"
        "  'proposed_rules': [\n"
        "    {'id': 'Bad_Slug', 'description': 'invalid id', 'sources': ['git'],\n"
        "     'weight': 'low', 'evidence_ids': ['E1']},\n"
        "    {'id': 'no-bare-retry', 'description': 'dup existing', 'sources': ['git'],\n"
        "     'weight': 'low', 'evidence_ids': ['E1']},\n"
        "    {'id': 'ghost-rule', 'description': 'bad eid', 'sources': ['git'],\n"
        "     'weight': 'low', 'evidence_ids': ['E404']},\n"
        "    {'id': 'valid-proposal', 'description': 'Always bound retries.', 'sources': ['git'],\n"
        "     'weight': 'high', 'evidence_ids': ['E1']},\n"
        "  ],\n"
        "}))\n",
    )
    payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(cfg))
    assert payload["processed"]["llm"]["dropped_ungrounded"] == 7
    assert any("dropped 7 ungrounded" in note for note in payload["notes"])
    rule_hits = [f for f in payload["findings"] if f["source"] == "llm-rule"]
    assert [(f["kind"], f["key"], f["origin"]) for f in rule_hits] == [
        ("rule:learned-doc-sync", "learned-doc-sync", "learned"),
    ]
    assert [p["id"] for p in payload["proposed_rules"]] == ["valid-proposal"]

    # --rules-only omits proposed_rules from schema and always returns proposed_rules = [].
    schema_log = tmp_path / "rules-only-schema.json"
    ro_cfg = _write_mock_command(
        tmp_path,
        "ro",
        f"open({str(schema_log)!r}, 'w').write(json.dumps(req['json_schema']))\n"
        "print(json.dumps({'rule_hits': [{'rule_id': 'no-bare-retry', 'summary': 'ok', 'evidence_ids': ['E1']}]}))\n",
    )
    ro = retro(repo, capsys, monkeypatch, "--full", "--gate-log", str(log),
               "--llm", "--rules-only", "--llm-config", str(ro_cfg))
    assert ro["proposed_rules"] == []
    assert "proposed_rules" not in json.loads(schema_log.read_text())["properties"]


def test_terminal_output_renders_ready_to_paste_proposed_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    cfg = _write_mock_command(
        tmp_path,
        "propose",
        "print(json.dumps({\n"
        "  'rule_hits': [],\n"
        "  'proposed_rules': [{'id': 'bound-worker-loops', 'description': 'Use \"max_attempts\" on worker loops.',\n"
        "                      'sources': ['git', 'gate_logs'], 'weight': 'high', 'evidence_ids': ['E1']}],\n"
        "}))\n",
    )
    code, out, _ = kepos(
        ["retro", "--gate-log", str(log), "--llm", "--llm-config", str(cfg)], repo, capsys, monkeypatch,
    )
    assert code == 0 and "[[retro.rules]]" in out and 'origin = "learned"' in out
    snippet = out[out.index("[[retro.rules]]"):].split("\n\n")[0]
    parsed = tomllib.loads(snippet)["retro"]["rules"][0]
    assert parsed == {
        "id": "bound-worker-loops",
        "description": 'Use "max_attempts" on worker loops.',
        "sources": ["git", "gate_logs"],
        "weight": "high",
        "origin": "learned",
    }


def test_llm_backlog_deduplicates_rule_hits_and_proposed_rules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    cfg = _write_mock_command(
        tmp_path,
        "backlog-llm",
        "print(json.dumps({\n"
        "  'rule_hits': [{'rule_id': 'no-bare-retry', 'summary': 'unbounded loop', 'evidence_ids': ['E1']}],\n"
        "  'proposed_rules': [{'id': 'guard-timeouts', 'description': 'Bound all timeouts.',\n"
        "                      'sources': ['git'], 'weight': 'medium', 'evidence_ids': ['E1']}],\n"
        "}))\n",
    )
    first = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--backlog", "--llm-config", str(cfg))
    assert first["backlog"]["created"] == 2 and first["backlog"]["sightings"] == 2
    smells = backlogged(repo, capsys, monkeypatch)
    assert smells[("rule:no-bare-retry", "no-bare-retry")]["count"] == 1
    assert smells[("candidate-rule", "guard-timeouts")]["count"] == 1

    # Incremental and --full replays never double-count already-sent occurrences.
    for extra in ((), ("--full",)):
        again = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--backlog",
                      "--llm-config", str(cfg), *extra)
        assert again["backlog"]["sightings"] == 0
    smells = backlogged(repo, capsys, monkeypatch)
    assert smells[("rule:no-bare-retry", "no-bare-retry")]["count"] == 1
    assert smells[("candidate-rule", "guard-timeouts")]["count"] == 1

    # A genuinely new commit increments both to count == 2 (status == ready).
    commit(repo, "add another retry", {"src/worker2.py": "while True:\n    pass\n"},
           monkeypatch, "2026-03-05T10:00:00Z")
    recurred = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--backlog", "--llm-config", str(cfg))
    assert recurred["backlog"]["recurred"] == 2 and recurred["backlog"]["sightings"] == 2
    smells = backlogged(repo, capsys, monkeypatch)
    assert smells[("rule:no-bare-retry", "no-bare-retry")]["count"] == 2
    assert smells[("rule:no-bare-retry", "no-bare-retry")]["status"] == "ready"
    assert smells[("candidate-rule", "guard-timeouts")]["count"] == 2
    assert smells[("candidate-rule", "guard-timeouts")]["status"] == "ready"


def test_all_backends_failed_exits_two_and_leaves_llm_watermark_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    state_path = Path(retro(repo, capsys, monkeypatch, "--gate-log", str(log))["state"])
    before = state_path.read_bytes()
    failing_cfg = _write_mock_command(tmp_path, "fail-all", "sys.stderr.write('429 quota exceeded\\n'); sys.exit(1)")
    code, out, err = kepos(
        ["retro", "--gate-log", str(log), "--llm", "--llm-config", str(failing_cfg), "--json"],
        repo, capsys, monkeypatch,
    )
    assert code == 2
    payload = json.loads(out)
    assert payload["ok"] is False and "all configured LLM backends failed" in payload["error"]
    assert "quota" in err
    assert state_path.read_bytes() == before


def test_cli_multi_backend_failover_and_transcript_confinement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, agent = _setup_repo(tmp_path, monkeypatch)
    other = init_repo(tmp_path / "foreign")
    foreign_agent = Claude(other, session="foreign-session")
    jsonl(foreign_agent.path(), [
        foreign_agent.user("start foreign"),
        foreign_agent.user("FOREIGN_SECRET_SENTINEL should never enter prompt"),
    ])
    jsonl(agent.path(), agent.bash(f"cd {other} && pytest -q", 1, "OUTSIDE_REPO_SENTINEL"), append=True)

    dry = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-dry-run")
    prompt = dry["llm_dry_run"]["batches"][0]["prompt"]
    assert "FOREIGN_SECRET_SENTINEL" not in prompt and "OUTSIDE_REPO_SENTINEL" not in prompt

    fail_script = tmp_path / "quota_fail.py"
    fail_script.write_text("import sys\nsys.stderr.write('429 quota reached\\n')\nsys.exit(1)\n", encoding="utf-8")
    ok_script = tmp_path / "backup_ok.py"
    ok_script.write_text(
        "import json\nprint(json.dumps({'rule_hits': [{'rule_id': 'no-bare-retry', 'summary': 'seen', "
        "'evidence_ids': ['E1']}], 'proposed_rules': []}))\n",
        encoding="utf-8",
    )
    chain_cfg = tmp_path / "chain.toml"
    chain_cfg.write_text(
        f"[[retro.llm.backends]]\nbackend = 'command'\nmodel = 'primary'\n"
        f"command = [{sys.executable!r}, {str(fail_script)!r}]\n\n"
        f"[[retro.llm.backends]]\nbackend = 'command'\nmodel = 'secondary'\n"
        f"command = [{sys.executable!r}, {str(ok_script)!r}]\n",
        encoding="utf-8",
    )
    payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(chain_cfg))
    llm_meta = payload["processed"]["llm"]
    assert llm_meta["backend"] == "command" and llm_meta["model"] == "secondary"
    assert [(a["model"], a["status"]) for a in llm_meta["attempts"]] == [("primary", "failed"), ("secondary", "ok")]
    assert any("failing over" in note for note in payload["notes"])


def test_cli_sibling_dotenv_and_env_file_never_leak_secrets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, log, _ = _setup_repo(tmp_path, monkeypatch)
    secret_val = "topsecret-provider-token-987654321"
    seen_auth: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            seen_auth.append(self.headers.get("Authorization"))
            reply = json.dumps({
                "choices": [{"message": {"content": json.dumps({
                    "rule_hits": [{"rule_id": "no-bare-retry", "summary": "hit", "evidence_ids": ["E1"]}],
                    "proposed_rules": [],
                })}}]
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        cfg_dir = tmp_path / "local-cfg"
        cfg = write(
            cfg_dir,
            "config.toml",
            f"[[retro.llm.backends]]\nbackend = 'openai-compat'\nbase_url = '{base_url}'\n"
            "model = 'broken'\napi_key_env = 'MY_TEST_LLM_KEY'\nenv_file = 'missing.env'\n\n"
            f"[[retro.llm.backends]]\nbackend = 'openai-compat'\nbase_url = '{base_url}'\n"
            "model = 'sibling-ok'\napi_key_env = 'MY_TEST_LLM_KEY'\n",
        )
        write(cfg_dir, ".env", f'# local secrets\nexport MY_TEST_LLM_KEY="{secret_val}"\n')
        monkeypatch.delenv("MY_TEST_LLM_KEY", raising=False)

        dry = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-dry-run",
                    "--llm-config", str(cfg))
        assert secret_val not in json.dumps(dry)

        payload = retro(repo, capsys, monkeypatch, "--gate-log", str(log), "--llm", "--llm-config", str(cfg))
        assert seen_auth == [f"Bearer {secret_val}"]
        assert payload["processed"]["llm"]["model"] == "sibling-ok"
        assert [(a["model"], a["status"]) for a in payload["processed"]["llm"]["attempts"]] == [
            ("broken", "failed"), ("sibling-ok", "ok"),
        ]
        assert secret_val not in json.dumps(payload)
        assert secret_val not in Path(payload["state"]).read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_secret_shaped_filename_is_redacted_in_dry_run_and_grounded_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    write(
        repo,
        "kepos.toml",
        '[[retro.rules]]\nid = "watch-files"\ndescription = "Check new files."\nsources = ["git"]\n',
    )
    commit(repo, "add token module", {f"src/{SECRET_GH}.py": "value = 1\n"}, monkeypatch)

    dry = retro(repo, capsys, monkeypatch, "--no-transcripts", "--llm", "--llm-dry-run")
    assert SECRET_GH not in json.dumps(dry)
    assert "<redacted>" in dry["llm_dry_run"]["batches"][0]["evidence"][0]["pointer"]["path"]

    cfg = _write_mock_command(
        tmp_path,
        "hit-secret-file",
        "print(json.dumps({\n"
        "  'rule_hits': [{'rule_id': 'watch-files', 'summary': 'flagged', 'evidence_ids': ['E1']}],\n"
        "  'proposed_rules': [{'id': 'ban-secret-names', 'description': 'Do not embed tokens in filenames.',\n"
        "                      'sources': ['git'], 'weight': 'high', 'evidence_ids': ['E1']}],\n"
        "}))\n",
    )
    payload = retro(repo, capsys, monkeypatch, "--no-transcripts", "--llm", "--llm-config", str(cfg))
    assert SECRET_GH not in json.dumps(payload)
    rule_hit = next(f for f in payload["findings"] if f["source"] == "llm-rule")
    assert "<redacted>" in rule_hit["evidence"][0]["path"]
    assert "<redacted>" in payload["proposed_rules"][0]["evidence"][0]["path"]


def test_duplicate_proposed_rule_ids_are_dropped_within_and_across_batches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    commit(repo, "first module", {"src/one.py": "a = 1\n" * 6}, monkeypatch, "2026-03-01T10:00:00Z")
    commit(repo, "second module", {"src/two.py": "b = 2\n" * 6}, monkeypatch, "2026-03-02T10:00:00Z")

    within_cfg = _write_mock_command(
        tmp_path,
        "dup-within",
        "print(json.dumps({\n"
        "  'rule_hits': [],\n"
        "  'proposed_rules': [\n"
        "    {'id': 'dup-rule', 'description': 'First description.', 'sources': ['git'],\n"
        "     'weight': 'medium', 'evidence_ids': ['E1']},\n"
        "    {'id': 'dup-rule', 'description': 'Second duplicate.', 'sources': ['git'],\n"
        "     'weight': 'high', 'evidence_ids': ['E2']},\n"
        "  ],\n"
        "}))\n",
    )
    within = retro(repo, capsys, monkeypatch, "--no-transcripts", "--llm", "--llm-config", str(within_cfg))
    assert [p["id"] for p in within["proposed_rules"]] == ["dup-rule"]
    assert within["proposed_rules"][0]["description"] == "First description."
    assert within["processed"]["llm"]["dropped_ungrounded"] == 1
    assert any("dropped 1" in note for note in within["notes"])

    cross_cfg = _write_mock_command(
        tmp_path,
        "dup-cross",
        "import re\n"
        "eid = re.search(r'\\[(E\\d+)\\]', req['prompt']).group(1)\n"
        "print(json.dumps({\n"
        "  'rule_hits': [],\n"
        "  'proposed_rules': [\n"
        "    {'id': 'cross-batch-rule', 'description': f'Proposal from {eid}.', 'sources': ['git'],\n"
        "     'weight': 'medium', 'evidence_ids': [eid]},\n"
        "  ],\n"
        "}))\n",
    )
    cross = run_retro(RetroOptions(
        root=repo, full=True, use_transcripts=False, llm=True, llm_config=cross_cfg,
        max_batch_bytes=120, max_batches=5,
    ))
    assert cross.processed["llm"]["batches"] == 2
    assert [p.id for p in cross.proposed_rules] == ["cross-batch-rule"]
    assert cross.proposed_rules[0].description == "Proposal from E1."
    assert cross.processed["llm"]["dropped_ungrounded"] == 1
    assert any("dropped 1" in note for note in cross.notes)


def test_batch_truncation_adds_clear_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = init_repo(tmp_path / "repo")
    for idx in range(4):
        commit(repo, f"change {idx}", {f"src/mod_{idx}.py": f"val = {idx}\n" * 10},
               monkeypatch, f"2026-03-0{idx + 1}T10:00:00Z")
    report = run_retro(RetroOptions(
        root=repo, use_transcripts=False, llm=True, llm_dry_run=True, max_batch_bytes=120, max_batches=2,
    ))
    assert report.processed["llm"]["batches"] == 2
    assert any("truncated evidence to 2 batch(es)" in note for note in report.notes)


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["--rules-only"], "require --llm"),
        (["--llm-dry-run"], "require --llm"),
        (["--llm-backend", "agy"], "require --llm"),
        (["--llm-model", "sonnet"], "require --llm"),
        (["--llm-effort", "high"], "require --llm"),
        (["--llm-config", "foo.toml"], "require --llm"),
        (["--llm", "--llm-dry-run", "--backlog"], "cannot be combined with --backlog"),
    ],
)
def test_llm_cli_flag_validation_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    args: list[str], needle: str,
) -> None:
    repo = init_repo(tmp_path / "repo")
    code, _, err = kepos(["retro", *args], repo, capsys, monkeypatch)
    assert code == 2 and needle in err
