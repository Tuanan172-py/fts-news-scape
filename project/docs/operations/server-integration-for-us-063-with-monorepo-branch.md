---
id: RB-server-integration-for-us-063-with-monorepo-branch
type: runbook
title: Server integration for US-063 with monorepo branch isolation
status: active
created: 2026-12-25
updated: 2026-12-25
lang: en
audience: agent
adr: [ADR-0012, ADR-0022, ADR-0024, ADR-0026, ADR-0030, ADR-0033]
story: [US-038, US-058, US-062, US-063]
plan: [PLN-20261123-1510-production-upgrade-to-article-compact-v3-and-sync, PLN-20261225-0347-event-unit-deep-research]
related: [FACT-monorepo-one-way-sync-and-server-branch-isolation]
summary: Execute a zero-conflict fast-forward deployment of US-063 onto the production server branch dev/us038 without touching active fpa-toolkit monorepo integration branches.
---

# RB-server-integration-for-us-063-with-monorepo-branch — Server integration for US-063 with monorepo branch isolation

## Purpose

Deploy Story `US-063` (Stage 1 zero-token event foundation and `fpts-market-intel v1.2.0`) onto the production server worktree `C:\src\news-scraper` (`dev/us038`). Preserve the one-way monorepo sync boundary (`PLN-20261123-1510` D2) and leave every active monorepo branch untouched.

### Branch Boundary Rules for Server Agents

1. **Deploy ONLY from `origin/feat/us063-on-dev-us038`**. That branch is a linear child of `origin/dev/us038` (`9a76ffe`) with zero merge parents from `origin/main` or `origin/m3/v3-readiness`.
2. **NEVER merge `origin/feat/chot1-event-foundation` directly into `dev/us038` before Milestone M3**. It carries `origin/main` (`5c1ff9f`) and `origin/m3/v3-readiness` (`5b1491f`) in its ancestry.
3. **NEVER merge `origin/main` or `origin/import/clean-*` back into `dev/us038`**. Doing so breaks the `fpa-toolkit` monorepo merge-base and strips machine-local `.gitignore` entries.
4. **NEVER modify, rebase, or push to protected monorepo integration branches**:
   - `origin/main` (`fpa-toolkit` `satellite_sync pull` mirror target).
   - `origin/import/clean-20261005`, `origin/import/clean-20261120`, `origin/import/clean-20261123`, `origin/import/clean-20261126` (frozen sync packages).
   - `origin/task/monorepo-satellite-init` (satellite bootstrap branch).
   - `origin/m3/v3-readiness` (`article-compact-v3` and `obt/3` staging branch awaiting M3 approval).
   - `origin/research_spearhead_financial_toolkit`, `origin/dev/us049-codebase-modularization`, `origin/feat/nextgen-gemini-model-workflow`.

## Preconditions

- Active session runs on the production server host inside `C:\src\news-scraper`.
- Current branch in `C:\src\news-scraper` is `dev/us038` and `git status --short` is empty.
- Python environments exist at `C:\venvs\news-scape\Scripts\python.exe` and the host Python 3.13+ runtime with `duckdb` and `pyarrow` installed.
- Current ICT wall-clock time is outside all five `flush_windows` (`07:15-07:45`, `08:15-08:40`, `12:15-12:45`, `15:15-15:45`, `17:15-17:45`).
- Never check out another branch inside `C:\src\news-scraper` while `ops_daemon` is running (`ADR-0022`).

## Steps

| Step | Command | Expected result |
|---|---|---|
| 1. Fetch remotes in read-only mode | `Set-Location C:\src\news-scraper; git fetch origin --prune; git status -sb` | Output shows `## dev/us038...origin/dev/us038` and zero modified or untracked files. |
| 2. Verify monorepo ancestry isolation | `& "C:\venvs\news-scape\Scripts\python.exe" -c "import subprocess, sys; rc = lambda b: subprocess.run(['git','merge-base','--is-ancestor',b,'origin/feat/us063-on-dev-us038']).returncode; bad = [b for b in ('origin/main','origin/m3/v3-readiness','origin/import/clean-20261126') if rc(b) == 0]; print('CONTAMINATED:', bad); sys.exit(1 if bad else 0)"` | Prints `CONTAMINATED: []` and exits `0`. Abort immediately if exit code is `1`. |
| 3. Check fast-forward relation with local `dev/us038` | `git merge-base --is-ancestor HEAD origin/feat/us063-on-dev-us038; Write-Output "FF_CHECK=$LASTEXITCODE"` | `FF_CHECK=0` means `dev/us038` can fast-forward directly. If `FF_CHECK=1`, follow **Case B** below Step 4. |
| 4. Stage and test in an isolated sibling worktree | `git worktree add --detach C:\src\news-scraper-us063-stage origin/feat/us063-on-dev-us038` | Creates `C:\src\news-scraper-us063-stage` without disturbing the running daemon in `C:\src\news-scraper`. |
| 5. Run verification gates in the staging worktree | `Set-Location C:\src\news-scraper-us063-stage; $env:NEWS_SCAPE_PRODUCTION_HOST = ""; & "C:\venvs\news-scape\Scripts\python.exe" -m pytest project/tests/test_stage1_event_foundation.py project/tests/test_article_tick.py project/tests/test_story_cluster.py project/tests/test_ops_core.py --basetemp=.pytest_cache/basetemp_stage -q; & "C:\venvs\news-scape\Scripts\python.exe" scripts/harness_cli.py --json doc lint --summary` | All tests pass (`0 failed`) and `doc lint` reports `"errors": 0`. |
| 6. Verify DuckDB plugin and prefix contract in staging | `Set-Location C:\src\news-scraper-us063-stage\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/article_run.py --check-prefix; python ..\plugins\fpts-market-intel\tools\lakehouse_client.py check-env` | `--check-prefix` exits `0` and `check-env` reports `"ok": true` using the host Python with `duckdb`. |
| 7. Pause `ops_daemon` and drain active waves | `Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py send /pause; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py status` | Daemon acknowledges `/pause`. Wait until `status` shows no `RUNNING` wave before Step 8. |
| 8. Stop scheduled tasks and record rollback SHA | `Set-Location C:\src\news-scraper; $PRE_SHA = (git rev-parse HEAD).Trim(); Write-Output "PRE_SHA=$PRE_SHA"; schtasks /End /TN news-scape-ops-watchdog; schtasks /End /TN news-scape-ops` | Both Scheduled Tasks stop cleanly and `PRE_SHA` is logged for instant rollback. |
| 9. Back up operational SQLite databases safely | `$bk = "C:\data\news-scape\state\backup_us063_$(Get-Date -Format yyyyMMdd_HHmmss)"; New-Item -ItemType Directory -Force -Path $bk \| Out-Null; & "C:\venvs\news-scape\Scripts\python.exe" -c "import sqlite3, sys; b = sys.argv[1]; [(s := sqlite3.connect(f'file:C:/data/news-scape/{n}?mode=ro', uri=True), d := sqlite3.connect(f'{b}/{n}'), s.backup(d), d.close(), s.close()) for n in ('monocle.db','ops.db')]; print('BACKUP_OK', b)" $bk` | Prints `BACKUP_OK` with consistent SQLite `.backup` copies of `monocle.db` and `ops.db`. |
| 10. Fast-forward `dev/us038` in `C:\src\news-scraper` | `Set-Location C:\src\news-scraper; git merge --ff-only origin/feat/us063-on-dev-us038` | Fast-forwards `dev/us038` with zero merge commits. |
| 11. Assert `obt/2` schema and machine-local `.gitignore` | `Set-Location C:\src\news-scraper; Select-String -Path .gitignore -Pattern "teamwork"; Select-String -Path project\src\research_db\production.py -Pattern 'OBT_SCHEMA = "obt/2"'` | Both patterns match (`teamwork` remains ignored and `OBT_SCHEMA` stays `"obt/2"`). |
| 12. Remove the temporary staging worktree | `Set-Location C:\src\news-scraper; git worktree remove C:\src\news-scraper-us063-stage` | Staging worktree is removed cleanly and `git status --short` in `C:\src\news-scraper` is empty. |
| 13. Restart tasks, resume daemon, and push `dev/us038` | `schtasks /Run /TN news-scape-ops; schtasks /Run /TN news-scape-ops-watchdog; Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py send /resume; Set-Location C:\src\news-scraper; git push origin dev/us038` | Daemon reports healthy status, `/resume` succeeds, and `origin/dev/us038` updates via fast-forward. |
| 14. Warm the Lakehouse cache and watch two waves | `Set-Location C:\src\news-scraper; python plugins\fpts-market-intel\tools\lakehouse_client.py status; Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py status` | First `status` builds `lakehouse-cache/3`; second `status` hits warm cache in ~1-2 seconds; next waves finish `DONE` with `0` partition errors. |

### Case B — When Local `dev/us038` Advanced Past `9a76ffe` (`FF_CHECK=1`)

When `dev/us038` on the server gained new operational commits after `9a76ffe`, rebase inside the staging worktree before Step 7:

1. In Step 4, create a named local branch in the staging worktree:
   `git worktree add -b temp/us063-rebased C:\src\news-scraper-us063-stage origin/feat/us063-on-dev-us038`
2. Inside `C:\src\news-scraper-us063-stage`, rebase linearly onto local `dev/us038`:
   `Set-Location C:\src\news-scraper-us063-stage; git rebase dev/us038`
3. Run Steps 2, 5, and 6 inside `C:\src\news-scraper-us063-stage`.
4. In Step 10, fast-forward `C:\src\news-scraper` from `temp/us063-rebased`:
   `Set-Location C:\src\news-scraper; git merge --ff-only temp/us063-rebased`
5. In Step 12, remove the worktree and delete `temp/us063-rebased` (`git branch -d temp/us063-rebased`).

### Optional Post-Cutover Maintenance Tasks

1. **Historical False-Cluster Cleanup (run only while `ops_daemon` is paused)**:
   - Dry-run first: `Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/maintenance/clean_bad_story_clusters.py --dry-run`
   - Apply after operator confirmation: `& "C:\venvs\news-scape\Scripts\python.exe" scripts/maintenance/clean_bad_story_clusters.py --apply`
2. **Export 231 Blind Pairs for `CON-1` Analyst Labelling (read-only on `monocle.db`)**:
   - `Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/maintenance/prepare_con1_gold_sample.py`
3. **Enable Subscriber Watchlist Telegram Push (`Stage 5A`)**:
   - Add `NEWS_SCAPE_SUB_TG_TOKEN=<dedicated_readonly_bot_token>` and `NEWS_SCAPE_SUB_TG_CHAT_MAP={"AnPT":"<chat_id>"}` to `C:\data\news-scape\secrets\ops.env`.
   - Never reuse `OPS_TELEGRAM_BOT_TOKEN` for subscriber broadcasts. Restart `news-scape-ops` after editing `ops.env`.

### Coexistence Rules for Next Monorepo Sync and Milestone M3

- **Packaging `import/clean-<YYYYMMDD>` for `fpa-toolkit`**: Always branch `import/clean-<YYYYMMDD>` from `dev/us038` inside a separate worktree. Restore `.gitignore` and `docs/SESSION-LATEST.md` to the `f1d655c` baseline in a dedicated sync commit (`PLN-20261123-1510` P8) before opening a pull request to `main`.
- **Merging `origin/m3/v3-readiness` at Milestone M3**: When the operator approves Milestone M3 (`article-compact-v3` and `obt/3`), merge `origin/m3/v3-readiness` into `dev/us038` in a staging worktree. Use `origin/feat/chot1-event-foundation` (`1e96018`) as the pre-tested resolution reference for the six shared files (`agy_runner.py`, `lakehouse_client.py`, `ops.yaml`, `ops/config.py`, `publisher.py`, `research_db/production.py`).

## Troubleshooting

- **`git merge --ff-only` fails with `Not possible to fast-forward`**: Do not run a non-fast-forward merge in `C:\src\news-scraper`. Follow **Case B** above in `C:\src\news-scraper-us063-stage` first.
- **`check-env` reports missing `duckdb` on `C:\venvs\news-scape`**: Run `lakehouse_client.py` with the host Python 3.13 interpreter where `duckdb` and `pyarrow` are installed, or install `duckdb` and `pyarrow` into `C:\venvs\news-scape` while tasks are stopped.
- **`ops_daemon.py status` shows an old stalled `PARKED` wave**: Run `python scripts/ops_daemon.py send "/cancel <WAVE_ID>"` to invoke `salvage_parked_wave`, which marks the wave `CANCELLED`, clears `resume_on_breaker`, and refunds un-ingested article attempts.
- **SharePoint `PUB-2` `.xlsx` size warning on historical user spreadsheets**: Vouched `users/output/<user>/<date>.xlsx` entries are now accepted automatically when non-empty on disk (`_is_vouched_office_xlsx`).

## Rollback

1. Pause the daemon and stop Scheduled Tasks:
   `Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py send /pause; schtasks /End /TN news-scape-ops-watchdog; schtasks /End /TN news-scape-ops`
2. Reset `dev/us038` to the recorded `PRE_SHA` (before pushing, or revert the range if already pushed):
   `Set-Location C:\src\news-scraper; git reset --hard $PRE_SHA`
   *(If already pushed to `origin/dev/us038`, run `git revert --no-edit $PRE_SHA..HEAD` instead of `reset --hard` so remote history stays append-only.)*
3. If `clean_bad_story_clusters.py --apply` was executed and needs reversal, restore `monocle.db` and `ops.db` from `$bk` created in Step 9 while all processes are stopped.
4. Restart `news-scape-ops` and `news-scape-ops-watchdog`, then run `ops_daemon.py send /resume`.

## References

- Story specification: `docs/stories/US-063-stage1-zero-token-event-foundation-and-plugin-upgrade.md`
- Monorepo M1-M3 sync plan: `plans/20261123-1510-production-upgrade-to-article-compact-v3-and-sync/plan.md`
- Event-centric deep research plan: `plans/20261225-0347-event-unit-deep-research/plan.md`
- Monorepo isolation fact: `docs/knowledge/facts/monorepo-one-way-sync-and-server-branch-isolation.md`
- Daemon operations reference: `project/docs/operations/ops-daemon.md`
