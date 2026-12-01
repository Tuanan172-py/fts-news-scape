"""Dựng sheet Radar chú ý cho tệp giao hàng từ bảng signal_daily theo watchlist người dùng."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side

from src.analytics.pit_features import load_pit_daily_summary
from src.analytics.signals import load_hose_holidays, next_session

SHEET_NAME = "Radar chú ý"
LOOKBACK_DAYS = 6
MAX_ROWS = 300

# (khoá trong signal_daily, nhãn hiển thị, độ rộng cột, định dạng số)
RADAR_FIELDS: list[tuple[str, str, int, str | None]] = [
    ("trade_date", "Phiên", 12, None),
    ("entity_id", "Thực thể", 26, None),
    ("n_articles", "Số bài", 9, "0"),
    ("n_sources", "Số nguồn", 10, "0"),
    ("n_stories", "Số câu chuyện", 14, "0"),
    ("share", "Tỷ trọng", 10, "0.0%"),
    ("ama_z", "Chú ý bất thường (z)", 20, "0.0"),
    ("stale_ratio", "Tin đăng lại", 12, "0%"),
    ("n_updates", "Bản cập nhật", 13, "0"),
    ("net_sent_story", "Sentiment theo câu chuyện", 24, "0.00"),
    ("net_sent_volume", "Sentiment theo số bài", 22, "0.00"),
    ("net_sent_norm", "Sentiment hiệu chỉnh nguồn", 26, "0.00"),
    ("dispersion", "Phân tán giữa nguồn", 19, "0.00"),
    ("sent_shift", "Dịch chuyển sentiment", 20, "0.00"),
    ("first_source", "Nguồn đưa tin đầu", 24, None),
    ("coverage_pct", "Độ phủ phân tích (%)", 20, "0.0"),
    ("code", "Mã", 12, None),
    ("max_catalyst_score", "Catalyst max", 14, "0.00"),
    ("n_catalysts", "Số catalyst", 13, "0"),
    ("net_ent_sent", "Sentiment thực thể", 19, "0.00"),
]


def _next_session(d: date) -> date:
    """Tính ngày giao dịch kế tiếp sau ngày d theo lịch nghỉ lễ HOSE."""
    return next_session(d, load_hose_holidays())


def radar_rows(
    conn: sqlite3.Connection,
    entity_ids: set[str],
    day: str,
    *,
    registry=None,
) -> list[dict]:
    """Đọc các dòng tín hiệu của những thực thể người dùng theo dõi quanh ngày giao hàng.

    Bảng thiếu hoặc không có dòng thì trả danh sách rỗng và sheet bị bỏ.

    Args:
        conn: Kết nối chỉ đọc tới DB vận hành.
        entity_ids: Tập entity_id trong đăng ký của người dùng.
        day: Ngày giao hàng ISO `YYYY-MM-DD`.
        registry: Đối tượng EntityRegistry tùy chọn để ánh xạ mã thân thiện.

    Returns:
        Tối đa 300 dòng, mới nhất trước, trong cùng phiên thì chú ý bất thường cao trước.
    """
    if not entity_ids:
        return []
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return []
    lo, hi = (d - timedelta(days=LOOKBACK_DAYS)).isoformat(), _next_session(d).isoformat()
    ids = sorted(entity_ids)
    rows: list[dict] = []
    try:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                f"SELECT * FROM signal_daily WHERE trade_date BETWEEN ? AND ? "
                f"AND entity_id IN ({marks})", [lo, hi, *chunk])
            names = [c[0] for c in cur.description]
            rows += [dict(zip(names, r)) for r in cur.fetchall()]
    except sqlite3.OperationalError:
        return []

    pit_map = load_pit_daily_summary(conn, set(ids), lo, hi)

    for r in rows:
        eid = r.get("entity_id") or ""
        ent = registry.get(eid) if registry is not None else None
        r["code"] = (ent.get("code") if ent and ent.get("code") else eid.split(":", 1)[-1])
        pit = pit_map.get((eid, r.get("trade_date") or ""))
        if pit:
            r["max_catalyst_score"] = pit.get("max_catalyst_score")
            r["n_catalysts"] = pit.get("n_catalysts")
            r["net_ent_sent"] = pit.get("net_ent_sent")

    rows.sort(key=lambda r: (r["trade_date"], r["ama_z"] if r["ama_z"] is not None else -1e9),
              reverse=True)
    return rows[:MAX_ROWS]


def add_radar_sheet(wb: Workbook, rows: list[dict]) -> None:
    """Thêm sheet Radar chú ý vào workbook; không làm gì khi không có dòng.

    Args:
        wb: Workbook giao hàng đã có sheet chính.
        rows: Kết quả của `radar_rows`.
    """
    if not rows:
        return
    ws = wb.create_sheet(SHEET_NAME)
    header_font, border = Font(bold=True), Border(bottom=Side(style="thin"))
    for col, (_k, label, width, _fmt) in enumerate(RADAR_FIELDS, start=1):
        cell = ws.cell(row=1, column=col, value=label)
        cell.font, cell.border = header_font, border
        cell.alignment = Alignment(vertical="center", horizontal="left")
        ws.column_dimensions[cell.column_letter].width = width
    for r_i, row in enumerate(rows, start=2):
        for col, (key, _label, _w, fmt) in enumerate(RADAR_FIELDS, start=1):
            val = row.get(key)
            cell = ws.cell(row=r_i, column=col)
            if isinstance(val, str):
                cell.value = val
                cell.data_type = "s"
            else:
                cell.value = val
                if fmt and val is not None:
                    cell.number_format = fmt
            cell.alignment = Alignment(vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(RADAR_FIELDS)).column_letter}{ws.max_row}"
