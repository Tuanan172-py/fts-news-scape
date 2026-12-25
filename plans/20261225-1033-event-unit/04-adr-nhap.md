---
id: ADR-DRAFT            # allocate with `harness_cli.py doc new --type adr` on a branch from fpa/main
type: adr
title: Event unit built on top of articles with a two-key merge rule
status: proposed
lane: high-risk
created: 2026-12-25
lang: en
approvers: []
amends: []
related: [ADR-0010, ADR-0013, ADR-0016, ADR-0017, ADR-0026, ADR-0033]
summary_vi: Thêm lớp sự kiện dựng trên bài; chỉ gộp khi bộ lọc tất định và LLM cùng đồng ý; ID sự kiện bền; chạy song song trước, chưa đổi đầu ra.
---

# ADR (draft, not approved): Event unit built on top of articles

**Summary**
1. Add an event layer above articles; the Article Lane and its outputs stay unchanged.
2. Merge on a verbatim copy, or when a deterministic filter and an LLM verdict both agree.
3. Event ids are allocated once and survive merge and split; every change is logged.
4. Run in shadow first, in a separate database file, with no change to any delivered output.
5. Not approved. Evidence is provisional: gold labels come from agents, and the rule was picked after seeing results.

## Context

- `story_clusters` catches 40% of same-event pairs in a 231-pair sample (39 of 98), precision 0.975.
- `cluster_id` hashes the canonical article, so it changes when that article leaves the 3-day window; 1,085 clusters carry a wrong `n_members`.
- Readers need one entry per event: what happened, who reported it, what is new, where sources differ, what came before.

## Decision

1. An event is one concrete occurrence (who, did what, to what, when). Copies, rewrites and same-event articles merge. A new milestone opens a new event linked in a chain. Same-topic articles stay apart.
2. An article MUST join an event only if (a) it is a verified verbatim copy of a member, or (b) the deterministic filter proposes it and the LLM returns `same`. `unsure` MUST NOT merge.
3. The deterministic filter only proposes. It MUST NOT produce a semantic verdict (AGENTS.md 7.3).
4. The verdict and summary go through a ranked project runner (ADR-0026.D3) under one shared validator (ADR-0017). Every statement in a summary MUST cite article ids; conflicting figures MUST be shown, not resolved.
5. Event ids are allocated at opening and never derived from members. A merge leaves a redirect; a split records the parent. The history is append-only.
6. No article is deleted or hidden. Total sources and independent sources are both stored; copies do not count as independent.
7. Shadow data MUST live in its own file (`events.db`), not in `monocle.db`. Moving it into Parquet or delivery needs a separate approval.
8. `story_id` keeps its ADR-0033 meaning. An event id would be a new column.

## Alternatives

| Option | Why rejected |
|---|---|
| P1: presentation layer over current clusters | Misses 60% of same-event pairs |
| P2: deterministic only | 6 of 40 large clusters wrong; replaces a semantic verdict with a script |
| P3: LLM verdict on filtered candidates only | Precision 0.891; pulls follow-ups into the original event |
| Extend `article-compact` with `same_event_as` | The schema is closed, and an article is analysed before its siblings exist |

## Consequences

- Gains: one entry per event, stable ids, visible differences between sources, event chains.
- Costs: one more LLM step (about 0.2 calls per article, tokens not measured), a gold set to maintain, one more file to operate.
- Risk: large events drift. Mitigation: score clusters of four or more articles separately; compare a new article with the event record, not with one member.

## Rollback

Stop the shadow job and delete `events.db`. Nothing else reads it.

## Open before acceptance

- [ ] Operator confirms the definition and its four open cases.
- [ ] Operator confirms the gold labels.
- [ ] A fresh, human-labelled sample confirms precision >= 0.97.
- [ ] Token cost, latency and precision measured on the project runner.
