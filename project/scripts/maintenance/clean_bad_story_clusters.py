"""Audit and repair polluted story clusters, stale member counts, and invalid inherited disclosures."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.stdio import force_utf8_stdio  # noqa: E402
from src.db.preflight import resolve_db_path  # noqa: E402
from src.pipeline import story_cluster as sc  # noqa: E402

force_utf8_stdio()

VN_TZ = timezone(timedelta(hours=7))
KNOWN_POLLUTED_CLUSTERS = frozenset({"S7abff5f7ddad", "Sd0b73eaff039"})


def _load_doc_from_row(row: tuple) -> sc.Doc:
    """Build a `story_cluster.Doc` from an `articles` query tuple.

    Args:
        row: Tuple `(article_id, title, source_domain, published_at, fetched_at, content_text, symbols)`.

    Returns:
        Precomputed `Doc` object for copy-guard validation.
    """
    aid, title, domain, pub_at, fetch_at, text, symbols = row
    return sc.make_doc(
        aid,
        title or "",
        domain or "",
        sc._epoch(pub_at) or sc._epoch(fetch_at),
        text or "",
        sc._symbols(symbols),
    )


def audit_and_clean_clusters(
    db_path: Path,
    *,
    apply: bool = False,
    enqueue_reanalysis: bool = True,
) -> dict[str, Any]:
    """Inspect `story_clusters` and `cluster_members` for P1-fixed violations and rollup drift.

    Identifies `copy` edges that fail `is_valid_copy_pair` (such as distinct tickers, distinct
    numbers, or short `^CODE:` disclosures with low title overlap), known polluted boilerplate
    clusters, and `story_clusters.n_members` drift. When `apply` is True, detaches invalid
    members into clean singleton clusters, recomputes exact `story_clusters` rollups, and queues
    previously inherited disclosures into `reanalysis_requests`.

    Args:
        db_path: Path to `monocle.db`.
        apply: Perform database repairs when True; otherwise run read-only diagnostics.
        enqueue_reanalysis: Insert `reanalysis_requests` rows for invalidated `inherited` copies.

    Returns:
        Dictionary summarizing detected anomalies and applied repairs.
    """
    uri = f"file:{Path(db_path).as_posix()}?mode={'rw' if apply else 'ro'}"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    now_iso = datetime.now(VN_TZ).isoformat(timespec="seconds")
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "cluster_members" not in tables or "story_clusters" not in tables:
            return {"status": "no_cluster_tables", "invalid_copies": 0, "drift_clusters": 0}

        drift_rows = conn.execute(
            "SELECT sc.cluster_id, sc.n_members, COUNT(cm.article_id) AS actual_n "
            "FROM story_clusters sc "
            "LEFT JOIN cluster_members cm ON cm.cluster_id = sc.cluster_id "
            "GROUP BY sc.cluster_id "
            "HAVING COALESCE(sc.n_members, -1) != COUNT(cm.article_id)"
        ).fetchall()

        copy_rows = conn.execute(
            "SELECT cm.article_id, cm.cluster_id, cm.method, cm.score, cm.evidence "
            "FROM cluster_members cm WHERE cm.role = 'copy'"
        ).fetchall()

        polluted_rows = conn.execute(
            f"SELECT article_id, cluster_id, role FROM cluster_members "
            f"WHERE cluster_id IN ({','.join('?' * len(KNOWN_POLLUTED_CLUSTERS))})",
            tuple(KNOWN_POLLUTED_CLUSTERS),
        ).fetchall()

        needed_ids: set[str] = set()
        copy_meta: list[tuple[str, str, str, float, str]] = []
        for aid, cid, method, score, ev_raw in copy_rows:
            try:
                ev = json.loads(ev_raw or "{}")
            except ValueError:
                ev = {}
            src_id = str(ev.get("inherit_from") or "")
            needed_ids.add(aid)
            if src_id:
                needed_ids.add(src_id)
            copy_meta.append((aid, cid, method or "sha", float(score or 1.0), src_id))
        for aid, _, _ in polluted_rows:
            needed_ids.add(aid)

        docs_by_id: dict[str, sc.Doc] = {}
        needed_list = sorted(needed_ids)
        for i in range(0, len(needed_list), 400):
            chunk = needed_list[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                f"SELECT url_title_hash, title, source_domain, published_at, fetched_at, "
                f"content_text, symbols FROM articles WHERE url_title_hash IN ({marks})",
                chunk,
            ):
                docs_by_id[r[0]] = _load_doc_from_row(r)

        invalid_copies: list[dict[str, str]] = []
        for aid, cid, method, score, src_id in copy_meta:
            doc_a = docs_by_id.get(src_id)
            doc_b = docs_by_id.get(aid)
            if doc_a is None or doc_b is None:
                invalid_copies.append({"article_id": aid, "cluster_id": cid, "reason": "missing_source"})
                continue
            cont = 1.0 if method == "sha" else max(score, 0.95)
            if not sc.is_valid_copy_pair(doc_a, doc_b, containment=cont):
                invalid_copies.append({
                    "article_id": aid,
                    "cluster_id": cid,
                    "inherit_from": src_id,
                    "title": doc_b.title[:100],
                    "reason": "failed_p1_fixed_guard",
                })

        detach_ids = {item["article_id"] for item in invalid_copies}
        by_polluted: dict[str, list[str]] = defaultdict(list)
        for aid, cid, _role in polluted_rows:
            by_polluted[cid].append(aid)
            detach_ids.add(aid)

        inherited_to_reanalyze: list[str] = []
        if "l1_outputs" in tables and detach_ids:
            d_list = sorted(detach_ids)
            for i in range(0, len(d_list), 400):
                chunk = d_list[i:i + 400]
                marks = ",".join("?" * len(chunk))
                for (aid,) in conn.execute(
                    f"SELECT article_id FROM l1_outputs "
                    f"WHERE article_id IN ({marks}) AND l1_source = 'inherited'",
                    chunk,
                ):
                    inherited_to_reanalyze.append(aid)

        report: dict[str, Any] = {
            "mode": "apply" if apply else "dry_run",
            "drift_clusters": len(drift_rows),
            "invalid_copies": len(invalid_copies),
            "polluted_cluster_members": sum(len(v) for v in by_polluted.values()),
            "detach_total": len(detach_ids),
            "inherited_reanalysis_candidates": len(inherited_to_reanalyze),
            "samples": invalid_copies[:10],
        }

        if not apply:
            return report

        touched_cids = {r[0] for r in drift_rows} | set(KNOWN_POLLUTED_CLUSTERS)
        for item in invalid_copies:
            touched_cids.add(item["cluster_id"])

        for aid in sorted(detach_ids):
            new_cid = sc._cluster_id(aid)
            touched_cids.add(new_cid)
            conn.execute(
                "UPDATE cluster_members SET cluster_id = ?, role = 'canonical', method = 'single', "
                "score = NULL, evidence = '{}', decided_by = 'clean_bad_story_clusters', decided_at = ? "
                "WHERE article_id = ?",
                (new_cid, now_iso, aid),
            )

        all_orphan_cids = {
            r[0]
            for r in conn.execute(
                "SELECT cluster_id FROM story_clusters WHERE cluster_id NOT IN "
                "(SELECT DISTINCT cluster_id FROM cluster_members)"
            ).fetchall()
        }
        sc.refresh_story_cluster_rollups(conn, touched_cids | all_orphan_cids, now_iso)
        conn.execute(
            "DELETE FROM story_clusters WHERE cluster_id NOT IN "
            "(SELECT DISTINCT cluster_id FROM cluster_members)"
        )

        queued = 0
        if enqueue_reanalysis and inherited_to_reanalyze:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS reanalysis_requests ("
                "article_id TEXT PRIMARY KEY, tag TEXT NOT NULL, reason TEXT, "
                "requested_at TEXT NOT NULL, requested_by TEXT)"
            )
            for aid in sorted(set(inherited_to_reanalyze)):
                cur = conn.execute(
                    "INSERT OR REPLACE INTO reanalysis_requests "
                    "(article_id, tag, reason, requested_at, requested_by) VALUES (?, ?, ?, ?, ?)",
                    (
                        aid,
                        "chot1-p1-fixed-cbtt",
                        "Invalidated false inherited copy under P1-fixed legal disclosure guards",
                        now_iso,
                        "clean_bad_story_clusters",
                    ),
                )
                queued += cur.rowcount

        conn.commit()
        report["reanalysis_queued"] = queued
        return report
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    """Parse CLI options and audit or repair story clusters in `monocle.db`.

    Args:
        argv: Optional CLI argument vector.

    Returns:
        Zero exit code on completion.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="Path to monocle.db; defaults to resolve_db_path().")
    parser.add_argument("--apply", action="store_true", help="Apply repairs instead of read-only dry-run.")
    parser.add_argument(
        "--no-reanalysis",
        action="store_true",
        help="Skip queueing invalidated inherited articles into reanalysis_requests.",
    )
    args = parser.parse_args(argv)
    target_db = Path(args.db) if args.db else resolve_db_path()
    if not target_db.is_file():
        print(json.dumps({"error": f"Database not found: {target_db}"}, ensure_ascii=False))
        return 1
    result = audit_and_clean_clusters(
        target_db,
        apply=args.apply,
        enqueue_reanalysis=not args.no_reanalysis,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
