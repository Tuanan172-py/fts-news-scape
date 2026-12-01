"""Xây dựng kho đặc trưng Point-in-Time (PIT) chống rò rỉ tương lai cho mô hình định lượng."""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from src.agent.article_contract import (
    PR_NOISE_EVENT_KINDS,
    compute_catalyst_score,
    safe_catalyst_score,
    unwrap_sentiment,
)
from src.analytics.signals import (
    ENTITY_PREFIXES,
    VN_TZ,
    _SENTIMENT_SCORE,
    load_hose_holidays,
    normalize_event_kind,
    parse_ts,
    pit_ingest_ts,
    published_precision,
    trade_date_of,
)

SESSION_BUCKETS: tuple[str, ...] = (
    "PRE_ATO",
    "ATO_AUCTION",
    "MORNING_CONT",
    "LUNCH_BREAK",
    "AFTERNOON_CONT",
    "ATC_LOCK",
)

_PIT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS pit_features (
  entity_id TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  session_bucket TEXT NOT NULL DEFAULT 'ALL',
  n_articles INTEGER NOT NULL DEFAULT 0,
  n_stories INTEGER NOT NULL DEFAULT 0,
  n_primary INTEGER NOT NULL DEFAULT 0,
  n_mentioned INTEGER NOT NULL DEFAULT 0,
  n_catalysts INTEGER NOT NULL DEFAULT 0,
  net_ent_sent REAL,
  primary_ent_sent REAL,
  story_net_ent_sent REAL,
  story_primary_ent_sent REAL,
  max_catalyst_score REAL NOT NULL DEFAULT 0.0,
  mean_catalyst_score REAL NOT NULL DEFAULT 0.0,
  story_max_catalyst REAL NOT NULL DEFAULT 0.0,
  n_act INTEGER NOT NULL DEFAULT 0,
  n_gui INTEGER NOT NULL DEFAULT 0,
  n_rec INTEGER NOT NULL DEFAULT 0,
  n_missing_analyzed_at INTEGER NOT NULL DEFAULT 0,
  quant_facts_count INTEGER NOT NULL DEFAULT 0,
  session_buckets_json TEXT NOT NULL DEFAULT '[]',
  event_kinds_json TEXT NOT NULL DEFAULT '[]',
  latest_avail_at TEXT,
  cutoff_at TEXT,
  built_at TEXT NOT NULL,
  PRIMARY KEY (entity_id, trade_date, session_bucket)
);
CREATE INDEX IF NOT EXISTS idx_pit_features_trade_date ON pit_features(trade_date);
"""

_PIT_MIGRATION_COLS: tuple[tuple[str, str], ...] = (
    ("session_bucket", "TEXT NOT NULL DEFAULT 'ALL'"),
    ("n_stories", "INTEGER NOT NULL DEFAULT 0"),
    ("story_net_ent_sent", "REAL"),
    ("story_primary_ent_sent", "REAL"),
    ("story_max_catalyst", "REAL NOT NULL DEFAULT 0.0"),
    ("n_act", "INTEGER NOT NULL DEFAULT 0"),
    ("n_gui", "INTEGER NOT NULL DEFAULT 0"),
    ("n_rec", "INTEGER NOT NULL DEFAULT 0"),
    ("n_missing_analyzed_at", "INTEGER NOT NULL DEFAULT 0"),
    ("latest_avail_at", "TEXT"),
    ("cutoff_at", "TEXT"),
    ("built_at", "TEXT NOT NULL DEFAULT ''"),
)

_PIT_INSERT_COLS: tuple[str, ...] = (
    "entity_id",
    "trade_date",
    "session_bucket",
    "n_articles",
    "n_stories",
    "n_primary",
    "n_mentioned",
    "n_catalysts",
    "net_ent_sent",
    "primary_ent_sent",
    "story_net_ent_sent",
    "story_primary_ent_sent",
    "max_catalyst_score",
    "mean_catalyst_score",
    "story_max_catalyst",
    "n_act",
    "n_gui",
    "n_rec",
    "n_missing_analyzed_at",
    "quant_facts_count",
    "session_buckets_json",
    "event_kinds_json",
    "latest_avail_at",
    "cutoff_at",
    "built_at",
)


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def ensure_pit_schema(conn: sqlite3.Connection) -> None:
    """Khởi tạo và nâng cấp idempotent bảng `pit_features` cùng chỉ mục ngày giao dịch.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
    """
    conn.executescript(_PIT_SCHEMA_SQL)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(pit_features)").fetchall()}
    for col_name, col_def in _PIT_MIGRATION_COLS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE pit_features ADD COLUMN {col_name} {col_def}")


def classify_hose_session(
    ts: datetime,
    holidays: set[date] | None = None,
) -> tuple[date, str]:
    """Phân loại dấu thời gian khả dụng của bài viết vào phiên giao dịch và khung giờ HOSE.

    Các khung giờ chuẩn của sàn HOSE:
    - `PRE_ATO`: Trước 09:00 của ngày giao dịch hoặc tin ngoài giờ từ phiên trước chuyển sang.
    - `ATO_AUCTION`: Khớp lệnh định kỳ mở cửa `[09:00, 09:15)`.
    - `MORNING_CONT`: Khớp lệnh liên tục phiên sáng `[09:15, 11:30)`.
    - `LUNCH_BREAK`: Nghỉ trưa `[11:30, 13:00)`.
    - `AFTERNOON_CONT`: Khớp lệnh liên tục phiên chiều `[13:00, 14:30)`.
    - `ATC_LOCK`: Khớp lệnh định kỳ đóng cửa `[14:30, 14:45)`.

    Args:
        ts: Thời điểm khả dụng của bài viết.
        holidays: Tập ngày nghỉ lễ HOSE tùy chọn.

    Returns:
        Cặp `(trade_date, session_bucket)` tương ứng.
    """
    dt = ts.astimezone(VN_TZ) if ts.tzinfo else ts.replace(tzinfo=VN_TZ)
    hol = holidays if holidays is not None else load_hose_holidays()
    td = trade_date_of(dt, hol)
    if dt.date() < td:
        return td, "PRE_ATO"
    hm = (dt.hour, dt.minute)
    if hm < (9, 0):
        return td, "PRE_ATO"
    if hm < (9, 15):
        return td, "ATO_AUCTION"
    if hm < (11, 30):
        return td, "MORNING_CONT"
    if hm < (13, 0):
        return td, "LUNCH_BREAK"
    if hm < (14, 30):
        return td, "AFTERNOON_CONT"
    return td, "ATC_LOCK"


def pit_three_timestamps(
    published_at: str | None,
    first_seen_at: str | None,
    analyzed_at: str | None = None,
    holidays: set[date] | None = None,
) -> dict[str, Any]:
    """Tính bộ ba dấu thời gian Point-in-Time (xuất bản, thu thập, hoàn tất phân tích).

    Phiên giao dịch và khung giờ HOSE được phân loại theo `pit_available_at`
    (`max(ingest_dt, anal_dt)`) để ngăn rò rỉ tương lai khi phân tích hoàn tất sau
    giờ đóng cửa.

    Args:
        published_at: Chuỗi thời gian xuất bản bài viết.
        first_seen_at: Chuỗi thời gian hệ thống thu thập bài viết lần đầu.
        analyzed_at: Chuỗi thời gian mô hình hoàn tất phân tích.
        holidays: Tập ngày nghỉ lễ HOSE tùy chọn.

    Returns:
        Từ điển chứa thông tin độ chính xác thời gian, mốc PIT và phiên giao dịch HOSE.
    """
    pub_prec = published_precision(published_at)
    ingest_dt = pit_ingest_ts(published_at, first_seen_at)
    anal_dt = parse_ts(analyzed_at)

    if ingest_dt is not None and anal_dt is not None:
        avail_dt = max(ingest_dt, anal_dt)
    else:
        avail_dt = ingest_dt or anal_dt

    hol = holidays if holidays is not None else load_hose_holidays()
    td, bucket = classify_hose_session(avail_dt, hol) if avail_dt is not None else (None, None)
    ingest_td, ingest_bucket = (
        classify_hose_session(ingest_dt, hol) if ingest_dt is not None else (None, None)
    )

    return {
        "published_at": published_at,
        "published_at_precision": pub_prec,
        "first_seen_at": first_seen_at,
        "analyzed_at": analyzed_at,
        "pit_ingest_at": ingest_dt.isoformat(timespec="seconds") if ingest_dt else None,
        "pit_available_at": avail_dt.isoformat(timespec="seconds") if avail_dt else None,
        "trade_date": td.isoformat() if td else None,
        "session_bucket": bucket,
        "ingest_trade_date": ingest_td.isoformat() if ingest_td else None,
        "ingest_session_bucket": ingest_bucket,
        "pit_status": "ok" if anal_dt is not None else "missing_analyzed_at",
    }


def _coerce_cutoff(cutoff: datetime | str | None, *, strict_cutoff: bool = False) -> datetime | None:
    """Chuẩn hóa mốc cắt thời gian `cutoff` về đối tượng `datetime` có múi giờ Việt Nam.

    Args:
        cutoff: Đối tượng `datetime`, chuỗi ISO 8601 hoặc None.
        strict_cutoff: Khi True, chuỗi chỉ có ngày (`YYYY-MM-DD`) chuẩn hóa về `00:00:00+07:00`
            theo chuẩn ADR-0033; khi False (mặc định), chuẩn hóa về `23:59:59+07:00`.

    Returns:
        Đối tượng `datetime` giờ Việt Nam hoặc None.
    """
    if cutoff is None:
        return None
    if isinstance(cutoff, datetime):
        return cutoff.astimezone(VN_TZ) if cutoff.tzinfo else cutoff.replace(tzinfo=VN_TZ)
    dt = parse_ts(str(cutoff))
    if dt is not None and published_precision(str(cutoff)) == "date":
        if strict_cutoff:
            return dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return dt.replace(hour=23, minute=59, second=59, microsecond=0)
    return dt


def _aggregate_pit_items(
    eid: str,
    td_iso: str,
    session_bucket: str,
    items: list[dict[str, Any]],
    cutoff_iso: str | None,
) -> dict[str, Any]:
    """Gom nhóm đặc trưng từ danh sách bài viết của một thực thể tại một phiên hoặc khung giờ."""
    sents = [x["sentiment"] for x in items if x["sentiment"] is not None]
    prim_sents = [
        x["sentiment"]
        for x in items
        if x["role"] == "primary" and x["sentiment"] is not None
    ]
    cats = [x["catalyst_score"] for x in items]

    by_story: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_story[item["story_key"]].append(item)

    story_sents: list[int] = []
    story_prim_sents: list[int] = []
    story_max_cats: list[float] = []
    for members in by_story.values():
        ordered = sorted(
            members,
            key=lambda x: (x["cluster_role"] != "canonical", x["avail_at"], x["article_id"]),
        )
        rep_sent = next((m["sentiment"] for m in ordered if m["sentiment"] is not None), None)
        if rep_sent is not None:
            story_sents.append(rep_sent)
        rep_prim = next(
            (m["sentiment"] for m in ordered if m["role"] == "primary" and m["sentiment"] is not None),
            None,
        )
        if rep_prim is not None:
            story_prim_sents.append(rep_prim)
        story_max_cats.append(max(m["catalyst_score"] for m in members))

    n_missing = sum(1 for x in items if x["missing_analyzed_at"])
    return {
        "entity_id": eid,
        "trade_date": td_iso,
        "session_bucket": session_bucket,
        "n_articles": len(items),
        "n_stories": len(by_story),
        "n_primary": sum(1 for x in items if x["role"] == "primary"),
        "n_mentioned": sum(1 for x in items if x["role"] != "primary"),
        "n_catalysts": sum(1 for x in items if x["catalyst_score"] >= 0.45),
        "net_ent_sent": round(statistics.fmean(sents), 4) if sents else None,
        "primary_ent_sent": round(statistics.fmean(prim_sents), 4) if prim_sents else None,
        "story_net_ent_sent": round(statistics.fmean(story_sents), 4) if story_sents else None,
        "story_primary_ent_sent": (
            round(statistics.fmean(story_prim_sents), 4) if story_prim_sents else None
        ),
        "max_catalyst_score": round(max(cats), 4) if cats else 0.0,
        "mean_catalyst_score": round(statistics.fmean(cats), 4) if cats else 0.0,
        "story_max_catalyst": round(max(story_max_cats), 4) if story_max_cats else 0.0,
        "session_buckets": sorted({x["bucket"] for x in items if x["bucket"]}),
        "event_kinds": sorted({x["event_kind"] for x in items if x["event_kind"]}),
        "quant_facts_count": sum(x["qf_count"] for x in items),
        "n_act": sum(1 for x in items if x["horizon"] == "act"),
        "n_gui": sum(1 for x in items if x["horizon"] == "gui"),
        "n_rec": sum(1 for x in items if x["horizon"] == "rec"),
        "n_missing_analyzed_at": n_missing,
        "pit_status": "missing_analyzed_at" if n_missing > 0 else "ok",
        "latest_avail_at": max((x["avail_at"] for x in items), default=None),
        "cutoff_at": cutoff_iso,
    }


def _fetch_pit_candidate_rows(
    conn: sqlite3.Connection,
    cutoff_dt: datetime | None,
    days: int,
) -> list[tuple]:
    """Truy vấn bài viết ứng viên kèm bộ lọc chỉ mục SQL theo cửa sổ thời gian."""
    if not (_has_table(conn, "articles") and _has_table(conn, "l1_outputs")):
        return []
    has_ag = _has_table(conn, "agent_outputs")
    has_cm = _has_table(conn, "cluster_members")

    cm_cols = "cm.cluster_id, cm.role" if has_cm else "NULL AS cluster_id, NULL AS role"
    cm_join = "LEFT JOIN cluster_members cm ON cm.article_id = a.url_title_hash" if has_cm else ""

    if cutoff_dt is not None and days > 0:
        sql_since = (cutoff_dt.date() - timedelta(days=days + 14)).isoformat()
        cand_branches = [
            "SELECT url_title_hash AS article_id FROM articles WHERE published_at >= ?",
            "SELECT url_title_hash AS article_id FROM articles WHERE published_at IS NULL OR published_at = ''",
            "SELECT article_id FROM l1_outputs WHERE dod_pass = 1 AND created_at >= ?",
        ]
        params: list[Any] = [sql_since, sql_since]
        if has_ag:
            cand_branches.append("SELECT article_id FROM agent_outputs WHERE dod_pass = 1 AND created_at >= ?")
            params.append(sql_since)
        cand_sql = "\n                UNION\n                ".join(cand_branches)

        ag_cols = "ag.output_json, ag.created_at" if has_ag else "NULL AS output_json, NULL AS created_at"
        ag_join = (
            """
            LEFT JOIN (
                SELECT o.article_id, o.output_json, o.created_at
                FROM agent_outputs o
                JOIN (
                    SELECT article_id, MAX(id) AS id
                    FROM agent_outputs
                    WHERE dod_pass = 1 AND article_id IN (SELECT article_id FROM cand)
                    GROUP BY article_id
                ) m ON m.id = o.id
            ) ag ON ag.article_id = a.url_title_hash
            """
            if has_ag
            else ""
        )
        sql = f"""
            WITH cand AS (
                {cand_sql}
            )
            SELECT a.url_title_hash, a.source_domain, a.published_at, a.fetched_at,
                   l1.output_json, l1.created_at, {ag_cols}, {cm_cols}
            FROM cand c
            CROSS JOIN articles a ON a.url_title_hash = c.article_id
            CROSS JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
                 AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
            {ag_join}
            {cm_join}
        """
        return conn.execute(sql, tuple(params)).fetchall()

    ag_cols = "ag.output_json, ag.created_at" if has_ag else "NULL AS output_json, NULL AS created_at"
    ag_join = (
        """
        LEFT JOIN (
            SELECT o.article_id, o.output_json, o.created_at
            FROM agent_outputs o
            JOIN (
                SELECT article_id, MAX(id) AS id
                FROM agent_outputs
                WHERE dod_pass = 1
                GROUP BY article_id
            ) m ON m.id = o.id
        ) ag ON ag.article_id = a.url_title_hash
        """
        if has_ag
        else ""
    )
    sql = f"""
        SELECT a.url_title_hash, a.source_domain, a.published_at, a.fetched_at,
               l1.output_json, l1.created_at, {ag_cols}, {cm_cols}
        FROM articles a
        JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
             AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
        {ag_join}
        {cm_join}
        ORDER BY a.url_title_hash
    """
    return conn.execute(sql).fetchall()


def build_pit_feature_rows(
    conn: sqlite3.Connection,
    *,
    cutoff: datetime | str | None = None,
    days: int = 30,
    exclude_pr_csr: bool = True,
    strict_cutoff: bool = False,
    require_analyzed_at: bool = False,
    include_sessions: bool = False,
) -> list[dict[str, Any]]:
    """Tổng hợp bảng đặc trưng Point-in-Time theo cặp `(entity_id, trade_date)` tại mốc `cutoff`.

    Chỉ sử dụng các bài viết có thời điểm khả dụng `pit_available_at` không vượt quá
    `cutoff` (hoặc nhỏ hơn hẳn `cutoff` khi `strict_cutoff=True`), phân loại phiên theo
    `pit_available_at`, khử trùng lặp cụm câu chuyện và loại bỏ bài PR/CSR khi
    `exclude_pr_csr=True`.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
        cutoff: Mốc thời gian cắt Point-in-Time; bài có `avail_dt > cutoff` bị loại bỏ.
        days: Độ rộng cửa sổ ngày tính ngược từ mốc `cutoff`.
        exclude_pr_csr: Cờ loại bỏ bài PR/CSR (`PR_CSR`, `PR_BRANDING`) khỏi đặc trưng xúc tác.
        strict_cutoff: Dùng quy tắc so sánh chặt ADR-0033 (`avail_dt >= cutoff` bị loại,
            chuỗi ngày đơn chuẩn hóa về `00:00:00+07:00`).
        require_analyzed_at: Khi True, bỏ qua bài thiếu dấu thời gian phân tích hợp lệ.
        include_sessions: Khi True, xuất kèm dòng tổng hợp theo từng `session_bucket` bên
            cạnh dòng tổng ngày `'ALL'`.

    Returns:
        Danh sách từ điển đặc trưng theo từng cặp `(entity_id, trade_date)` hoặc
        `(entity_id, trade_date, session_bucket)`.
    """
    cutoff_dt = _coerce_cutoff(cutoff, strict_cutoff=strict_cutoff)
    holidays = load_hose_holidays()
    try:
        rows = _fetch_pit_candidate_rows(conn, cutoff_dt, days)
    except sqlite3.OperationalError:
        return []

    grouped_daily: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    grouped_sess: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)

    for aid, _src, pub_raw, fetch_raw, l1_raw, l1_created, ag_raw, ag_created, cm_cid, cm_role in rows:
        ingest_dt = pit_ingest_ts(pub_raw, fetch_raw)
        if ingest_dt is None:
            continue
        anal_candidates = [d for d in (parse_ts(ag_created), parse_ts(l1_created)) if d is not None]
        anal_dt = max(anal_candidates) if anal_candidates else None
        missing_anal = anal_dt is None
        if require_analyzed_at and missing_anal:
            continue

        avail_dt = max(ingest_dt, anal_dt) if anal_dt is not None else ingest_dt
        if cutoff_dt is not None:
            if strict_cutoff and avail_dt >= cutoff_dt:
                continue
            if not strict_cutoff and avail_dt > cutoff_dt:
                continue

        try:
            l1_doc = json.loads(l1_raw or "{}") or {}
        except (ValueError, TypeError):
            l1_doc = {}
        try:
            ag_doc = json.loads(ag_raw or "{}") or {}
        except (ValueError, TypeError):
            ag_doc = {}

        raw_ek = ag_doc.get("event_kind") or ag_doc.get("ek")
        event_kind = normalize_event_kind(raw_ek)
        if exclude_pr_csr and (
            event_kind in PR_NOISE_EVENT_KINDS
            or str(raw_ek or "").strip().upper() in PR_NOISE_EVENT_KINDS
        ):
            continue

        art_sent_raw = unwrap_sentiment(ag_doc.get("sentiment")) or unwrap_sentiment(
            ag_doc.get("sn")
        )
        art_sent = _SENTIMENT_SCORE.get(art_sent_raw.lower())

        hz_raw = str(ag_doc.get("horizon") or ag_doc.get("hz") or "").strip().lower()
        horizon = hz_raw if hz_raw in ("act", "gui", "rec") else None

        qfacts = ag_doc.get("quant_facts") or ag_doc.get("qf")
        if not isinstance(qfacts, list):
            qfacts = []
        cat_score = safe_catalyst_score(ag_doc.get("catalyst_score"))
        if cat_score is None:
            cat_score = compute_catalyst_score({
                "ek": event_kind,
                "qf": qfacts,
                "ts": ag_doc.get("time_sensitivity") or ag_doc.get("ts"),
            })

        td, bucket = classify_hose_session(avail_dt, holidays)
        if cutoff_dt is not None and days > 0:
            min_date = cutoff_dt.date().toordinal() - days
            if td.toordinal() < min_date:
                continue

        story_key = cm_cid or f"solo:{aid}"
        cluster_role = cm_role or "canonical"
        avail_iso = avail_dt.isoformat(timespec="seconds")
        td_iso = td.isoformat()

        ent_items: dict[str, dict[str, Any]] = {}
        for ent in l1_doc.get("entities") or []:
            if not isinstance(ent, dict) or ent.get("in_list") is False:
                continue
            eid = ent.get("entity_id")
            if not isinstance(eid, str) or not eid.startswith(ENTITY_PREFIXES):
                continue
            role = ent.get("role") or "primary"
            ent_sent_str = ent.get("ent_sentiment")
            if isinstance(ent_sent_str, str) and ent_sent_str.strip():
                ent_sent = _SENTIMENT_SCORE.get(ent_sent_str.strip().lower())
                if ent_sent is None:
                    ent_sent = art_sent
            else:
                ent_sent = art_sent
            item = {
                "article_id": aid,
                "story_key": story_key,
                "cluster_role": cluster_role,
                "role": role,
                "sentiment": ent_sent,
                "catalyst_score": float(cat_score),
                "event_kind": event_kind,
                "horizon": horizon,
                "bucket": bucket,
                "qf_count": len(qfacts),
                "avail_at": avail_iso,
                "missing_analyzed_at": missing_anal,
            }
            prev = ent_items.get(eid)
            if prev is None or (prev["role"] != "primary" and role == "primary"):
                ent_items[eid] = item

        for eid, item in ent_items.items():
            grouped_daily[(eid, td_iso)].append(item)
            if include_sessions:
                grouped_sess[(eid, td_iso, bucket)].append(item)

    cutoff_iso = cutoff_dt.isoformat(timespec="seconds") if cutoff_dt else None
    out: list[dict[str, Any]] = []
    for (eid, td_iso), items in sorted(grouped_daily.items()):
        out.append(_aggregate_pit_items(eid, td_iso, "ALL", items, cutoff_iso))
    if include_sessions:
        for (eid, td_iso, bucket), items in sorted(grouped_sess.items()):
            out.append(_aggregate_pit_items(eid, td_iso, bucket, items, cutoff_iso))
    return out


def build_pit_session_feature_rows(
    conn: sqlite3.Connection,
    *,
    cutoff: datetime | str | None = None,
    days: int = 30,
    exclude_pr_csr: bool = True,
    strict_cutoff: bool = False,
    require_analyzed_at: bool = False,
) -> list[dict[str, Any]]:
    """Tổng hợp riêng các dòng đặc trưng PIT theo từng khung giờ HOSE (không gồm dòng `'ALL'`).

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
        cutoff: Mốc thời gian cắt Point-in-Time.
        days: Độ rộng cửa sổ ngày tính ngược từ mốc `cutoff`.
        exclude_pr_csr: Cờ loại bỏ bài PR/CSR khỏi đặc trưng xúc tác.
        strict_cutoff: Dùng quy tắc so sánh chặt ADR-0033.
        require_analyzed_at: Bỏ qua bài thiếu thời điểm phân tích khi True.

    Returns:
        Danh sách từ điển đặc trưng theo từng `(entity_id, trade_date, session_bucket)`.
    """
    rows = build_pit_feature_rows(
        conn,
        cutoff=cutoff,
        days=days,
        exclude_pr_csr=exclude_pr_csr,
        strict_cutoff=strict_cutoff,
        require_analyzed_at=require_analyzed_at,
        include_sessions=True,
    )
    return [r for r in rows if r.get("session_bucket") != "ALL"]


def persist_pit_features(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    *,
    since_day: str | None = None,
    built_at: str | None = None,
    commit: bool = True,
) -> int:
    """Lưu danh sách đặc trưng PIT vào bảng `pit_features` một cách idempotent.

    Args:
        conn: Kết nối ghi tới cơ sở dữ liệu SQLite.
        rows: Danh sách dòng kết quả từ `build_pit_feature_rows`.
        since_day: Ngày `YYYY-MM-DD` xóa cũ trước khi nạp lại cửa sổ.
        built_at: Dấu thời gian tạo bảng định dạng ISO 8601; mặc định giờ hiện tại VN.
        commit: Tự động commit giao dịch khi True.

    Returns:
        Số dòng đã ghi vào bảng `pit_features`.
    """
    ensure_pit_schema(conn)
    ts_built = built_at or datetime.now(VN_TZ).isoformat(timespec="seconds")
    if since_day:
        conn.execute("DELETE FROM pit_features WHERE trade_date >= ?", (since_day,))
    if rows:
        payload = []
        for r in rows:
            payload.append((
                r["entity_id"],
                r["trade_date"],
                r.get("session_bucket") or "ALL",
                int(r.get("n_articles") or 0),
                int(r.get("n_stories") or 0),
                int(r.get("n_primary") or 0),
                int(r.get("n_mentioned") or 0),
                int(r.get("n_catalysts") or 0),
                r.get("net_ent_sent"),
                r.get("primary_ent_sent"),
                r.get("story_net_ent_sent"),
                r.get("story_primary_ent_sent"),
                float(r.get("max_catalyst_score") or 0.0),
                float(r.get("mean_catalyst_score") or 0.0),
                float(r.get("story_max_catalyst") or 0.0),
                int(r.get("n_act") or 0),
                int(r.get("n_gui") or 0),
                int(r.get("n_rec") or 0),
                int(r.get("n_missing_analyzed_at") or 0),
                int(r.get("quant_facts_count") or 0),
                json.dumps(r.get("session_buckets") or [], ensure_ascii=False),
                json.dumps(r.get("event_kinds") or [], ensure_ascii=False),
                r.get("latest_avail_at"),
                r.get("cutoff_at"),
                r.get("built_at") or ts_built,
            ))
        placeholders = ", ".join("?" for _ in _PIT_INSERT_COLS)
        conn.executemany(
            f"INSERT OR REPLACE INTO pit_features ({', '.join(_PIT_INSERT_COLS)}) "
            f"VALUES ({placeholders})",
            payload,
        )
    if commit:
        conn.commit()
    return len(rows)


def verify_zero_lookahead(
    conn: sqlite3.Connection,
    cutoff: datetime | str,
    future_articles: list[dict[str, Any]] | None = None,
) -> bool:
    """Kiểm chứng bất biến không rò rỉ dữ liệu tương lai qua mốc cắt `cutoff`.

    Chèn thử các bản ghi bài viết tương lai (`published_at > cutoff`, `fetched_at > cutoff`,
    hoặc `analyzed_at > cutoff`) trong một savepoint tạm thời, tính lại vector đặc trưng
    PIT tại `cutoff` rồi hoàn tác savepoint và đối chiếu từng byte với kết quả trước đó.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
        cutoff: Mốc thời gian cắt Point-in-Time cần kiểm chứng.
        future_articles: Danh sách bài viết tương lai tùy chọn; khi None sẽ tự động kiểm
            cả 3 véc-tơ rò rỉ `published_at`, `fetched_at`, và `analyzed_at`.

    Returns:
        True khi vector đặc trưng tại `cutoff` bất biến tuyệt đối trước dữ liệu tương lai.
    """
    before = build_pit_feature_rows(conn, cutoff=cutoff)
    if future_articles is None:
        cutoff_dt = _coerce_cutoff(cutoff) or datetime.now(VN_TZ)
        t_past_pub = (cutoff_dt - timedelta(minutes=10)).isoformat(timespec="seconds")
        t_past_fetch = (cutoff_dt - timedelta(minutes=5)).isoformat(timespec="seconds")
        t_future = (cutoff_dt + timedelta(minutes=1)).isoformat(timespec="seconds")
        probes = [
            {
                "article_id": "__pit_probe_pub_future",
                "published_at": t_future,
                "fetched_at": t_future,
                "analyzed_at": t_future,
            },
            {
                "article_id": "__pit_probe_fetch_future",
                "published_at": t_past_pub,
                "fetched_at": t_future,
                "analyzed_at": t_future,
            },
            {
                "article_id": "__pit_probe_anal_future",
                "published_at": t_past_pub,
                "fetched_at": t_past_fetch,
                "analyzed_at": t_future,
            },
        ]
    else:
        probes = list(future_articles)

    if not probes:
        return True

    conn.execute("SAVEPOINT pit_zero_lookahead_probe")
    try:
        for idx, item in enumerate(probes):
            aid = item.get("article_id") or f"__pit_future_probe_{idx}"
            pub_ts = item["published_at"]
            fetch_ts = item.get("fetched_at") or pub_ts
            anal_ts = item.get("analyzed_at") or fetch_ts
            l1_ts = item.get("l1_created_at") or anal_ts
            src = item.get("source_domain") or "probe.vn"
            entities = item.get("entities") or ["TICKER:HPG"]
            sentiment = item.get("sentiment") or "negative"
            conn.execute(
                "INSERT OR REPLACE INTO articles (url, url_title_hash, title, source_domain, "
                "published_at, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
                (f"http://probe/{aid}", aid, "Future Probe", src, pub_ts, fetch_ts),
            )
            l1_doc = {
                "entities": [
                    {"entity_id": e, "in_list": True, "role": "primary", "ent_sentiment": sentiment}
                    for e in entities
                ]
            }
            tbl_l1 = "l1_" + "outputs"
            tbl_ag = "agent_" + "outputs"
            conn.execute(
                f"INSERT OR REPLACE INTO {tbl_l1} (article_id, output_json, recognized, "
                "agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at, l1_source) "
                "VALUES (?, ?, 1, 'probe', 'probe', 0.9, 1, '[]', ?, 'agent')",
                (aid, json.dumps(l1_doc), l1_ts),
            )
            conn.execute(
                f"INSERT OR REPLACE INTO {tbl_ag} (article_id, raw_sha256, work_item_id, output_json, "
                "agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at) "
                "VALUES (?, ?, NULL, ?, 'probe', 'probe', 0.9, 1, '[]', ?)",
                (aid, f"sha_{aid}", json.dumps({"sentiment": sentiment}), anal_ts),
            )
        after = build_pit_feature_rows(conn, cutoff=cutoff)
    finally:
        conn.execute("ROLLBACK TO SAVEPOINT pit_zero_lookahead_probe")
        conn.execute("RELEASE SAVEPOINT pit_zero_lookahead_probe")

    return before == after


def load_pit_daily_summary(
    conn: sqlite3.Connection,
    entity_ids: set[str] | list[str] | tuple[str, ...],
    lo_date: str,
    hi_date: str,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Đọc tóm tắt đặc trưng PIT mức ngày (`session_bucket = 'ALL'`) cho danh sách thực thể.

    Kiểm tra lược đồ bảng `pit_features` qua `PRAGMA table_info(pit_features)` để lọc
    `session_bucket = 'ALL'` khi cột tồn tại, đồng thời tương thích bảng 2 khóa cũ.

    Args:
        conn: Kết nối tới cơ sở dữ liệu SQLite.
        entity_ids: Tập mã định danh thực thể cần truy vấn.
        lo_date: Ngày giao dịch bắt đầu (`YYYY-MM-DD`).
        hi_date: Ngày giao dịch kết thúc (`YYYY-MM-DD`).

    Returns:
        Từ điển ánh xạ `(entity_id, trade_date)` tới `max_catalyst_score`, `n_catalysts`,
        và `net_ent_sent`.
    """
    ids = sorted({str(eid) for eid in (entity_ids or ()) if eid})
    if not ids:
        return {}
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(pit_features)").fetchall()}
    except sqlite3.OperationalError:
        return {}
    if not cols:
        return {}

    session_filter = " AND session_bucket = 'ALL'" if "session_bucket" in cols else ""
    pit_map: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                f"SELECT entity_id, trade_date, max_catalyst_score, n_catalysts, net_ent_sent "
                f"FROM pit_features WHERE trade_date BETWEEN ? AND ? "
                f"AND entity_id IN ({marks}){session_filter}",
                [lo_date, hi_date, *chunk],
            )
            names = [c[0] for c in cur.description]
            for raw_row in cur.fetchall():
                d_row = dict(zip(names, raw_row))
                pit_map[(d_row["entity_id"], d_row["trade_date"])] = d_row
    except sqlite3.OperationalError:
        return {}
    return pit_map
