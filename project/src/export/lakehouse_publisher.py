"""Xuất kho dữ liệu Lakehouse Parquet (ZSTD) kèm manifest SHA-256 tương thích DuckDB và ADR-0033."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.agent.article_contract import (
    SENTIMENT_MAP,
    TIME_MAP,
    compute_catalyst_score,
    safe_catalyst_score,
    unwrap_sentiment,
)
from src.analytics.pit_features import (
    _has_table,
    build_pit_feature_rows,
    pit_three_timestamps,
)
from src.analytics.signals import (
    VN_TZ,
    load_hose_holidays,
    normalize_event_kind,
    parse_ts,
    published_precision,
)
from src.core.config import get_data_paths
from src.db.preflight import resolve_db_path

GATE_VERSION = "research-gate/2-adr0024"
MANIFEST_SCHEMA = "news-research-production/1"
OBT_SCHEMA = "obt/2+adr0024"
UNPUBLISHED_WINDOW_HOURS = 48.0
OFFICIAL_TARGET_MARKERS: frozenset[str] = frozenset({
    "fra - data",
    "fra_dataingestion - news-data",
})

_EK_TAG_RE = re.compile(r"(?:^|,)ek:[A-Z_]+")

ARTICLES_SCHEMA = pa.schema([
    pa.field("article_id", pa.string()),
    pa.field("url", pa.string()),
    pa.field("title", pa.string()),
    pa.field("source_domain", pa.string()),
    pa.field("published_at", pa.string()),
    pa.field("updated_at", pa.string()),
    pa.field("dev_id", pa.string()),
    pa.field("batch_id", pa.string()),
    pa.field("summary", pa.string()),
    pa.field("key_points", pa.list_(pa.string())),
    pa.field("implication", pa.string()),
    pa.field("sentiment", pa.string()),
    pa.field("time_sensitivity", pa.string()),
    pa.field("citations", pa.list_(pa.string())),
    pa.field("entities", pa.list_(pa.string())),
    pa.field("symbols", pa.list_(pa.string())),
    pa.field("categories", pa.string()),
    pa.field("intent_llm", pa.string()),
    pa.field("intent_code", pa.string()),
    pa.field("intent_source", pa.string()),
    pa.field("gold_status", pa.string()),
    pa.field("raw_sha256", pa.string()),
    pa.field("first_seen_at", pa.string()),
    pa.field("published_at_precision", pa.string()),
    pa.field("analyzed_at", pa.string()),
    pa.field("story_id", pa.string()),
    pa.field("story_role", pa.string()),
    pa.field("story_n_sources", pa.int32()),
    pa.field("event_kind", pa.string()),
    pa.field("horizon", pa.string()),
    pa.field("catalyst_score", pa.float64()),
    pa.field("quant_facts_json", pa.string()),
    pa.field("ent_sentiments_json", pa.string()),
    pa.field("pit_ingest_at", pa.string()),
    pa.field("pit_available_at", pa.string()),
    pa.field("trade_date", pa.string()),
    pa.field("session_bucket", pa.string()),
])

PIT_FEATURES_SCHEMA = pa.schema([
    pa.field("entity_id", pa.string()),
    pa.field("trade_date", pa.string()),
    pa.field("session_bucket", pa.string()),
    pa.field("n_articles", pa.int32()),
    pa.field("n_stories", pa.int32()),
    pa.field("n_primary", pa.int32()),
    pa.field("n_mentioned", pa.int32()),
    pa.field("n_catalysts", pa.int32()),
    pa.field("net_ent_sent", pa.float64()),
    pa.field("primary_ent_sent", pa.float64()),
    pa.field("story_net_ent_sent", pa.float64()),
    pa.field("story_primary_ent_sent", pa.float64()),
    pa.field("max_catalyst_score", pa.float64()),
    pa.field("mean_catalyst_score", pa.float64()),
    pa.field("story_max_catalyst", pa.float64()),
    pa.field("n_act", pa.int32()),
    pa.field("n_gui", pa.int32()),
    pa.field("n_rec", pa.int32()),
    pa.field("n_missing_analyzed_at", pa.int32()),
    pa.field("quant_facts_count", pa.int32()),
    pa.field("session_buckets", pa.list_(pa.string())),
    pa.field("event_kinds", pa.list_(pa.string())),
    pa.field("latest_avail_at", pa.string()),
    pa.field("cutoff_at", pa.string()),
    pa.field("built_at", pa.string()),
])

SIGNAL_DAILY_SCHEMA = pa.schema([
    pa.field("entity_id", pa.string()),
    pa.field("trade_date", pa.string()),
    pa.field("n_articles", pa.int32()),
    pa.field("n_sources", pa.int32()),
    pa.field("n_stories", pa.int32()),
    pa.field("share", pa.float64()),
    pa.field("ama_z", pa.float64()),
    pa.field("stale_ratio", pa.float64()),
    pa.field("cascade_minutes", pa.float64()),
    pa.field("n_updates", pa.int32()),
    pa.field("net_sent_story", pa.float64()),
    pa.field("net_sent_volume", pa.float64()),
    pa.field("net_sent_norm", pa.float64()),
    pa.field("dispersion", pa.float64()),
    pa.field("sent_shift", pa.float64()),
    pa.field("first_source", pa.string()),
    pa.field("coverage_pct", pa.float64()),
    pa.field("built_at", pa.string()),
])


def is_official_target(path: str | Path) -> bool:
    """Kiểm tra đường dẫn đích có nằm trong kho sản xuất SharePoint chính thức hay không.

    Args:
        path: Đường dẫn thư mục đích cần kiểm tra.

    Returns:
        True nếu đường dẫn chứa dấu hiệu kho chính thức `FRA - Data`.
    """
    resolved = Path(path).resolve()
    for part in resolved.parts:
        low = part.strip().lower()
        if low in OFFICIAL_TARGET_MARKERS or "fra - data" in low:
            return True
    return False


def resolve_publish_target(target: str | Path | None = None) -> Path:
    """Phân giải đường dẫn thư mục gốc Lakehouse đích.

    Thứ tự ưu tiên: tham số `target`, biến môi trường `NEWS_SCAPE_PUBLISH_DIR`,
    và `get_data_paths().root / 'lakehouse'`.

    Args:
        target: Đường dẫn đích chỉ định trực tiếp (tùy chọn).

    Returns:
        Đường dẫn tuyệt đối tới thư mục đích Lakehouse.
    """
    if target is not None and str(target).strip():
        return Path(str(target).strip()).resolve()
    env_dir = (os.environ.get("NEWS_SCAPE_PUBLISH_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).resolve()
    return (get_data_paths().root / "lakehouse").resolve()


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Không tìm thấy cơ sở dữ liệu: {resolved}")
    conn = sqlite3.connect(
        f"file:{resolved.as_posix()}?mode=ro",
        uri=True,
        timeout=30.0,
        check_same_thread=False,
    )
    conn.execute("PRAGMA busy_timeout=30000")
    conn.row_factory = sqlite3.Row
    return conn


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _atomic_replace_bytes(dst: Path, payload: bytes, *, attempts: int = 6) -> None:
    """Ghi tệp nguyên tử qua tệp `.partial`, gọi `fsync` và thử lại khi bị khóa trên Windows."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.parent / f".{dst.name}.partial"
    with open(part, "wb") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    last_err: PermissionError | None = None
    for i in range(attempts):
        try:
            os.replace(part, dst)
            return
        except PermissionError as exc:
            last_err = exc
            if i < attempts - 1:
                time.sleep(0.5 * (2 ** i))
    if part.exists():
        try:
            part.unlink()
        except OSError:
            pass
    assert last_err is not None
    raise last_err


def _atomic_replace_file(src: Path, dst: Path) -> None:
    _atomic_replace_bytes(dst, src.read_bytes())


def _partition_rel_path(dataset: str, day: str) -> str:
    year, month, ymd = day[:4], day[5:7], day.replace("-", "")
    return f"parquet/{dataset}/year={year}/month={month}/part-{ymd}.parquet"


def _vn_day_of(raw_ts: str | None) -> str | None:
    dt = parse_ts((raw_ts or "").strip())
    if dt is None:
        return None
    return dt.date().isoformat()


def _unwrap_summary(ag_doc: dict[str, Any]) -> str:
    raw = ag_doc.get("summary") or ag_doc.get("s")
    if isinstance(raw, dict):
        raw = raw.get("abstractive") or raw.get("text") or ""
    return str(raw or "").strip()


def _unwrap_key_points(ag_doc: dict[str, Any]) -> list[str]:
    raw_sum = ag_doc.get("summary")
    raw = None
    if isinstance(raw_sum, dict) and raw_sum.get("key_points") is not None:
        raw = raw_sum.get("key_points")
    if raw is None:
        raw = ag_doc.get("key_points") or ag_doc.get("k")
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if str(x or "").strip()]


def _unwrap_implication(ag_doc: dict[str, Any]) -> str:
    raw = ag_doc.get("implication") or ag_doc.get("im")
    if isinstance(raw, dict):
        raw = raw.get("text") or ""
    return str(raw or "").strip()


def _unwrap_citations(ag_doc: dict[str, Any]) -> list[str]:
    raw = ag_doc.get("citations") or ag_doc.get("c")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            txt = (
                item.get("text")
                or item.get("quote")
                or item.get("paragraph")
                or item.get("source_span")
                or item.get("claim")
                or ""
            )
            txt = str(txt).strip()
            if txt:
                out.append(txt)
        elif isinstance(item, str):
            txt = item.strip()
            if txt:
                out.append(txt)
    return out


def _normalize_sentiment(ag_doc: dict[str, Any]) -> str:
    raw = unwrap_sentiment(ag_doc.get("sentiment")) or unwrap_sentiment(ag_doc.get("sn"))
    s = raw.lower()
    if s in SENTIMENT_MAP:
        return SENTIMENT_MAP[s]
    if s in ("positive", "negative", "neutral"):
        return s
    return "neutral"


def _normalize_time_sensitivity(ag_doc: dict[str, Any]) -> str:
    raw = ag_doc.get("time_sensitivity") or ag_doc.get("ts")
    s = str(raw or "").strip().lower()
    if s in TIME_MAP:
        return TIME_MAP[s]
    if s in ("urgent", "today", "this_week", "this_month", "archive"):
        return s
    return "this_week"


def _normalize_article_row(
    row: sqlite3.Row,
    holidays: set[date],
) -> tuple[str, dict[str, Any]] | None:
    """Chuẩn hóa một dòng bài viết sang bản ghi `obt/2+adr0024`, trả None nếu không đạt cổng."""
    try:
        ag_doc = json.loads(row["agent_json"] or "{}") or {}
    except (ValueError, TypeError):
        return None
    if not isinstance(ag_doc, dict):
        return None

    summary = _unwrap_summary(ag_doc)
    key_points = _unwrap_key_points(ag_doc)
    implication = _unwrap_implication(ag_doc)
    citations = _unwrap_citations(ag_doc)
    if not (summary and key_points and implication and citations):
        return None

    pub_raw = (row["published_at"] or "").strip()
    fetch_raw = (row["fetched_at"] or "").strip()
    pub_eff = pub_raw or fetch_raw
    day = _vn_day_of(pub_eff)
    if not day:
        return None

    try:
        l1_doc = json.loads(row["l1_json"] or "{}") or {}
    except (ValueError, TypeError):
        l1_doc = {}
    if not isinstance(l1_doc, dict):
        l1_doc = {}

    meta_labels = (l1_doc.get("processing_metadata") or {}).get("intent_source") or {}
    if not isinstance(meta_labels, dict):
        meta_labels = {}

    ent_tags: list[str] = []
    prov_counts: dict[str, int] = {}
    llm_eids: set[str] = set()
    code_eids: set[str] = set()
    ent_sentiments: dict[str, str] = {}
    has_primary = False

    for ent in l1_doc.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        if not ent.get("in_list", True):
            continue
        eid = str(ent.get("entity_id") or "").strip()
        if not eid:
            continue
        etype = str(ent.get("type") or eid.split(":", 1)[0] or "UNKNOWN").strip()
        role = str(ent.get("role") or "primary").strip().lower()
        if role not in ("primary", "mentioned"):
            role = "primary"
        prov = str(ent.get("provenance") or meta_labels.get(eid) or "BOTH").strip().upper()
        ent_tags.append(f"{eid} [{etype}|{role}|{prov}]")
        prov_counts[prov] = prov_counts.get(prov, 0) + 1
        if prov in ("BOTH", "LLM_ONLY"):
            llm_eids.add(eid)
        if prov in ("BOTH", "CODE_ONLY"):
            code_eids.add(eid)
        if role == "primary" and prov != "CODE_ONLY":
            has_primary = True
        es = ent.get("ent_sentiment")
        if isinstance(es, str) and es.strip():
            ent_sentiments[eid] = es.strip().lower()

    intent_source = (
        "; ".join(f"{k}:{v}" for k, v in sorted(prov_counts.items()))
        if prov_counts
        else str(row["l1_source"] or "agent")
    )
    symbols = [s.strip().upper() for s in str(row["symbols"] or "").split(",") if s.strip()]

    raw_ek = ag_doc.get("event_kind") or ag_doc.get("ek")
    event_kind = normalize_event_kind(raw_ek)
    cats = str(row["categories"] or "").strip()
    if event_kind and not _EK_TAG_RE.search(cats):
        cats = f"{cats},ek:{event_kind}" if cats else f"ek:{event_kind}"

    hz_raw = str(ag_doc.get("horizon") or ag_doc.get("hz") or "").strip().lower()
    horizon = hz_raw if hz_raw in ("act", "gui", "rec") else None

    qf = ag_doc.get("quant_facts") or ag_doc.get("qf")
    qf_list = qf if isinstance(qf, list) else []

    ts_norm = _normalize_time_sensitivity(ag_doc)
    cat_score = safe_catalyst_score(ag_doc.get("catalyst_score"))
    if cat_score is None:
        n_src = int(row["story_n_sources"] or 1)
        cat_score = float(
            compute_catalyst_score(
                {"ek": event_kind, "qf": qf_list, "ts": ts_norm},
                n_sources=n_src,
                has_primary_entity=has_primary,
            )
        )

    ag_ts_raw = row["agent_created_at"]
    l1_ts_raw = row["l1_created_at"]
    ag_dt = parse_ts(ag_ts_raw)
    l1_dt = parse_ts(l1_ts_raw)
    if ag_dt is not None and l1_dt is not None:
        anal_at = ag_ts_raw if ag_dt >= l1_dt else l1_ts_raw
    else:
        anal_at = ag_ts_raw or l1_ts_raw
    pit = pit_three_timestamps(pub_eff, fetch_raw, anal_at, holidays=holidays)

    record = {
        "article_id": row["article_id"],
        "url": row["url"] or "",
        "title": row["title"] or "",
        "source_domain": row["source_domain"] or "",
        "published_at": pub_eff,
        "updated_at": row["agent_created_at"] or fetch_raw,
        "dev_id": row["agent_provider"] or "news_scape",
        "batch_id": f"b_{day.replace('-', '')}",
        "summary": summary,
        "key_points": key_points,
        "implication": implication,
        "sentiment": _normalize_sentiment(ag_doc),
        "time_sensitivity": ts_norm,
        "citations": citations,
        "entities": ent_tags,
        "symbols": symbols,
        "categories": cats,
        "intent_llm": "; ".join(sorted(llm_eids)),
        "intent_code": "; ".join(sorted(code_eids)),
        "intent_source": intent_source,
        "gold_status": "GOLD",
        "raw_sha256": row["raw_sha256"] or "",
        "first_seen_at": fetch_raw,
        "published_at_precision": published_precision(pub_raw),
        "analyzed_at": anal_at,
        "story_id": row["story_id"],
        "story_role": row["story_role"],
        "story_n_sources": int(row["story_n_sources"]) if row["story_n_sources"] is not None else None,
        "event_kind": event_kind,
        "horizon": horizon,
        "catalyst_score": cat_score,
        "quant_facts_json": json.dumps(qf_list, ensure_ascii=False),
        "ent_sentiments_json": json.dumps(ent_sentiments, ensure_ascii=False),
        "pit_ingest_at": pit["pit_ingest_at"],
        "pit_available_at": pit["pit_available_at"],
        "trade_date": pit["trade_date"],
        "session_bucket": pit["session_bucket"],
    }
    return day, record


def _latest_article_day(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT MAX(published_at) FROM articles").fetchone()
    day = _vn_day_of(row[0] if row else None)
    return day or datetime.now(VN_TZ).date().isoformat()


def _article_day_fingerprints(
    conn: sqlite3.Connection,
    sql_since: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Tính dấu vân tay theo ngày VN cho tập bài viết hợp lệ trong `monocle.db`."""
    has_cm = _has_table(conn, "cluster_members")
    has_sc = _has_table(conn, "story_clusters")
    cm_expr = (
        "COALESCE(sc.built_at, ''), COALESCE(sc.n_sources, 0)"
        if (has_cm and has_sc)
        else "'', 0"
    )
    cm_join = (
        "LEFT JOIN cluster_members cm ON cm.article_id = a.url_title_hash "
        "LEFT JOIN story_clusters sc ON sc.cluster_id = cm.cluster_id"
        if (has_cm and has_sc)
        else ""
    )
    if sql_since is not None:
        sql = f"""
            WITH cand AS (
                SELECT url_title_hash AS article_id FROM articles WHERE published_at >= ?
                UNION
                SELECT url_title_hash AS article_id FROM articles
                WHERE published_at IS NULL OR published_at = ''
            )
            SELECT
                COALESCE(NULLIF(a.published_at, ''), a.fetched_at) AS ts_eff,
                m.id AS ag_id,
                l1.id AS l1_id,
                {cm_expr}
            FROM cand c
            JOIN articles a ON a.url_title_hash = c.article_id
            JOIN l1_outputs l1
              ON l1.article_id = a.url_title_hash
             AND l1.dod_pass = 1
             AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
            JOIN (
                SELECT article_id, MAX(id) AS id
                FROM agent_outputs
                WHERE dod_pass = 1 AND article_id IN (SELECT article_id FROM cand)
                GROUP BY article_id
            ) m ON m.article_id = a.url_title_hash
            {cm_join}
        """
        cursor = conn.execute(sql, (sql_since,))
    else:
        sql = f"""
            SELECT
                COALESCE(NULLIF(a.published_at, ''), a.fetched_at) AS ts_eff,
                m.id AS ag_id,
                l1.id AS l1_id,
                {cm_expr}
            FROM articles a
            JOIN l1_outputs l1
              ON l1.article_id = a.url_title_hash
             AND l1.dod_pass = 1
             AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
            JOIN (
                SELECT article_id, MAX(id) AS id
                FROM agent_outputs
                WHERE dod_pass = 1
                GROUP BY article_id
            ) m ON m.article_id = a.url_title_hash
            {cm_join}
        """
        cursor = conn.execute(sql)

    agg: dict[str, dict[str, Any]] = {}
    for ts_eff, ag_id, l1_id, sc_built, sc_src in cursor:
        day = _vn_day_of(ts_eff)
        if not day:
            continue
        cur = agg.get(day)
        if cur is None:
            agg[day] = {
                "n_rows": 1,
                "max_ag_id": int(ag_id),
                "max_l1_id": int(l1_id),
                "max_cluster_built": str(sc_built or ""),
                "sum_story_sources": int(sc_src or 0),
            }
        else:
            cur["n_rows"] += 1
            if int(ag_id) > cur["max_ag_id"]:
                cur["max_ag_id"] = int(ag_id)
            if int(l1_id) > cur["max_l1_id"]:
                cur["max_l1_id"] = int(l1_id)
            if str(sc_built or "") > cur["max_cluster_built"]:
                cur["max_cluster_built"] = str(sc_built or "")
            cur["sum_story_sources"] += int(sc_src or 0)

    out: dict[str, dict[str, Any]] = {}
    for day, d in sorted(agg.items()):
        fp = (
            f"{d['n_rows']}:{d['max_ag_id']}:{d['max_l1_id']}:"
            f"{d['max_cluster_built']}:{d['sum_story_sources']}"
        )
        out[day] = {"fp": fp, "n_rows": d["n_rows"]}
    return out


def _query_articles_for_day(conn: sqlite3.Connection, day: str) -> list[sqlite3.Row]:
    d_obj = date.fromisoformat(day)
    lo = (d_obj - timedelta(days=1)).isoformat()
    hi = (d_obj + timedelta(days=2)).isoformat()
    has_cm = _has_table(conn, "cluster_members")
    has_sc = _has_table(conn, "story_clusters")
    cm_cols = (
        "cm.cluster_id AS story_id, cm.role AS story_role, sc.n_sources AS story_n_sources"
        if (has_cm and has_sc)
        else "NULL AS story_id, NULL AS story_role, NULL AS story_n_sources"
    )
    cm_join = (
        "LEFT JOIN cluster_members cm ON cm.article_id = a.url_title_hash "
        "LEFT JOIN story_clusters sc ON sc.cluster_id = cm.cluster_id"
        if (has_cm and has_sc)
        else ""
    )
    sql = f"""
        WITH cand AS (
            SELECT url_title_hash AS article_id FROM articles
            WHERE published_at >= ? AND published_at < ?
            UNION
            SELECT url_title_hash AS article_id FROM articles
            WHERE (published_at IS NULL OR published_at = '')
              AND fetched_at >= ? AND fetched_at < ?
        )
        SELECT
            a.url_title_hash AS article_id,
            a.url,
            a.title,
            a.source_domain,
            a.published_at,
            a.fetched_at,
            a.symbols,
            a.categories,
            ag.id AS ag_id,
            ag.raw_sha256,
            ag.output_json AS agent_json,
            ag.agent_provider,
            ag.model_used,
            ag.created_at AS agent_created_at,
            l1.id AS l1_id,
            l1.output_json AS l1_json,
            l1.l1_source,
            l1.created_at AS l1_created_at,
            {cm_cols}
        FROM cand c
        JOIN articles a ON a.url_title_hash = c.article_id
        JOIN l1_outputs l1
          ON l1.article_id = a.url_title_hash
         AND l1.dod_pass = 1
         AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
        JOIN (
            SELECT o.article_id, o.id, o.raw_sha256, o.output_json, o.agent_provider, o.model_used, o.created_at
            FROM agent_outputs o
            JOIN (
                SELECT article_id, MAX(id) AS id
                FROM agent_outputs
                WHERE dod_pass = 1 AND article_id IN (SELECT article_id FROM cand)
                GROUP BY article_id
            ) latest ON latest.id = o.id
        ) ag ON ag.article_id = a.url_title_hash
        {cm_join}
        ORDER BY COALESCE(NULLIF(a.published_at, ''), a.fetched_at) DESC, a.url_title_hash ASC
    """
    return conn.execute(sql, (lo, hi, lo, hi)).fetchall()


def _validate_parquet_with_duckdb(duck_con: duckdb.DuckDBPyConnection, pq_path: Path, expected_rows: int) -> None:
    cnt_row = duck_con.execute(
        "SELECT COUNT(*) FROM read_parquet(?)",
        [str(pq_path)],
    ).fetchone()
    actual = int(cnt_row[0]) if cnt_row else -1
    if actual != expected_rows:
        raise RuntimeError(
            f"DuckDB xác thực thất bại cho {pq_path}: kỳ vọng {expected_rows}, thực tế {actual}"
        )


def _write_staged_parquet(
    duck_con: duckdb.DuckDBPyConnection,
    rows: list[dict[str, Any]],
    schema: pa.Schema,
    stage_path: Path,
) -> tuple[bytes, str]:
    table = pa.Table.from_pylist(rows, schema=schema)
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, stage_path, compression="ZSTD")
    _validate_parquet_with_duckdb(duck_con, stage_path, len(rows))
    data = stage_path.read_bytes()
    return data, _sha256_bytes(data)


def _publish_bytes_if_changed(dst: Path, payload: bytes, sha_hex: str) -> bool:
    if dst.is_file() and _sha256_file(dst) == sha_hex:
        return False
    _atomic_replace_bytes(dst, payload)
    return True


def _load_state(state_file: Path, target_key: str) -> dict[str, dict[str, dict[str, Any]]]:
    if not state_file.is_file():
        return {"articles": {}, "pit_features": {}, "signal_daily": {}}
    try:
        doc = json.loads(state_file.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {"articles": {}, "pit_features": {}, "signal_daily": {}}
    targets = doc.get("targets") or {}
    entry = targets.get(target_key) or {}
    return {
        "articles": dict(entry.get("articles") or {}),
        "pit_features": dict(entry.get("pit_features") or {}),
        "signal_daily": dict(entry.get("signal_daily") or {}),
    }


def _save_state(state_file: Path, target_key: str, state: dict[str, dict[str, dict[str, Any]]]) -> None:
    doc: dict[str, Any] = {"schema": "lakehouse-state/1", "targets": {}}
    if state_file.is_file():
        try:
            loaded = json.loads(state_file.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict) and isinstance(loaded.get("targets"), dict):
                doc["targets"] = dict(loaded["targets"])
        except (OSError, ValueError):
            pass
    doc["targets"][target_key] = state
    payload = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_replace_bytes(state_file, payload)


def _table_day_fingerprints(
    conn: sqlite3.Connection,
    table: str,
    since_day: str | None = None,
) -> dict[str, dict[str, Any]]:
    if not _has_table(conn, table):
        return {}
    where = "WHERE trade_date >= ?" if since_day else ""
    params = (since_day,) if since_day else ()
    sql = (
        f"SELECT trade_date AS day, COUNT(*) AS n_rows, COALESCE(MAX(built_at), '') AS max_built "
        f"FROM {table} {where} GROUP BY trade_date ORDER BY trade_date"
    )
    out: dict[str, dict[str, Any]] = {}
    for day, n_rows, max_built in conn.execute(sql, params):
        if day:
            out[str(day)] = {"fp": f"{int(n_rows)}:{max_built}", "n_rows": int(n_rows)}
    return out


def _compute_freshness(
    conn: sqlite3.Connection,
    target_dir: Path,
    art_state: dict[str, dict[str, Any]],
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, Any]:
    now_vn = datetime.now(VN_TZ)
    win_cutoff = (now_vn - timedelta(hours=UNPUBLISHED_WINDOW_HOURS)).isoformat(timespec="seconds")

    newest_pub = newest_seen = newest_anal = None
    date_only_share = 0.0
    total_exported = 0

    pq_paths = [
        str(target_dir / meta["path"])
        for meta in art_state.values()
        if (target_dir / meta["path"]).is_file()
    ]
    if pq_paths:
        row = duck_con.execute(
            """
            SELECT
                MAX(published_at),
                MAX(first_seen_at),
                MAX(analyzed_at),
                COUNT(*),
                COUNT(*) FILTER (WHERE published_at_precision IN ('date', 'missing'))
            FROM read_parquet(?, union_by_name = true)
            """,
            [pq_paths],
        ).fetchone()
        if row:
            newest_pub, newest_seen, newest_anal = row[0], row[1], row[2]
            total_exported = int(row[3] or 0)
            n_date_only = int(row[4] or 0)
            date_only_share = round(n_date_only / total_exported, 4) if total_exported else 0.0

    unpub_row = conn.execute(
        """
        SELECT COUNT(*)
        FROM articles a
        WHERE a.rowid > COALESCE((SELECT MAX(rowid) FROM articles), 0) - 20000
          AND a.fetched_at >= ?
          AND NOT (
              EXISTS (
                  SELECT 1 FROM l1_outputs l1
                  WHERE l1.article_id = a.url_title_hash
                    AND l1.dod_pass = 1
                    AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
              )
              AND EXISTS (
                  SELECT 1 FROM agent_outputs ag
                  WHERE ag.article_id = a.url_title_hash
                    AND ag.dod_pass = 1
              )
          )
        """,
        (win_cutoff,),
    ).fetchone()
    unpublished = int(unpub_row[0]) if unpub_row else 0

    return {
        "newest_published_at": newest_pub,
        "newest_first_seen_at": newest_seen,
        "newest_analyzed_at": newest_anal,
        "date_only_share": date_only_share,
        "unpublished_captured": unpublished,
        "unpublished_window_hours": UNPUBLISHED_WINDOW_HOURS,
    }


def _publish_dataset_partitions(
    *,
    dataset: str,
    schema: pa.Schema,
    live_fps: dict[str, dict[str, Any]],
    ds_state: dict[str, dict[str, Any]],
    eval_days: set[str],
    row_loader: Any,
    target_dir: Path,
    stage_dir: Path,
    duck_con: duckdb.DuckDBPyConnection,
    rebuild: bool,
    dry_run: bool,
) -> dict[str, Any]:
    written: list[str] = []
    unchanged: list[str] = []
    removed: list[str] = []
    skipped_invalid = 0

    for old_day in sorted(list(ds_state.keys())):
        if old_day in eval_days and old_day not in live_fps:
            old_path = target_dir / ds_state[old_day]["path"]
            if not dry_run and old_path.is_file():
                old_path.unlink()
            ds_state.pop(old_day, None)
            removed.append(old_day)

    for day in sorted(live_fps.keys()):
        live_fp = live_fps[day]["fp"]
        rel_path = _partition_rel_path(dataset, day)
        dst_file = target_dir / rel_path
        prev = ds_state.get(day)
        is_dirty = (
            rebuild
            or prev is None
            or prev.get("fp") != live_fp
            or not dst_file.is_file()
            or dst_file.stat().st_size != int(prev.get("size_bytes") or -1)
        )
        if not is_dirty:
            unchanged.append(day)
            continue

        rows, n_skip = row_loader(day)
        skipped_invalid += n_skip
        if not rows:
            if not dry_run and dst_file.is_file():
                dst_file.unlink()
            ds_state.pop(day, None)
            if prev is not None:
                removed.append(day)
            continue

        if dry_run:
            written.append(day)
            continue

        stage_file = stage_dir / rel_path
        payload, sha_hex = _write_staged_parquet(duck_con, rows, schema, stage_file)
        _publish_bytes_if_changed(dst_file, payload, sha_hex)
        ds_state[day] = {
            "fp": live_fp,
            "path": rel_path,
            "rows": len(rows),
            "size_bytes": len(payload),
            "sha256": sha_hex,
        }
        written.append(day)

    return {
        "written": written,
        "unchanged": unchanged,
        "removed": removed,
        "skipped_invalid": skipped_invalid,
    }


def _dataset_manifest_block(ds_state: dict[str, dict[str, Any]]) -> dict[str, Any]:
    files = [
        {
            "path": meta["path"],
            "day": day,
            "rows": int(meta["rows"]),
            "size_bytes": int(meta["size_bytes"]),
            "sha256": meta["sha256"],
        }
        for day, meta in sorted(ds_state.items())
    ]
    days_sorted = [f["day"] for f in files]
    return {
        "total_rows": sum(f["rows"] for f in files),
        "total_partitions": len(files),
        "date_from": days_sorted[0] if days_sorted else None,
        "date_to": days_sorted[-1] if days_sorted else None,
        "files": files,
    }


def publish_lakehouse(
    *,
    db_path: str | Path | None = None,
    target: str | Path | None = None,
    rebuild: bool = False,
    dry_run: bool = False,
    days: int | None = None,
    skip_pit: bool = False,
    skip_signals: bool = False,
    allow_official: bool = False,
    trigger: str = "manual",
) -> dict[str, Any]:
    """Xuất gia tăng các phân vùng Parquet ZSTD và manifest Lakehouse từ `monocle.db` ở chế độ chỉ đọc.

    Args:
        db_path: Đường dẫn `monocle.db`; mặc định lấy qua `resolve_db_path()`.
        target: Thư mục đích Lakehouse; mặc định qua `resolve_publish_target()`.
        rebuild: Khi True, dựng lại toàn bộ phân vùng thay vì chỉ ngày thay đổi.
        dry_run: Khi True, chỉ tính kế hoạch và thống kê mà không ghi đĩa.
        days: Giới hạn số ngày gần nhất cần xuất (None để xuất toàn bộ lịch sử).
        skip_pit: Bỏ qua xuất bảng `pit_features` khi True.
        skip_signals: Bỏ qua xuất bảng `signal_daily` khi True.
        allow_official: Bắt buộc đặt True nếu ghi vào đường dẫn chính thức `FRA - Data`.
        trigger: Nhãn nguồn kích hoạt ghi vào manifest.

    Returns:
        Từ điển báo cáo kết quả xuất, danh sách ngày cập nhật/bỏ qua và đường dẫn manifest.

    Raises:
        PermissionError: Khi đích thuộc vùng chính thức `FRA - Data` mà `allow_official=False`.
        ValueError: Khi đích trùng với thư mục chứa tệp SQLite nguồn.
        FileNotFoundError: Khi không tìm thấy cơ sở dữ liệu nguồn.
    """
    src_db = Path(db_path).resolve() if db_path is not None else resolve_db_path()
    target_dir = resolve_publish_target(target)

    if is_official_target(target_dir) and not allow_official:
        raise PermissionError(
            f"Từ chối ghi vào kho chính thức '{target_dir}' khi chưa bật allow_official=True."
        )
    if target_dir == src_db.parent:
        raise ValueError(
            f"Thư mục Lakehouse '{target_dir}' không được trùng với thư mục chứa monocle.db."
        )

    data_paths = get_data_paths()
    state_file = data_paths.staging / "lakehouse_state.json"
    target_key = str(target_dir).lower()
    state = _load_state(state_file, target_key)
    if rebuild and not dry_run:
        state = {"articles": {}, "pit_features": {}, "signal_daily": {}}

    holidays = load_hose_holidays()
    run_id = uuid.uuid4().hex[:12]
    stage_dir = data_paths.staging / "lakehouse_build" / run_id

    conn = _connect_ro(src_db)
    duck_con = duckdb.connect(database=":memory:")
    try:
        since_day: str | None = None
        if days is not None and days > 0:
            anchor_day = _latest_article_day(conn)
            since_day = (date.fromisoformat(anchor_day) - timedelta(days=days - 1)).isoformat()
            sql_since = (date.fromisoformat(since_day) - timedelta(days=2)).isoformat()
            all_art_fps = _article_day_fingerprints(conn, sql_since=sql_since)
            art_fps = {d: v for d, v in all_art_fps.items() if d >= since_day}
            art_eval_days = {d for d in state["articles"] if d >= since_day} | set(art_fps.keys())
        else:
            all_art_fps = _article_day_fingerprints(conn)
            art_fps = all_art_fps
            art_eval_days = set(state["articles"].keys()) | set(art_fps.keys())

        def _load_articles_day(day: str) -> tuple[list[dict[str, Any]], int]:
            rows_raw = _query_articles_for_day(conn, day)
            out_rows: list[dict[str, Any]] = []
            n_skip = 0
            for r in rows_raw:
                norm = _normalize_article_row(r, holidays)
                if norm is None:
                    n_skip += 1
                    continue
                art_day, rec = norm
                if art_day == day:
                    out_rows.append(rec)
            return out_rows, n_skip

        art_res = _publish_dataset_partitions(
            dataset="articles",
            schema=ARTICLES_SCHEMA,
            live_fps=art_fps,
            ds_state=state["articles"],
            eval_days=art_eval_days,
            row_loader=_load_articles_day,
            target_dir=target_dir,
            stage_dir=stage_dir,
            duck_con=duck_con,
            rebuild=rebuild,
            dry_run=dry_run,
        )

        # Xuất pit_features (ưu tiên đọc từ bảng SQLite nếu có; fallback tính read-only nếu bảng chưa tạo).
        pit_res: dict[str, Any] = {"written": [], "unchanged": [], "removed": [], "skipped_invalid": 0}
        if not skip_pit:
            built_now = datetime.now(VN_TZ).isoformat(timespec="seconds")
            has_pit_table = _has_table(conn, "pit_features")
            pit_fps = _table_day_fingerprints(conn, "pit_features", since_day) if has_pit_table else {}

            if has_pit_table and pit_fps:
                pit_eval_days = (
                    ({d for d in state["pit_features"] if d >= since_day} | set(pit_fps.keys()))
                    if since_day
                    else (set(state["pit_features"].keys()) | set(pit_fps.keys()))
                )

                def _load_pit_from_db(day: str) -> tuple[list[dict[str, Any]], int]:
                    db_rows = conn.execute(
                        "SELECT * FROM pit_features WHERE trade_date = ? ORDER BY entity_id, session_bucket",
                        (day,),
                    ).fetchall()
                    out_rows: list[dict[str, Any]] = []
                    for r in db_rows:
                        rk = r.keys()
                        sb = json.loads(r["session_buckets_json"] or "[]") if "session_buckets_json" in rk else []
                        ek = json.loads(r["event_kinds_json"] or "[]") if "event_kinds_json" in rk else []
                        out_rows.append({
                            "entity_id": r["entity_id"],
                            "trade_date": r["trade_date"],
                            "session_bucket": r["session_bucket"] if "session_bucket" in rk else "ALL",
                            "n_articles": int(r["n_articles"] or 0),
                            "n_stories": int(r["n_stories"] or 0) if "n_stories" in rk else int(r["n_articles"] or 0),
                            "n_primary": int(r["n_primary"] or 0),
                            "n_mentioned": int(r["n_mentioned"] or 0),
                            "n_catalysts": int(r["n_catalysts"] or 0),
                            "net_ent_sent": r["net_ent_sent"],
                            "primary_ent_sent": r["primary_ent_sent"],
                            "story_net_ent_sent": r["story_net_ent_sent"] if "story_net_ent_sent" in rk else r["net_ent_sent"],
                            "story_primary_ent_sent": r["story_primary_ent_sent"] if "story_primary_ent_sent" in rk else r["primary_ent_sent"],
                            "max_catalyst_score": float(r["max_catalyst_score"] or 0.0),
                            "mean_catalyst_score": float(r["mean_catalyst_score"] or 0.0),
                            "story_max_catalyst": float(r["story_max_catalyst"] or 0.0) if "story_max_catalyst" in rk else float(r["max_catalyst_score"] or 0.0),
                            "n_act": int(r["n_act"] or 0) if "n_act" in rk else 0,
                            "n_gui": int(r["n_gui"] or 0) if "n_gui" in rk else 0,
                            "n_rec": int(r["n_rec"] or 0) if "n_rec" in rk else 0,
                            "n_missing_analyzed_at": int(r["n_missing_analyzed_at"] or 0) if "n_missing_analyzed_at" in rk else 0,
                            "quant_facts_count": int(r["quant_facts_count"] or 0),
                            "session_buckets": sb if isinstance(sb, list) else [],
                            "event_kinds": ek if isinstance(ek, list) else [],
                            "latest_avail_at": r["latest_avail_at"] if "latest_avail_at" in rk else None,
                            "cutoff_at": r["cutoff_at"] if "cutoff_at" in rk else None,
                            "built_at": r["built_at"] if "built_at" in rk else built_now,
                        })
                    return out_rows, 0

                pit_res = _publish_dataset_partitions(
                    dataset="pit_features",
                    schema=PIT_FEATURES_SCHEMA,
                    live_fps=pit_fps,
                    ds_state=state["pit_features"],
                    eval_days=pit_eval_days,
                    row_loader=_load_pit_from_db,
                    target_dir=target_dir,
                    stage_dir=stage_dir,
                    duck_con=duck_con,
                    rebuild=rebuild,
                    dry_run=dry_run,
                )
            else:
                # Fallback read-only khi monocle.db chưa có bảng pit_features.
                anchor_d = (
                    date.fromisoformat(max(art_fps.keys()))
                    if art_fps
                    else datetime.now(VN_TZ).date()
                )
                cutoff_dt = datetime(anchor_d.year, anchor_d.month, anchor_d.day, 23, 59, 59, tzinfo=VN_TZ)
                computed_pit = build_pit_feature_rows(
                    conn,
                    cutoff=cutoff_dt,
                    days=days or 3650,
                    exclude_pr_csr=True,
                    include_sessions=True,
                )
                by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for row in computed_pit:
                    if since_day and row["trade_date"] < since_day:
                        continue
                    by_day[row["trade_date"]].append({
                        "entity_id": row["entity_id"],
                        "trade_date": row["trade_date"],
                        "session_bucket": row.get("session_bucket") or "ALL",
                        "n_articles": int(row["n_articles"]),
                        "n_stories": int(row["n_stories"]),
                        "n_primary": int(row["n_primary"]),
                        "n_mentioned": int(row["n_mentioned"]),
                        "n_catalysts": int(row["n_catalysts"]),
                        "net_ent_sent": row["net_ent_sent"],
                        "primary_ent_sent": row["primary_ent_sent"],
                        "story_net_ent_sent": row["story_net_ent_sent"],
                        "story_primary_ent_sent": row["story_primary_ent_sent"],
                        "max_catalyst_score": float(row["max_catalyst_score"]),
                        "mean_catalyst_score": float(row["mean_catalyst_score"]),
                        "story_max_catalyst": float(row["story_max_catalyst"]),
                        "n_act": int(row["n_act"]),
                        "n_gui": int(row["n_gui"]),
                        "n_rec": int(row["n_rec"]),
                        "n_missing_analyzed_at": int(row["n_missing_analyzed_at"]),
                        "quant_facts_count": int(row["quant_facts_count"]),
                        "session_buckets": list(row["session_buckets"]),
                        "event_kinds": list(row["event_kinds"]),
                        "latest_avail_at": row["latest_avail_at"],
                        "cutoff_at": row["cutoff_at"],
                        "built_at": built_now,
                    })
                ro_fps = {
                    d: {"fp": f"{len(rlist)}:{max((x.get('latest_avail_at') or '') for x in rlist)}", "n_rows": len(rlist)}
                    for d, rlist in by_day.items()
                }
                pit_eval_days = (
                    ({d for d in state["pit_features"] if d >= since_day} | set(ro_fps.keys()))
                    if since_day
                    else (set(state["pit_features"].keys()) | set(ro_fps.keys()))
                )
                pit_res = _publish_dataset_partitions(
                    dataset="pit_features",
                    schema=PIT_FEATURES_SCHEMA,
                    live_fps=ro_fps,
                    ds_state=state["pit_features"],
                    eval_days=pit_eval_days,
                    row_loader=lambda d: (by_day.get(d, []), 0),
                    target_dir=target_dir,
                    stage_dir=stage_dir,
                    duck_con=duck_con,
                    rebuild=rebuild,
                    dry_run=dry_run,
                )

        # Xuất signal_daily từ bảng SQLite nếu tồn tại.
        sig_res: dict[str, Any] = {"written": [], "unchanged": [], "removed": [], "skipped_invalid": 0}
        if not skip_signals and _has_table(conn, "signal_daily"):
            sig_fps = _table_day_fingerprints(conn, "signal_daily", since_day)
            sig_eval_days = (
                ({d for d in state["signal_daily"] if d >= since_day} | set(sig_fps.keys()))
                if since_day
                else (set(state["signal_daily"].keys()) | set(sig_fps.keys()))
            )

            def _load_signals_day(day: str) -> tuple[list[dict[str, Any]], int]:
                rows_s = conn.execute(
                    """
                    SELECT entity_id, trade_date, n_articles, n_sources, n_stories, share, ama_z,
                           stale_ratio, cascade_minutes, n_updates, net_sent_story, net_sent_volume,
                           net_sent_norm, dispersion, sent_shift, first_source, coverage_pct, built_at
                    FROM signal_daily
                    WHERE trade_date = ?
                    ORDER BY entity_id
                    """,
                    (day,),
                ).fetchall()
                return [dict(r) for r in rows_s], 0

            sig_res = _publish_dataset_partitions(
                dataset="signal_daily",
                schema=SIGNAL_DAILY_SCHEMA,
                live_fps=sig_fps,
                ds_state=state["signal_daily"],
                eval_days=sig_eval_days,
                row_loader=_load_signals_day,
                target_dir=target_dir,
                stage_dir=stage_dir,
                duck_con=duck_con,
                rebuild=rebuild,
                dry_run=dry_run,
            )

        if dry_run:
            return {
                "status": "dry_run",
                "db": str(src_db),
                "target": str(target_dir),
                "articles": art_res,
                "pit_features": pit_res,
                "signal_daily": sig_res,
            }

        # Đồng bộ _catalog/entities.json trước khi ghi manifest.
        catalog_meta: dict[str, Any] | None = None
        ent_src = data_paths.entities_json
        if ent_src.is_file():
            ent_bytes = ent_src.read_bytes()
            ent_sha = _sha256_bytes(ent_bytes)
            ent_dst = target_dir / "_catalog" / "entities.json"
            _publish_bytes_if_changed(ent_dst, ent_bytes, ent_sha)
            mtime_iso = datetime.fromtimestamp(ent_src.stat().st_mtime, tz=VN_TZ).isoformat()
            catalog_meta = {
                "path": "_catalog/entities.json",
                "size_bytes": len(ent_bytes),
                "sha256": ent_sha,
                "source_modified_at": mtime_iso,
            }

        art_files = [
            {
                "path": meta["path"],
                "day": day,
                "rows": int(meta["rows"]),
                "size_bytes": int(meta["size_bytes"]),
                "sha256": meta["sha256"],
            }
            for day, meta in sorted(state["articles"].items())
        ]
        days_sorted = [f["day"] for f in art_files]
        freshness = _compute_freshness(conn, target_dir, state["articles"], duck_con)
        now_iso = datetime.now(VN_TZ).isoformat(timespec="seconds")

        manifest = {
            "schema": MANIFEST_SCHEMA,
            "updated_at": now_iso,
            "trigger": trigger,
            "gate_version": GATE_VERSION,
            "total_unique_articles": sum(f["rows"] for f in art_files),
            "total_partitions": len(art_files),
            "date_from": days_sorted[0] if days_sorted else None,
            "date_to": days_sorted[-1] if days_sorted else None,
            "obt_schema": OBT_SCHEMA,
            "columns": list(ARTICLES_SCHEMA.names),
            "freshness": freshness,
            "catalog": catalog_meta,
            "files": art_files,
            "datasets": {
                "pit_features": _dataset_manifest_block(state["pit_features"]),
                "signal_daily": _dataset_manifest_block(state["signal_daily"]),
            },
        }
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        today_day = datetime.now(VN_TZ).date().isoformat()
        _atomic_replace_bytes(target_dir / "_manifest" / f"{today_day}.json", manifest_bytes)
        _atomic_replace_bytes(target_dir / "_manifest" / "latest.json", manifest_bytes)
        _save_state(state_file, target_key, state)

        any_written = bool(art_res["written"] or pit_res["written"] or sig_res["written"])
        any_removed = bool(art_res["removed"] or pit_res["removed"] or sig_res["removed"])
        status = "updated" if (any_written or any_removed) else "unchanged"
        return {
            "status": status,
            "db": str(src_db),
            "target": str(target_dir),
            "manifest_path": str(target_dir / "_manifest" / "latest.json"),
            "total_unique_articles": manifest["total_unique_articles"],
            "total_partitions": manifest["total_partitions"],
            "date_from": manifest["date_from"],
            "date_to": manifest["date_to"],
            "articles": art_res,
            "pit_features": pit_res,
            "signal_daily": sig_res,
        }
    finally:
        duck_con.close()
        conn.close()
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def verify_manifest(target: str | Path | None = None) -> dict[str, Any]:
    """Kiểm chứng toàn vẹn SHA-256, kích thước và số dòng Parquet của `_manifest/latest.json`.

    Args:
        target: Thư mục gốc Lakehouse cần kiểm tra; mặc định dùng `resolve_publish_target()`.

    Returns:
        Từ điển gồm `ok` (bool), `checked_files` (int) và `errors` (list[str]).
    """
    target_dir = resolve_publish_target(target)
    manifest_file = target_dir / "_manifest" / "latest.json"
    if not manifest_file.is_file():
        return {"ok": False, "checked_files": 0, "errors": [f"Thiếu manifest: {manifest_file}"]}

    doc = json.loads(manifest_file.read_text(encoding="utf-8"))
    errors: list[str] = []
    checked = 0

    parquet_entries: list[dict[str, Any]] = list(doc.get("files") or [])
    for ds_block in (doc.get("datasets") or {}).values():
        if isinstance(ds_block, dict):
            parquet_entries.extend(ds_block.get("files") or [])

    duck_con = duckdb.connect(database=":memory:")
    try:
        for entry in parquet_entries:
            rel = entry["path"]
            fpath = target_dir / rel
            checked += 1
            if not fpath.is_file():
                errors.append(f"Thiếu tệp Parquet: {rel}")
                continue
            actual_size = fpath.stat().st_size
            if actual_size != int(entry["size_bytes"]):
                errors.append(f"Sai kích thước {rel}: kỳ vọng {entry['size_bytes']}, thực tế {actual_size}")
            actual_sha = _sha256_file(fpath)
            if actual_sha != entry["sha256"]:
                errors.append(f"Sai SHA-256 {rel}: kỳ vọng {entry['sha256']}, thực tế {actual_sha}")
            cnt = int(duck_con.execute("SELECT COUNT(*) FROM read_parquet(?)", [str(fpath)]).fetchone()[0])
            if cnt != int(entry["rows"]):
                errors.append(f"Sai số dòng {rel}: kỳ vọng {entry['rows']}, thực tế {cnt}")

        catalog = doc.get("catalog")
        if isinstance(catalog, dict) and catalog.get("path"):
            checked += 1
            cpath = target_dir / catalog["path"]
            if not cpath.is_file():
                errors.append(f"Thiếu catalog: {catalog['path']}")
            else:
                if cpath.stat().st_size != int(catalog["size_bytes"]):
                    errors.append(f"Sai kích thước catalog {catalog['path']}")
                if _sha256_file(cpath) != catalog["sha256"]:
                    errors.append(f"Sai SHA-256 catalog {catalog['path']}")
    finally:
        duck_con.close()

    return {"ok": not errors, "checked_files": checked, "errors": errors}
