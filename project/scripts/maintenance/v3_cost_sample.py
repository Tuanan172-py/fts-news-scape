"""Measure article-compact-v3 token cost against live v2 batches on identical task packets."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _connect_ro(path: Path) -> sqlite3.Connection:
    """Open a SQLite database in read-only URI mode.

    Args:
        path: Path to the SQLite database file.

    Returns:
        Read-only SQLite connection.
    """
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def agg(results: list[dict[str, Any]], arm: str) -> dict[str, int | float]:
    """Aggregate batch token, latency, and status counts for one measurement arm.

    Args:
        results: Per-batch comparison records containing v2 and v3 metadata.
        arm: Arm key to aggregate, either ``v2`` or ``v3``.

    Returns:
        Aggregated totals across all non-empty batches for the requested arm.
    """
    totals: Counter[str] = Counter()
    for record in results:
        meta = record[arm]
        if not meta:
            continue
        usage = meta.get("usage") or {}
        totals["batches"] += 1
        totals["articles"] += record["n"]
        for key in ("input_tokens", "output_tokens", "thinking_tokens", "total_tokens"):
            totals[key] += usage.get(key) or 0
        totals["latency_s"] += meta.get("latency_seconds") or 0
        totals["items_total"] += meta.get("items_total") or 0
        totals["items_valid"] += meta.get("items_valid") or 0
        totals["attempts"] += meta.get("attempts") or 1
        totals["status_ok"] += 1 if meta.get("status") == "OK" else 0
    return dict(totals)


def main(argv: list[str] | None = None) -> int:
    """Run the P7 v3-versus-v2 cost sampling workflow and write summary reports.

    Args:
        argv: Optional command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code (0 on completion).
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "proj",
        type=Path,
        help="Integration project directory containing the v3 source tree.",
    )
    parser.add_argument(
        "out_dir",
        type=Path,
        help="Output scratch directory for temp data root and JSON reports.",
    )
    parser.add_argument(
        "since",
        help="ISO-8601 timestamp lower bound for selecting DONE waves.",
    )
    parser.add_argument(
        "target_n",
        type=int,
        help="Minimum number of articles to sample.",
    )
    parser.add_argument(
        "--dry",
        action="store_true",
        help="Print selected waves and source spread without running agy.",
    )
    parser.add_argument(
        "--live-dir",
        type=Path,
        default=None,
        help="Read-only live data directory; defaults to paths.data_root().",
    )
    args = parser.parse_args(argv)

    proj = args.proj.resolve()
    work = args.out_dir.resolve()
    since = args.since
    target_n = args.target_n

    for entry in (str(PROJECT_ROOT), str(proj)):
        if entry not in sys.path:
            sys.path.insert(0, entry)

    from src.core import paths
    from src.core.staging import safe_json_dump
    from src.core.stdio import force_utf8_stdio

    force_utf8_stdio()
    live_dir = Path(args.live_dir).resolve() if args.live_dir else paths.data_root()

    ops = _connect_ro(live_dir / "ops.db")
    try:
        waves = [
            row[0]
            for row in ops.execute(
                "SELECT wave_id FROM ops_waves WHERE opened_at >= ? AND status = 'DONE' ORDER BY opened_at",
                (since,),
            )
        ]
        picked: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        n = 0
        for wave_id in waves:
            man = json.loads(
                (live_dir / "agent_tasks" / "article" / f"wave_{wave_id}.json").read_text(encoding="utf-8")
            )
            for batch in man["batches"]:
                meta_path = live_dir / "agent_outputs_article" / f"{batch['batch_id']}.meta.json"
                if not meta_path.is_file():
                    continue
                picked.append((wave_id, batch, json.loads(meta_path.read_text(encoding="utf-8"))))
                n += batch["n"]
            if n >= target_n:
                break
        print(f"waves since {since}: {len(waves)}; picked {len(picked)} batches, {n} articles")

        ids: list[str] = []
        for _, batch, _ in picked:
            mp = json.loads((live_dir / batch["map"]).read_text(encoding="utf-8"))
            ids.extend(str(val) for val in (mp.get("index") or {}).values())

        mono = _connect_ro(live_dir / "monocle.db")
        try:
            spread: Counter[str] = Counter()
            for idx in range(0, len(ids), 500):
                chunk = [item for item in ids[idx : idx + 500] if item]
                if not chunk:
                    continue
                placeholders = ",".join("?" * len(chunk))
                query = (
                    f"SELECT source_domain, COUNT(*) FROM articles "
                    f"WHERE url_title_hash IN ({placeholders}) GROUP BY 1"
                )
                spread.update(dict(mono.execute(query, chunk).fetchall()))
        finally:
            mono.close()
        print("source spread:", dict(spread.most_common()))
        if args.dry:
            return 0

        # Isolate all writes under work/temp_root after resolving live_dir.
        root = work / "temp_root"
        (root / "agent_tasks" / "article").mkdir(parents=True, exist_ok=True)
        os.environ["MONOCLE_DATA_DIR"] = str(root)
        for env_key in ("NEWS_SCAPE_RESEARCH_DB_DIR", "NEWS_SCAPE_PUBLISH_DIR"):
            os.environ[env_key] = str(work / env_key.lower())

        import src.ops.config as ops_config

        ops_config.article_contract = lambda cfg=None: "v3"
        from src.agent import prefix
        from src.agent.agy_runner import AgyRunner

        assert prefix.active_contract() == "v3", prefix.active_contract()
        runner = AgyRunner(profile_root=work / "profiles", work_root=work / "agywork")
        wave_out_dir = work / "out"
        wave_out_dir.mkdir(parents=True, exist_ok=True)

        results: list[dict[str, Any]] = []
        by_wave: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
        for wave_id, batch, meta_v2 in picked:
            by_wave.setdefault(wave_id, []).append((batch, meta_v2))

        for wave_id, items in by_wave.items():
            brk = ops.execute("SELECT state FROM provider_breakers WHERE provider='agy'").fetchone()
            parked = ops.execute(
                "SELECT COUNT(*) FROM ops_waves WHERE opened_at >= ? AND status='PARKED'",
                (since,),
            ).fetchone()[0]
            if (brk and brk[0] != "CLOSED") or parked:
                print(f"STOP before {wave_id}: breaker={brk}, parked={parked}")
                break
            batches: list[dict[str, Any]] = []
            for batch, _ in items:
                dst = root / batch["path"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(live_dir / batch["path"], dst)
                batches.append(dict(batch))
            t0 = time.time()
            res = runner.run_wave({"wave": f"P7_{wave_id}", "batches": batches}, wave_out_dir, concurrency=2)
            preview = res if not isinstance(res, dict) else {k: res[k] for k in list(res)[:4]}
            print(f"{wave_id}: {len(batches)} batches in {time.time() - t0:.0f}s -> {preview}")
            for batch, meta_v2 in items:
                mf = wave_out_dir / f"{batch['batch_id']}.meta.json"
                meta_v3 = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {}
                results.append(
                    {"wave": wave_id, "batch": batch["batch_id"], "n": batch["n"], "v2": meta_v2, "v3": meta_v3}
                )
            safe_json_dump(results, work / "p7_results.json", indent=1)

        summary = {
            "since": since,
            "picked_articles": n,
            "source_spread": dict(spread),
            "v2": agg(results, "v2"),
            "v3": agg(results, "v3"),
            "v3_model": "gemini-3.8-flash-low",
            "v3_prefix_hash": prefix.prefix_hash("v3"),
        }
        safe_json_dump(summary, work / "p7_summary.json", indent=1)
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 0
    finally:
        ops.close()


if __name__ == "__main__":
    raise SystemExit(main())
