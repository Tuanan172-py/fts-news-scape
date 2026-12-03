# TEST_MATRIX.md — Evidence Vocabulary + Live Proof Table (H2-H5)

Golden rule: **"No proof = not implemented."** A claim without a mechanical result is a plan, not a fact.

> [!TIP]
> **H2-H5 Queryable Matrix:**
> Bắt đầu từ cấp độ H2, bảng trạng thái sống được lưu bền vững trong `harness.db` và có thể truy vấn thời gian thực bằng lệnh:
> ```powershell
> python scripts/harness_cli.py query matrix
> ```

## Status enum

| Status | Meaning |
|--------|---------|
| `planned` | Story exists, not started. |
| `in_progress` | Being worked (WIP=1 per worktree, ADR-0022). |
| `implemented` | Reached ONLY via a real validation command that ran + is recorded. Never hand-flipped. |
| `changed` | Previously implemented, since modified (needs re-proof). |
| `retired` | Removed / superseded. |
| `blocked` | Halted on an external dependency / Hard Gate / ADR requirement. |
| `deferred` | Intentionally postponed with explicit reason. |

## Proof tiers

| Tier | For news-scape means |
|------|----------------------|
| **Unit** | Pure-function tests (parsers, dedup hash, sentiment rules) — `pytest tests/`. |
| **Integration** | Scraper → parse → dedup → store against captured fixtures. |
| **E2E** | A full cycle (`scripts/run_once.py <domain>`) or `verify_quality.py`. |
| **Platform** | Runtime/ops (scheduler, WAL, graceful shutdown, health check). |

A tier is `1` (passed, evidence recorded), `0` (not passed/not run), or `—` (N/A for this story).

## Live Proof Table (Snapshot H2)

| Story | Parent/Epic | Status | Unit | Integ | E2E | Platform | Evidence |
|-------|-------------|--------|:----:|:-----:|:---:|:--------:|----------|
| [US-001](stories/US-001-gold-agent-output-contract.md) | Phase 3 — Gold / agent-extract | `planned` | 0 | — | — | — | Hard gate (blocked on contract decision + ADR) |
| [US-002](stories/US-002-optimize-user-output-format.md) | Per-User Output Workflow | `implemented` | 1 | 1 | — | — | Pytest 13/13 passed + real run 60 rows generated |
| [US-003](stories/US-003-antigravity-multi-agent-hierarchy.md) | Antigravity Multi-Agent Hierarchy | `implemented` | 0 | 0 | — | — | Story tồn tại nhưng CHƯA có dòng proof — nợ từ phiên trước |
| US-004 · US-006 · US-007 | Batch processing / manifest / payload optimization | `lost` | — | — | — | — | **File story MẤT** trong sự cố 2026-09-07 (untracked, không khôi phục được) — xem US-008 §6 |
| [US-008](stories/US-008-l1-only-gate-and-backlog-tooling.md) | Per-User Output + Multi-Agent Hierarchy | `implemented` | 1 | 1 | 0 | — | 355 passed · export thật 424 dòng (GOLD 384/L1_ONLY 40) · 17 batch cho 423 bài T1 · commit `9c06234` |
| [US-011](stories/US-011-bronze-capture-cadence-and-deferred-deleted-article-loss-prevention.md) | Bronze Ingestion Pipeline | `implemented` | 1 | 1 | — | — | 395/395 pytest passed · capture_interval 15→5p · deleted_at_source (404/410) · l1_route job tự động |
| [US-012](stories/US-012-content-recovery-engine.md) | Bronze Ingestion Pipeline | `implemented` | 1 | 1 | — | — | 403/403 passed · vá hồi quy US-011 (retry ghi sổ xuống DB) · giveup cap 5 · mode=failed · từ chối artifact trang lỗi |
| [US-013](stories/US-013-radar-false-404-and-bronze-guard-rail.md) | Bronze Ingestion Pipeline | `implemented` | 1 | — | — | — | 403/403 passed · guard rail chứng minh RED/GREEN thật trên znews.yaml · radar cảnh báo 404 giả theo domain |
| [US-014](stories/US-014-context-budget-counts-orchestrator-reads-only.md) | Harness policy | `implemented` | 1 | — | — | — | CONTEXT_RULES §1 + TRACE_SPEC §3 · backlog #6 resolved · trace #46-48 đạt score_context 1.0 |
| [US-015](stories/US-015-production-audit-cli-blind-spot-and-schema-regression.md) | Bronze Ingestion Pipeline | `implemented` | 1 | 1 | 1 | **1** | 413/413 passed · 5 lỗi sống phát hiện bằng chạy thật · **Platform proof đầu tiên**: morninger `capture/10min` + auto-drain `fetched=14 deleted_at_source=1` |
| [US-056](stories/US-056-test-safety-no-test-writes-live-operational-data.md) | M1 sync (PLN-20261123-1510) | `implemented` | 1 | 1 | — | 1 | Full suite at `8753312`: 1175 passed, 21 skipped (production_host) · touched files 60 passed, 21 skipped · live read-only audit and snapshot tests pass on the production host |
| [US-057](stories/US-057-adr-0027-and-the-entity-catalog-on-fra.md) | M1 sync (PLN-20261123-1510) | `implemented` | 1 | 1 | — | 1 | Lakehouse and research tests 72 passed · replay 4,665 research rows: 27,960 `CODE_ONLY` ids removed, 0 rows and 0 model-named ids lost · `--check-prefix` green, hash `80c6edfe7891330b` · R1 pass |
| [US-058](stories/US-058-article-compact-v3-code-behind-a-flag-and.md) | Article Lane v3 / Sync M1 (`PLN-20261123-1510`) | `implemented` | 1 | 1 | — | 1 | 109 targeted passed (`NEWS_SCAPE_PRODUCTION_HOST=""`); 1,239 full-suite passed pre-R2; `replay_p5.json` 2,343 rows byte-identical flag off; R2 passed (`e3c63db`); P7 cost report N=484 (19 waves, 23 batches); commits `803a861`..`cc3604c` |
| [US-059](stories/US-059-prevent-ops-daemon-repair-cap-deadlock-and-empty.md) | Autonomous Ops | `implemented` | 1 | 1 | — | 1 | Targeted ops and runner suite 99 passed · full suite 1,195 passed, 21 skipped (`a78ed30`) · real-process `ops_daemon.py status` and 14/14 post-unblock recovery waves DONE (`W11261015`..`W11261123`, 1,048 articles) |

> Rule reminder: Stories reach `implemented` ONLY after validation commands run and results are recorded. Never hand-flip.

