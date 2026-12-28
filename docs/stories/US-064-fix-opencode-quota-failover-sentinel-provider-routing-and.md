---
id: US-064
type: story
title: Fix OpenCode quota failover, sentinel provider routing, and cancelled wave cleanup
status: implemented
lane: normal
created: 2026-12-28
updated: 2026-12-28
lang: en
authors: [agent]
adr: [ADR-0026]
plan: []
evidence: []
verify: "python -m pytest tests/test_opencode_runner.py tests/test_ops_opencode_failover.py tests/test_ops_core.py -q"
summary: Classify OpenCode free-tier usage limits as QUOTA so daemon failover activates without demoting to L0, route sentinel to the active provider, and archive cancelled wave manifests.
---

# US-064 — Fix OpenCode quota failover, sentinel provider routing, and cancelled wave cleanup

<!--
Contract: docs/knowledge/README.md. WIP=1: at most one story with status in_progress.
Status vocabulary: planned, in_progress, blocked, deferred, implemented, changed, retired.
`verify` is the single command that proves the story; harness_cli story complete runs it.
-->

## Contract

When OpenCode returns a free-tier usage limit error, the runner and circuit breaker must classify it as `QUOTA` so `ops_daemon` opens the `opencode` breaker and fails over to backup providers without demoting the standing order to `L0`. `ops-sentinel` must prefer the active provider and configured OpenCode model cascade, and `salvage_parked_wave` must archive cancelled `wave_<id>.json` manifests so `pipeline_radar.py` does not report cancelled waves as pending.

## Acceptance Criteria

- [x] `OpencodeRunner._classify_cli_error` and `breakers.classify` classify `"Free usage limit reached ... OpenCode Go"` as `QUOTA`.
- [x] `call_opencode` walks configured OpenCode fallback models and `call_sentinel` respects `primary_provider="opencode"`.
- [x] `WaveSteps.salvage_parked_wave` moves `wave_<id>.json` to `_cancelled/` so `pipeline_radar.py` ignores cancelled waves.

## Design Notes

- Touched modules: `project/src/agent/opencode_runner.py`, `project/src/ops/breakers.py`, `project/src/ops/sentinel.py`, `project/src/ops/wave_flow.py`.
- Accumulates `step_finish` token usage across steps in `OpencodeRunner._run_batch_impl`.

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `pytest project/tests/test_opencode_runner.py project/tests/test_ops_opencode_failover.py project/tests/test_ops_core.py -v` | 57 passed |
| Integration | | |
| Platform | | |

## Evidence

- 57/57 unit tests passed on 2026-12-28; AST verified across all 6 touched Python files.
