---
id: FACT-monorepo-one-way-sync-and-server-branch-isolation
type: fact
title: Monorepo one-way sync and server branch isolation
status: active
created: 2026-12-25
updated: 2026-12-25
verified: 2026-12-25
lang: en
authors: [antigravity]
adr: [ADR-0022, ADR-0024, ADR-0026, ADR-0030, ADR-0033]
story: [US-038, US-058, US-063]
plan: [PLN-20261123-1510-production-upgrade-to-article-compact-v3-and-sync, PLN-20261225-0347-event-unit-deep-research]
related: [RB-server-integration-for-us-063-with-monorepo-branch]
evidence:
  - commit:9a76ffe
  - commit:e925b6b
  - commit:5b1491f
  - commit:5c1ff9f
  - path:plans/20261123-1510-production-upgrade-to-article-compact-v3-and-sync/plan.md
  - path:project/docs/operations/server-integration-for-us-063-with-monorepo-branch.md
summary: Production server branch dev/us038 feeds import/clean-* and main one-way for fpa-toolkit monorepo sync; features targeting the server must branch linearly from dev/us038 without merging main or m3/v3-readiness prematurely.
---

# FACT-monorepo-one-way-sync-and-server-branch-isolation — Monorepo one-way sync and server branch isolation

## Fact

1. Synchronization between `Research-FPA/news-scraper` and the `fpa-toolkit` monorepo (`packages/news`) is strictly one-way (`PLN-20261123-1510` D2): `dev/us038` -> `import/clean-<date>` -> `news-scraper main` -> `fpa-toolkit` `satellite_sync pull`.
2. Branches `origin/main` (`5c1ff9f`), `origin/import/clean-*` (`82793aa`, `f1d655c`, `c99f755`, `e925b6b`), and `origin/task/monorepo-satellite-init` (`5703464`) carry sync-specific commits such as `e925b6b`, which resets machine-local `.gitignore` entries (`.agents/teamwork/`, `.agents/skills/issue-intake-strategist/`) and `docs/SESSION-LATEST.md` to the `f1d655c` base.
3. Branch `origin/m3/v3-readiness` (`5b1491f`) stages Milestone M3 changes (`article-compact-v3`, `OBT_SCHEMA = "obt/3"`, `ADR-0028`, and `master.db` `analysis_meta_json` migration) and stays separate from `dev/us038` until Milestone M3 is explicitly opened.
4. For Story `US-063`, two branches exist with distinct roles:
   - `origin/feat/us063-on-dev-us038`: pure linear fast-forward child of `origin/dev/us038` (`9a76ffe`) with zero `main`, `import/clean-*`, or `m3/v3-readiness` ancestry, preserving `OBT_SCHEMA = "obt/2"` and server `.gitignore` rules for immediate server cutover.
   - `origin/feat/chot1-event-foundation`: pre-merged 3-way compatibility reference across `main` + `m3/v3-readiness` + `dev/us038` + `US-063` for the future Milestone M3 merge.

## Why

- Merging `origin/main`, `origin/import/clean-*`, or `origin/feat/chot1-event-foundation` directly into `dev/us038` on `C:\src\news-scraper` violates `PLN-20261123-1510` D2 and corrupts the 3-way Git merge-base used by `overlap.py` and `satellite_sync pull`.
- Pulling `e925b6b` into `dev/us038` removes machine-local `.gitignore` entries on the server host, dirtying the operational working tree.
- Pulling `m3/v3-readiness` into `dev/us038` prematurely upgrades live `FRA - Data/news` partitions from `obt/2` to `obt/3` outside the approved Milestone M3 gate.

## How to Apply

- When deploying features to the live production host `C:\src\news-scraper` (`dev/us038`), cut or cherry-pick a linear branch directly off `origin/dev/us038` (for `US-063`, use `origin/feat/us063-on-dev-us038` and follow `RB-server-integration-for-us-063-with-monorepo-branch`).
- Before any `git merge --ff-only` into `dev/us038`, mechanically assert that `git merge-base --is-ancestor <branch> <target>` returns `1` (not ancestor) for `origin/main`, `origin/import/clean-20261126`, and `origin/m3/v3-readiness` (until M3 opens).
- Never force-push, rebase, or commit directly onto `origin/main`, `origin/import/clean-*`, `origin/task/monorepo-satellite-init`, or `origin/m3/v3-readiness` during routine server operations.
