---
id: US-061
type: story
title: Harden agy sandbox hooks, profile cleanup, quota backoff, KPI hygiene, and attempt pruning
status: implemented
branch: audit_daemon_subscription
lane: normal
created: 2026-11-30
updated: 2026-11-30
lang: en
authors: [antigravity]
adr: [ADR-0011, ADR-0012, ADR-0014, ADR-0030]
plan: []
evidence:
  - path:project/src/agent/agy_runner.py
  - path:project/src/ops/breakers.py
  - path:project/src/ops/store.py
  - path:project/src/ops/wave_flow.py
  - path:project/src/ops/config.py
  - path:project/config/ops.yaml
  - path:project/tests/test_agy_runner.py
  - path:project/tests/test_ops_core.py
  - path:project/tests/test_ops_runtime.py
verify: "C:/venvs/news-scape/Scripts/python.exe -m pytest project/tests/test_agy_runner.py project/tests/test_ops_core.py project/tests/test_ops_runtime.py project/tests/test_ops_council_fixes.py project/tests/test_ops_supervision.py -q"
summary: Fix agy Zero-Tool hooks path and schema, auto-clean worker sandboxes, honor 429 reset hints with bounded breaker backoff, skip PARKED provider metrics, prune completed attempt rows, and raise research_publish stale_hours to cover overnight gaps.
---

# US-061 — Harden agy sandbox hooks, profile cleanup, quota backoff, KPI hygiene, and attempt pruning

## Contract

`AgyRunner` must write the defensive `PreToolUse` deny hook to `<profile>/.gemini/config/hooks.json` in Antigravity's named-hook schema so `agy` actually loads it (`loaded 1 named hooks from 1 hooks.json file(s)`). It must also clean up per-batch `agy_profiles` and `agy_work` directories after execution (preserving `profile_dir` only on `VIOLATION`). Finally, it must preserve upstream 429 `Resets in <duration>` and billing-cap hints, and skip wasted in-process retries on long quota caps. `Breakers` must parse `Resets in` and spending-limit hints to apply bounded backoff (`quota_max_open_minutes: 240`), avoiding 15-minute overnight retry storms. `WaveSteps.finalize` must skip `agent_metrics` writes for `PARKED` breaker waits and prune verified completed articles from `ops_article_attempts` upon `DONE`. `project/config/ops.yaml` must set `research_publish.stale_hours: 18` to cover overnight slot gaps without false alarms.

## Acceptance Criteria

- [x] `build_sandbox_profile()` writes `<profile>/.gemini/config/hooks.json` and `zero_tool_deny.json` in Antigravity named-hook schema; real `agy.exe` logs `loaded 1 named hooks from 1 hooks.json file(s)` and the shell command emits valid `{"decision":"deny",...}` JSON.
- [x] `AgyRunner` cleans `work_dir` and `profile_dir` automatically after `run_batch` (preserving `profile_dir` on `VIOLATION` or `cleanup_profile=False`), and exposes `cleanup_stale_profiles()` sparing `ops-sentinel` and active batches.
- [x] `AgyRunner` preserves `Resets in <duration>` and `spending limit reached` in `QUOTA` error messages and skips repeated 15s retries on long quota blocks; `Breakers.record()` honors reset hints and exponential backoff capped at `quota_max_open_minutes`.
- [x] `WaveSteps.finalize()` skips `wave_metrics.record_wave()` when `status == "PARKED"` with `resume_on_breaker=True`, and calls `OpsStore.prune_completed_attempts()` on verified completed wave articles after `DONE` while preserving failed-article attempt counts.
- [x] `project/config/ops.yaml` sets `breaker.quota_max_open_minutes: 240` and `research_publish.stale_hours: 18`.
- [x] Targeted unit tests, full `pytest project/tests/` suite, AST docstring linter, phrase scanner, and live operational cleanups pass with zero regressions.

## Design Notes

Fixes six operational defects uncovered by the 2026-11-30 `ops_daemon` full audit (`W11290725` 25.5-hour 429 storm, 43.2 GB orphaned `agy_profiles/`, 60,236 stale `ops_article_attempts` rows, 0 loaded hooks across 4,007 workers, and nightly false-positive `probe.research.failed`):
1. `project/src/agent/agy_runner.py`: write `<profile>/.gemini/config/hooks.json` referencing static `zero_tool_deny.json` via `type`/`cat` (eliminating Windows `cmd /c` quote-escaping bugs), wrap sandbox runs in `try/finally` cleanup, add `cleanup_stale_profiles()`, and preserve 429 reset hints while short-circuiting hopeless in-process retries.
2. `project/src/ops/breakers.py` and `project/src/ops/config.py`: add `parse_reset_minutes()` and bounded `QUOTA` backoff in `Breakers.record(..., detail="")` using `quota_max_open_minutes`.
3. `project/src/ops/store.py` and `project/src/ops/wave_flow.py`: add `OpsStore.prune_completed_attempts()`, forward breaker `detail` from `_record_breaker()`, skip `record_wave()` on breaker-parked waves, and prune only verified `dod_pass=1` (or received) articles on `DONE`.
4. `project/config/ops.yaml`: configure `breaker.quota_max_open_minutes: 240` and `research_publish.stale_hours: 18`.

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `pytest project/tests/test_agy_runner.py project/tests/test_ops_core.py project/tests/test_ops_runtime.py project/tests/test_ops_council_fixes.py project/tests/test_ops_supervision.py -q` | 139 passed |
| Integration | Full `pytest project/tests/ -q` (`NEWS_SCAPE_PRODUCTION_HOST=""`) | 1209 passed, 21 skipped, 0 failed |
| Lint | `ast_docstring_linter.py` (100% coverage) + `scan_code_phrases.py` (0 errors) + `harness_cli.py doc lint` | pass |
| Platform | Real `agy.exe` invocation verified `loaded 1 named hooks from 1 hooks.json file(s)`; live cleanup reclaimed 42.09 GiB and pruned 60,230 stale `ops_article_attempts` rows (sensor 156s -> 20s) | pass |

## Evidence

- Code: `project/src/agent/agy_runner.py`, `project/src/ops/breakers.py`, `project/src/ops/store.py`, `project/src/ops/wave_flow.py`, `project/src/ops/config.py`, `project/config/ops.yaml`
- Tests: `project/tests/test_agy_runner.py`, `project/tests/test_ops_core.py`, `project/tests/test_ops_runtime.py`
- Fact: `FACT-agy-keyring-clobber-by-stale-cli-process-and`
- Live recovery waves: `W11290725`..`W11301053` drained all 2026-11-28/29 weekend backlog (`FRA - Data/news` `date_to: 2026-11-30`).
