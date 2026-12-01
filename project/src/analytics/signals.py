"""Dựng các bảng tín hiệu insight phái sinh từ kết quả nhận diện và phân tích của mô hình."""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.agent.article_contract import PR_NOISE_EVENT_KINDS, unwrap_sentiment

VN_TZ = timezone(timedelta(hours=7))

ENTITY_PREFIXES = (
    "TICKER:",
    "IND_GICS1:",
    "IND_GICS2:",
    "IND_GICS3:",
    "MACRO",
    "ASSET_CLASS:",
    "INDEX:",
    "INSTITUTION:",
)
LINK_PREFIXES = ("TICKER:", "IND_GICS3:")
LEGACY_EVENT_KIND_MAP: dict[str, str] = {
    "PR_BRANDING": "PR_CSR",
    "EARNINGS_FINANCE": "EARN",
    "CORP_ACTION_MA": "MA_OWN",
    "LEGAL_RISK": "REG_LEGAL",
    "MACRO_POLICY": "MACRO_POL",
    "MARKET_MICROSTRUCTURE": "MKT_FLOW",
}
MARKET_CLOSE = (14, 45)
BASELINE_SESSIONS = 20
MIN_BASELINE_SESSIONS = 5
MIN_SAME_WEEKDAY = 4
Z_SD_FLOOR = 0.5
SHIFT_SESSIONS = 5
PROFILE_DAYS = 30
MIN_CO_OCCURRENCE = 3
LOAD_MARGIN_DAYS = 40
MIN_CASCADE_MEMBERS = 3

_SENTIMENT_SCORE = {
    "positive": 1,
    "negative": -1,
    "neutral": 0,
    "pos": 1,
    "neg": -1,
    "neu": 0,
    "+": 1,
    "-": -1,
    "0": 0,
}

DEFAULT_HOSE_HOLIDAYS: frozenset[date] = frozenset(
    date.fromisoformat(d)
    for d in (
        "2024-01-01",
        "2024-02-08",
        "2024-02-09",
        "2024-02-12",
        "2024-02-13",
        "2024-02-14",
        "2024-04-18",
        "2024-04-29",
        "2024-04-30",
        "2024-05-01",
        "2024-09-02",
        "2024-09-03",
        "2025-01-01",
        "2025-01-27",
        "2025-01-28",
        "2025-01-29",
        "2025-01-30",
        "2025-01-31",
        "2025-04-07",
        "2025-04-30",
        "2025-05-01",
        "2025-05-02",
        "2025-09-01",
        "2025-09-02",
        "2026-01-01",
        "2026-01-02",
        "2026-02-16",
        "2026-02-17",
        "2026-02-18",
        "2026-02-19",
        "2026-02-20",
        "2026-04-27",
        "2026-04-30",
        "2026-05-01",
        "2026-08-31",
        "2026-09-01",
        "2026-09-02",
    )
)


def _calendar_candidates(path: Path | None = None) -> list[Path]:
    if path is not None:
        return [Path(path)]
    proj_root = Path(__file__).resolve().parents[2]
    return [
        proj_root / "config" / "trading_calendar.json",
        proj_root.parent / "config" / "trading_calendar.json",
        Path.home() / ".gemini" / "config" / "plugins" / "fpts-market-intel" / "config" / "trading_calendar.json",
    ]


def _extract_calendar_holidays(doc: dict[str, Any]) -> tuple[set[date], set[int], set[int]]:
    holidays: set[date] = set()
    years: set[int] = set()
    unverified: set[int] = set()
    for d_str in doc.get("holidays") or []:
        holidays.add(date.fromisoformat(str(d_str)[:10]))
    years_map = doc.get("years") or {}
    if isinstance(years_map, dict):
        for y_key, entry in years_map.items():
            try:
                y_int = int(y_key)
            except (TypeError, ValueError):
                continue
            years.add(y_int)
            if isinstance(entry, dict):
                if not entry.get("verified"):
                    unverified.add(y_int)
                for d_str in entry.get("holidays") or []:
                    holidays.add(date.fromisoformat(str(d_str)[:10]))
    return holidays, years, unverified


def load_trading_calendar(path: Path | None = None) -> dict[str, Any]:
    """Nạp đầy đủ thông tin lịch giao dịch HOSE (hỗ trợ cả `trading-calendar/1` và dạng phẳng).

    Args:
        path: Đường dẫn tùy chọn tới tệp `trading_calendar.json`.

    Returns:
        Từ điển gồm `holidays`, `years`, `unverified`, `schema`, và `path`.
    """
    holidays = set(DEFAULT_HOSE_HOLIDAYS)
    years: set[int] = set()
    unverified: set[int] = set()
    schema = "default"
    loaded_path: str | None = None

    for cand in _calendar_candidates(path):
        if not cand.exists():
            continue
        try:
            doc = json.loads(cand.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(doc, dict):
            continue
        cal_hols, cal_years, cal_unv = _extract_calendar_holidays(doc)
        holidays.update(cal_hols)
        years.update(cal_years)
        unverified.update(cal_unv)
        schema = str(doc.get("schema") or schema)
        loaded_path = str(cand)
        break

    return {
        "holidays": holidays,
        "years": years,
        "unverified": unverified,
        "schema": schema,
        "path": loaded_path,
    }


def load_hose_holidays(path: Path | None = None) -> set[date]:
    """Nạp danh sách ngày nghỉ lễ HOSE từ tệp cấu hình hoặc bảng hằng số chuẩn.

    Args:
        path: Đường dẫn tùy chọn tới tệp `trading_calendar.json`.

    Returns:
        Tập các ngày `date` sàn HOSE nghỉ giao dịch.
    """
    return set(load_trading_calendar(path)["holidays"])


@dataclass
class Art:
    """Một bài đã có kết quả nhận diện đạt, kèm sentiment và vai trò trong cụm."""

    id: str
    source: str
    ts: datetime
    trade_date: date
    entities: frozenset[str]
    sentiment: int | None
    cluster: str
    role: str
    novelty: str | None
    entity_sentiments: dict[str, int] = field(default_factory=dict)
    event_kind: str | None = None
    ingest_ts: datetime | None = None

    def sentiment_for(self, entity_id: str) -> int | None:
        """Lấy điểm sắc thái gắn riêng với thực thể hoặc mặc định theo sắc thái bài viết.

        Args:
            entity_id: Mã định danh thực thể cần lấy sắc thái.

        Returns:
            Điểm sắc thái (+1, 0, -1) hoặc None.
        """
        if entity_id in self.entity_sentiments:
            return self.entity_sentiments[entity_id]
        return self.sentiment


def next_session(d: date, holidays: set[date] | None = None) -> date:
    """Trả ngày giao dịch đầu tiên sau ngày `d`, bỏ qua cuối tuần và ngày nghỉ lễ HOSE.

    Args:
        d: Ngày xuất phát.
        holidays: Tập ngày nghỉ lễ HOSE tùy chọn.

    Returns:
        Ngày phiên giao dịch kế tiếp.
    """
    hol = holidays if holidays is not None else load_hose_holidays()
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5 or nxt in hol:
        nxt += timedelta(days=1)
    return nxt


def trade_date_of(ts: datetime, holidays: set[date] | None = None) -> date:
    """Xác định phiên giao dịch chịu tác động đầu tiên của một tin theo lịch HOSE.

    Tin đăng từ 14:45 trở đi, vào cuối tuần hoặc vào ngày nghỉ lễ HOSE được tính cho phiên
    giao dịch mở cửa kế tiếp.

    Args:
        ts: Thời điểm khả dụng của bài viết theo giờ Việt Nam.
        holidays: Tập ngày nghỉ lễ HOSE tùy chọn.

    Returns:
        Ngày phiên giao dịch chịu tác động.
    """
    hol = holidays if holidays is not None else load_hose_holidays()
    d = ts.date()
    if d.weekday() >= 5 or d in hol:
        return next_session(d, hol)
    if (ts.hour, ts.minute) >= MARKET_CLOSE:
        return next_session(d, hol)
    return d


def published_precision(raw: str | None) -> str:
    """Phân loại độ chính xác của chuỗi dấu thời gian.

    Args:
        raw: Chuỗi thời gian đầu vào.

    Returns:
        Một trong ba giá trị `'missing'`, `'date'`, hoặc `'datetime'`.
    """
    s = (raw or "").strip()
    if not s:
        return "missing"
    if len(s) <= 10 or ("T" not in s and " " not in s):
        return "date"
    if s[11:19].startswith("00:00:00") and len(s) <= 19:
        return "date"
    return "datetime"


def pit_ingest_ts(published_at: str | None, fetched_at: str | None = None) -> datetime | None:
    """Tính thời điểm khả dụng Point-in-Time không rò rỉ tương lai cho bài viết (ADR 0024).

    Khi `published_at` chỉ có ngày (`YYYY-MM-DD`, không có giờ phút), dùng `fetched_at`
    nếu có độ chính xác datetime hợp lệ từ ngày xuất bản trở đi; nếu không có thì gán
    `23:59:59+07:00` để đẩy sang phiên kế tiếp, triệt tiêu rò rỉ dữ liệu trong phiên.

    Args:
        published_at: Chuỗi thời điểm xuất bản bài viết.
        fetched_at: Chuỗi thời điểm hệ thống thu thập bài viết lần đầu.

    Returns:
        Đối tượng `datetime` giờ Việt Nam đại diện cho mốc khả dụng PIT, hoặc None.
    """
    pub_prec = published_precision(published_at)
    fetch_prec = published_precision(fetched_at)
    pub_dt = parse_ts(published_at)
    fetch_dt = parse_ts(fetched_at)

    if pub_prec == "datetime" and pub_dt is not None:
        if fetch_prec == "datetime" and fetch_dt is not None:
            return max(pub_dt, fetch_dt)
        return pub_dt
    if pub_prec == "date" and pub_dt is not None:
        if fetch_prec == "datetime" and fetch_dt is not None and fetch_dt.date() >= pub_dt.date():
            return fetch_dt
        return pub_dt.replace(hour=23, minute=59, second=59)
    if fetch_dt is not None:
        if fetch_prec == "date":
            return fetch_dt.replace(hour=23, minute=59, second=59)
        return fetch_dt
    return None


def parse_ts(raw: str | None) -> datetime | None:
    """Đọc chuỗi ISO 8601 thành datetime giờ Việt Nam.

    Args:
        raw: Chuỗi thời gian, có hoặc không có múi giờ.

    Returns:
        datetime có múi giờ, hoặc None khi chuỗi rỗng hay sai định dạng.
    """
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.astimezone(VN_TZ) if dt.tzinfo else dt.replace(tzinfo=VN_TZ)


def sentiment_score(raw_json: str | None) -> int | None:
    """Đọc sentiment số (+1, 0, -1) từ đầu ra phân tích của mô hình.

    Hỗ trợ chuỗi phẳng (`sentiment`/`sn`) và đối tượng lồng (`polarity`/`overall`) không phân biệt hoa thường.

    Args:
        raw_json: Nội dung cột `agent_outputs.output_json`.

    Returns:
        Điểm sentiment, hoặc None khi không có hay không hợp lệ.
    """
    if not raw_json:
        return None
    try:
        doc = json.loads(raw_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict):
        return None
    val = unwrap_sentiment(doc.get("sentiment"))
    if not val:
        val = unwrap_sentiment(doc.get("sn"))
    return _SENTIMENT_SCORE.get(val.lower()) if val else None


def entity_ids(raw_json: str | None, prefixes: tuple[str, ...] = ENTITY_PREFIXES) -> frozenset[str]:
    """Lấy các mã thực thể thuộc nhóm cho phép từ đầu ra nhận diện của mô hình.

    Args:
        raw_json: Nội dung cột `l1_outputs.output_json`.
        prefixes: Tiền tố mã thực thể được giữ lại.

    Returns:
        Tập entity_id.
    """
    if not raw_json:
        return frozenset()
    try:
        ents = json.loads(raw_json).get("entities") or []
    except (ValueError, AttributeError):
        return frozenset()
    return frozenset(e["entity_id"] for e in ents
                     if isinstance(e, dict)
                     and e.get("in_list") is not False
                     and isinstance(e.get("entity_id"), str)
                     and e["entity_id"].startswith(prefixes))


def entity_sentiment_map(raw_json: str | None) -> dict[str, int]:
    """Đọc bảng ánh xạ `entity_id -> điểm sắc thái (+1, 0, -1)` từ đầu ra nhận diện L1 (ADR 0024).

    Args:
        raw_json: Nội dung cột `l1_outputs.output_json`.

    Returns:
        Từ điển ánh xạ mã định danh thực thể sang điểm sắc thái số.
    """
    if not raw_json:
        return {}
    try:
        ents = json.loads(raw_json).get("entities") or []
    except (ValueError, AttributeError):
        return {}
    out: dict[str, int] = {}
    for e in ents:
        if not isinstance(e, dict) or e.get("in_list") is False:
            continue
        eid = e.get("entity_id")
        raw_sent = e.get("ent_sentiment")
        if isinstance(eid, str) and isinstance(raw_sent, str):
            score = _SENTIMENT_SCORE.get(raw_sent.strip().lower())
            if score is not None:
                out[eid] = score
    return out


def zscore(value: float, sample: list[float]) -> float:
    """Tính z-score của `value` so với `sample`, độ lệch chuẩn có sàn.

    Args:
        value: Giá trị cần chuẩn hoá.
        sample: Các giá trị nền.

    Returns:
        (value - trung bình) chia cho max(độ lệch chuẩn, sàn).
    """
    return (value - statistics.fmean(sample)) / max(statistics.pstdev(sample), Z_SD_FLOOR)


def normalize_event_kind(raw: str | None) -> str | None:
    """Chuẩn hóa mã phân loại sự kiện từ cả ADR-0032 cũ và ADR-0024 mới.

    Args:
        raw: Chuỗi `event_kind` hoặc `ek` thô từ đầu ra mô hình.

    Returns:
        Mã sự kiện viết hoa đã ánh xạ về chuẩn ADR-0024 (hoặc giữ nguyên nếu chưa có ánh xạ), hoặc None.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    norm = raw.strip().upper()
    return LEGACY_EVENT_KIND_MAP.get(norm, norm)


def _extract_event_kind(raw_json: str | None) -> str | None:
    if not raw_json:
        return None
    try:
        doc = json.loads(raw_json) or {}
    except (ValueError, TypeError):
        return None
    if not isinstance(doc, dict):
        return None
    return normalize_event_kind(doc.get("event_kind") or doc.get("ek"))


def _evidence_novelty(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        val = json.loads(raw).get("novelty")
    except (ValueError, AttributeError):
        return None
    return val if isinstance(val, str) else None


def load_data(
    conn: sqlite3.Connection,
    since_day: str,
    *,
    cutoff_dt: datetime | None = None,
) -> tuple[list[Art], Counter]:
    """Đọc các bài đã phân tích đạt và đếm số bài đăng mỗi phiên giao dịch theo mốc PIT.

    Args:
        conn: Kết nối tới DB vận hành.
        since_day: Ngày ISO `YYYY-MM-DD` là mốc dưới theo ngày giao dịch PIT.
        cutoff_dt: Mốc thời gian cắt trên Point-in-Time; loại bỏ bài có mốc khả dụng sau ngưỡng này.

    Returns:
        Bộ (danh sách Art có ít nhất một thực thể, Counter trade_date -> tổng số bài đăng).
    """
    since_d = date.fromisoformat(since_day[:10])
    sql_since = (since_d - timedelta(days=7)).isoformat()
    holidays = load_hose_holidays()
    totals: Counter = Counter()
    try:
        tot_rows = conn.execute(
            """
            SELECT a.published_at, a.fetched_at FROM articles a WHERE a.published_at >= ?
            UNION ALL
            SELECT a.published_at, a.fetched_at FROM articles a
            WHERE a.published_at IS NULL OR a.published_at = ''
            """,
            (sql_since,),
        ).fetchall()
    except sqlite3.OperationalError:
        return [], totals
    for pub_raw, fetch_raw in tot_rows:
        ts = pit_ingest_ts(pub_raw, fetch_raw)
        if ts:
            if cutoff_dt is not None and ts > cutoff_dt:
                continue
            td = trade_date_of(ts, holidays)
            if td >= since_d:
                totals[td] += 1
    try:
        rows = conn.execute(
            """
            WITH cand AS (
                SELECT url_title_hash AS article_id FROM articles WHERE published_at >= ?
                UNION
                SELECT url_title_hash AS article_id FROM articles
                WHERE published_at IS NULL OR published_at = ''
                UNION
                SELECT article_id FROM l1_outputs WHERE dod_pass = 1 AND created_at >= ?
                UNION
                SELECT article_id FROM agent_outputs WHERE dod_pass = 1 AND created_at >= ?
            )
            SELECT a.url_title_hash, a.source_domain, a.published_at, a.fetched_at,
                   l1.output_json, l1.created_at, ag.output_json, ag.created_at,
                   cm.cluster_id, cm.role, cm.evidence
            FROM cand c
            CROSS JOIN articles a ON a.url_title_hash = c.article_id
            CROSS JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
                 AND COALESCE(l1.l1_source, 'agent') <> 'code_first'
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
            LEFT JOIN cluster_members cm ON cm.article_id = a.url_title_hash
            """,
            (sql_since, sql_since, sql_since),
        ).fetchall()
    except sqlite3.OperationalError:
        return [], totals
    arts: list[Art] = []
    for aid, src, pub_raw, fetch_raw, l1, l1_created, ag, ag_created, cid, role, ev in rows:
        ingest_ts = pit_ingest_ts(pub_raw, fetch_raw)
        ents = entity_ids(l1)
        if ingest_ts is None or not ents:
            continue
        anal_candidates = [d for d in (parse_ts(ag_created), parse_ts(l1_created)) if d is not None]
        anal_ts = max(anal_candidates) if anal_candidates else None
        avail_ts = max(ingest_ts, anal_ts) if anal_ts is not None else ingest_ts
        if cutoff_dt is not None and avail_ts > cutoff_dt:
            continue
        td = trade_date_of(avail_ts, holidays)
        if td < since_d:
            continue
        arts.append(
            Art(
                aid,
                src,
                avail_ts,
                td,
                ents,
                sentiment_score(ag),
                cid or f"solo:{aid}",
                role or "canonical",
                _evidence_novelty(ev),
                entity_sentiments=entity_sentiment_map(l1),
                event_kind=_extract_event_kind(ag),
                ingest_ts=ingest_ts,
            )
        )
    return arts, totals


def build_source_profile(arts: list[Art], window_end: date,
                         days: int = PROFILE_DAYS) -> list[dict]:
    """Tổng hợp hồ sơ từng nguồn trong cửa sổ `days` ngày kết thúc ở `window_end`.

    `lead_rate` là tỷ lệ bài của nguồn đăng sớm nhất trong cụm trên số bài của nguồn thuộc
    cụm có từ hai nguồn trở lên; None khi nguồn không có bài nào thuộc cụm như vậy.

    Args:
        arts: Các bài đã phân tích.
        window_end: Ngày cuối của cửa sổ.
        days: Độ dài cửa sổ tính bằng ngày.

    Returns:
        Danh sách dòng cho bảng `source_profile`.
    """
    start = window_end - timedelta(days=days - 1)
    win = [a for a in arts if start <= a.ts.date() <= window_end]
    clusters: dict[str, list[Art]] = defaultdict(list)
    for a in win:
        clusters[a.cluster].append(a)
    lead_ids = {min(m, key=lambda x: (x.ts, x.id)).id
                for m in clusters.values() if len({x.source for x in m}) >= 2}
    in_multi = {x.id for m in clusters.values() if len({y.source for y in m}) >= 2 for x in m}
    by_src: dict[str, list[Art]] = defaultdict(list)
    for a in win:
        by_src[a.source].append(a)
    out = []
    for src, items in sorted(by_src.items()):
        scored = [a.sentiment for a in items if a.sentiment is not None]
        multi = [a for a in items if a.id in in_multi]
        out.append({
            "source_domain": src, "window_end": window_end.isoformat(), "n": len(items),
            "pos_rate": sum(1 for s in scored if s > 0) / len(scored) if scored else None,
            "neg_rate": sum(1 for s in scored if s < 0) / len(scored) if scored else None,
            "lead_rate": sum(1 for a in multi if a.id in lead_ids) / len(multi) if multi else None,
            "original_rate": sum(1 for a in items if a.role == "canonical") / len(items)})
    return out


def build_entity_links(arts: list[Art], window_end: date, days: int = PROFILE_DAYS) -> list[dict]:
    """Tính độ liên kết PMI giữa các cặp thực thể cùng xuất hiện trong một bài.

    Args:
        arts: Các bài đã phân tích.
        window_end: Ngày cuối của cửa sổ.
        days: Độ dài cửa sổ tính bằng ngày.

    Returns:
        Danh sách dòng cho bảng `entity_links`, mỗi cặp có `entity_a < entity_b`.
    """
    start = window_end - timedelta(days=days - 1)
    sets = []
    for a in arts:
        if start <= a.ts.date() <= window_end:
            ids = sorted(e for e in a.entities if e.startswith(LINK_PREFIXES))
            if ids:
                sets.append(ids)
    n = len(sets)
    single: Counter = Counter()
    pair: Counter = Counter()
    for ids in sets:
        single.update(ids)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                pair[(ids[i], ids[j])] += 1
    return [{"entity_a": a, "entity_b": b, "window_end": window_end.isoformat(), "n_co": c,
             "pmi": math.log2(c * n / (single[a] * single[b]))}
            for (a, b), c in sorted(pair.items()) if c >= MIN_CO_OCCURRENCE]


def _source_baseline(profile: list[dict]) -> dict[str, float]:
    return {p["source_domain"]: (p["pos_rate"] or 0.0) - (p["neg_rate"] or 0.0) for p in profile}


def _mean_or_none(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _story_votes(items: list[Art], entity_id: str | None = None) -> list[int]:
    by_cluster: dict[str, list[Art]] = defaultdict(list)
    for a in items:
        by_cluster[a.cluster].append(a)
    votes = []
    for members in by_cluster.values():
        ordered = sorted(members, key=lambda x: (x.role != "canonical", x.ts, x.id))
        if entity_id is not None:
            pick = next(
                (m.sentiment_for(entity_id) for m in ordered if m.sentiment_for(entity_id) is not None),
                None,
            )
        else:
            pick = next((m.sentiment for m in ordered if m.sentiment is not None), None)
        if pick is not None:
            votes.append(pick)
    return votes


def _cascade_minutes(items: list[Art]) -> float | None:
    by_cluster: dict[str, list[Art]] = defaultdict(list)
    for a in items:
        by_cluster[a.cluster].append(a)
    spans = []
    for members in by_cluster.values():
        if len(members) >= MIN_CASCADE_MEMBERS:
            ts = sorted(m.ts for m in members)
            spans.append((ts[MIN_CASCADE_MEMBERS - 1] - ts[0]).total_seconds() / 60.0)
    return _mean_or_none(spans)


def build_signal_daily(
    arts: list[Art],
    totals: Counter,
    profile: list[dict] | None = None,
    *,
    exclude_pr_csr: bool = True,
) -> list[dict]:
    """Tính chỉ số chú ý và sentiment cho từng cặp thực thể và phiên giao dịch (nhân quả PIT, gắn sắc thái thực thể).

    Args:
        arts: Các bài đã phân tích, gồm cả phần nền dùng tính z-score.
        totals: Tổng số bài đăng mỗi phiên giao dịch, dùng tính `coverage_pct`.
        profile: Hồ sơ nguồn tham chiếu tùy chọn; chuẩn hóa theo ngày `d` luôn tính nhân quả trên `[d-29, d]`.
        exclude_pr_csr: Loại trừ bài PR/CSR (`PR_CSR`, `PR_BRANDING`) khỏi tín hiệu khi True.

    Returns:
        Danh sách dòng cho bảng `signal_daily`, trên mọi phiên có dữ liệu.
    """
    active_arts = (
        [a for a in arts if (a.event_kind or "").upper() not in PR_NOISE_EVENT_KINDS]
        if exclude_pr_csr
        else list(arts)
    )
    if not active_arts:
        return []
    fallback_base = _source_baseline(profile or [])
    holidays = load_hose_holidays()
    cell: dict[tuple[str, date], list[Art]] = defaultdict(list)
    day_articles: dict[date, set[str]] = defaultdict(set)
    analysed: Counter = Counter()
    for a in active_arts:
        day_articles[a.trade_date].add(a.id)
        analysed[a.trade_date] += 1
        for e in a.entities:
            cell[(e, a.trade_date)].append(a)
    first, last = min(d for _, d in cell), max(d for _, d in cell)
    sessions = [
        first + timedelta(days=i)
        for i in range((last - first).days + 1)
        if (first + timedelta(days=i)).weekday() < 5 and (first + timedelta(days=i)) not in holidays
    ]
    counts: dict[str, dict[date, int]] = defaultdict(dict)
    for (e, d), items in cell.items():
        counts[e][d] = len(items)

    causal_base_cache: dict[date, dict[str, float]] = {}
    rows: dict[tuple[str, date], dict] = {}
    for (e, d), items in sorted(cell.items(), key=lambda kv: kv[0][1]):
        if d not in causal_base_cache:
            prof_d = build_source_profile(active_arts, d)
            causal_base_cache[d] = _source_baseline(prof_d) if prof_d else fallback_base
        base = causal_base_cache[d]

        prior = [s for s in sessions if s < d][-BASELINE_SESSIONS:]
        z = None
        if len(prior) >= MIN_BASELINE_SESSIONS:
            same = [s for s in prior if s.weekday() == d.weekday()]
            sample = same if len(same) >= MIN_SAME_WEEKDAY else prior
            z = zscore(len(items), [counts[e].get(s, 0) for s in sample])
        scored = [a for a in items if a.sentiment_for(e) is not None]
        vol = [a.sentiment_for(e) for a in scored]
        votes = _story_votes(items, entity_id=e)
        by_src: dict[str, list[int]] = defaultdict(list)
        for a in scored:
            by_src[a.source].append(a.sentiment_for(e))
        src_means = [statistics.fmean(v) for v in by_src.values()]
        norm = _mean_or_none([a.sentiment_for(e) - base.get(a.source, 0.0) for a in scored])
        past_norm = [rows[(e, s)]["net_sent_norm"] for s in sessions
                     if s < d and (e, s) in rows and rows[(e, s)]["net_sent_norm"] is not None
                     ][-SHIFT_SESSIONS:]
        stale = sum(1 for a in items
                    if a.role == "copy" or (a.role == "candidate" and a.novelty == "none"))
        total = totals.get(d, 0)
        rows[(e, d)] = {
            "entity_id": e, "trade_date": d.isoformat(), "n_articles": len(items),
            "n_sources": len({a.source for a in items}),
            "n_stories": len({a.cluster for a in items}),
            "share": len(items) / len(day_articles[d]), "ama_z": z,
            "stale_ratio": stale / len(items), "cascade_minutes": _cascade_minutes(items),
            "n_updates": sum(1 for a in items if a.role == "candidate"),
            "net_sent_story": _mean_or_none(votes),
            "net_sent_volume": _mean_or_none(vol), "net_sent_norm": norm,
            "dispersion": statistics.pstdev(src_means) if len(src_means) >= 2 else None,
            "sent_shift": (norm - statistics.fmean(past_norm)) if norm is not None and past_norm
            else None,
            "first_source": min(items, key=lambda a: (a.ts, a.id)).source,
            "coverage_pct": round(100.0 * analysed[d] / total, 1) if total else None}
    return list(rows.values())


def _insert(conn: sqlite3.Connection, table: str, cols: list[str], rows: list[dict]) -> None:
    if rows:
        conn.executemany(
            f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})",
            [tuple(r[c] for c in cols) for r in rows])


SIGNAL_COLS = ["entity_id", "trade_date", "n_articles", "n_sources", "n_stories", "share", "ama_z",
               "stale_ratio", "cascade_minutes", "n_updates", "net_sent_story", "net_sent_volume",
               "net_sent_norm", "dispersion", "sent_shift", "first_source", "coverage_pct", "built_at"]
LINK_COLS = ["entity_a", "entity_b", "window_end", "n_co", "pmi"]
PROFILE_COLS = ["source_domain", "window_end", "n", "pos_rate", "neg_rate", "lead_rate",
                "original_rate"]


def build_all(
    conn: sqlite3.Connection,
    today: date | None = None,
    days: int = 30,
    write: bool = True,
    *,
    include_pit: bool = True,
    exclude_pr_csr: bool = True,
) -> dict[str, list[dict]]:
    """Dựng lại các bảng tín hiệu và đặc trưng PIT trong cửa sổ `days` ngày rồi ghi vào DB.

    Xoá các dòng của cửa sổ rồi ghi lại, nên chạy lặp lại cho cùng kết quả.

    Args:
        conn: Kết nối ghi tới DB vận hành. Hàm commit khi `write` là True.
        today: Ngày kết thúc cửa sổ; mặc định là hôm nay theo giờ Việt Nam.
        days: Số ngày của cửa sổ cần dựng lại.
        write: False để chỉ tính, không ghi.
        include_pit: Tính và lưu kèm bảng `pit_features` khi True.
        exclude_pr_csr: Loại trừ bài PR/CSR khỏi tín hiệu và đặc trưng PIT khi True.

    Returns:
        Từ điển các bảng `signal_daily`, `entity_links`, `source_profile` và `pit_features`.
    """
    today = today or datetime.now(VN_TZ).date()
    since = today - timedelta(days=days - 1)
    cutoff_dt = datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=VN_TZ)
    arts, totals = load_data(
        conn,
        (since - timedelta(days=LOAD_MARGIN_DAYS)).isoformat(),
        cutoff_dt=cutoff_dt,
    )
    capped_arts = [a for a in arts if a.ts <= cutoff_dt]
    active_arts = (
        [a for a in capped_arts if (a.event_kind or "").upper() not in PR_NOISE_EVENT_KINDS]
        if exclude_pr_csr
        else capped_arts
    )
    profile = build_source_profile(active_arts, today)
    links = build_entity_links(active_arts, today)
    built_at = datetime.now(VN_TZ).isoformat(timespec="seconds")
    daily = [
        {**r, "built_at": built_at}
        for r in build_signal_daily(active_arts, totals, profile, exclude_pr_csr=exclude_pr_csr)
        if r["trade_date"] >= since.isoformat()
    ]
    pit_rows: list[dict] = []
    if include_pit:
        from src.analytics.pit_features import (
            build_pit_feature_rows,
            ensure_pit_schema,
            persist_pit_features,
        )

        pit_rows = build_pit_feature_rows(
            conn,
            cutoff=cutoff_dt,
            days=days,
            exclude_pr_csr=exclude_pr_csr,
            include_sessions=True,
        )
    if write:
        conn.execute("DELETE FROM signal_daily WHERE trade_date >= ?", (since.isoformat(),))
        conn.execute("DELETE FROM entity_links WHERE window_end >= ?", (since.isoformat(),))
        conn.execute("DELETE FROM source_profile WHERE window_end >= ?", (since.isoformat(),))
        _insert(conn, "signal_daily", SIGNAL_COLS, daily)
        _insert(conn, "entity_links", LINK_COLS, links)
        _insert(conn, "source_profile", PROFILE_COLS, profile)
        if include_pit:
            ensure_pit_schema(conn)
            persist_pit_features(
                conn,
                pit_rows,
                since_day=since.isoformat(),
                built_at=built_at,
                commit=False,
            )
        conn.commit()
    return {
        "signal_daily": daily,
        "entity_links": links,
        "source_profile": profile,
        "pit_features": pit_rows,
    }
