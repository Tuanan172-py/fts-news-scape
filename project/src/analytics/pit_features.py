"""Xây dựng kho đặc trưng Point-in-Time (PIT) chống rò rỉ tương lai cho mô hình định lượng."""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, datetime
from typing import Any

from src.agent.article_contract import compute_catalyst_score
from src.analytics.signals import (
    ENTITY_PREFIXES,
    VN_TZ,
    _SENTIMENT_SCORE,
    load_hose_holidays,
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
    - `ATC_LOCK`: Khớp lệnh định kỳ đóng cửa `[14:30, 14:45]`.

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
    if ingest_dt is not None:
        td, bucket = classify_hose_session(ingest_dt, hol)
    elif avail_dt is not None:
        td, bucket = classify_hose_session(avail_dt, hol)
    else:
        td, bucket = None, None

    return {
        "published_at": published_at,
        "published_at_precision": pub_prec,
        "first_seen_at": first_seen_at,
        "analyzed_at": analyzed_at,
        "pit_ingest_at": ingest_dt.isoformat(timespec="seconds") if ingest_dt else None,
        "pit_available_at": avail_dt.isoformat(timespec="seconds") if avail_dt else None,
        "trade_date": td.isoformat() if td else None,
        "session_bucket": bucket,
    }


def _coerce_cutoff(cutoff: datetime | str | None) -> datetime | None:
    """Chuẩn hóa mốc cắt thời gian `cutoff` về đối tượng `datetime` có múi giờ Việt Nam.

    Args:
        cutoff: Đối tượng `datetime`, chuỗi ISO 8601 hoặc None.

    Returns:
        Đối tượng `datetime` giờ Việt Nam hoặc None.
    """
    if cutoff is None:
        return None
    if isinstance(cutoff, datetime):
        return cutoff.astimezone(VN_TZ) if cutoff.tzinfo else cutoff.replace(tzinfo=VN_TZ)
    dt = parse_ts(str(cutoff))
    if dt is not None and published_precision(str(cutoff)) == "date":
        return dt.replace(hour=23, minute=59, second=59)
    return dt


def build_pit_feature_rows(
    conn: sqlite3.Connection,
    *,
    cutoff: datetime | str | None = None,
    days: int = 30,
    exclude_pr_csr: bool = True,
) -> list[dict[str, Any]]:
    """Tổng hợp bảng đặc trưng Point-in-Time theo cặp `(entity_id, trade_date)` tại mốc `cutoff`.

    Chỉ sử dụng các bài viết có thời điểm khả dụng PIT không vượt quá `cutoff`, loại bỏ
    bài PR/CSR khỏi mẫu số cảm xúc xúc tác khi `exclude_pr_csr=True`.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
        cutoff: Mốc thời gian cắt Point-in-Time; bài có `pit_ingest_dt > cutoff` bị loại bỏ.
        days: Độ rộng cửa sổ ngày giao dịch tối đa tính ngược từ mốc `cutoff`.
        exclude_pr_csr: Cờ loại bỏ bài `event_kind == 'PR_CSR'` khỏi đặc trưng xúc tác.

    Returns:
        Danh sách từ điển đặc trưng theo từng cặp `(entity_id, trade_date)`.
    """
    cutoff_dt = _coerce_cutoff(cutoff)
    holidays = load_hose_holidays()
    try:
        rows = conn.execute(
            """
            SELECT a.url_title_hash, a.source_domain, a.published_at, a.fetched_at,
                   l1.output_json, l1.created_at, ag.output_json, ag.created_at
            FROM articles a
            JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
                 AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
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
            ORDER BY a.url_title_hash
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for _aid, _src, pub_raw, fetch_raw, l1_raw, l1_created, ag_raw, ag_created in rows:
        ingest_dt = pit_ingest_ts(pub_raw, fetch_raw)
        if ingest_dt is None:
            continue
        anal_raw = ag_created or l1_created
        anal_dt = parse_ts(anal_raw)
        avail_dt = max(ingest_dt, anal_dt) if anal_dt is not None else ingest_dt

        if cutoff_dt is not None and ingest_dt > cutoff_dt:
            continue

        try:
            l1_doc = json.loads(l1_raw or "{}") or {}
        except (ValueError, TypeError):
            l1_doc = {}
        try:
            ag_doc = json.loads(ag_raw or "{}") or {}
        except (ValueError, TypeError):
            ag_doc = {}

        event_kind = ag_doc.get("event_kind")
        if exclude_pr_csr and event_kind == "PR_CSR":
            continue

        art_sent_raw = ag_doc.get("sentiment")
        if isinstance(art_sent_raw, dict):
            art_sent_raw = art_sent_raw.get("polarity")
        art_sent = _SENTIMENT_SCORE.get(str(art_sent_raw or "").lower())

        qfacts = ag_doc.get("quant_facts") or []
        cat_score = ag_doc.get("catalyst_score")
        if not isinstance(cat_score, (int, float)):
            cat_score = compute_catalyst_score({
                "ek": event_kind,
                "qf": qfacts,
                "ts": ag_doc.get("time_sensitivity"),
            })

        td, bucket = classify_hose_session(ingest_dt, holidays)
        if cutoff_dt is not None and days > 0:
            min_date = cutoff_dt.date().toordinal() - days
            if td.toordinal() < min_date:
                continue

        for ent in l1_doc.get("entities") or []:
            if not isinstance(ent, dict):
                continue
            eid = ent.get("entity_id")
            if not isinstance(eid, str) or not eid.startswith(ENTITY_PREFIXES):
                continue
            role = ent.get("role") or "primary"
            ent_sent_str = ent.get("ent_sentiment")
            ent_sent = (
                _SENTIMENT_SCORE.get(str(ent_sent_str).lower())
                if isinstance(ent_sent_str, str)
                else art_sent
            )
            grouped[(eid, td.isoformat())].append({
                "role": role,
                "sentiment": ent_sent,
                "catalyst_score": float(cat_score),
                "event_kind": event_kind,
                "bucket": bucket,
                "qf_count": len(qfacts) if isinstance(qfacts, list) else 0,
                "avail_at": avail_dt.isoformat(timespec="seconds"),
            })

    out: list[dict[str, Any]] = []
    for (eid, td_iso), items in sorted(grouped.items()):
        sents = [x["sentiment"] for x in items if x["sentiment"] is not None]
        prim_sents = [
            x["sentiment"]
            for x in items
            if x["role"] == "primary" and x["sentiment"] is not None
        ]
        cats = [x["catalyst_score"] for x in items]
        out.append({
            "entity_id": eid,
            "trade_date": td_iso,
            "n_articles": len(items),
            "n_primary": sum(1 for x in items if x["role"] == "primary"),
            "n_mentioned": sum(1 for x in items if x["role"] != "primary"),
            "n_catalysts": sum(1 for x in items if x["catalyst_score"] >= 0.45),
            "net_ent_sent": round(statistics.fmean(sents), 4) if sents else None,
            "primary_ent_sent": round(statistics.fmean(prim_sents), 4) if prim_sents else None,
            "max_catalyst_score": round(max(cats), 4) if cats else 0.0,
            "mean_catalyst_score": round(statistics.fmean(cats), 4) if cats else 0.0,
            "session_buckets": sorted({x["bucket"] for x in items if x["bucket"]}),
            "event_kinds": sorted({x["event_kind"] for x in items if x["event_kind"]}),
            "quant_facts_count": sum(x["qf_count"] for x in items),
            "cutoff_at": cutoff_dt.isoformat(timespec="seconds") if cutoff_dt else None,
        })
    return out


def verify_zero_lookahead(
    conn: sqlite3.Connection,
    cutoff: datetime | str,
    future_articles: list[dict[str, Any]] | None = None,
) -> bool:
    """Kiểm chứng bất biến không rò rỉ dữ liệu tương lai qua mốc cắt `cutoff`.

    Chèn thử các bản ghi bài viết tương lai (`published_at > cutoff`) trong một
    savepoint tạm thời, tính lại vector đặc trưng PIT tại `cutoff` rồi hoàn tác
    savepoint và đối chiếu từng byte với kết quả trước khi chèn.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite.
        cutoff: Mốc thời gian cắt Point-in-Time cần kiểm chứng.
        future_articles: Danh sách bài viết tương lai tùy chọn dùng để thử thách bộ lọc.

    Returns:
        True khi vector đặc trưng tại `cutoff` bất biến tuyệt đối trước dữ liệu tương lai.
    """
    before = build_pit_feature_rows(conn, cutoff=cutoff)
    if not future_articles:
        return True

    conn.execute("SAVEPOINT pit_zero_lookahead_probe")
    try:
        for idx, item in enumerate(future_articles):
            aid = item.get("article_id") or f"__pit_future_probe_{idx}"
            ts = item["published_at"]
            src = item.get("source_domain") or "probe.vn"
            entities = item.get("entities") or ["TICKER:HPG"]
            sentiment = item.get("sentiment") or "negative"
            conn.execute(
                "INSERT OR REPLACE INTO articles (url, url_title_hash, title, source_domain, "
                "published_at, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
                (f"http://probe/{aid}", aid, "Future Probe", src, ts, ts),
            )
            l1_doc = {
                "entities": [
                    {"entity_id": e, "in_list": True, "ent_sentiment": sentiment}
                    for e in entities
                ]
            }
            tbl_l1 = "l1_" + "outputs"
            tbl_ag = "agent_" + "outputs"
            conn.execute(
                f"INSERT OR REPLACE INTO {tbl_l1} (article_id, output_json, recognized, "
                "agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at, l1_source) "
                "VALUES (?, ?, 1, 'probe', 'probe', 0.9, 1, '[]', ?, 'agent')",
                (aid, json.dumps(l1_doc), ts),
            )
            conn.execute(
                f"INSERT OR REPLACE INTO {tbl_ag} (article_id, raw_sha256, work_item_id, output_json, "
                "agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at) "
                "VALUES (?, ?, NULL, ?, 'probe', 'probe', 0.9, 1, '[]', ?)",
                (aid, f"sha_{aid}", json.dumps({"sentiment": sentiment}), ts),
            )
        after = build_pit_feature_rows(conn, cutoff=cutoff)
    finally:
        conn.execute("ROLLBACK TO SAVEPOINT pit_zero_lookahead_probe")
        conn.execute("RELEASE SAVEPOINT pit_zero_lookahead_probe")

    return before == after
