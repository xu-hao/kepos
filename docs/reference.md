# Reference

## Rules

`kepos check` reports these rule identifiers:

| Rule | Measures |
| --- | --- |
| `context-lines`, `context-bytes` | Always-loaded context files ([`[context].files`](configuration.md#context): `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md` at any depth, plus any index docs you add). Symlinks such as `CLAUDE.md -> AGENTS.md` are counted once. Well-formed `<!-- <name>:begin -->` … `<!-- <name>:end -->` blocks (and one adjacent blank separator line) are excluded when [`[context].ignore_managed_blocks`](configuration.md#context) is `true` (default). |
| `file-lines`, `file-bytes` | Every source file matched by [`[files].include`](configuration.md#files) (Python, JS/TS, Go, Rust, Java, Kotlin, Ruby, PHP, C/C++, C#, Swift, Scala, shell, Lua by default). |
| `function-lines` | Python function/method length from the `def` line to its last line (`ast`). Nested functions are measured separately as `outer.inner`. |
| `function-branches` | Python branch complexity: each `if`/`elif`, `for`, `while`, `try`, `match`, and conditional expression counts 1; each extra `and`/`or` operand and each comprehension `if` counts 1. Nested functions and classes are excluded. |
| `module-symbols` | Exported top-level symbols: the length of a literal `__all__`, otherwise the public (non-`_`) functions, classes, and assigned names. |
| `class-symbols` | Methods, nested classes, and attributes defined in a class body (dunders excluded). |
| `split-name` | Shallow split names such as `*_part2.*`, `*_utils2.*`, `*_helpers2.*`, `*_misc2.*`, and numbered siblings like `cli2.py` beside `cli.py`. |
| `suppression-<kind>` | Inline escape hatches per file: `noqa`, `type-ignore`, `eslint-disable`, `ts-ignore` (also `@ts-expect-error` and `@ts-nocheck`), `pytest-skip` (`pytest.mark.skip`/`skipif`, `pytest.skip()`, `unittest.skip*`), `pytest-xfail` (`pytest.mark.xfail`, `pytest.xfail()`, `unittest.expectedFailure`). In Python only real comments and real attribute uses count, never string literals. |

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Clean, or the command succeeded. `kepos scan` findings are not violations. |
| `1` | A budget or ratchet violation (`kepos check`, or `kepos ratchet` with violations remaining). |
| `2` | Usage or configuration error. |

(local-state-store)=
## Local state store

Stateful subcommands keep machine-local state in `<git-common-dir>/kepos/`, shared by
all linked worktrees of a repository: scan watermarks (`watermarks.json`) and the smell
queue (`queue.sqlite3`). Nothing in it is committed. [`kepos store`](cli.md#kepos-store)
prints the path. The policy gate (`kepos check`, `kepos ratchet`) never uses the store
and never reads Git.

## JSON documents

Every document names its `format` and the `kepos` `version`. With `--json`, a usage or
configuration error also prints
`{"format": "...", "version": "...", "ok": false, "exit_code": 2, "error": "..."}`;
argument-parsing errors (such as an unknown option) print only usage text.

### `kepos-check-v1`

```json
{
  "format": "kepos-check-v1", "version": "0.2.0", "root": "/repo", "config": "/repo/kepos.toml",
  "ok": false, "exit_code": 1,
  "summary": {"files_scanned": 12, "context_files": 1, "violations": 1, "baselined": 2, "tightenable": 0},
  "violations": [{"rule": "function-lines", "category": "functions", "path": "src/app.py",
                  "symbol": "Job.run", "line": 40, "metric": "lines", "value": 120,
                  "ceiling": 80, "baseline": null, "limit": 80}],
  "baselined": [], "tightenable": [], "notes": []
}
```

### `kepos-ratchet-v1`

`mode`, `root`, `config`, `dry_run`, `written`, `ok`, `exit_code`, `changes` (each with
`category`, `key`, `metric`, `old`, `new`, and `action`: `add`, `increase`, `tighten`,
or `remove`), and `remaining_violations` (shaped like check violations).

(kepos-scan-v1)=
### `kepos-scan-v1`

```json
{
  "format": "kepos-scan-v1", "version": "0.2.0", "root": "/repo",
  "state": "/repo/.git/kepos/watermarks.json", "mode": "incremental", "since": null,
  "ok": true, "exit_code": 0,
  "processed": {"git": {"commits": 3}, "gate_logs": {"files": 1, "lines": 40, "runs": 1},
                "transcripts": {"files": 2, "records": 118}},
  "summary": {"findings": 1, "with_new_activity": 1},
  "findings": [{"id": "ks-3f2a9c1d7b6e4a05", "source": "git", "kind": "fix-hotspot", "key": "src/app.py",
                "title": "src/app.py: 3 fix/revert commits of 4 touching it (75%)", "count": 3, "new": 1,
                "score": 27, "first_seen": "2026-11-20T09:00:00Z", "last_seen": "2026-11-28T06:00:00Z",
                "metrics": {"fix": 3, "touches": 4, "density": 0.75},
                "evidence": [{"commit": "9b4f94ac0c36", "excerpt": "fix: total", "path": "src/app.py"}]}],
  "enqueued": null, "notes": []
}
```

`mode` is `incremental`, `full`, or `since`. With `--enqueue`, `enqueued` holds the
`database` path and the number of smells `created` and `recurred` and of `sightings`
sent.

### `kepos-store-v1`

`path` (the store directory) and `exists`.

### `kepos-queue-v1`

```json
{
  "format": "kepos-queue-v1", "version": "0.2.0", "action": "add", "ok": true, "exit_code": 0,
  "database": "/repo/.git/kepos/queue.sqlite3", "promote_threshold": 2,
  "created": false, "previous_status": "buffered", "new_evidence": 1,
  "item": {"id": 3, "fingerprint": "64bd5949a1c0e7f2", "kind": "duplicate-helper", "key": null,
           "summary": "JSON envelope assembled by hand in each subcommand", "status": "ready",
           "count": 2, "first_seen": "2026-11-28T06:00:00Z", "last_seen": "2026-11-28T07:30:00Z",
           "closed_at": null, "ref": null, "note": null,
           "evidence": [{"path": "src/app/cli.py", "line": 63}, {"path": "src/app/queue.py", "line": 40}]}
}
```

`list` returns `counts` (per status) and `items`; `promote` and `resolve` return the
changed `items`; `gc` returns `dry_run`, `removed` (each with a `reason` of `closed` or
`stale`), and `remaining`.
