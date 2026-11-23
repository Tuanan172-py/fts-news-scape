---
id: ADR-0028
type: adr
title: Per-entity impact and provenance stamps in the Article Lane
status: accepted
lane: high-risk
created: 2026-11-16
updated: 2026-11-19
lang: en
authors: [agent]
approvers: ["operator AnPT (Tuanan172-py) 2026-11-19, conditional, news-scraper#9"]
story: []
supersedes: []
amends: [ADR-0017]
related: [ADR-0027]
evidence:
  - "path:project/src/agent/impact_contract.py"
  - "test:project/tests/test_impact_contract.py"
  - "trace: decision log, fpa-toolkit docs/programs/news-upstream-pass/decisions.md, rows U0-U22"
  - "url: https://github.com/Research-FPA/news-scraper/issues/9#issuecomment-7005616576 (operator, conditional; conditions in the section Operator conditions)"
  - "metric: eval record fpa-toolkit docs/programs/news-upstream-pass/eval-u12-rubric-r3.md (gold-set gate met on rubric r3 on the first set only; not met on the second after a third labeller, a gold round and three screens, decisions U16 to U21)"
summary: An opt-in contract article-compact-v3 adds one impact item per listed entity on rubric r3, and every LLM row carries contract, rubric, prompt, runner and model stamps. v2 stays the production default; enabling v3 is operator-gated.
summary_vi: Hợp đồng article-compact-v3 (tùy chọn) thêm đánh giá tác động cho từng thực thể đã nêu theo thang r3, mỗi dòng LLM mang dấu hợp đồng, thang, prompt, runner và mô hình.
---

# ADR-0028 — Per-entity impact and provenance stamps in the Article Lane

## Context

- The monorepo rates each story's effect per subject downstream (news-watch, the all-hands tracker, the daily brief).
Each consumer re-runs its own LLM pass over the same article, so ratings drift between surfaces and the quota is spent several times.
- ADR-0017 retired `materiality` and `impact_area`, because the archived agent prompts asked for them outside the Article Lane contract.
That retirement removed free-form impact fields; it did not decide against a validated, enumerated rating.
- The news-watch impact rubric (direction `+ - 0`, severity 0 to 3, horizon, channel, a reason of at most 240 characters) is the rating the consumers already read.
  It is at version r3 since decision U12 of program `news-upstream-pass`.
- Rows carry no record of which contract, prompt, runner or model produced them, so a rerun on another model cannot be told apart from the first run.

## Decision

1. Add contract `article-compact-v3`: the v2 record plus key `x`, a list of `[surface, group, dir, sev, horizon, channel, why]`.
   This reverses the ADR-0017 retirement of impact fields for this one enumerated form only.
2. Accepted grammar, deny the rest. Each item names a `(surface, group)` pair listed in `e` (surface case-insensitive, group exact).
   `dir` is in `+ - 0`; `sev` is an integer 0 to 3, and 0 requires `dir` `0`.
   Horizon is `s` or `l`; channel is in the rubric's list; `why` has 1 to 240 characters; one item per entity.
   An item for an entity not in `e` rejects the record, so a rating cannot introduce an entity (the MLS false-ticker case).
3. The model emits surfaces only. Code resolves surfaces to catalog ids (ADR-0027) and applies the exclude gate afterwards; a trap is flagged `excluded_trap`, never deleted.
4. Every LLM row carries stamps: `contract_version`, `rubric_version`, `prompt_hash` (first 16 hex of the SHA-256 of the system prompt), `runner`, `model`, `processed_at` (UTC).
   Consumers read impact only from an accepted `(runner, model)` pair; other rows are `unaccepted`.
5. v3 is opt-in (`validate_record(..., impacts=True)`). v2 output and validation are unchanged, and production stays on v2 until the operator conditions below are met.
6. Runner and model inherit the ADR-0017 benchmark: agy `gemini-3.8-flash-low` first.

## Alternatives

| Option | Why rejected |
|---|---|
| Keep rating in each consumer | Ratings drift between surfaces and the quota is spent once per consumer for the same article. |
| Restore free-form `materiality` and `impact_area` | ADR-0017 retired them because nothing validated them; an enumerated, validated item keeps that retirement for free text. |
| Let the model emit catalog ids | The model would introduce entities (the MLS false-ticker case); code resolves surfaces to ids under ADR-0027 instead. |
| Make v3 the default now | Enabling v3 in production is gated by the operator conditions below (production-runner cost at real volume, contract rebuilt on the merged v2, rollout order); production stays on v2 until they hold. |

## Consequences

- One rating per article and entity, shared by every downstream surface; reruns are comparable through the stamps.
- The prompt grows by one field per entity, so output tokens rise; the cost measurement decides whether one pass fits the daily quota or a second review pass is needed.
- Rating quality depends on one model family. The gold set is labelled by two seats of different families, and their correlation stays the named residual risk.

## Acceptance gate

- Cross-family gold set: direction and severity agreement reported against the r2 baseline (direction kappa 0.77).
  Met 2026-11-17 on rubric r3 (decision U14): three runs on 60 fresh stories clear the bar fixed before the runs, with mean direction kappa 0.64, rated precision 0.69 and recall 0.91.
  The 0.77 baseline is the news-watch surface on another sample, so the two kappas are not directly comparable.
  Not replicated 2026-11-18 (decision U15): on a second fresh set, r3 reaches rated precision 0.69 but recall 0.74, ticker recall 0.70 and direction kappa 0.51, under the U14 bar.
  Reopened as not met 2026-11-18 (decision U16): a third labeller confirms both gold sets, and r3 misses direction kappa on the second set and pooled ticker recall (0.82 against 0.90).
  Gold revised 2026-11-18 (decision U19): after a bounded round on the third labeller's disputed items, r3 passes every line pooled over both sets (ticker recall 0.91) except direction kappa on the second set (0.47). On that set alone, rated precision (0.57) is also under 0.60.
  Four attempts to lift it failed their screens on both sets (decisions U19 and U20): rubric r4c (kappa 0.56 and 0.56) and the unchanged r3 prompt at thinking high (kappa 0.41 and 0.57).
  Result: the gate is **not met** on the second, policy-heavy set. Rubric r3 is the v3 prompt as measured, the shortfall is recorded here, and no further variant runs without a new decision (U21). The operator accepted this shortfall for the opt-in contract on 2026-11-19 (decision U22).
- Cost per day measured on a real partition. Accepted on personal-seat numbers (Duc, 2026-11-19; [u5-cost.md](../../../../docs/programs/news-upstream-pass/u5-cost.md)): the arms ran on personal seats (U10), not the production runner, and assumed 640 articles a day.
  The operator reports 2,000 to 6,200 articles a day on 16 to 18 November, which at about 7.6 seconds an article is 4.3 to 13.2 hours a day, not 5.7% of the day.
  Condition 3 below therefore holds v3 off in production until the cost is measured on `agy` at real volume.
- Operator approval, after notice to the news-scraper operator.
  Given 2026-11-19 by the operator, conditional ([news-scraper#9](https://github.com/Research-FPA/news-scraper/issues/9#issuecomment-7005616576)): the second-set shortfall (direction kappa 0.47 against 0.6) is acceptable for an opt-in contract with production on v2, subject to the conditions below.

## Operator conditions

Set by the news-scraper operator on approval ([news-scraper#9](https://github.com/Research-FPA/news-scraper/issues/9#issuecomment-7005616576), 2026-11-19).
Acceptance covers the contract as an opt-in option; none of these is waived by it, and wiring v3 into production waits on all of them.

1. **Contract.**
   v3 is the current production v2 plus `x`, including `ek` (ADR-0032).
   The v3 contract on `main` is built on a v2 without `ek` and would reject or strip production records, so it is rebuilt on the merged v2 before wiring.
2. **Columns.**
   Add no column that duplicates an existing one: `processed_at` reuses `analyzed_at` (ADR-0033 D1); `runner` and `model` reuse `agent_provider` and `model_used`.
   New columns (`x`, `contract_version`, `rubric_version`, `prompt_hash`) go at the end of the schema, `obt_schema` is bumped, and old partitions read as NULL, as ADR-0033 D1 did.
3. **Cost and schedule.**
   - `ops_daemon` enables v3 only after a measurement on `agy` (the production runner) at real volume; `agy` returns 429 today.
   - v3 replaces the v2 pass, runs no extra pass, and stays inside the per-batch article cap of L1 (ADR-0026).
   - v3 is off by default in configuration.
4. **Rollout order.**
   - Merge `dev/us038` into `packages/news` on `main` before any new ADR or story is created on `main`; otherwise `harness_cli doc new` reissues ADR-0029 and US-049 and collides with production numbering.
   - ADR-0027 runs in production before v3, because v3 relies on it to map surfaces to catalog codes.

Consumer rule from the same approval: readers of v3 output flag `direction` on non-ticker entities as `low-confidence` until a new gold set clears the bar.
Rated precision is 0.95 to 1.00 for tickers and about 0.58 for other groups in the measured record. Most errors rate a whole sector from one company's story or a rate theme from a rate table.

## Rollback

v3 is opt-in and production stays on v2, so rollback is a revert of the v3 contract, its prompt variant and the stamps; no published partition carries `x`, so no data needs rewriting.
The repository owner or the operator may do it.

## Follow-up

- [x] Decision U16: the gold-set gate is reopened as not met (2026-11-18).
- [x] Decision U18: the misses diagnosed (2026-11-18).
- [x] Decision U19: gold round done; r4c failed its screen (2026-11-18).
- [x] Decision U20: thinking-high screen of the unchanged r3 prompt; failed on both sets (2026-11-18).
- [x] Decision U21: r3 lands as the v3 prompt, this ADR stays proposed with the shortfall recorded, production stays on v2 (2026-11-18, option (a), taken under Duc's instruction to land the work).
- [x] Cost per day (U5): measured on personal seats and accepted by Duc 2026-11-19 for this gate; the production-runner measurement at real volume is operator condition 3 and precedes enabling v3.
- [x] Operator approval of the shortfall (second-set direction kappa 0.47 against 0.6): given 2026-11-19, conditional, `status: accepted` (decision U22).
- [x] Merge `dev/us038` into `packages/news` (condition 4): landed 2026-11-23 as the merge commit `0d0cf3c1` (PR #610) from the operator's checkpoint `import/clean-20261120`; the v3 contract now sits on production's v2 with `ek` and `x` together (condition 1).
- [ ] Regenerate `ARTICLE_SYSTEM_CORE.md` and its `.meta.json` as a pair on the production machine (the merged md no longer matches the imported hash; the generator needs the production `entities.json`).
- [ ] ADR-0027 in production before v3 (condition 4), and the operator's call on `include_mentions` for `CODE_ONLY` ids, which ADR-0027 keeps out of `entities`.
- [ ] Publisher wiring for `x` and the stamp columns (new columns at the end of the schema, `obt_schema` bumped, old partitions NULL), as a separate ticket.
- [ ] Measure v3 cost on `agy` at real volume, then the operator approves enabling it in `ops_daemon` (condition 3).
- [ ] Not decided here: analyst-extensible sections of the record.
