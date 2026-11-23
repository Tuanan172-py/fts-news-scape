"""P7 (plan PLN-20261123-1510): v3 cost on the same packets live v2 analysed after a given time (plan D7).

Reads live data read-only (ops.db, monocle.db, task and meta files), copies the selected
task packets into a temp data root, runs v3 through agy from the integration worktree, and
writes only under <work>. Stops between waves if the agy breaker leaves CLOSED or a live
wave ends PARKED.

Usage: python scripts/maintenance/v3_cost_sample.py <integration_project_dir> <work_dir> <since_iso> <target_n> [--dry]
"""
import json
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

proj, work, since, target_n = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
dry = "--dry" in sys.argv
LIVE = Path(r"C:\data\news-scape")
ro = lambda p: sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)  # noqa: E731

ops = ro(LIVE / "ops.db")
waves = [r[0] for r in ops.execute(
    "SELECT wave_id FROM ops_waves WHERE opened_at >= ? AND status = 'DONE' ORDER BY opened_at", (since,))]
picked, n = [], 0
for w in waves:
    man = json.loads((LIVE / "agent_tasks" / "article" / f"wave_{w}.json").read_text(encoding="utf-8"))
    for b in man["batches"]:
        meta = LIVE / "agent_outputs_article" / f"{b['batch_id']}.meta.json"
        if not meta.is_file():
            continue
        picked.append((w, b, json.loads(meta.read_text(encoding="utf-8"))))
        n += b["n"]
    if n >= target_n:
        break
print(f"waves since {since}: {len(waves)}; picked {len(picked)} batches, {n} articles")

# Source spread of the picked articles (map files hold the article ids).
ids = []
for _, b, _ in picked:
    mp = json.loads((LIVE / b["map"]).read_text(encoding="utf-8"))
    ids.extend(str(v) for v in (mp.get("index") or {}).values())
mono = ro(LIVE / "monocle.db")
spread = Counter()
for i in range(0, len(ids), 500):
    chunk = [x for x in ids[i:i + 500] if x]
    q = f"SELECT source_domain, COUNT(*) FROM articles WHERE url_title_hash IN ({','.join('?' * len(chunk))}) GROUP BY 1"
    spread.update(dict(mono.execute(q, chunk).fetchall()))
print("source spread:", dict(spread.most_common()))
if dry:
    sys.exit(0)

# Temp data root with the same relative layout; v3 forced in-process.
root = work / "temp_root"
(root / "agent_tasks" / "article").mkdir(parents=True, exist_ok=True)
os.environ["MONOCLE_DATA_DIR"] = str(root)
for k in ("NEWS_SCAPE_RESEARCH_DB_DIR", "NEWS_SCAPE_PUBLISH_DIR"):
    os.environ[k] = str(work / k.lower())
sys.path.insert(0, str(proj))
import src.ops.config as ops_config  # noqa: E402
ops_config.article_contract = lambda cfg=None: "v3"
from src.agent.agy_runner import AgyRunner  # noqa: E402
from src.agent import prefix  # noqa: E402
assert prefix.active_contract() == "v3", prefix.active_contract()
runner = AgyRunner(profile_root=work / "profiles", work_root=work / "agywork")
out_dir = work / "out"
out_dir.mkdir(exist_ok=True)

results = []
by_wave = {}
for w, b, m in picked:
    by_wave.setdefault(w, []).append((b, m))
for w, items in by_wave.items():
    brk = ops.execute("SELECT state FROM provider_breakers WHERE provider='agy'").fetchone()
    parked = ops.execute("SELECT COUNT(*) FROM ops_waves WHERE opened_at >= ? AND status='PARKED'", (since,)).fetchone()[0]
    if (brk and brk[0] != "CLOSED") or parked:
        print(f"STOP before {w}: breaker={brk}, parked={parked}")
        break
    batches = []
    for b, _ in items:
        dst = root / b["path"]
        shutil.copyfile(LIVE / b["path"], dst)
        batches.append(dict(b))
    t0 = time.time()
    res = runner.run_wave({"wave": f"P7_{w}", "batches": batches}, out_dir, concurrency=2)
    print(f"{w}: {len(batches)} batches in {time.time() - t0:.0f}s -> {res if not isinstance(res, dict) else {k: res[k] for k in list(res)[:4]}}")
    for b, m2 in items:
        mf = out_dir / f"{b['batch_id']}.meta.json"
        m3 = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {}
        results.append({"wave": w, "batch": b["batch_id"], "n": b["n"], "v2": m2, "v3": m3})
    (work / "p7_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


def agg(arm):
    s = Counter()
    for r in results:
        m = r[arm]
        if not m:
            continue
        u = m.get("usage") or {}
        s["batches"] += 1
        s["articles"] += r["n"]
        for k in ("input_tokens", "output_tokens", "thinking_tokens", "total_tokens"):
            s[k] += u.get(k) or 0
        s["latency_s"] += m.get("latency_seconds") or 0
        s["items_total"] += m.get("items_total") or 0
        s["items_valid"] += m.get("items_valid") or 0
        s["attempts"] += m.get("attempts") or 1
        s["status_ok"] += 1 if m.get("status") == "OK" else 0
    return dict(s)


summary = {"since": since, "picked_articles": n, "source_spread": dict(spread), "v2": agg("v2"), "v3": agg("v3"),
           "v3_model": "gemini-3.8-flash-low", "v3_prefix_hash": prefix.prefix_hash("v3")}
(work / "p7_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False, indent=1))
