---
id: US-063
type: story
title: Stage 1 zero-token event foundation, legal copy guards, plugin consolidation, and watchlist alerts
status: in_progress
branch: feat/chot1-event-foundation
lane: normal
created: 2026-12-25
updated: 2026-12-25
lang: en
authors: [antigravity]
adr: [ADR-0010, ADR-0012, ADR-0013, ADR-0016, ADR-0017, ADR-0025, ADR-0026, ADR-0030, ADR-0033]
plan: [PLN-20261225-0347-event-unit-deep-research]
proposal: [PRP-20261022-market-intel-skills-council]
evidence:
  - path:plans/20261225-0347-event-unit-deep-research/plan.md
  - path:docs/proposals/20261022-market-intel-skills-council.md
verify: "C:/venvs/news-scape/Scripts/python.exe -m pytest project/tests/test_stage1_event_foundation.py --basetemp=.pytest_cache/basetemp_us063 -q"
summary: Deliver the Stage 1 zero-token event foundation across intraday hot-lane prioritization, legal filing copy guards, stable cluster identity, Excel event view, six consolidated market-intel skills, and watchlist Telegram push alerts.
---

# US-063 — Stage 1 zero-token event foundation, legal copy guards, plugin consolidation, and watchlist alerts

## Contract

The platform must process fresh intraday articles ahead of older backlog without spending extra model tokens. It must salvage stalled parked waves without burning article attempts, and guard corporate disclosures against false copy inheritance. Story clusters must keep stable identifiers across rolling windows and isolate brand gold tables, foreign-flow session summaries, conference directives, and multi-ticker roundups. Delivery surfaces must expose both richest and latest coverage across Excel, six consolidated `fpts-market-intel` skills, and a read-only watchlist Telegram push channel.

## Acceptance Criteria

- [x] Stage 0 operations: prioritize fresh intraday articles (`<= 6h`, batch 25) ahead of backlog, add `probe_analysis_lag`, reuse `agy` profiles per slot, fix `article_tick` `L0`, fix `PUB-2` `.xlsx`, and salvage stalled `PARKED` waves safely.
- [x] Stage 1A clustering: enforce five `P1-fixed` copy guards, preserve stable `cluster_id` with accurate `n_members`, apply domain rules `3A` and `4a-4d` plus `P2` visual grouping, and ship `clean_bad_story_clusters.py` plus a `CON-1` review helper.
- [x] Stage 2A Excel and Stage 5A alerts: add a leading `Sự kiện Watchlist` sheet beside flat `Watchlist News`, align `signals.py` to `14:45` and HOSE holidays, and route urgent watchlist stories through a subscriber Telegram bot.
- [x] Plugin `fpts-market-intel`: enable manifest-keyed DuckDB caching, replace `arg_min` loss with richest-plus-latest story rows, enforce `is_enriched`, SQL allowlisting, ticker stoplists, holiday `trade_date` cutoffs, accent-free search, and fold twelve skills into six.
- [x] All touched Python files pass `ast_docstring_linter.py` at 100% coverage and `scan_code_phrases.py` with zero banned phrases, `doc lint` reports zero errors, and unit plus subprocess CLI tests pass.

## Design Notes

- Owner approved decisions `1A`, `2A`, `3A`, `4a-4d`, and `5A` from `PLN-20261225-0347-event-unit-deep-research` on 2026-12-25.
- Strictly zero new LLM calls and zero changes to `article.contract: v2` (`article-compact-v2.schema.json`), preserving ADR-0010, ADR-0013, and ADR-0017.
- Three active Git lines (`origin/main`, `origin/m3/v3-readiness`, and `origin/dev/us038`) are unified on `feat/chot1-event-foundation` before applying Stage 1 changes.

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `pytest project/tests/test_stage1_event_foundation.py` and core suites (`test_article_tick`, `test_story_cluster`, `test_ops_core`) | `99 passed, 0 failed` on venv (`17/17` Stage 1 tests passed on Python 3.13) |
| Integration | Python 3.13 DuckDB/Parquet/PIT/plugin suites + AST docstring check + banned phrase scan + `doc lint` | `78 passed, 0 failed`; `0` missing public docstrings; `0` banned phrases; `doc lint` `0` errors |
| Platform | Subprocess `AUTOMATION_CLIS` `--help` pipe tests and read-only production Lakehouse smoke benchmark (`80,355` articles) | `21/21` CLIs clean; warm `status` `107.4s -> 1.25s` (`85.6x`), warm `buzz` `0.80s` (`33.7x` vs `27s`) |

## Evidence

- Approved plan: `plans/20261225-0347-event-unit-deep-research/plan.md`
- Approved council proposal: `docs/proposals/20261022-market-intel-skills-council.md`
