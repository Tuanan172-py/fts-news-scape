---
id: US-062
type: story
title: Integrate OpenCode free-tier failover and agy v1.6.0 sandbox auth
status: implemented
lane: normal
created: 2026-12-21
updated: 2026-12-21
lang: en
authors: [antigravity]
adr: [ADR-0012, ADR-0017, ADR-0026]
plan: []
evidence:
  - path:project/src/agent/opencode_runner.py
  - path:project/src/agent/agy_runner.py
  - path:project/src/ops/daemon.py
  - path:project/src/ops/order.py
  - path:project/config/ops.yaml
  - path:docs/knowledge/facts/opencode-free-tier-reasoning-variants-and-agy-v1.md
  - "wave:W12211443 (100/100 DONE, 0.0% fail, opencode/hy4-flash-free#none, batch 25)"
verify: "python -m pytest tests/test_opencode_runner.py tests/test_agy_runner.py tests/test_ops_opencode_failover.py tests/test_ops_core.py tests/test_ops_runtime.py -q"
summary: Promote empirically benchmarked OpenCode free-tier models into ops_daemon 3-provider failover (batch 25) and propagate agy v1.6.0 unified-session markers in worker sandboxes.
---

# US-062 — Integrate OpenCode free-tier failover and agy v1.6.0 sandbox auth

## Contract

The operations layer (`ops_daemon`) and `OpencodeRunner` MUST support `opencode` as a first-class provider ranked alongside `agy` and `openrouter` (`PROVIDERS = ("agy", "opencode", "openrouter")` per ADR-0026.D3). `OpencodeRunner` MUST run in isolated empty directories using `--standalone` with staggered launches, boot-race retry, `#none` reasoning variants, per-model batch caps, and accurate `AUTH`/`QUOTA`/`RETRYABLE` status classification. `OpsDaemon` MUST walk all ranked fallback providers, rebind `PARKED` waves when switching providers or under `failover == "auto"`, and let `ops-sentinel` fall back to OpenCode when `agy` fails. `AgyRunner.build_sandbox_profile()` MUST propagate `.gemini/antigravity-unified-session` into worker sandboxes for `agy v1.6.0+`.

## Acceptance Criteria

- [x] `OpencodeRunner` defaults to `opencode/hy4-flash-free#none` with configurable `wave.opencode_models`, `--standalone`, empty `cwd`, 2.5s stagger, boot-race retry, and `AUTH`/`QUOTA`/`RETRYABLE` status mapping.
- [x] `PROVIDERS = ("agy", "opencode", "openrouter")` across `order.py`, `commands.py`, `daemon.py`, `sentinel.py`, and `scripts/ops_daemon.py`.
- [x] `OpsDaemon` walks the full fallback chain and rebinds `PARKED` waves to the active/fallback provider on retry or auto-resume.
- [x] `project/config/ops.yaml` sets `wave.runner: opencode`, `wave.batch: 25`, and `wave.opencode_models`.
- [x] `AgyRunner.build_sandbox_profile()` propagates host `.gemini/antigravity-unified-session` into worker sandboxes.
- [x] Production deployment to `C:\src\news-scraper`, daemon restart, `W12171140` cancellation, and live wave verification (`W12211443`: `100/100 DONE`, `0.0%` failed, delivered `2026-12-18.xlsx`) on OpenCode.

## Design Notes

- Empirical 10-model benchmark on `opencode v2.1.2` (`FACT-opencode-free-tier-reasoning-variants-and-agy-v1`) proved 6 of 10 live free models time out (>210s) due to non-disableable reasoning. `hy4-flash-free#none` and `muse-ember-1.1-free` pass 50/50 articles with 0 rejects, while `nemotron-3.5-super-vl-free#none` passes 24/25 with `ticF1=0.86`.
- Setting `wave.batch: 25` keeps all three primary and backup tiers inside their verified operating envelope (~65-75s per batch).

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `pytest tests/test_opencode_runner.py tests/test_agy_runner.py tests/test_ops_core.py tests/test_ops_runtime.py tests/test_ops_opencode_failover.py tests/test_ops_council_fixes.py tests/test_cli_entrypoints.py -q` | 139 passed |
| Integration | `pytest tests/test_ops_supervision.py tests/test_ops_manual.py tests/test_ops_present.py tests/test_ops_restart_lock.py tests/test_ops_trace.py -q` + AST linter + phrase scan + `doc lint` | 91 passed, 100% docstring, 0 errors |
| Platform | Production `ops_daemon` wave `W12211443` (`2026-12-18`, `opencode`, `batch: 25`, `failover: auto`) | `DONE` 100/100 (0.0% fail), TIC 97%, delivered `2026-12-18.xlsx`; `W12211454` auto-opened |

## Evidence

- `docs/knowledge/facts/opencode-free-tier-reasoning-variants-and-agy-v1.md`
- `project/src/agent/opencode_runner.py`, `project/src/agent/agy_runner.py`, `project/src/ops/daemon.py`, `project/src/ops/order.py`, `project/src/ops/breakers.py`, `project/src/ops/commands.py`, `project/src/ops/sentinel.py`, `project/src/ops/wave_flow.py`, `project/config/ops.yaml`
- Production wave `W12211443`: `100/100` analyzed & ingested (`analyze` 180s + `repair1` 65s + `finish` 58s + `deliver` 34s)
