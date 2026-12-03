---
id: US-058
type: story
title: Article-compact-v3 code behind a flag and agy cost sample
status: implemented
branch: m1/us058-v3
lane: high-risk
created: 2026-11-23
updated: 2026-11-26
lang: en
authors: [agent]
adr: [ADR-0028, ADR-0033]
plan: [PLN-20261123-1510-production-upgrade-to-article-compact-v3-and-sync]
evidence:
  - "commit: 803a861 (copy v3 file set from fpa-toolkit main 7c582c80)"
  - "commit: 07a592f (generate ARTICLE_SYSTEM_CORE_V3.md and meta, hash 6df41447b856aa83)"
  - "commit: 4c314a1 (wire article.contract flag, stamps, four schema columns and obt/3)"
  - "commit: e3c63db (read article.contract only from the supplied config, R2 fix)"
  - "commit: 5cd299a (add v3_cost_sample.py for P7 and M3 rerun)"
  - "commit: 61c2230 (rename sample temp root to avoid a data path literal)"
  - "commit: cc3604c (refactor v3_cost_sample.py with CLI guard, paths.data_root, safe_json_dump and docstrings)"
  - "trace: R2 blind review on gemini-4-hydrogen-high passed after fix e3c63db"
  - "metric: replay_p5.json (2,343 rows byte-identical with flag off except four new NULL columns)"
  - "metric: P7 cost report (N=484 articles, 19 waves, 23 batches on agy gemini-3.8-flash-low)"
  - "test: 109 passed on targeted v3, impact, labels, plugin and paths tests"
verify: "C:/venvs/news-scape/Scripts/python.exe -m pytest project/tests/test_impact_contract.py project/tests/test_impact_labels.py project/tests/test_plugin_lakehouse_client.py project/tests/test_article_contract_v3_flag.py -q"
summary: Production code can run article-compact-v3 behind a flag that stays off, writes the x and provenance columns under obt/3, and has a measured agy cost.
---

# US-058 — Article-compact-v3 code behind a flag and agy cost sample

## Contract

The operator can switch the article pass between `v2` and `v3` with one config flag, default `v2`. With the flag off, output is unchanged except four new NULL-able columns at the end of the schema. With it on, records carry `x` and the contract, rubric and prompt stamps. A cost report on `agy` supports the M3 decision.

## Acceptance Criteria

- [x] `article.contract: v2 | v3` in `config/ops.yaml`, default `v2`, read in one place.
- [x] No runner hardcodes the v2 prefix path; `check_prefix` covers both variants.
- [x] `x`, `contract_version`, `rubric_version`, `prompt_hash` are last in `LAKEHOUSE_ARTICLE_SCHEMA`; `OBT_SCHEMA` is `obt/3`.
- [x] Flag off: a replayed v2 batch gives the same rows except the new columns.
- [x] P7 report on about 400 articles, tokens primary, time as reference.

## Design Notes

Plan PLN-20261123-1510, phases P5 and P7. Decisions D2, D4, D5, D7. The branch joins `import/clean-20261126` and reaches `dev/us038` only at M3, by merge.

## Verification

| Tier | Command or check | Result |
|---|---|---|
| Unit | `verify` command plus `project/tests/test_paths.py` | 109 passed (`NEWS_SCAPE_PRODUCTION_HOST=""`) |
| Integration | Full suite before R2 and `replay_p5.json` replay | 1,239 passed; 2,343 rows byte-identical with flag off |
| Platform | P7 cost report and R2 blind review | N=484 (19 waves, 23 batches) on `agy`; R2 passed (`e3c63db`) |

## Evidence

- Commit `803a861` copies the v3 file set from fpa-toolkit `origin/main` `7c582c80`. Eight files are byte-identical; ADR-0028 carries four minimal doc lint fixes.
- Commit `07a592f` adds `ARTICLE_SYSTEM_CORE_V3.md` and its meta, hash `6df41447b856aa83`; the v2 prefix and the preset are untouched.
- Commit `4c314a1` wires the flag `article.contract` (default `v2`), the prefix lookup, the stamps, the four columns and `obt/3`.
- Commit `e3c63db` fixes the R2 finding so `article_contract` reads only the supplied config. R2 blind review on `gemini-4-hydrogen-high` passed.
- Commits `5cd299a`, `61c2230` and `cc3604c` add and refactor `v3_cost_sample.py` with a CLI guard, `paths.data_root`, `safe_json_dump` and Google docstrings.
- Targeted tests: 109 passed across `test_article_contract_v3_flag.py`, `test_impact_contract.py`, `test_impact_labels.py`, `test_plugin_lakehouse_client.py` and `test_paths.py`.
- Full suite before R2: 1,239 passed, ignoring three challenger files for a collection error predating this branch (`No module named 'project'`).
- Replay (`replay_p5.json`): 2,343 rows with flag off match pre-P5 output byte-for-byte, except the four new NULL columns.
- P7 cost report: N=484 articles across 19 waves and 23 batches on `agy` `gemini-3.8-flash-low`, with tokens primary and time as reference.
- DB schema change: the research master table `articles` gains a nullable `analysis_meta_json` column through `master._migrate_schema`. It reaches live data only at M3.
