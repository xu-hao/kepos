# Reference

(rules)=
## Rules

`kepos gate` reports these stable rule identifiers:

| Rule | Measures |
| --- | --- |
| `context-lines`, `context-bytes` | Always-loaded context files ([`[context].files`](configuration.md#context): `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md` at any depth, plus any configured index docs). Symlinks such as `CLAUDE.md -> AGENTS.md` are counted once. Well-formed `<!-- <name>:begin -->` … `<!-- <name>:end -->` blocks (and one adjacent blank separator line) are excluded when [`[context].ignore_managed_blocks`](configuration.md#context) is `true` (default). |
| `file-lines`, `file-bytes` | Every source file matched by [`[files].include`](configuration.md#files) and not excluded (Python, JS/TS, Go, Rust, Java, Kotlin, Ruby, PHP, C/C++, C#, Swift, Scala, shell, Lua by default). |
| `function-lines` | Python function or method span from `def`/`async def` to its last line (`ast`). Nested functions are measured independently as `outer.inner`. |
| `function-branches` | Python decision points inside a function body: each `if`/`elif`, `for`/`async for`, `while`, `try`, `match`, and ternary expression counts `1`; each extra `and`/`or` operand and each comprehension `if` counts `1`. Nested functions and classes are excluded from the outer count. |
| `module-symbols` | Exported top-level Python symbols: unique entries in a literal `__all__` when present, else public (non-`_`) functions, classes, and assigned names. |
| `class-symbols` | Methods, nested classes, and attributes defined directly in a Python class body (dunder names `__*__` excluded). |
| `split-name` | Shallow split filenames such as `*_part2.*`, `*_utils2.*`, `*_helpers2.*`, `*_misc2.*`, and numbered siblings like `cli2.py` beside `cli.py`. |
| `suppression-<kind>` | Inline escape hatches per file: `noqa`, `type-ignore`, `eslint-disable`, `ts-ignore` (including `@ts-expect-error` and `@ts-nocheck`), `pytest-skip` (`pytest.mark.skip`/`skipif`, `pytest.skip()`, `unittest.skip*`), and `pytest-xfail` (`pytest.mark.xfail`, `pytest.xfail()`, `unittest.expectedFailure`). In Python, only real comments and AST attribute uses count — never string literals. |

(exit-codes)=
## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Clean, or the command succeeded. (`kepos retro` findings are informational leads, never violations.) |
| `1` | Policy ceiling or ratchet baseline violation (`kepos gate` — including untightened overrides in the [records layout](configuration.md#ratchet-records) — or `kepos ratchet --tighten` / `--migrate` when unbaselined violations remain). |
| `2` | Usage or configuration error. |

(local-state-store)=
## Local state store

Stateful subcommands (`kepos retro` and `kepos backlog`) store machine-local state under
`<git-common-dir>/kepos/`, shared across all linked `git worktree` checkouts of the
repository and never committed to Git:

| File | Purpose |
| --- | --- |
| `watermarks.json` | Incremental cursors (including the separate `"llm"` cursor section), cumulative clusters, and sent-to-backlog occurrence digests (`kepos-retro-state-v1`). |
| `retro.lock` | Cross-process `flock` lock file serializing concurrent `kepos retro` runs on one store. |
| `backlog.sqlite3` | WAL-mode SQLite database backing `kepos backlog` (with `-wal` / `-shm` sidecars while active). |

[`kepos store`](cli.md#kepos-store) prints the resolved directory path. The Quality Gate
(`kepos gate`, `kepos ratchet`) never touches this directory and never invokes Git.

(json-documents)=
## JSON documents

Every `--json` payload includes `"format"` and `"version"`. On a `KeposError` (invalid
configuration, missing state directory outside Git, invalid transition, etc.), `--json`
also emits a structured error envelope on stdout alongside the stderr message:

```json
{"format": "kepos-gate-v1", "version": "0.4.0", "ok": false, "exit_code": 2, "error": "..."}
```

CLI syntax errors caught by `argparse` (such as an unknown flag) print standard usage
text to stderr and exit `2`.

(kepos-gate-v1)=
### `kepos-gate-v1`

Emitted by `kepos gate --json`:

```json
{
  "format": "kepos-gate-v1",
  "version": "0.4.0",
  "root": "/repo",
  "config": "/repo/kepos.toml",
  "ok": false,
  "exit_code": 1,
  "summary": {
    "files_scanned": 12,
    "context_files": 1,
    "violations": 1,
    "baselined": 2,
    "tightenable": 0
  },
  "violations": [
    {
      "rule": "function-lines",
      "category": "functions",
      "path": "src/app.py",
      "symbol": "Job.run",
      "line": 40,
      "metric": "lines",
      "value": 120,
      "ceiling": 80,
      "baseline": null,
      "limit": 80
    }
  ],
  "baselined": [],
  "tightenable": [],
  "notes": []
}
```

(kepos-ratchet-v1)=
### `kepos-ratchet-v1`

Emitted by `kepos ratchet --json`: contains `mode` (`init`, `tighten`,
`allow-increase`, or `migrate`), `root`, `config`, `dry_run`, `written`, `ok`, `exit_code`, `changes`
(each with `category`, `key`, `metric`, `old`, `new`, and `action`: `add`, `increase`,
`tighten`, or `remove`), and `remaining_violations` (same finding objects as
`kepos-gate-v1`). `layout` is `inline` or `records`, and `record` is the path of the
record file written (or planned, with `--dry-run`), else `null`.

(kepos-ratchet-record-v1)=
### `kepos-ratchet-record-v1`

The TOML file format under `kepos.ratchets/` in the
[records layout](configuration.md#ratchet-records). The file name is the first 32
hexadecimal digits of the SHA-256 of its LF-normalized text, plus `.toml`.

| Key | Meaning |
| --- | --- |
| `format` | `kepos-ratchet-record-v1`. |
| `reason` | The audited `--reason`. Required if any change raises an override. |
| `changes[].category`, `key`, `metric` | The target, as in the inline tables. Split filenames use `split_names`, the path, and `name`. |
| `changes[].action` | `add` (start an override at the configured ceiling), `increase`, `tighten`, or `remove`. |
| `changes[].epoch` | Which lifetime of the override the change belongs to. The highest epoch sets the base; net tightenings from earlier epochs carry forward. |
| `changes[].old`, `new` | The signed change is `new - old`. |
| `changes[].edit` | Fingerprint of the earlier changes and the resulting file content. Equal changes count once. |
| `changes[].ceiling` | On `remove` (and `tighten` after a ceiling drop): the override applies only above the smallest stored ceiling in its epoch. |

[The technical report](ratchet-records.md) explains why each field is needed.

(kepos-retro-v1)=
### `kepos-retro-v1`

Emitted by `kepos retro --json`:

```json
{
  "format": "kepos-retro-v1",
  "version": "0.4.0",
  "root": "/repo",
  "state": "/repo/.git/kepos/watermarks.json",
  "mode": "incremental",
  "since": null,
  "ok": true,
  "exit_code": 0,
  "processed": {
    "git": {"commits": 3},
    "gate_logs": {"files": 1, "lines": 40, "runs": 1},
    "transcripts": {"files": 2, "records": 118}
  },
  "summary": {"findings": 1, "with_new_activity": 1},
  "findings": [
    {
      "id": "kr-3f2a9c1d7b6e4a05",
      "source": "git",
      "kind": "fix-hotspot",
      "key": "src/app.py",
      "title": "src/app.py: 3 fix/revert commits of 4 touching it (75%)",
      "count": 3,
      "new": 1,
      "score": 27,
      "first_seen": "2026-11-20T09:00:00Z",
      "last_seen": "2026-11-28T06:00:00Z",
      "metrics": {"fix": 3, "touches": 4, "density": 0.75},
      "evidence": [{"commit": "9b4f94ac0c36", "excerpt": "fix: total", "path": "src/app.py"}]
    }
  ],
  "proposed_rules": [],
  "backlog": null,
  "notes": []
}
```

`mode` is `incremental`, `full`, or `since`. Finding IDs always start with `kr-`. When
`--backlog` is passed, `backlog` is an object with `database`, `created`, `recurred`, and
`sightings`.

When `--llm` is passed, the document adds:

- `processed.llm`: `{"backend", "model", "batches", "dropped_ungrounded", "attempts"}`,
  where each entry in `attempts` records `{"backend", "model", "status", "error"}`.
- Rule findings (`source: "llm-rule"`, `kind: "rule:<id>"`, `key: "<id>"`) also include
  `"origin"` (`"manual"` or `"learned"`) and surface on their first occurrence.
- `proposed_rules`: grounded candidate rules (`id`, `description`, `sources`, `weight`,
  `origin: "learned"`, `evidence`); empty when `--llm` is not used or `--rules-only` is set.
- `llm_dry_run` (present only with `--llm-dry-run`): `{"rules_only", "rules", "batches"}`
  containing the exact redacted evidence items and prompts.

(kepos-llm-request-v1)=
### `kepos-llm-request-v1`

Custom `command` backends receive one JSON object on stdin and must write a schema-valid
JSON object to stdout:

```json
{
  "format": "kepos-llm-request-v1",
  "prompt": "...",
  "json_schema": {"type": "object", "required": ["rule_hits", "proposed_rules"], "...": "..."}
}
```

(kepos-backlog-v1)=
### `kepos-backlog-v1`

Emitted by `kepos backlog <action> --json`:

```json
{
  "format": "kepos-backlog-v1",
  "version": "0.4.0",
  "action": "add",
  "ok": true,
  "exit_code": 0,
  "database": "/repo/.git/kepos/backlog.sqlite3",
  "promote_threshold": 2,
  "created": false,
  "previous_status": "buffered",
  "new_evidence": 1,
  "item": {
    "id": 3,
    "fingerprint": "64bd5949a1c0e7f2",
    "kind": "duplicate-helper",
    "key": null,
    "summary": "JSON envelope assembled by hand in each subcommand",
    "status": "ready",
    "count": 2,
    "first_seen": "2026-11-28T06:00:00Z",
    "last_seen": "2026-11-28T07:30:00Z",
    "closed_at": null,
    "ref": null,
    "note": null,
    "evidence": [
      {"path": "src/app/cli.py", "line": 63},
      {"path": "src/app/backlog_cli.py", "line": 40}
    ]
  }
}
```

`list` returns `counts` (per status) and `items`; `promote` and `resolve` return the
updated `items`; `gc` returns `dry_run`, `removed` (each item annotated with `reason`:
`closed` or `stale`), and `remaining`.

(kepos-store-v1)=
### `kepos-store-v1`

Emitted by `kepos store --json`: contains `path` (resolved store directory) and `exists`
(`true` or `false`).
