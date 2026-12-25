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
verify: "C:/venvs/news-scape/Scripts/python.exe -m pytest project/tests/test_stage1_event_foundation.py -q"
summary: Deliver the Stage 1 zero-token event foundation across intraday hot-lane prioritization, legal filing copy guards, stable cluster identity, Excel event view, six consolidated market-intel skills, and watchlist Telegram push alerts.
---

# US-063 — Stage 1 zero-token event foundation, legal copy guards, plugin consolidation, and watchlist alerts

## Contract

The platform must process fresh intraday articles ahead of older backlog without spending extra model tokens, salvage stalled parked waves without burning article attempts, and guard corporate disclosures against false copy inheritance. Story clusters must keep stable identifiers across rolling windows, separate brand gold tables, foreign-flow session summaries, conference directives, and multi-ticker roundups, and surface both richest and latest coverage across Excel, six consolidated `fpts-market-intel` skills, and a separate read-only watchlist Telegram push channel.

## Acceptance Criteria

- [ ] Stage 0 operations: `sensor`, `article_pack`, and `ops_daemon` prioritize fresh intraday articles within the hot window (`<= 6h`, batch 25) ahead of older backlog, add `probe_analysis_lag`, reuse `agy` worker profiles safely per slot and prefix hash, fix `article_tick` fail-safe `L0`, fix `PUB-2` SharePoint `.xlsx` verification, and provide atomic `cancel_and_salvage_parked_wave` refunding unanalyzed provider-stalled attempts.
- [ ] Stage 1A clustering and legal guards: `story_cluster.py` enforces five `P1-fixed` copy guards (matching tickers, domain-aware numbers, body length or `>= 0.90` title overlap, 72h window, no antonym legal verb flip), preserves stable `cluster_id` across rolling refreshes with accurate `n_members`, applies rules `3A` and `4a-4d` plus `P2` visual grouping, and ships `clean_bad_story_clusters.py` plus a 30-article `CON-1` review helper.
- [ ] Stage 2A Excel and Stage 5A alerts: `user_output.py` and `xlsx_delivery.py` add a leading `Sự kiện Watchlist` sheet while keeping the flat 15-column `Watchlist News` sheet with suppressed verbatim copies and adjacent related groups; `signals.py` honors `14:45` and HOSE holidays; `watchlist_alerts.py` routes urgent or official watchlist stories through a dedicated subscriber Telegram bot with per-session caps.
- [ ] Plugin `fpts-market-intel` (`PRP-20261022` Option A + Stage 2A): `lakehouse_client.py` and `lakehouse_pit.py` enable manifest-keyed cutoff-independent DuckDB caching, replace `arg_min` loss with richest-plus-latest story aggregation, parallel headline framing, independent source counts, core-consensus entities, `is_enriched` filtering, strict SQL allowlist, listed-ticker stoplist and multi-ticker `--target`, holiday `trade_date` cutoffs, accent-insensitive search, and fold twelve skills into six core skills.
- [ ] All touched Python files pass `ast_docstring_linter.py` at 100% coverage and `scan_code_phrases.py` with zero banned phrases, `doc lint` reports zero errors, and unit plus real CLI subprocess verification tests pass across both Python runtimes.

## Design Notes

- Owner approved decisions `1A`, `2A`, `3A`, `4a-4d`, and `5A` from `PLN-20261225-0347-event-unit-deep-research` on 2026-12-25.
- Strictly zero new LLM calls and zero changes to `article.contract: v2` (`article-compact-v2.schema.json`), preserving ADR-0010, ADR-0013, and ADR-0017.
- Three active Git lines (`origin/main`, `origin/m3/v3-readiness`, and `origin/dev/us038`) are unified on `feat/chot1-event-foundation` before applying Stage 1 changes.

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `pytest project/tests/test_stage1_event_foundation.py` and touched module suites | pending |
| Integration | Python 3.13 DuckDB/Parquet/Excel suite + AST docstring linter + phrase scanner + `doc lint` | pending |
| Platform | Subprocess CLI execution proofs and read-only smoke queries on production Parquet partitions | pending |

## Evidence

- Approved plan: `plans/20261225-0347-event-unit-deep-research/plan.md`
- Approved council proposal: `docs/proposals/20261022-market-intel-skills-council.md`
