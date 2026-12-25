"""Export the delivery report as a monochrome Excel (.xlsx) file."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side

from src.core.staging import safe_atomic_write
from src.export.radar_sheet import add_radar_sheet

SHEET_NAME = "Watchlist News"
EVENT_SHEET_NAME = "Sự kiện Watchlist"

EVENT_FIELDS: list[tuple[str, str, int, bool]] = [
    ("last_date",           "Latest Time",          16, False),
    ("first_date",          "First Seen",           16, False),
    ("matched_entities",    "Core Entities",        20, False),
    ("headline",            "Representative Title", 48, True),
    ("time_sensitivity",    "Time Sensitivity",     16, False),
    ("sentiment",           "Consensus Sentiment",  18, False),
    ("independent_sources", "Indep. Sources",       14, False),
    ("total_articles",      "Articles",             10, False),
    ("sources_list",        "Outlets",              26, True),
    ("summary",             "Richest Summary",      64, True),
    ("latest_update",       "What Is New",          54, True),
    ("parallel_headlines",  "Source Framing",       60, True),
    ("implication",         "Market Implication",   46, True),
    ("url",                 "Primary URL",          38, False),
    ("event_id",            "Cluster ID",           18, False),
]

# DELIVERY contract: (key in the row dict, display label, column width, wrap text).
# Block order: location, classification (short, for scanning and filtering), source, long text, technical.
DELIVERY_FIELDS: list[tuple[str, str, int, bool]] = [
    ("date",             "Date",               16, False),
    ("matched_entities", "Matched Entities",   20, False),
    # Three columns that expose the recognition source, placed next to the entity column
    # where readers look. `Intent — LLM` is what the model recognized from meaning,
    # `Intent — Code` is what the hard dictionary matched. What appears only in the first
    # column is the value the model adds: sub-brands, industries inferred from context, and
    # macro themes without keywords.
    ("intent_llm",       "Intent — LLM",       28, True),
    ("intent_code",      "Intent — Code",      22, True),
    ("intent_source",    "Intent Source",      18, False),
    ("title",            "Title",              48, True),
    ("sentiment",        "Sentiment",          12, False),
    ("time_sensitivity", "Time Sensitivity",   16, False),
    ("gold_status",      "Gold Status",        14, False),
    ("source_domain",    "Source",             16, False),
    ("summary",          "Summary",            64, True),
    ("key_points",       "Key Points",         64, True),
    ("implication",      "Market Implication", 46, True),
    ("url",              "URL",                38, False),
    ("article_id",       "Article ID",         20, False),
]

# Enum → English label. Raw / unexpected values are preserved as-is.
SENTIMENT_EN = {"positive": "Positive", "negative": "Negative", "neutral": "Neutral"}
TIME_SENSITIVITY_EN = {
    "urgent": "Urgent", "today": "Today", "this_week": "This Week",
    "this_month": "This Month", "archive": "Archive",
}
GOLD_STATUS_EN = {"GOLD": "Full", "L1_ONLY": "Preliminary"}

_EN_MAPS = {
    "sentiment": SENTIMENT_EN,
    "time_sensitivity": TIME_SENSITIVITY_EN,
    "gold_status": GOLD_STATUS_EN,
}
_VN_MAPS = _EN_MAPS  # Backward compatibility alias

_HEADER_FONT = Font(bold=True)
_HEADER_BORDER = Border(bottom=Side(style="thin"))
_HEADER_ALIGN = Alignment(vertical="center", horizontal="left")
_WRAP_ALIGN = Alignment(vertical="top", wrap_text=True)
_PLAIN_ALIGN = Alignment(vertical="top")


def en_label(field: str, value) -> str:
    """Convert a technical enum value to its English display label.

    Args:
        field: Field name to convert.
        value: Internal value to look up.

    Returns:
        Matching display label, or the original value as a string if it is not mapped.
    """
    m = _EN_MAPS.get(field)
    if not m:
        return "" if value is None else str(value)
    return m.get(value, "" if value in (None, "") else str(value))


vn_label = en_label  # Backward compatibility alias


def _set_text(cell, value: str, *, align) -> None:
    """Set a plain text value in a cell to prevent formula injection.

    Args:
        cell: Worksheet cell.
        value: Text to store.
        align: Alignment applied to the cell.
    """
    cell.value = value
    cell.data_type = "s"
    cell.alignment = align


def _parse_date(s: str) -> datetime | date | None:
    """Parse a date or date-time string.

    Args:
        s: String in the form 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD'.

    Returns:
        A datetime when the time part is present, a date when only the date is present, otherwise None.
    """
    raw = (s or "").strip()
    if len(raw) >= 16:
        try:
            return datetime.strptime(raw[:16], "%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            pass
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def build_workbook(rows: list[dict]) -> Workbook:
    """Build the monochrome Excel workbook from the aggregated articles.

    Args:
        rows: Article data dicts keyed by DELIVERY_FIELDS.

    Returns:
        Formatted openpyxl Workbook.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    for col, (_key, label, width, _wrap) in enumerate(DELIVERY_FIELDS, start=1):
        cell = ws.cell(row=1, column=col)
        _set_text(cell, label, align=_HEADER_ALIGN)
        cell.font = _HEADER_FONT
        cell.border = _HEADER_BORDER
        ws.column_dimensions[cell.column_letter].width = width

    for r_i, row in enumerate(rows, start=2):
        for col, (key, _label, _width, wrap) in enumerate(DELIVERY_FIELDS, start=1):
            cell = ws.cell(row=r_i, column=col)
            align = _WRAP_ALIGN if wrap else _PLAIN_ALIGN
            raw = row.get(key, "")

            if key == "date":
                d = _parse_date(raw)
                if d is not None:
                    cell.value = d
                    cell.number_format = "yyyy-mm-dd hh:mm" if isinstance(d, datetime) else "yyyy-mm-dd"
                    cell.alignment = align
                else:
                    _set_text(cell, str(raw or ""), align=align)
                continue

            if key in _EN_MAPS:
                _set_text(cell, en_label(key, raw), align=align)
                continue

            _set_text(cell, "" if raw is None else str(raw), align=align)
            # Clickable link without the Hyperlink style, to stay monochrome.
            if key == "url" and str(raw or "").startswith(("http://", "https://")):
                cell.hyperlink = str(raw)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(DELIVERY_FIELDS)).column_letter}{max(ws.max_row, 1)}"
    return wb


def add_event_sheet(wb: Workbook, event_rows: list[dict], *, leading: bool = True) -> None:
    """Insert the monochrome event-grouped summary worksheet into `wb`.

    Keeps `wb.active` pointing to `Watchlist News` so downstream consumers reading `wb.active`
    continue receiving the flat 15-column article contract while analysts see `Sự kiện Watchlist`
    as the leading tab.

    Args:
        wb: Target openpyxl workbook.
        event_rows: Aggregated event dictionaries keyed by `EVENT_FIELDS`.
        leading: Place the worksheet at tab index 0 when True.
    """
    ws = wb.create_sheet(title=EVENT_SHEET_NAME, index=0 if leading else None)
    for col, (_key, label, width, _wrap) in enumerate(EVENT_FIELDS, start=1):
        cell = ws.cell(row=1, column=col)
        _set_text(cell, label, align=_HEADER_ALIGN)
        cell.font = _HEADER_FONT
        cell.border = _HEADER_BORDER
        ws.column_dimensions[cell.column_letter].width = width

    for r_i, row in enumerate(event_rows, start=2):
        for col, (key, _label, _width, wrap) in enumerate(EVENT_FIELDS, start=1):
            cell = ws.cell(row=r_i, column=col)
            align = _WRAP_ALIGN if wrap else _PLAIN_ALIGN
            raw = row.get(key, "")
            if key in ("last_date", "first_date"):
                d = _parse_date(str(raw or ""))
                if d is not None:
                    cell.value = d
                    cell.number_format = "yyyy-mm-dd hh:mm" if isinstance(d, datetime) else "yyyy-mm-dd"
                    cell.alignment = align
                else:
                    _set_text(cell, str(raw or ""), align=align)
                continue
            if key in ("independent_sources", "total_articles") and isinstance(raw, int):
                cell.value = raw
                cell.alignment = align
                continue
            if key in _EN_MAPS:
                _set_text(cell, en_label(key, raw), align=align)
                continue
            _set_text(cell, "" if raw is None else str(raw), align=align)
            if key == "url" and str(raw or "").startswith(("http://", "https://")):
                cell.hyperlink = str(raw)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(EVENT_FIELDS)).column_letter}{max(ws.max_row, 1)}"
    if SHEET_NAME in wb.sheetnames:
        wb.active = wb.sheetnames.index(SHEET_NAME)


def write_delivery_xlsx(path: str | Path, rows: list[dict],
                        radar_rows: list[dict] | None = None,
                        event_rows: list[dict] | None = None) -> tuple[Path, bool]:
    """Write the table to an Excel (.xlsx) file through a safe atomic write.

    Args:
        path: Target file path.
        rows: Article data dicts.
        radar_rows: Signal rows for the attention-radar sheet; empty or None adds no sheet.
        event_rows: Aggregated event rows for the leading `Sự kiện Watchlist` tab; None omits it.

    Returns:
        Tuple of the path actually written and the flag that the write fell back to a snapshot because of a lock.
    """
    wb = build_workbook(rows)
    if event_rows is not None:
        add_event_sheet(wb, event_rows, leading=True)
    if radar_rows:
        add_radar_sheet(wb, radar_rows)
    if SHEET_NAME in wb.sheetnames:
        wb.active = wb.sheetnames.index(SHEET_NAME)
    return safe_atomic_write(Path(path), wb.save, binary=True, fallback_on_lock=True)
