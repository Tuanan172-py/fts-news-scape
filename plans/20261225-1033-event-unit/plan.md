---
id: PLN-20261225-1033-event-unit
type: plan
title: Event unit research and gate 1 decision
status: draft
lane: high-risk
created: 2026-12-25
updated: 2026-12-25
lang: en
authors: [claude-opus-5-6]
adr: [ADR-0010, ADR-0013, ADR-0016, ADR-0017, ADR-0026, ADR-0033]
story: [US-035]
evidence:
  - commit:5c1ff9f
  - path:project/src/pipeline/story_cluster.py
  - "metric: 231 labelled pairs from 62 seed articles, week 2026-12-14 to 2026-12-20"
  - "metric: monocle.db read-only on 2026-12-25, 67,507 clustered articles in 63,482 clusters"
summary: Research package for an event layer above articles, with current state, event definition, option comparison and an ADR draft; it stops at gate 1 and contains no implementation plan.
---

# PLN-20261225-1033-event-unit — Event unit research and gate 1 decision

## Context

- Goal: a reader opens one entry per event and sees what happened, who reported it, what is new, where sources differ and what came before.
- Status: gate 1 is open. The operator is doing further research and has not approved any option.
- No code, schema or database was changed. The baseline is `fpa/main` at commit `5c1ff9f`.

| File | Content (Vietnamese) |
|---|---|
| [00-nguong-truoc-khi-do.md](00-nguong-truoc-khi-do.md) | Pass thresholds written before measuring |
| [01-hien-trang.md](01-hien-trang.md) | Current state, sizes, wrong and missed merges |
| [02-dinh-nghia-su-kien.md](02-dinh-nghia-su-kien.md) | Event definition, 24 real examples, four open cases |
| [03-so-sanh-phuong-an.md](03-so-sanh-phuong-an.md) | Option comparison, scoring matrix, limits |
| [04-adr-nhap.md](04-adr-nhap.md) | ADR draft without an allocated id |
| [data/bo-mau-231-cap.csv](data/bo-mau-231-cap.csv) | Labelled pairs with an empty reviewer column |

## Decisions

- None is approved by this plan.
- Fixed constraints: the Article Lane stays the only processing path (ADR-0010), and no article is deleted (ADR-0013).
- Semantic verdicts belong to an LLM agent, through a ranked project runner (ADR-0026.D3) and the shared validator (ADR-0017).

## Design

- Proposed rule, called two-key: merge on a verified verbatim copy, or when the deterministic filter and the LLM both agree.
- Provisional result: precision 0.986 with a 95% interval of 0.93 to 1.00, recall 0.735.
- The rule was chosen after seeing the results, so it needs a fresh sample.

## Roadmap

| Phase | Name | Lane | Size | Depends on | Acceptance |
|---|---|---|---|---|---|
| P1 | Operator research and definition | normal | S | none | Definition and four open cases confirmed |
| P2 | Gold label review | normal | S | P1 | Reviewer column filled in the CSV |
| P3 | Gate 1 | high-risk | S | P1, P2 | Operator approves or rejects an option |
| P4 | Implementation plan | high-risk | M | P3 | Shadow-first stories written, then stop at gate 2 |

## Verification

- Pass thresholds are in `00-nguong-truoc-khi-do.md` and MUST NOT change after results are seen.
- Confirmation needs a new sample labelled by a person, scored on the project runner.
- Clusters of four or more articles are scored separately, because the red team found 6 of 40 wrong with the deterministic filter alone.
- Scripts under `data/script/` document the method. They read temporary extracts from the session and do not run as they are.

## Out of Scope

- Any change to code, schema, Parquet, Excel or the plugin before gate 2.
- Two defects found on the way, which deserve their own story: the exact-hash copy branch lacks the figure and ticker guard, and stale clusters keep wrong ids.

## Risks

- Both labellers and the simulated LLM verdict are Claude models, so they can share the same errors.
- One week of data with a G20 summit has more shared news than usual.
- Token cost, latency and precision on `agy` are not measured.
