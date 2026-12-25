---
id: PLN-20261225-0347-event-unit-deep-research
type: plan
title: Event-centric news management deep research
status: approved
lane: high-risk
created: 2026-12-25
updated: 2026-12-25
lang: en
authors: [antigravity]
adr: [ADR-0010, ADR-0013, ADR-0016, ADR-0017, ADR-0026, ADR-0030, ADR-0032, ADR-0033]
story: [US-035, US-055]
evidence:
  - commit:5c1ff9f
  - path:project/src/pipeline/story_cluster.py
  - path:plugins/fpts-market-intel/tools/lakehouse_client.py
  - "metric: 80,355 unique articles across 948 production Parquet partitions verified read-only on 2026-12-25"
  - "metric: 231 labelled pairs across 60 active seeds audited on 2026-12-25, Horvitz-Thompson two-key recall 0.624"
summary: Owner-approved research package and Stage 1 zero-token execution specification for event-centric news management, covering hot intraday lane, copy guards, Excel, plugin consolidation and watchlist alerts.
---

# PLN-20261225-0347-event-unit-deep-research — Event-centric news management deep research

## Context

- Goal: evaluate event-centric news management so the project owner can choose to proceed, proceed partially or stop.
- Reader target: grasp what happened, who reported it, what is new, where sources differ, prior context and affected entities.
- Baseline: `fpa/main` at commit `5c1ff9f`, cross-checked against `origin/dev/us038` (`9a76ffe`), `origin/m3/v3-readiness` (`5b1491f`) and `origin/plan/event-unit` (`d808e8b`).
- Scope rule: research only; zero code, schema or database mutations and zero news processing waves were executed.

| File | Content (Vietnamese deliverable) |
|---|---|
| [tong-hop.md](tong-hop.md) | Three-page executive synthesis answering the three core questions, recommendation and falsification conditions |
| [nen-tang-theo-bai.md](nen-tang-theo-bai.md) | End-to-end flow diagram, full registry and pipeline inventory, output inventory and migration classification |
| [tu-duy-theo-su-kien.md](tu-duy-theo-su-kien.md) | Conceptual model, bitemporal design rules, user workflow analysis and two real events shown both ways |
| [dinh-huong-den-cung.md](dinh-huong-den-cung.md) | Mature target state, refined maturity tiers with promotion and stop gates, and three architectural scenarios |
| [tham-chieu.md](tham-chieu.md) | External academic and product survey with explicit primary-source access labels and domain mismatches |
| [phan-bien.md](phan-bien.md) | Independent four-member adversarial critique, statistical and PIT audit, twenty citation checks and design fixes |
| [cau-hoi-can-quyet.md](cau-hoi-can-quyet.md) | Six owner-only strategic and domain decisions with concrete recommendations and option consequences |

## Decisions

- Owner approved option 1A (two-stage gated path: execute Stage 1 zero-token package now; gate Stage 2 LLM event layer behind fourteen green days; hard stop on 3B, 4, 5B).
- Owner approved option 2A (zero USD monthly API budget on ranked free-tier runners `agy`, `opencode`, `openrouter`, prioritizing intraday hot articles ahead of older backlog).
- Owner approved option 3A (legal filing insurance: exempt `^CODE:` disclosures, insider trade notices and unmatched bond defaults from fuzzy or semantic merging).
- Owner approved all four domain boundary rules (4a separate gold brand tables, 4b separate VN-Index vs foreign flow, 4c separate conference directives, 4d non-core multi-ticker roundups).
- Owner approved option 5A (add leading `Sự kiện Watchlist` sheet beside flat `Watchlist News`, fold twelve plugin skills into six per `PRP-20261022`, and add read-only watchlist Telegram alerts).
- Existing constraints remain binding: the Article Lane stays the sole article processor (ADR-0010, `article.contract: v2`), and no article is deleted (ADR-0013).

## Design

- Recommended path: a gated two-stage strategy starting with a zero-token foundation and grouping upgrade (Stage 1).
- Stage 1 unifies branches, cuts intraday latency below thirty minutes, fixes exact-hash copy guards, restores Excel and upgrades display grouping.
- Stage 2 (asynchronous two-key LLM event ledger at five flush windows, immutable `parquet/articles/` and bitemporal `event_log`) opens only if Stage 1 proves insufficient.
- Hard stops apply to automated management-guidance ledgers, quantitative price-impact analogs without licensed OHLCV data, and press-scraped ex-right calendars.

## Roadmap

| Phase | Name | Lane | Size | Depends on | Acceptance |
|---|---|---|---|---|---|
| P1 | Owner review of seven research deliverables | high-risk | S | none | Owner resolves the six decisions in `cau-hoi-can-quyet.md` |
| P2 | Stage 1 zero-token foundation and user validation | normal | M | P1 | Seven green days with intraday median lag within thirty minutes and user interviews completed |
| P3 | Gate check for Stage 2 LLM event layer | high-risk | S | P2 | Proceed to Tier-3 ADR only if at least three of five users need deeper rewrite merging and `agy` passes gold gates |

## Verification

- All twenty-five registry agents, six governance skills, fourteen pipeline stages or loops, fifteen CLI lenses and twelve plugin skills are inventoried.
- Twenty citations across code, schemas, configuration, Parquet outputs and academic papers were audited independently, and five draft errors were corrected.
- All metrics carry measurement methods and dates; `monocle.db`-only figures inherited from `PLN-20261225-1033-event-unit` are marked unverified locally and cross-checked against Production Parquet.

## Out of Scope

- Writing implementation stories, modifying source code or schemas, editing SQLite databases, or running article analysis waves before owner approval.
- Building automated leadership-commitment ledgers, quantitative surprise or analog scoring, press-extracted trading calendars, or standalone web RAG servers.

## Risks

- The 231-pair sample has effective size 111.3 under seed clustering (`p = 0.353` against `Precision <= 0.97`), Claude-only labels and zero `agy` measurements.
- Free-tier runner quotas stalled analysis from 2026-12-22 to 2026-12-25 and may constrain LLM capacity to the Article Lane alone.
- Asymmetric loss on corporate disclosures means one false merge of two legal filings harms analysts far more than duplicate rows.
