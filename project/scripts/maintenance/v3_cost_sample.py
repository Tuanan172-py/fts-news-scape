"""Measure article-compact-v3 token cost against v2 across batch sizes and repair passes."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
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
        meta = record.get(arm)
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


def _count_domain_errors(meta: dict[str, Any]) -> Counter[str]:
    """Count domain error codes recorded inside one batch meta dictionary.

    Args:
        meta: Parsed batch ``.meta.json`` dictionary.

    Returns:
        Counter mapping each validation error code to its occurrence count.
    """
    counts: Counter[str] = Counter()
    for line in meta.get("domain_errors") or []:
        rhs = str(line).split(": ", 1)[-1]
        for code in rhs.split(","):
            clean = code.strip()
            if clean:
                counts[clean] += 1
    return counts


def select_stratified_articles(
    pool: list[dict[str, Any]],
    target_n: int,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Select up to ``target_n`` unique articles balanced across source domains.

    Uses round-robin selection over domains sorted alphabetically so smaller
    sources receive equal representation before larger domains fill the tail.

    Args:
        pool: Candidate dicts with ``article_id``, ``source_domain``, and ``item``.
        target_n: Maximum number of articles to select.

    Returns:
        Tuple of ``(selected_articles, source_counts)``.
    """
    by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen_ids: set[str] = set()
    for entry in pool:
        aid = str(entry.get("article_id") or "")
        if not aid or aid in seen_ids:
            continue
        seen_ids.add(aid)
        domain = str(entry.get("source_domain") or "unknown")
        by_domain[domain].append(entry)

    domains = sorted(by_domain.keys())
    selected: list[dict[str, Any]] = []
    cursors = {d: 0 for d in domains}
    while len(selected) < target_n:
        progressed = False
        for d in domains:
            if len(selected) >= target_n:
                break
            idx = cursors[d]
            if idx < len(by_domain[d]):
                selected.append(by_domain[d][idx])
                cursors[d] = idx + 1
                progressed = True
        if not progressed:
            break

    spread = Counter(str(x.get("source_domain") or "unknown") for x in selected)
    return selected, dict(spread.most_common())


def build_repacked_batches(
    articles: list[dict[str, Any]],
    batch_size: int,
    *,
    tag: str,
    packet_dir: Path,
    day: str,
) -> list[dict[str, Any]]:
    """Pack a list of articles into compact JSON task packets of ``batch_size``.

    Args:
        articles: Selected article entries containing ``article_id`` and ``item``.
        batch_size: Maximum articles per task packet.
        tag: Prefix tag embedded in each generated ``batch_id``.
        packet_dir: Destination directory for generated ``.task.json`` files.
        day: ISO date string written to the packet ``d`` field.

    Returns:
        List of manifest batch descriptors with ``batch_id``, ``n``, ``path``,
        and ``article_ids``.
    """
    packet_dir.mkdir(parents=True, exist_ok=True)
    batches: list[dict[str, Any]] = []
    for offset in range(0, len(articles), max(1, batch_size)):
        chunk = articles[offset : offset + max(1, batch_size)]
        seq = (offset // max(1, batch_size)) + 1
        batch_id = f"article_{tag}_b{batch_size}_{seq:02d}"
        reindexed: list[dict[str, Any]] = []
        aids: list[str] = []
        for idx, entry in enumerate(chunk):
            item = dict(entry["item"])
            item["i"] = idx
            reindexed.append(item)
            aids.append(str(entry["article_id"]))
        payload = {"d": day, "n": len(reindexed), "a": reindexed}
        task_path = packet_dir / f"{batch_id}.task.json"
        task_path.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        batches.append(
            {
                "batch_id": batch_id,
                "n": len(reindexed),
                "path": str(task_path),
                "article_ids": aids,
                "entries": chunk,
            }
        )
    return batches


def collect_article_pool(
    live_dir: Path,
    since: str,
    min_pool: int,
) -> list[dict[str, Any]]:
    """Load unique article items from completed waves and annotate with source domains.

    Args:
        live_dir: Read-only operational data directory containing ``ops.db``,
            ``monocle.db``, and ``agent_tasks/article``.
        since: ISO-8601 lower bound for ``ops_waves.opened_at``.
        min_pool: Target minimum candidate pool size across all domains.

    Returns:
        List of article dictionaries with ``article_id``, ``source_domain``, and ``item``.
    """
    ops = _connect_ro(live_dir / "ops.db")
    try:
        waves = [
            row[0]
            for row in ops.execute(
                "SELECT wave_id FROM ops_waves WHERE opened_at >= ? AND status = 'DONE' ORDER BY opened_at DESC",
                (since,),
            )
        ]
    finally:
        ops.close()

    raw_entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for wave_id in waves:
        man_path = live_dir / "agent_tasks" / "article" / f"wave_{wave_id}.json"
        if not man_path.is_file():
            continue
        try:
            man = json.loads(man_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for batch in man.get("batches") or []:
            task_path = live_dir / str(batch.get("path") or "")
            map_path = live_dir / str(batch.get("map") or "")
            if not (task_path.is_file() and map_path.is_file()):
                continue
            try:
                task = json.loads(task_path.read_text(encoding="utf-8"))
                mp = json.loads(map_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            idx_map = mp.get("index") or {}
            for item in task.get("a") or []:
                aid = str(idx_map.get(str(item.get("i"))) or "")
                if not aid or aid in seen_ids:
                    continue
                seen_ids.add(aid)
                raw_entries.append({"article_id": aid, "item": item})
        if len(raw_entries) >= min_pool:
            break

    domain_map: dict[str, str] = {}
    mono = _connect_ro(live_dir / "monocle.db")
    try:
        aids = [e["article_id"] for e in raw_entries]
        for offset in range(0, len(aids), 500):
            chunk = aids[offset : offset + 500]
            if not chunk:
                continue
            placeholders = ",".join("?" * len(chunk))
            rows = mono.execute(
                f"SELECT url_title_hash, source_domain FROM articles WHERE url_title_hash IN ({placeholders})",
                chunk,
            ).fetchall()
            for aid, domain in rows:
                domain_map[str(aid)] = str(domain or "unknown")
    finally:
        mono.close()

    for entry in raw_entries:
        entry["source_domain"] = domain_map.get(entry["article_id"], "unknown")
    return raw_entries


def summarize_arm_run(
    pass1_records: list[dict[str, Any]],
    repair_records: list[dict[str, Any]],
    total_articles: int,
) -> dict[str, Any]:
    """Summarize pass-1, repair-pass, and combined metrics for one contract and batch size.

    Args:
        pass1_records: Batch meta records collected during pass 1.
        repair_records: Batch meta records collected during repair rounds.
        total_articles: Total unique articles evaluated in this arm.

    Returns:
        Dictionary with pass-1, repair, and all-inclusive totals plus error rates.
    """
    def _fold(rows: list[dict[str, Any]]) -> dict[str, Any]:
        c: Counter[str] = Counter()
        errs: Counter[str] = Counter()
        raw_sum = 0
        trunc_missing = 0
        quota_hits = 0
        for row in rows:
            meta = row.get("meta") or {}
            usage = meta.get("usage") or {}
            c["batches"] += 1
            c["items_total"] += int(row.get("n") or meta.get("items_total") or 0)
            c["items_valid"] += int(meta.get("items_valid") or 0)
            c["input_tokens"] += int(usage.get("input_tokens") or 0)
            c["output_tokens"] += int(usage.get("output_tokens") or 0)
            c["thinking_tokens"] += int(usage.get("thinking_tokens") or 0)
            c["total_tokens"] += int(usage.get("total_tokens") or 0)
            c["latency_s"] += float(meta.get("latency_seconds") or row.get("latency_s") or 0.0)
            c["status_ok"] += 1 if row.get("status") == "OK" else 0
            if row.get("status") == "QUOTA":
                quota_hits += 1
            raw_rec = int((meta.get("transport") or {}).get("raw_records") or 0)
            raw_sum += raw_rec
            n_exp = int(row.get("n") or 0)
            if raw_rec < n_exp:
                trunc_missing += n_exp - raw_rec
            errs.update(_count_domain_errors(meta))
        return {
            "batches": c["batches"],
            "items_total": c["items_total"],
            "items_valid": c["items_valid"],
            "raw_records": raw_sum,
            "truncated_articles": trunc_missing,
            "input_tokens": c["input_tokens"],
            "output_tokens": c["output_tokens"],
            "thinking_tokens": c["thinking_tokens"],
            "total_tokens": c["total_tokens"],
            "latency_s": round(float(c["latency_s"]), 2),
            "status_ok": c["status_ok"],
            "quota_hits": quota_hits,
            "domain_errors": dict(errs.most_common()),
        }

    p1 = _fold(pass1_records)
    rep = _fold(repair_records)
    combined_valid = min(total_articles, p1["items_valid"] + rep["items_valid"])
    combined_tokens = p1["total_tokens"] + rep["total_tokens"]
    combined_latency = round(p1["latency_s"] + rep["latency_s"], 2)
    return {
        "articles": total_articles,
        "pass1": p1,
        "repair": rep,
        "total": {
            "batches": p1["batches"] + rep["batches"],
            "items_valid": combined_valid,
            "completion_rate": round(combined_valid / max(1, total_articles), 4),
            "pass1_truncation_rate": round(p1["truncated_articles"] / max(1, total_articles), 4),
            "missing_x_count": int(p1["domain_errors"].get("missing:x", 0))
            + int(rep["domain_errors"].get("missing:x", 0)),
            "input_tokens": p1["input_tokens"] + rep["input_tokens"],
            "output_tokens": p1["output_tokens"] + rep["output_tokens"],
            "thinking_tokens": p1["thinking_tokens"] + rep["thinking_tokens"],
            "total_tokens": combined_tokens,
            "tokens_per_valid_article": round(combined_tokens / max(1, combined_valid), 1),
            "latency_s": combined_latency,
            "seconds_per_valid_article": round(combined_latency / max(1, combined_valid), 2),
            "quota_hits": p1["quota_hits"] + rep["quota_hits"],
        },
    }


def _check_live_breaker(live_dir: Path) -> tuple[bool, str]:
    """Read the live agy breaker state in read-only mode.

    Args:
        live_dir: Operational data directory holding ``ops.db``.

    Returns:
        Pair of ``(is_closed, detail_message)``.
    """
    ops = _connect_ro(live_dir / "ops.db")
    try:
        row = ops.execute(
            "SELECT state FROM provider_breakers WHERE provider='agy'"
        ).fetchone()
    finally:
        ops.close()
    state = row[0] if row else "CLOSED"
    return state == "CLOSED", f"breaker={state}"


def _run_stratified_matrix(
    *,
    live_dir: Path,
    work: Path,
    since: str,
    target_n: int,
    batch_sizes: list[int],
    arms: list[str],
    model: str,
    concurrency: int,
    max_repair_rounds: int,
    dry: bool,
) -> int:
    """Execute stratified batch-size and contract comparison including repair rounds.

    Args:
        live_dir: Read-only live data directory.
        work: Isolated output scratch directory.
        since: ISO-8601 lower bound for candidate waves.
        target_n: Number of unique articles to sample across sources.
        batch_sizes: List of batch sizes to compare (for example ``[25, 50]``).
        arms: Contract variants to compare (for example ``["v2", "v3"]``).
        model: Model identifier passed to ``AgyRunner``.
        concurrency: Parallel worker count per wave.
        max_repair_rounds: Maximum repair rounds after pass 1.
        dry: Print source spread and planned batch counts without invoking ``agy``.

    Returns:
        Process exit code (0 on completion).
    """
    from src.agent import prefix
    from src.agent.agy_runner import AgyRunner
    from src.core.staging import safe_json_dump

    pool = collect_article_pool(live_dir, since, min_pool=max(target_n * 8, 1200))
    selected, spread = select_stratified_articles(pool, target_n)
    print(f"stratified pool={len(pool)}; selected={len(selected)}; spread={spread}")
    if dry:
        for bs in batch_sizes:
            n_batches = (len(selected) + bs - 1) // bs
            print(f"  plan: batch_size={bs} -> {n_batches} batches/arm x arms={arms}")
        return 0

    root = work / "temp_root"
    (root / "agent_tasks" / "article").mkdir(parents=True, exist_ok=True)
    os.environ["MONOCLE_DATA_DIR"] = str(root)
    for env_key in ("NEWS_SCAPE_RESEARCH_DB_DIR", "NEWS_SCAPE_PUBLISH_DIR"):
        os.environ[env_key] = str(work / env_key.lower())

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    matrix_results: dict[str, Any] = {
        "mode": "stratified_matrix",
        "since": since,
        "model": model,
        "selected_articles": len(selected),
        "source_spread": spread,
        "batch_sizes": batch_sizes,
        "arms": arms,
        "max_repair_rounds": max_repair_rounds,
        "prefix_hashes": {arm: prefix.prefix_hash(arm) for arm in arms},
        "runs": {},
        "aborted_reason": None,
    }

    for bs in batch_sizes:
        for arm in arms:
            key = f"b{bs}_{arm}"
            closed, detail = _check_live_breaker(live_dir)
            if not closed:
                matrix_results["aborted_reason"] = f"Stopped before {key}: {detail}"
                print(matrix_results["aborted_reason"])
                break

            run_dir = work / key
            pkt_dir = run_dir / "packets"
            out_dir = run_dir / "out"
            out_dir.mkdir(parents=True, exist_ok=True)

            batches = build_repacked_batches(
                selected, bs, tag=f"M3_{arm}", packet_dir=pkt_dir, day=day
            )
            runner = AgyRunner(
                profile_root=work / "profiles",
                work_root=work / "agywork",
                model=model,
                contract=arm,
            )

            pass1_records: list[dict[str, Any]] = []
            repair_records: list[dict[str, Any]] = []
            missing_entries: list[dict[str, Any]] = []

            t0 = time.time()
            manifest = {
                "wave": f"M3_{key}_p1",
                "batches": [{"batch_id": b["batch_id"], "path": b["path"]} for b in batches],
            }
            wave_res = runner.run_wave(manifest, out_dir, concurrency=concurrency, contract=arm)
            res_by_id = {r["batch_id"]: r for r in wave_res.get("results", [])}
            quota_hit = False
            for b in batches:
                bid = b["batch_id"]
                rinfo = res_by_id.get(bid, {})
                mf = out_dir / f"{bid}.meta.json"
                of = out_dir / f"{bid}.output.json"
                meta = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {}
                out_recs = json.loads(of.read_text(encoding="utf-8")) if of.is_file() else []
                valid_idx = {int(rec["i"]) for rec in out_recs if "i" in rec}
                for idx, entry in enumerate(b["entries"]):
                    if idx not in valid_idx:
                        missing_entries.append(entry)
                pass1_records.append(
                    {
                        "batch_id": bid,
                        "n": b["n"],
                        "status": rinfo.get("status", meta.get("status", "UNKNOWN")),
                        "error": rinfo.get("error", ""),
                        "meta": meta,
                    }
                )
                if rinfo.get("status") == "QUOTA":
                    quota_hit = True

            print(
                f"[{key} pass1] {len(batches)} batches in {time.time() - t0:.1f}s | "
                f"missing={len(missing_entries)}/{len(selected)} | quota_hit={quota_hit}"
            )

            for r_round in range(1, max_repair_rounds + 1):
                if not missing_entries or quota_hit:
                    break
                closed, detail = _check_live_breaker(live_dir)
                if not closed:
                    matrix_results["aborted_reason"] = f"Stopped before {key} repair {r_round}: {detail}"
                    print(matrix_results["aborted_reason"])
                    break
                rep_batches = build_repacked_batches(
                    missing_entries,
                    bs,
                    tag=f"M3_{arm}_r{r_round}",
                    packet_dir=pkt_dir,
                    day=day,
                )
                t_rep = time.time()
                rep_man = {
                    "wave": f"M3_{key}_r{r_round}",
                    "batches": [{"batch_id": b["batch_id"], "path": b["path"]} for b in rep_batches],
                }
                rep_res = runner.run_wave(rep_man, out_dir, concurrency=concurrency, contract=arm)
                rep_by_id = {r["batch_id"]: r for r in rep_res.get("results", [])}
                next_missing: list[dict[str, Any]] = []
                for b in rep_batches:
                    bid = b["batch_id"]
                    rinfo = rep_by_id.get(bid, {})
                    mf = out_dir / f"{bid}.meta.json"
                    of = out_dir / f"{bid}.output.json"
                    meta = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {}
                    out_recs = json.loads(of.read_text(encoding="utf-8")) if of.is_file() else []
                    valid_idx = {int(rec["i"]) for rec in out_recs if "i" in rec}
                    for idx, entry in enumerate(b["entries"]):
                        if idx not in valid_idx:
                            next_missing.append(entry)
                    repair_records.append(
                        {
                            "round": r_round,
                            "batch_id": bid,
                            "n": b["n"],
                            "status": rinfo.get("status", meta.get("status", "UNKNOWN")),
                            "error": rinfo.get("error", ""),
                            "meta": meta,
                        }
                    )
                    if rinfo.get("status") == "QUOTA":
                        quota_hit = True
                print(
                    f"[{key} repair {r_round}] {len(rep_batches)} batches in {time.time() - t_rep:.1f}s | "
                    f"remaining_missing={len(next_missing)}"
                )
                missing_entries = next_missing

            summary = summarize_arm_run(pass1_records, repair_records, len(selected))
            matrix_results["runs"][key] = {
                "batch_size": bs,
                "contract": arm,
                "summary": summary,
                "pass1_records": pass1_records,
                "repair_records": repair_records,
            }
            safe_json_dump(matrix_results, work / "m3_matrix_results.json", indent=1)
            if quota_hit or matrix_results["aborted_reason"]:
                break
        if matrix_results["aborted_reason"]:
            break

    compact_summary = {
        k: v["summary"] for k, v in matrix_results["runs"].items()
    }
    safe_json_dump(
        {
            "model": model,
            "selected_articles": len(selected),
            "source_spread": spread,
            "prefix_hashes": matrix_results["prefix_hashes"],
            "aborted_reason": matrix_results["aborted_reason"],
            "runs": compact_summary,
        },
        work / "m3_matrix_summary.json",
        indent=1,
    )
    print(json.dumps(compact_summary, ensure_ascii=False, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the v3-versus-v2 cost sampling workflow and write summary reports.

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
    parser.add_argument(
        "--stratified",
        action="store_true",
        help="Sample evenly across source domains and repack by --batch-sizes with repairs.",
    )
    parser.add_argument(
        "--batch-sizes",
        default="25,50",
        help="Comma-separated batch sizes for --stratified mode (default: 25,50).",
    )
    parser.add_argument(
        "--arms",
        default="v2,v3",
        help="Comma-separated contract arms for --stratified mode (default: v2,v3).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override agy model identifier (defaults to AgyRunner DEFAULT_MODEL).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="Maximum parallel batches per wave (default: 2).",
    )
    parser.add_argument(
        "--max-repair-rounds",
        type=int,
        default=2,
        help="Maximum repair rounds per arm in --stratified mode (default: 2).",
    )
    args = parser.parse_args(argv)

    proj = args.proj.resolve()
    work = args.out_dir.resolve()
    since = args.since
    target_n = args.target_n

    for entry in (str(PROJECT_ROOT), str(proj)):
        if entry not in sys.path:
            sys.path.insert(0, entry)

    from src.agent import agy_runner as agy_mod
    from src.core import paths
    from src.core.staging import safe_json_dump
    from src.core.stdio import force_utf8_stdio

    force_utf8_stdio()
    live_dir = Path(args.live_dir).resolve() if args.live_dir else paths.data_root()
    model = args.model or agy_mod.DEFAULT_MODEL

    if args.stratified:
        batch_sizes = [int(x.strip()) for x in args.batch_sizes.split(",") if x.strip()]
        arms = [x.strip() for x in args.arms.split(",") if x.strip()]
        return _run_stratified_matrix(
            live_dir=live_dir,
            work=work,
            since=since,
            target_n=target_n,
            batch_sizes=batch_sizes,
            arms=arms,
            model=model,
            concurrency=args.concurrency,
            max_repair_rounds=args.max_repair_rounds,
            dry=args.dry,
        )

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

        root = work / "temp_root"
        (root / "agent_tasks" / "article").mkdir(parents=True, exist_ok=True)
        os.environ["MONOCLE_DATA_DIR"] = str(root)
        for env_key in ("NEWS_SCAPE_RESEARCH_DB_DIR", "NEWS_SCAPE_PUBLISH_DIR"):
            os.environ[env_key] = str(work / env_key.lower())

        from src.agent import prefix
        from src.agent.agy_runner import AgyRunner

        runner = AgyRunner(
            profile_root=work / "profiles",
            work_root=work / "agywork",
            model=model,
            contract="v3",
        )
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
            res = runner.run_wave(
                {"wave": f"P7_{wave_id}", "batches": batches},
                wave_out_dir,
                concurrency=args.concurrency,
                contract="v3",
            )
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
            "v3_model": model,
            "v3_prefix_hash": prefix.prefix_hash("v3"),
        }
        safe_json_dump(summary, work / "p7_summary.json", indent=1)
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 0
    finally:
        ops.close()


if __name__ == "__main__":
    raise SystemExit(main())
