---
id: FACT-opencode-free-tier-reasoning-variants-and-agy-v1
type: fact
title: OpenCode free-tier reasoning variants and agy v1.6.0 unified-session marker
status: active
created: 2026-12-21
updated: 2026-12-21
verified: 2026-12-21
lang: en
authors: [antigravity]
adr: [ADR-0012, ADR-0017, ADR-0026]
evidence:
  - path:project/src/agent/opencode_runner.py
  - path:project/src/agent/agy_runner.py
  - path:project/src/ops/daemon.py
summary: OpenCode free-tier models enable reasoning by default and require `#none` plus staggered `--standalone` runs in empty cwds; agy v1.6.0 requires `.gemini/antigravity-unified-session` in sandboxed worker profiles.
---

# FACT-opencode-free-tier-reasoning-variants-and-agy-v1 — OpenCode free-tier reasoning variants and agy v1.6.0 unified-session marker

## Fact

1. On `opencode v2.1.2` (`OpenCode Console`), 6 of 10 live free models enable reasoning without a `#none` option. Those models exhaust output budgets or exceed 210s on 10-article batches (e.g., `deepseek-v4.1-flash-free` burned 32,005 reasoning tokens with 0 output tokens in 213.6s).
2. Passing `#none` cuts latency by ~6x. Across real 10/25/50-article batches from `monocle.db`, four live models pass contract validation: `opencode/hy4-flash-free#none` (50/50 valid in 173.7s, ZDR), `opencode/muse-ember-1.1-free` (50/50 valid in 98.8s, default variant), `opencode/nemotron-3.5-super-vl-free#none` (24/25 valid, `ticF1=0.86`), and `opencode/iceman-free` (25/25 valid, slow).
3. Launching two `opencode run --standalone` workers simultaneously can fail with `Standalone server exited before reporting ready`. Staggering launches by 2.5s and retrying startup races once eliminates the failure. Running inside an empty temp `cwd` prevents repository `AGENTS.md` leakage.
4. `agy.EXE v1.6.0` (auto-updated 2026-12-18) migrated Windows credentials from `gemini:antigravity` to `gemini:antigravity-unified`. It reads that keyring only when `<USERPROFILE>/.gemini/antigravity-unified-session` exists; sandboxed workers without that 0-byte marker fail with `Authentication required`.

## Why

- From 2026-12-17 11:40 to 2026-12-21 11:27, `ops_daemon` stalled on `W12171140` with 33 consecutive `AUTH` errors on `agy`, leaving 1,217 pending articles.
- Meanwhile, `opencode_runner.py` hardcoded deprecated (`minimax-m3.1-flash-free`, `beam-free`) or reasoning-timeout models, and `src/ops/order.py` omitted `opencode` from `PROVIDERS`.

## How to Apply

- Always benchmark `#none` or the lowest reasoning variant before promoting a rotating OpenCode free model into `wave.opencode_models` in `project/config/ops.yaml`. Keep OpenCode batches at `25` articles with `--standalone`, empty `cwd`, and 2.5s stagger.
- Keep `build_sandbox_profile()` in `project/src/agent/agy_runner.py` copying `.gemini/antigravity-unified-session` whenever present on the host profile.
