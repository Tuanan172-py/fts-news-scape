"""Động cơ DuckDB nhúng và bộ điều phối truy vấn Lakehouse cho fpts-market-intel."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    import duckdb
except ImportError:
    duckdb = None  # type: ignore[assignment]

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lakehouse_pit  # noqa: E402  (sibling module, ADR-0033)


# Production (FRA - Data/news, chỉ tin đã xử lý trọn vẹn, ADR-0030) đứng trước sandbox.
DEFAULT_SHORTCUT_NAMES = [
    "FRA - Data/news",
    "FRA_DataIngestion - news-data",
    "news-data",
]

THEMES_FILE = Path(__file__).resolve().parents[1] / "config" / "themes.json"

# Cột tối thiểu mà các lens cần; cột thiếu trong Parquet được bù NULL để chịu được lệch schema.
REQUIRED_COLUMNS: dict[str, str] = {
    "article_id": "VARCHAR",
    "url": "VARCHAR",
    "title": "VARCHAR",
    "source_domain": "VARCHAR",
    "published_at": "VARCHAR",
    "summary": "VARCHAR",
    "key_points": "VARCHAR[]",
    "implication": "VARCHAR",
    "sentiment": "VARCHAR",
    "time_sensitivity": "VARCHAR",
    "entities": "VARCHAR[]",
    "symbols": "VARCHAR[]",
    "intent_source": "VARCHAR",
    "gold_status": "VARCHAR",
    # Point-in-time and story columns (ADR-0033); NULL in partitions written before obt/2.
    "first_seen_at": "VARCHAR",
    "published_at_precision": "VARCHAR",
    "analyzed_at": "VARCHAR",
    "story_id": "VARCHAR",
    "story_role": "VARCHAR",
    "story_n_sources": "INTEGER",
}

NON_TICKER_3CHAR = frozenset({
    "GDP", "CPI", "PPI", "PMI", "FED", "ECB", "BOJ", "SBV", "SSC", "IMF", "ILO", "WHO", "WB", "ADB",
    "USD", "EUR", "JPY", "CNY", "VND", "GBP", "AUD", "SGD", "KRW", "THB",
    "CEO", "CFO", "COO", "CTO", "ETF", "IPO", "ROE", "ROA", "ROS", "EPS", "NIM", "CAR", "NPL",
    "OTC", "HNX", "VSD", "KRX", "GMT", "ICT", "UTC",
    "FDI", "ODA", "BOT", "PPP", "VAT", "CIT", "PIT", "WTO",
    "IOT", "ERP", "SJC", "TOP", "VIP", "HOT", "NEW", "PRO", "MAX", "MIN",
    "BDS", "KCN", "CCN", "XNK", "TTP", "EVN", "PVN", "TKV", "MOF", "MPI", "MOC", "MOT", "MOH",
    "DAU", "GIA", "VON", "VAY", "NOI", "MOI", "CAO", "TOT", "XAU", "LON", "NHO", "SAN",
    "TIN", "BAO", "NAM", "QUY", "DOT", "LAN",
})

_FORBIDDEN_SQL_KW_RE = re.compile(
    r"\b(DROP|DELETE|UPDATE|INSERT|MERGE|TRUNCATE|ALTER|CREATE|REPLACE|COPY|ATTACH|DETACH|"
    r"EXPORT|IMPORT|INSTALL|LOAD|PRAGMA|CALL|SET|RESET|USE|CHECKPOINT|VACUUM|FORCE|SECRET)\b",
    re.IGNORECASE,
)
_ALLOWED_RELATIONS = frozenset({
    "articles", "raw_articles", "article_entities", "article_entities_all", "unnest",
})
_SQL_PAREN_KEYWORDS = frozenset({
    "select", "where", "and", "or", "not", "in", "exists", "case", "when", "then", "else",
    "cast", "try_cast", "extract", "filter", "over", "partition", "by", "using", "values",
    "as", "on", "having", "limit", "offset", "distinct", "between", "from", "join",
})
_ALLOWED_SQL_FNS = frozenset({
    "count", "sum", "avg", "min", "max", "any_value", "arg_min", "arg_max", "first", "last",
    "median", "quantile", "quantile_cont", "quantile_disc", "stddev", "stddev_pop", "stddev_samp",
    "variance", "var_pop", "var_samp", "corr", "covar_pop", "regr_slope", "bool_or", "bool_and",
    "list", "array_agg", "string_agg", "group_concat", "array_length", "len", "length", "lower",
    "upper", "trim", "ltrim", "rtrim", "substr", "substring", "replace", "regexp_replace",
    "regexp_extract", "regexp_matches", "strip_accents", "split_part", "concat", "concat_ws",
    "coalesce", "nullif", "ifnull", "greatest", "least", "abs", "round", "floor", "ceil",
    "ceiling", "sqrt", "ln", "log", "log10", "exp", "pow", "power", "sign", "isnan", "isinf",
    "date_trunc", "date_part", "date_diff", "datediff", "date_sub", "date_add", "strftime",
    "strptime", "epoch", "year", "month", "day", "dayofweek", "isodow", "week", "quarter",
    "hour", "minute", "second", "now", "current_date", "current_timestamp", "today", "make_date",
    "row_number", "rank", "dense_rank", "ntile", "lag", "lead", "cume_dist", "percent_rank",
    "struct_pack", "json_extract", "json_extract_string", "list_contains", "array_to_string",
    "list_aggr", "list_filter", "list_transform", "list_sort", "list_distinct", "unnest",
    "chr", "ord", "ascii", "strpos", "instr", "position", "starts_with", "ends_with",
})
_CLAUSE_STOP_WORDS = frozenset({
    "where", "group", "having", "window", "qualify", "order", "limit", "offset",
    "union", "intersect", "except", "on", "using",
})


def _strip_sql_comments_and_strings(sql: str) -> tuple[str, str]:
    """Tách bỏ chú thích SQL, chặn hằng dollar-quoted và thay hằng chuỗi đơn bằng token kiểm tra.

    Args:
        sql: Câu lệnh SQL thô từ người gọi.

    Returns:
        Bộ `(with_str_tokens, without_strings)` đã xoá chú thích `--` và `/* ... */`
        đồng thời bóc dấu nháy kép quanh định danh để chống lách luật kiểu `"COPY"`.

    Raises:
        ValueError: Khi phát hiện hằng chuỗi dollar-quoted (`$$...$$` hoặc `$tag$...$tag$`).
    """
    out_tokens: list[str] = []
    out_nostr: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out_tokens.append(" ")
            out_nostr.append(" ")
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            out_tokens.append(" ")
            out_nostr.append(" ")
            continue
        if ch == "$":
            m_dq = re.match(r"^\$[A-Za-z0-9_]*\$", sql[i:])
            if m_dq:
                raise ValueError(
                    "Chỉ cho phép truy vấn đọc dữ liệu nội bộ, cấm hằng chuỗi dollar-quoted ($$)"
                )
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'" and i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                if sql[i] == "'":
                    i += 1
                    break
                i += 1
            out_tokens.append(" '__STR__' ")
            out_nostr.append(" ")
            continue
        if ch == '"':
            i += 1
            ident: list[str] = []
            while i < n:
                if sql[i] == '"' and i + 1 < n and sql[i + 1] == '"':
                    ident.append('"')
                    i += 2
                    continue
                if sql[i] == '"':
                    i += 1
                    break
                ident.append(sql[i])
                i += 1
            word = "".join(ident)
            out_tokens.append(f" {word} ")
            out_nostr.append(f" {word} ")
            continue
        out_tokens.append(ch)
        out_nostr.append(ch)
        i += 1
    return "".join(out_tokens), "".join(out_nostr)


def _check_from_segments_allowlist(with_str: str, allowed_rels: set[str]) -> None:
    """Chặn mọi hằng chuỗi đường dẫn tệp và bảng ngoài danh sách cho phép trong mệnh đề FROM/JOIN.

    Args:
        with_str: Chuỗi SQL đã thay hằng chuỗi đơn thành `'__STR__'`.
        allowed_rels: Tập tên bảng/view và CTE nội bộ được phép truy vấn.

    Raises:
        ValueError: Khi mệnh đề FROM/JOIN chứa hằng chuỗi tệp hoặc bảng không hợp lệ.
    """
    tokens = re.findall(r"'__STR__'|[(),;]|[A-Za-z_][A-Za-z0-9_.]*", with_str)
    n = len(tokens)
    idx = 0
    while idx < n:
        low = tokens[idx].lower()
        if low in ("from", "join"):
            # Skip EXTRACT(... FROM ...) or TRIM(... FROM ...) where FROM is inside scalar parens
            # followed by an expression rather than a relation only when preceded by EXTRACT/TRIM;
            # check relation tokens until clause boundary at the current parenthesis depth.
            idx += 1
            base_depth = 0
            expect_rel = True
            while idx < n:
                tok = tokens[idx]
                tlow = tok.lower()
                if tok == "(":
                    next_low = tokens[idx + 1].lower() if idx + 1 < n else ""
                    if next_low in ("select", "with"):
                        # Skip nested subquery; the outer loop will inspect its inner FROM later.
                        sub_depth = 1
                        idx += 1
                        while idx < n and sub_depth > 0:
                            if tokens[idx] == "(":
                                sub_depth += 1
                            elif tokens[idx] == ")":
                                sub_depth -= 1
                            idx += 1
                        expect_rel = False
                        continue
                    base_depth += 1
                    idx += 1
                    continue
                if tok == ")":
                    if base_depth == 0:
                        break
                    base_depth -= 1
                    idx += 1
                    continue
                if base_depth == 0 and (tok == ";" or tlow in _CLAUSE_STOP_WORDS or tlow == "join" or tlow in (
                    "inner", "left", "right", "full", "cross", "natural",
                )):
                    break
                if tok == "'__STR__'":
                    raise ValueError(
                        "Chỉ cho phép truy vấn đọc dữ liệu nội bộ, cấm đọc đường dẫn tệp trực tiếp trong FROM/JOIN"
                    )
                if tok == ",":
                    expect_rel = True
                    idx += 1
                    continue
                if expect_rel and re.match(r"^[A-Za-z_]", tok):
                    if tlow not in allowed_rels and tlow not in ("lateral",):
                        raise ValueError(
                            f"Chỉ cho phép truy vấn đọc dữ liệu trên bảng nội bộ, cấm nguồn: {tok}"
                        )
                    if tlow != "lateral":
                        expect_rel = False
                idx += 1
            continue
        idx += 1


def _validate_readonly_sql(sql: str) -> None:
    """Kiểm định allowlist nghiêm ngặt câu lệnh SQL chỉ đọc trên các view nội bộ của phiên DuckDB.

    Args:
        sql: Câu lệnh SQL cần kiểm tra.

    Raises:
        ValueError: Khi câu lệnh rỗng, ghép nhiều lệnh, không bắt đầu bằng SELECT/WITH,
            gọi hàm ngoài danh sách cho phép hoặc tham chiếu tệp/bảng ngoài.
    """
    if not sql or not sql.strip():
        raise ValueError("Chỉ cho phép truy vấn đọc dữ liệu (câu lệnh rỗng)")
    expanded = sql.replace("{articles}", "raw_articles").replace("{entities}", "article_entities")
    with_str, no_str = _strip_sql_comments_and_strings(expanded)
    trimmed = no_str.strip()
    if trimmed.endswith(";"):
        trimmed = trimmed[:-1].strip()
    if ";" in trimmed:
        raise ValueError("Chỉ cho phép truy vấn đọc dữ liệu đơn lẻ, cấm ghép nhiều câu lệnh SQL")
    m_kw = _FORBIDDEN_SQL_KW_RE.search(trimmed)
    if m_kw:
        raise ValueError(
            f"Chỉ cho phép truy vấn đọc dữ liệu, cấm từ khóa: {m_kw.group(1).upper()}"
        )
    if not re.match(r"^(?:SELECT|WITH)\b", trimmed, re.IGNORECASE):
        raise ValueError("Chỉ cho phép truy vấn đọc dữ liệu bắt đầu bằng SELECT hoặc WITH")

    cte_names = {
        m.lower()
        for m in re.findall(r"\bWITH\s+(?:RECURSIVE\s+)?([A-Za-z_]\w*)\s+AS\s*\(", trimmed, re.IGNORECASE)
    } | {
        m.lower()
        for m in re.findall(r",\s*([A-Za-z_]\w*)\s+AS\s*\(\s*(?:SELECT|WITH)\b", trimmed, re.IGNORECASE)
    }

    for fn_name in re.findall(r"\b([A-Za-z_]\w*)\s*\(", trimmed):
        flow = fn_name.lower()
        if flow not in _ALLOWED_SQL_FNS and flow not in _SQL_PAREN_KEYWORDS and flow not in cte_names:
            raise ValueError(
                f"Chỉ cho phép truy vấn đọc dữ liệu nội bộ, cấm hàm ngoài danh sách an toàn: {fn_name.upper()}"
            )

    # Extract EXTRACT(... FROM col) / TRIM(... FROM col) before scanning relation FROM clauses.
    rel_scan = re.sub(
        r"\b(?:EXTRACT|TRIM)\s*\([^()]*\)",
        " ",
        with_str,
        flags=re.IGNORECASE,
    )
    _check_from_segments_allowlist(rel_scan, set(_ALLOWED_RELATIONS) | cte_names)


def check_python_environment(custom_root: str | Path | None = None) -> dict[str, Any]:
    """Kiểm tra trình thông dịch Python, thư viện `duckdb`/`pyarrow` và đường dẫn Lakehouse.

    Args:
        custom_root: Đường dẫn Lakehouse tùy chọn để kiểm tra kèm.

    Returns:
        Từ điển chẩn đoán môi trường kèm danh sách trình thông dịch thay thế nếu thiếu `duckdb`.
    """
    import shutil
    import subprocess

    pyarrow_ver: str | None = None
    try:
        import pyarrow as _pa
        pyarrow_ver = getattr(_pa, "__version__", "installed")
    except ImportError:
        pyarrow_ver = None

    lakehouse_root: str | None = None
    lakehouse_err: str | None = None
    try:
        lakehouse_root = str(resolve_lakehouse_root(custom_root))
    except FileNotFoundError as exc:
        lakehouse_err = str(exc).splitlines()[0]

    candidates: list[str] = []
    if duckdb is None:
        probe_paths = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python313" / "python.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python" / "Python312" / "python.exe",
            Path("C:/venvs/news-scape/Scripts/python.exe"),
        ]
        py_launcher = shutil.which("py")
        if py_launcher:
            probe_paths.append(Path(py_launcher))
        for cand in probe_paths:
            if not cand.exists():
                continue
            cmd = [str(cand), "-3.13", "-c", "import duckdb; print(duckdb.__version__)"] if cand.stem.lower() == "py" else [
                str(cand), "-c", "import duckdb; print(duckdb.__version__)"
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
                if proc.returncode == 0:
                    candidates.append(" ".join(cmd[:-2]))
            except OSError:
                continue

    return {
        "ok": duckdb is not None,
        "executable": sys.executable,
        "python_version": sys.version.split()[0],
        "duckdb_version": getattr(duckdb, "__version__", None) if duckdb is not None else None,
        "pyarrow_version": pyarrow_ver,
        "lakehouse_root": lakehouse_root,
        "lakehouse_error": lakehouse_err,
        "fallback_interpreters": candidates,
    }


def _fold_vn(text: str) -> str:
    """Chuẩn hoá chữ thường, bỏ dấu thanh và chuyển đ -> d cho đối sánh tiếng Việt."""
    s = unicodedata.normalize("NFD", (text or "").lower().replace("đ", "d"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.split())


def _sql_fold_expr(expr: str) -> str:
    """Biểu thức DuckDB chuẩn hoá tiếng Việt không dấu tương ứng với `_fold_vn`."""
    return f"regexp_replace(replace(lower(strip_accents(coalesce({expr}, ''))), 'đ', 'd'), '\\s+', ' ', 'g')"


def request_priority_refresh(
    target: str,
    *,
    reason: str = "analyst_on_demand",
    ops_db: str | Path | None = None,
) -> dict[str, Any]:
    """Ghi tín hiệu yêu cầu làm tươi ưu tiên vào `ops.db` để `ops_daemon` xử lý tuần tự.

    Args:
        target: Mã cổ phiếu, thực thể hoặc chủ đề cần ưu tiên.
        reason: Lý do yêu cầu.
        ops_db: Đường dẫn `ops.db`; mặc định lấy từ `MONOCLE_DATA_DIR/ops.db`.

    Returns:
        Từ điển xác nhận trạng thái ghi nhận yêu cầu.
    """
    clean_target = (target or "").strip()
    if not clean_target:
        raise ValueError("target không được rỗng")
    base_dir = Path(os.environ.get("MONOCLE_DATA_DIR", "C:/data/news-scape"))
    db_file = Path(ops_db) if ops_db else (base_dir / "ops.db")
    db_file.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone(timedelta(hours=7))).isoformat(timespec="seconds")
    conn = sqlite3.connect(db_file, timeout=15)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ops_priority_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target TEXT NOT NULL,
                reason TEXT,
                requested_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                fulfilled_wave_id TEXT
            )
            """
        )
        cur = conn.execute(
            "INSERT INTO ops_priority_requests (target, reason, requested_at, status) "
            "VALUES (?, ?, ?, 'pending')",
            (clean_target, reason, ts),
        )
        req_id = cur.lastrowid
        has_events = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ops_events'"
        ).fetchone()
        if has_events:
            conn.execute(
                "INSERT INTO ops_events (ts, kind, level, actor, message, data_json) "
                "VALUES (?, 'priority.requested', 'info', 'lakehouse_client', ?, ?)",
                (
                    ts,
                    f"Yêu cầu làm tươi ưu tiên cho {clean_target}",
                    json.dumps({"request_id": req_id, "target": clean_target, "reason": reason}, ensure_ascii=False),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return {
        "status": "queued",
        "request_id": req_id,
        "target": clean_target,
        "reason": reason,
        "requested_at": ts,
        "ops_db": str(db_file),
    }

MACRO_KINDS = ("MACRO_THEME", "MACRO_GEO", "INSTITUTION", "ASSET_CLASS", "INDEX")
SECTOR_KINDS = ("IND_GICS1", "IND_GICS2", "IND_GICS3")
Z_SD_FLOOR = 0.5
MIN_DAY_ARTICLES_FOR_PULSE = 5
BUZZ_MIN_ARTICLES = 3
BUZZ_MIN_BASELINE_DAYS = 7
DENSE_MIN_ARTICLES_PER_DAY = 50
ATC_CUTOFF = "14:45"
URGENCY_WEIGHTS = {"urgent": 1.5, "today": 1.2, "this_week": 0.6, "this_month": 0.2, "archive": 0.2}
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def load_regime_start(path: Path | None = None) -> date | None:
    """Đọc mốc đổi chế độ gán thực thể từ `config/regimes.json` hoặc `NEWS_ENTITY_REGIME_FROM`.

    Args:
        path: Đường dẫn tệp JSON; mặc định là `config/regimes.json` của plugin.

    Returns:
        Ngày bắt đầu chế độ gán thực thể hiện hành, hoặc None khi không khai báo.
    """
    env = os.environ.get("NEWS_ENTITY_REGIME_FROM")
    if env is not None:
        return _to_date(env) if env.strip() else None
    p = path or CONFIG_DIR / "regimes.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _to_date((data.get("entity_extraction") or {}).get("from"))


def load_universes(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Đọc các rổ mã (`vn30`, `vn100`...) dùng cho tham số `--universe`.

    Args:
        path: Đường dẫn tệp JSON; mặc định là `config/universes.json` của plugin.

    Returns:
        Từ điển tên rổ (chữ thường) sang `{"source", "as_of", "tickers"}`; rỗng khi thiếu tệp.
    """
    p = path or CONFIG_DIR / "universes.json"
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k.lower(): v for k, v in (data.get("universes") or {}).items()}


def load_universe_policy(path: Path | None = None) -> dict[str, Any]:
    """Đọc lịch rà soát rổ (`review_policy`) và cờ theo dõi (`watch_flags`) của `universes.json`.

    Args:
        path: Đường dẫn tệp JSON; mặc định là `config/universes.json` của plugin.

    Returns:
        `{"review_policy": {...}, "watch_flags": {...}}`; các khoá rỗng khi thiếu tệp.
    """
    p = path or CONFIG_DIR / "universes.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"review_policy": {}, "watch_flags": {}}
    return {"review_policy": data.get("review_policy") or {}, "watch_flags": data.get("watch_flags") or {}}


def _first_monday(year: int, month: int) -> date:
    """Trả thứ Hai đầu tiên của tháng, ước lượng ngày rổ mới có hiệu lực."""
    d = date(year, month, 1)
    return d + timedelta(days=(7 - d.weekday()) % 7)


def universe_review_info(entry: dict[str, Any], policy: dict[str, Any],
                         flags: dict[str, str] | None = None, today: date | None = None) -> dict[str, Any]:
    """Đánh giá độ cũ của một rổ so với lịch rà soát định kỳ của HOSE.

    Args:
        entry: Mục rổ trong `universes.json` (`source`, `as_of`, `tickers`).
        policy: `review_policy` của tệp cấu hình.
        flags: `watch_flags` (mã cần kiểm tra thêm).
        today: Ngày tham chiếu; mặc định là hôm nay theo giờ Việt Nam.

    Returns:
        Từ điển gồm `as_of`, `last_effective`, `next_effective`, `stale`, `review_window` và `warnings`.
    """
    today = today or datetime.now(timezone(timedelta(hours=7))).date()
    as_of = _to_date(entry.get("as_of"))
    months = sorted(policy.get("effective_months") or [])
    review_months = sorted(policy.get("periodic_review_months") or [])
    announce_day = int(policy.get("announce_from_day") or 15)
    effective = sorted(_first_monday(y, m) for y in (today.year - 1, today.year, today.year + 1) for m in months)
    last_eff = max((d for d in effective if d <= today), default=None)
    next_eff = min((d for d in effective if d > today), default=None)
    warnings: list[str] = []
    is_official = entry.get("source") not in ("market_cap_proxy", None, "")
    stale = bool(last_eff and (as_of is None or as_of < last_eff))
    if stale:
        warnings.append(f"Danh sách rổ lập ngày {as_of or 'không rõ'} cũ hơn kỳ cơ cấu có hiệu lực {last_eff}; cập nhật trước khi kết luận.")
    in_window = any(today.month == m and today.day >= announce_day for m in review_months)
    if in_window and next_eff:
        warnings.append(f"Đang trong kỳ rà soát định kỳ; rổ mới dự kiến hiệu lực khoảng {next_eff}.")
    if not is_official:
        warnings.append("Rổ là proxy vốn hóa, không phải danh sách chính thức của HOSE.")
    for code, note in (flags or {}).items():
        if code.upper() in {str(t).upper() for t in entry.get("tickers") or []}:
            warnings.append(f"{code}: {note}")
    return {"as_of": as_of, "last_effective": last_eff, "next_effective": next_eff,
            "stale": stale, "review_window": in_window, "warnings": warnings}

def published_precision(published_at: str | None) -> str:
    """Phân loại độ chính xác của mốc xuất bản nguồn, cùng quy tắc với `src.lakehouse.ingest`.

    Args:
        published_at: Chuỗi ISO 8601 hoặc None.

    Returns:
        `missing`, `date` (không có giờ, hoặc đúng 00:00) hoặc `datetime`.
    """
    raw = (published_at or "").strip()
    if len(raw) < 10:
        return "missing"
    time_part = raw[11:19] if len(raw) >= 16 else ""
    return "date" if not time_part or time_part in ("00:00:00", "00:00") else "datetime"


def normalize_cutoff(cutoff: str | None) -> str | None:
    """Chuẩn hoá mốc cắt point-in-time về ISO có múi giờ Việt Nam.

    Args:
        cutoff: `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM[:SS]` (hiểu là giờ ICT) hoặc chuỗi có múi giờ.

    Returns:
        Chuỗi ISO có offset, hoặc None khi không đặt.

    Raises:
        ValueError: Nếu chuỗi không đọc được.
    """
    if not cutoff:
        return None
    dt = datetime.fromisoformat(cutoff.strip().replace(" ", "T"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=7)))
    return dt.isoformat(timespec="seconds")


_REP_ORDER_SQL = (
    "struct_pack("
    "c := CASE WHEN coalesce(story_role, 'canonical') = 'copy' THEN 1 ELSE 0 END, "
    "e := CASE WHEN is_enriched THEN 0 ELSE 1 END, "
    "p := CASE WHEN coalesce(published_at_precision, 'datetime') = 'date' THEN 1 ELSE 0 END, "
    "r := -(length(coalesce(summary, '')) + length(coalesce(implication, ''))), "
    "t := coalesce(published_at, ''), "
    "i := coalesce(article_id, '')"
    ")"
)
_FIRST_ORDER_SQL = (
    "struct_pack("
    "p := CASE WHEN coalesce(published_at_precision, 'datetime') = 'date' THEN 1 ELSE 0 END, "
    "t := coalesce(published_at, ''), "
    "i := coalesce(article_id, '')"
    ")"
)
_LAST_ORDER_SQL = (
    "struct_pack("
    "p := CASE WHEN coalesce(published_at_precision, 'datetime') = 'date' THEN 0 ELSE 1 END, "
    "a := coalesce(CAST(available_at AS VARCHAR), coalesce(published_at, '')), "
    "t := coalesce(published_at, ''), "
    "i := coalesce(article_id, '')"
    ")"
)

STORY_COLUMNS = f"""
    story_key,
    arg_min(article_id, {_REP_ORDER_SQL}) AS article_id,
    arg_min(title, {_REP_ORDER_SQL}) AS title,
    min(published_at) AS first_published,
    max(published_at) AS last_published,
    count(*) AS n_articles,
    count(DISTINCT source_domain) AS n_sources,
    greatest(
        count(DISTINCT source_domain) FILTER (WHERE coalesce(story_role, 'canonical') <> 'copy'),
        CASE WHEN count(*) > 0 THEN 1 ELSE 0 END
    ) AS n_independent_sources,
    list(DISTINCT source_domain ORDER BY source_domain) AS sources,
    arg_min(source_domain, {_FIRST_ORDER_SQL}) AS first_source,
    arg_min(url, {_REP_ORDER_SQL}) AS url,
    arg_min(summary, {_REP_ORDER_SQL}) AS summary,
    arg_min(key_points, {_REP_ORDER_SQL}) AS key_points,
    arg_min(implication, {_REP_ORDER_SQL}) AS implication,
    arg_min(sentiment, {_REP_ORDER_SQL}) AS sentiment,
    arg_min(time_sensitivity, {_REP_ORDER_SQL}) AS time_sensitivity,
    bool_or(is_hot) AS is_hot,
    bool_or(is_urgent) AS is_urgent,
    arg_max(article_id, {_LAST_ORDER_SQL}) AS latest_article_id,
    arg_max(title, {_LAST_ORDER_SQL}) AS latest_title,
    arg_max(summary, {_LAST_ORDER_SQL}) AS latest_summary,
    arg_max(source_domain, {_LAST_ORDER_SQL}) AS latest_source,
    list(
        struct_pack(
            source := source_domain,
            published_at := published_at,
            title := title,
            sentiment := sentiment,
            role := coalesce(story_role, 'canonical')
        )
        ORDER BY published_at, article_id
    ) AS headlines
"""


def resolve_lakehouse_root(custom_root: str | Path | None = None) -> Path:
    """Xác định đường dẫn thư mục Lakehouse cục bộ theo giao thức Auto-Discovery 3 cấp.

    Args:
        custom_root: Đường dẫn ghi đè nếu được chỉ định trực tiếp.

    Returns:
        Đường dẫn Path tới thư mục gốc Lakehouse chứa _manifest/latest.json.

    Raises:
        FileNotFoundError: Khi không thể tự động nhận diện thư mục Lakehouse.
    """
    if custom_root:
        p = Path(custom_root).resolve()
        if (p / "_manifest" / "latest.json").exists():
            return p
        raise FileNotFoundError(f"Không tìm thấy _manifest/latest.json tại: {p}")

    # NEWS_SCAPE_PUBLISH_DIR là đích ghi của pipeline (sandbox), không phải nguồn đọc ưu tiên:
    # chỉ dùng làm phương án cuối khi không dò được kho Production.
    for var in ("NEWS_DATA_ROOT", "NEWS_SCAPE_RESEARCH_DB_DIR"):
        env_root = os.environ.get(var)
        if env_root:
            p = Path(env_root).resolve()
            if (p / "_manifest" / "latest.json").exists():
                return p

    home = Path.home()
    candidate_dirs = [
        home / "OneDrive - fpts.com.vn" / "Shortcuts",
        home / "OneDrive - fpts.com.vn",
        home / "OneDrive" / "Shortcuts",
        home / "OneDrive",
        home,
    ]

    for name in DEFAULT_SHORTCUT_NAMES:
        for base in candidate_dirs:
            candidate = base / name
            if (candidate / "_manifest" / "latest.json").exists():
                return candidate.resolve()

    publish_dir = os.environ.get("NEWS_SCAPE_PUBLISH_DIR")
    if publish_dir and (Path(publish_dir) / "_manifest" / "latest.json").exists():
        return Path(publish_dir).resolve()

    for entry in home.glob("OneDrive*/**/_manifest/latest.json"):
        return entry.parent.parent.resolve()

    raise FileNotFoundError(
        "Không thể tự động tìm thấy thư mục Lakehouse (FRA_DataIngestion - news-data).\n"
        "Vui lòng thiết lập biến môi trường NEWS_DATA_ROOT hoặc tạo Shortcut từ SharePoint:\n"
        "https://fptscomvn.sharepoint.com/sites/FRA_DataIngestion"
    )


def load_themes(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Đọc từ điển chủ đề (theme) do analyst cấu hình.

    Args:
        path: Đường dẫn tệp JSON; mặc định là `config/themes.json` của plugin.

    Returns:
        Từ điển `theme_key -> {label, group, entities, keywords}`; rỗng nếu thiếu tệp.
    """
    p = path or THEMES_FILE
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return data.get("themes", {})


def _to_date(value: str | date | None) -> date | None:
    """Chuyển chuỗi ISO `YYYY-MM-DD` thành `date`, giữ nguyên None."""
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _starts_before(start: date, dense_from: date | None) -> bool:
    """Cho biết cửa sổ bắt đầu ở `start` có lùi quá mốc dữ liệu đủ dày `dense_from` hay không."""
    return bool(dense_from and start < dense_from)


def _ratio(a: float | None, b: float | None) -> float | None:
    """Trả `a / b` làm tròn 2 chữ số, None khi mẫu bằng 0 hoặc thiếu."""
    if a is None or not b:
        return None
    return round(a / b, 2)


def _percentile_rank(value: float | None, sample: list[float]) -> float | None:
    """Tính phân vị (0-100) của `value` trong `sample` theo tỷ lệ phần tử nhỏ hơn hoặc bằng."""
    if value is None or not sample:
        return None
    return round(100.0 * sum(1 for s in sample if s <= value) / len(sample), 1)


class NewsLakehouseClient:
    """Client giao tiếp với Lakehouse qua DuckDB nhúng trên máy trạm cục bộ.

    Phiên DuckDB dựng sẵn hai view: `articles` (OBT kèm `pub_date`, `story_key`, `sent_score`,
    `is_hot`) và `article_entities` (dạng dài `article_id, entity_id, kind`, hợp nhất cột
    `entities` và `symbols`).

    Attributes:
        root: Đường dẫn tới thư mục Lakehouse.
        con: Phiên kết nối DuckDB in-memory.
        themes: Từ điển chủ đề đọc từ `config/themes.json`.
    """

    def __init__(
        self,
        root: str | Path | None = None,
        themes_path: Path | None = None,
        *,
        include_mentions: bool = False,
        master_db: str | Path | None = "auto",
        cutoff: str | None = None,
        cache: bool = False,
    ) -> None:
        """Khởi tạo phiên kết nối DuckDB nhúng và dựng các view phân tích.

        Args:
            root: Đường dẫn gốc Lakehouse (nếu None sẽ tự động dò tìm).
            themes_path: Tệp từ điển chủ đề tùy chọn.
            include_mentions: Khi True, bao gồm cả thực thể `mentioned` và `CODE_ONLY`.
            master_db: Đường dẫn `news_research_master.db` để đọc gộp Intraday Delta (`'auto'` hoặc `None`).
            cutoff: Mốc point-in-time ICT `YYYY-MM-DDTHH:MM[:SS]`; chỉ giữ bài có `available_at` trước mốc.
            cache: Khi True, đọc/ghi bảng đã dựng vào tệp cache cục bộ (ADR-0033 D6).

        Raises:
            RuntimeError: Nếu chưa cài đặt thư viện duckdb.
            FileNotFoundError: Nếu không tìm thấy thư mục Lakehouse.
        """
        if duckdb is None:
            env_diag = check_python_environment(root if isinstance(root, (str, Path)) else None)
            hint = (
                f" Gợi ý trình thông dịch có sẵn duckdb: {env_diag['fallback_interpreters'][0]}"
                if env_diag.get("fallback_interpreters")
                else ""
            )
            raise RuntimeError(
                f"Chưa cài đặt thư viện 'duckdb' trên {sys.executable}. "
                f"Vui lòng chạy: pip install duckdb.{hint}"
            )
        self._explicit_root = root is not None
        self.root = resolve_lakehouse_root(root)
        self.include_mentions = bool(include_mentions)
        self.master_db_path = self._resolve_master_db(master_db)
        self.intraday_delta_rows = 0
        self.con = duckdb.connect(database=":memory:")
        try:
            self.con.execute("SET TimeZone = 'Asia/Ho_Chi_Minh'")
        except Exception:  # noqa: BLE001
            try:
                self.con.execute("SET TimeZone = 'Asia/Bangkok'")
            except Exception:  # noqa: BLE001
                pass
        self.themes = load_themes(themes_path)
        self.regime_from = load_regime_start()
        self.universes = load_universes()
        self._universe_policy = load_universe_policy()
        self._catalog_tickers = self._load_catalog_tickers()
        self._range_cache: dict[str, Any] | None = None
        self._materialized = False
        self._external_locked = False
        self.cutoff = normalize_cutoff(cutoff)
        self.calendar = lakehouse_pit.load_trading_calendar()
        self.cache_hit = False
        self._open_session(cache)

    def _load_catalog_tickers(self) -> set[str] | None:
        """Đọc danh sách mã cổ phiếu niêm yết hợp lệ từ `_catalog/entities.json` nếu có."""
        if self.root is None:
            return None
        cat_file = self.root / "_catalog" / "entities.json"
        if not cat_file.is_file():
            return None
        try:
            data = json.loads(cat_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        tickers: set[str] = set()
        items = data.get("entities") if isinstance(data, dict) else data
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, dict):
                    eid = str(entry.get("entity_id") or entry.get("id") or "").upper()
                else:
                    eid = str(entry).upper()
                if eid.startswith("TICKER:") and len(eid) > 7:
                    tickers.add(eid.split(":", 1)[1])
        elif isinstance(data, dict):
            for k in data:
                up = str(k).upper()
                if up.startswith("TICKER:") and len(up) > 7:
                    tickers.add(up.split(":", 1)[1])
        return tickers if len(tickers) >= 50 else None

    def _open_session(self, cache: bool) -> None:
        """Dựng view, ưu tiên đọc bảng đã dựng từ cache cục bộ khi khoá cache khớp.

        Args:
            cache: Có dùng cache cục bộ hay không.
        """
        key = path = live_key = live_path = None
        if cache and self.root is not None and os.environ.get("NEWS_LAKEHOUSE_DISABLE_CACHE") != "1":
            key = lakehouse_pit.cache_key(self.root, None, self.master_db_path, {
                "cutoff": self.cutoff, "calendar": self.calendar["sha"]})
            path = lakehouse_pit.cache_path(self.root, "cutoff" if self.cutoff else "live")
            meta = lakehouse_pit.attach_cache(self.con, path, key)
            if meta is not None:
                self.cache_hit = True
                self._materialized = True
                self.intraday_delta_rows = int(meta.get("intraday_delta_rows") or 0)
                self._entity_view()
                return
            if self.cutoff:
                live_key = lakehouse_pit.cache_key(self.root, None, self.master_db_path, {
                    "cutoff": None, "calendar": self.calendar["sha"]})
                live_path = lakehouse_pit.cache_path(self.root, "live")
                base_meta = lakehouse_pit.hydrate_cutoff_from_live(self.con, live_path, live_key, self.cutoff)
                if base_meta is not None:
                    self.intraday_delta_rows = int(base_meta.get("intraday_delta_rows") or 0)
                    self._entity_view()
                    self._materialize()
                    lakehouse_pit.save_cache(self.con, path, key,
                                             {"intraday_delta_rows": self.intraday_delta_rows})
                    return
        self._build_views()
        if key and path:
            self._materialize()
            lakehouse_pit.save_cache(self.con, path, key,
                                     {"intraday_delta_rows": self.intraday_delta_rows})

    def _materialize(self) -> None:
        """Nạp `raw_articles`, `articles`, `article_entities_all` và `article_entities` vào bảng tạm một lần.

        Các lens lặp nhiều truy vấn (`themes`, `buzz`, `brief`, `query_custom_sql`) gọi hàm này để
        tránh quét lại hàng trăm tệp Parquet và cho phép khoá truy cập tệp ngoài an toàn.
        """
        if self._materialized:
            return
        for name in ("raw_articles", "articles", "article_entities_all"):
            self.con.execute(f"CREATE OR REPLACE TEMP TABLE _mat_{name} AS SELECT * FROM {name}")
        keep = "" if self.include_mentions else "WHERE role = 'primary' AND provenance <> 'CODE_ONLY'"
        self.con.execute(
            f"CREATE OR REPLACE TEMP TABLE _mat_article_entities AS SELECT * FROM _mat_article_entities_all {keep}")
        for name in ("article_entities", "article_entities_all", "articles", "raw_articles"):
            self.con.execute(f"DROP VIEW IF EXISTS {name}")
        for name in ("raw_articles", "articles", "article_entities_all", "article_entities"):
            self.con.execute(f"ALTER TABLE _mat_{name} RENAME TO {name}")
        self._materialized = True

    def _lock_external_access(self) -> None:
        """Nạp toàn bộ bảng phiên vào bộ nhớ và tắt hẳn `enable_external_access` của DuckDB."""
        if self._external_locked:
            return
        if self.cache_hit:
            for name in ("raw_articles", "articles", "article_entities_all"):
                self.con.execute(f"CREATE OR REPLACE TEMP TABLE _lock_{name} AS SELECT * FROM {name}")
            keep = "" if self.include_mentions else "WHERE role = 'primary' AND provenance <> 'CODE_ONLY'"
            self.con.execute(
                f"CREATE OR REPLACE TEMP TABLE _lock_article_entities AS SELECT * FROM _lock_article_entities_all {keep}"
            )
            for name in ("article_entities", "article_entities_all", "articles", "raw_articles"):
                self.con.execute(f"DROP VIEW IF EXISTS {name}")
            try:
                self.con.execute("DETACH lhcache")
            except Exception:  # noqa: BLE001
                pass
            for name in ("raw_articles", "articles", "article_entities_all", "article_entities"):
                self.con.execute(f"ALTER TABLE _lock_{name} RENAME TO {name}")
        else:
            self._materialize()
        self.con.execute("DROP VIEW IF EXISTS parquet_articles")
        self.con.execute("SET enable_external_access = false")
        self._external_locked = True

    def _resolve_master_db(self, master_db: str | Path | None) -> Path | None:
        """Xác định đường dẫn `news_research_master.db` cục bộ cho cầu nối Intraday Delta."""
        if master_db is None or os.environ.get("NEWS_LAKEHOUSE_DISABLE_DELTA") == "1":
            return None
        if master_db != "auto":
            p = Path(master_db)
            return p if p.is_file() else None
        env_master = os.environ.get("NEWS_MASTER_DB_PATH")
        if env_master:
            p = Path(env_master)
            return p if p.is_file() else None
        if self._explicit_root:
            return None
        candidate = Path(os.environ.get("MONOCLE_DATA_DIR", "C:/data/news-scape")) / "research_db" / "news_research_master.db"
        return candidate if candidate.is_file() else None

    @property
    def parquet_glob(self) -> str:
        """Trả về đường dẫn mẫu khớp tất cả các phân vùng Parquet."""
        return (self.root / "parquet" / "articles" / "*" / "*" / "*.parquet").as_posix()

    def _load_intraday_delta(self, max_parquet_date: str | None) -> bool:
        """Đọc Read-Only các bài mới từ `news_research_master.db` chưa kịp xuất Parquet."""
        if self.master_db_path is None or not self.master_db_path.is_file():
            return False
        cutoff = (max_parquet_date or "")[:10]
        try:
            sq = sqlite3.connect(f"file:{self.master_db_path.as_posix()}?mode=ro", uri=True, timeout=5)
        except sqlite3.Error:
            return False
        try:
            cols_info = {r[1] for r in sq.execute("PRAGMA table_info(article_entities)")}
            has_role = "role" in cols_info and "provenance" in cols_info
            where_sql = "WHERE published_date >= ?" if cutoff else ""
            params_sq = (cutoff,) if cutoff else ()
            art_rows = sq.execute(
                f"SELECT article_id, url, title, source_domain, published_at, fetched_at, "
                f"published_date, summary, key_points_json, implication, sentiment, "
                f"time_sensitivity, symbols, entity_source, analysis_at "
                f"FROM articles {where_sql}",
                params_sq,
            ).fetchall()
            story_map: dict[str, tuple] = {}
            try:
                story_map = {r[0]: r[1:] for r in sq.execute(
                    "SELECT article_id, story_id, story_role, n_sources FROM article_story")}
            except sqlite3.Error:
                story_map = {}
            if not art_rows:
                return False
            art_ids = [r[0] for r in art_rows]
            ent_map: dict[str, list[tuple[str, str, str, str]]] = {}
            for i in range(0, len(art_ids), 400):
                chunk = art_ids[i:i + 400]
                ph = ",".join("?" * len(chunk))
                if has_role:
                    ent_q = (
                        f"SELECT article_id, entity_id, type, role, provenance "
                        f"FROM article_entities WHERE article_id IN ({ph}) ORDER BY article_id, ordinal"
                    )
                    for aid, eid, etype, role, prov in sq.execute(ent_q, chunk):
                        if eid:
                            ent_map.setdefault(aid, []).append(
                                (eid, etype or "UNKNOWN", role or "primary", prov or "BOTH")
                            )
                else:
                    ent_q = (
                        f"SELECT article_id, entity_id, type "
                        f"FROM article_entities WHERE article_id IN ({ph}) ORDER BY article_id, ordinal"
                    )
                    for aid, eid, etype in sq.execute(ent_q, chunk):
                        if eid:
                            ent_map.setdefault(aid, []).append((eid, etype or "UNKNOWN", "primary", "BOTH"))
        except sqlite3.Error:
            return False
        finally:
            sq.close()

        self.con.execute("""
            CREATE OR REPLACE TEMP TABLE _intraday_delta (
                article_id VARCHAR,
                url VARCHAR,
                title VARCHAR,
                source_domain VARCHAR,
                published_at VARCHAR,
                summary VARCHAR,
                key_points VARCHAR[],
                implication VARCHAR,
                sentiment VARCHAR,
                time_sensitivity VARCHAR,
                entities VARCHAR[],
                symbols VARCHAR[],
                intent_source VARCHAR,
                gold_status VARCHAR,
                first_seen_at VARCHAR,
                published_at_precision VARCHAR,
                analyzed_at VARCHAR,
                story_id VARCHAR,
                story_role VARCHAR,
                story_n_sources INTEGER
            )
        """)
        payload = []
        for (aid, url, title, domain, pub, fetched, pub_date, summary, kp_json,
             implication, sentiment, ts, symbols_str, entity_source, analysis_at) in art_rows:
            try:
                kp_list = json.loads(kp_json) if kp_json else []
                if not isinstance(kp_list, list):
                    kp_list = [str(kp_list)]
            except Exception:
                kp_list = []
            ents = ent_map.get(aid, [])
            ent_tags = [f"{eid} [{etype}|{role}|{prov}]" for eid, etype, role, prov in ents]
            prov_counts: dict[str, int] = {}
            for _, _, _, prov in ents:
                prov_counts[prov] = prov_counts.get(prov, 0) + 1
            intent_src = (
                "; ".join(f"{k}:{v}" for k, v in sorted(prov_counts.items()))
                if prov_counts
                else (entity_source or "agent")
            )
            sym_list = [s.strip().upper() for s in (symbols_str or "").split(",") if s.strip()]
            payload.append((
                aid,
                url or "",
                title or "",
                domain or "",
                pub or fetched or pub_date or "",
                summary or "",
                kp_list,
                implication or "",
                sentiment or "neutral",
                ts or "today",
                ent_tags,
                sym_list,
                intent_src,
                "GOLD",
                fetched,
                published_precision(pub),
                analysis_at,
                *(story_map.get(aid) or (None, None, None)),
            ))
        self.con.executemany(
            f"INSERT INTO _intraday_delta VALUES ({', '.join('?' * 20)})",
            payload,
        )
        return True

    def _build_views(self) -> None:
        """Dựng view `raw_articles`, `articles`, `article_entities_all` và `article_entities`."""
        self.con.execute(
            f"CREATE OR REPLACE VIEW parquet_articles AS "
            f"SELECT * FROM read_parquet('{self.parquet_glob}', union_by_name = true)"
        )
        present_pq = {r[0] for r in self.con.execute("DESCRIBE parquet_articles").fetchall()}
        pq_cols = [
            name if name in present_pq else f"CAST(NULL AS {typ}) AS {name}"
            for name, typ in REQUIRED_COLUMNS.items()
        ]
        # `categories` carries the model event kind as an `ek:<KIND>` tag (ADR 0032); the
        # intraday delta never has it, so both branches expose the column explicitly.
        pq_cols.append("categories" if "categories" in present_pq else "CAST(NULL AS VARCHAR) AS categories")
        max_pq_row = self.con.execute(
            "SELECT max(substr(published_at, 1, 10)) FROM parquet_articles"
            if "published_at" in present_pq
            else "SELECT NULL"
        ).fetchone()
        max_pq_date = max_pq_row[0] if max_pq_row else None

        has_delta = self._load_intraday_delta(max_pq_date)
        if has_delta:
            delta_only = self.con.execute(
                "SELECT count(*) FROM _intraday_delta d "
                "WHERE d.article_id NOT IN (SELECT article_id FROM parquet_articles WHERE article_id IS NOT NULL)"
            ).fetchone()
            self.intraday_delta_rows = int(delta_only[0]) if delta_only else 0
            self.con.execute(f"""
                CREATE OR REPLACE VIEW _raw_articles_unfiltered AS
                SELECT {", ".join(REQUIRED_COLUMNS.keys())}, CAST(NULL AS VARCHAR) AS categories
                FROM _intraday_delta
                UNION ALL
                SELECT {", ".join(pq_cols)} FROM parquet_articles
                WHERE article_id NOT IN (SELECT article_id FROM _intraday_delta)
            """)
        else:
            self.con.execute("CREATE OR REPLACE VIEW _raw_articles_unfiltered AS SELECT * FROM parquet_articles")
        present = {r[0] for r in self.con.execute("DESCRIBE _raw_articles_unfiltered").fetchall()}
        avail_raw_pub = "TRY_CAST(published_at AS TIMESTAMPTZ)" if "published_at" in present else "CAST(NULL AS TIMESTAMPTZ)"
        avail_raw_seen = "TRY_CAST(first_seen_at AS TIMESTAMPTZ)" if "first_seen_at" in present else "CAST(NULL AS TIMESTAMPTZ)"
        avail_raw = f"greatest({avail_raw_pub}, coalesce({avail_raw_seen}, {avail_raw_pub}))"
        if self.cutoff:
            self.con.execute(f"""
                CREATE OR REPLACE VIEW raw_articles AS
                SELECT * FROM _raw_articles_unfiltered
                WHERE {avail_raw} IS NOT NULL
                  AND {avail_raw} < TRY_CAST('{self.cutoff}' AS TIMESTAMPTZ)
            """)
        else:
            self.con.execute("CREATE OR REPLACE VIEW raw_articles AS SELECT * FROM _raw_articles_unfiltered")
        cat_expr = "CAST(categories AS VARCHAR)" if "categories" in present else "CAST(NULL AS VARCHAR)"
        cols = []
        for name, typ in REQUIRED_COLUMNS.items():
            cols.append(name if name in present else f"CAST(NULL AS {typ}) AS {name}")
        lakehouse_pit.register_trading_map(self.con, self.calendar)
        # available_at (ADR-0033 D1): the later of source publication and first capture, the
        # only time a point-in-time question may filter on.
        avail = ("greatest(TRY_CAST(published_at AS TIMESTAMPTZ), "
                 "coalesce(TRY_CAST(first_seen_at AS TIMESTAMPTZ), TRY_CAST(published_at AS TIMESTAMPTZ)))")
        cutoff_sql = (f"AND {avail} < TRY_CAST('{self.cutoff}' AS TIMESTAMPTZ)" if self.cutoff else "")
        session = ("CAST(substr(published_at, 1, 10) AS DATE) + CASE WHEN "
                   f"substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END")
        enriched_expr = "length(trim(coalesce(summary, ''))) > 0"
        norm_title_expr = "nullif(trim(lower(regexp_replace(coalesce(title, ''), '[^\\pL\\pN]+', ' ', 'g'))), '')"
        self.con.execute(f"""
            CREATE OR REPLACE VIEW articles AS
            SELECT
                {", ".join(cols)},
                {avail} AS available_at,
                round(epoch(coalesce(TRY_CAST(first_seen_at AS TIMESTAMPTZ),
                                     TRY_CAST(published_at AS TIMESTAMPTZ))
                            - TRY_CAST(published_at AS TIMESTAMPTZ)) / 60.0, 1) AS capture_lag_min,
                CAST(substr(published_at, 1, 10) AS DATE) AS pub_date,
                coalesce(
                    nullif(story_id, ''),
                    CASE
                        WHEN {norm_title_expr} IS NOT NULL
                        THEN {norm_title_expr} || '#' || strftime(
                            date_trunc('week', CAST(substr(published_at, 1, 10) AS DATE)), '%Y-%m-%d'
                        )
                        ELSE NULL
                    END,
                    article_id
                ) AS story_key,
                ({enriched_expr}) AS is_enriched,
                ({enriched_expr} AND lower(coalesce(time_sensitivity, '')) IN ('urgent', 'urg')) AS is_urgent,
                CASE
                    WHEN NOT ({enriched_expr}) THEN NULL
                    ELSE CASE lower(coalesce(sentiment, ''))
                        WHEN 'positive' THEN 1 WHEN 'pos' THEN 1
                        WHEN 'negative' THEN -1 WHEN 'neg' THEN -1
                        WHEN 'neutral' THEN 0 WHEN 'neu' THEN 0
                    END
                END AS sent_score,
                ({enriched_expr} AND lower(coalesce(time_sensitivity, '')) IN ('urgent', 'urg', 'today')) AS is_hot,
                CASE
                    WHEN NOT ({enriched_expr}) THEN 0.0
                    ELSE CASE lower(coalesce(time_sensitivity, ''))
                        WHEN 'urgent' THEN {URGENCY_WEIGHTS['urgent']} WHEN 'urg' THEN {URGENCY_WEIGHTS['urgent']}
                        WHEN 'today' THEN {URGENCY_WEIGHTS['today']}
                        WHEN 'this_week' THEN {URGENCY_WEIGHTS['this_week']}
                        ELSE {URGENCY_WEIGHTS['archive']}
                    END
                END AS urgency_w,
                coalesce((SELECT t.trade_d FROM _trading_map t WHERE t.d = {session}), CAST(CASE
                    WHEN dayofweek(CAST(substr(published_at, 1, 10) AS DATE)
                                   + CASE WHEN substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END) = 6
                        THEN CAST(substr(published_at, 1, 10) AS DATE)
                             + CASE WHEN substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END + 2
                    WHEN dayofweek(CAST(substr(published_at, 1, 10) AS DATE)
                                   + CASE WHEN substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END) = 0
                        THEN CAST(substr(published_at, 1, 10) AS DATE)
                             + CASE WHEN substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END + 1
                    ELSE CAST(substr(published_at, 1, 10) AS DATE)
                         + CASE WHEN substr(published_at, 12, 5) >= '{ATC_CUTOFF}' THEN 1 ELSE 0 END
                END AS DATE)) AS trade_date,
                nullif(regexp_extract(coalesce({cat_expr}, ''), '(?:^|,)ek:([A-Z_]+)', 1), '')
                    AS event_kind,
                {_sql_fold_expr('title')} || chr(31) || {_sql_fold_expr('summary')} || chr(31)
                    || {_sql_fold_expr('implication')} || chr(31)
                    || {_sql_fold_expr('CAST(key_points AS VARCHAR)')} AS search_text
            FROM raw_articles
            WHERE published_at IS NOT NULL
              AND length(published_at) >= 10
              AND coalesce(gold_status, 'GOLD') = 'GOLD'
              {cutoff_sql}
        """)
        self.con.execute("""
            CREATE OR REPLACE VIEW article_entities_all AS
            WITH parsed AS (
                SELECT article_id,
                       upper(trim(regexp_replace(e, '\\s*\\[[^\\]]*\\]\\s*$', ''))) AS entity_id,
                       regexp_extract(e, '\\[([^\\]]*)\\]\\s*$', 1) AS meta_tag,
                       1 AS branch_prio
                FROM articles, unnest(entities) AS t(e)
                WHERE e IS NOT NULL AND trim(e) <> ''
                UNION ALL
                SELECT article_id,
                       'TICKER:' || upper(trim(s)) AS entity_id,
                       'TICKER|primary|LEGACY_SYMBOL' AS meta_tag,
                       2 AS branch_prio
                FROM articles, unnest(symbols) AS t(s)
                WHERE s IS NOT NULL
                  AND trim(s) <> ''
                  AND coalesce(gold_status, '') <> 'GOLD'
                  AND coalesce(array_length(entities), 0) = 0
                  AND NOT (
                      upper(trim(s)) = 'HCM'
                      AND regexp_matches(lower(coalesce(title, '')), '(tp\\.?\\s*hcm|hồ chí minh|tphcm)')
                      AND NOT regexp_matches(lower(coalesce(title, '')), '(hsc|chứng khoán tp|cổ phiếu hcm)')
                  )
            ),
            normalized AS (
                SELECT article_id,
                       entity_id,
                       split_part(entity_id, ':', 1) AS kind,
                       CASE
                           WHEN lower(trim(split_part(meta_tag, '|', 2))) IN ('primary', 'mentioned')
                           THEN lower(trim(split_part(meta_tag, '|', 2)))
                           ELSE 'primary'
                       END AS role,
                       coalesce(nullif(upper(trim(split_part(meta_tag, '|', 3))), ''), 'BOTH') AS provenance,
                       branch_prio
                FROM parsed
                WHERE entity_id IS NOT NULL AND entity_id NOT IN ('', 'TICKER:')
            )
            SELECT article_id,
                   entity_id,
                   any_value(kind) AS kind,
                   CASE WHEN bool_or(role = 'primary') THEN 'primary' ELSE 'mentioned' END AS role,
                   arg_min(
                       provenance,
                       CASE provenance
                           WHEN 'BOTH' THEN 1
                           WHEN 'LLM_ONLY' THEN 2
                           WHEN 'LEGACY_SYMBOL' THEN 3
                           ELSE 4
                       END
                   ) AS provenance
            FROM normalized
            GROUP BY article_id, entity_id
        """)
        self._entity_view()

    def _entity_view(self) -> None:
        """Dựng view `article_entities` (mặc định chỉ thực thể `primary`, bỏ `CODE_ONLY`)."""
        if self.include_mentions:
            self.con.execute(
                "CREATE OR REPLACE VIEW article_entities AS SELECT * FROM article_entities_all"
            )
        else:
            self.con.execute("""
                CREATE OR REPLACE VIEW article_entities AS
                SELECT * FROM article_entities_all
                WHERE role = 'primary' AND provenance <> 'CODE_ONLY'
            """)

    def _rows(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        """Thực thi SQL và trả danh sách từ điển với kiểu Python thuần."""
        cur = self.con.execute(sql, params or [])
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def data_range(self) -> dict[str, Any]:
        """Trả khoảng ngày có dữ liệu và số ngày có bài.

        Returns:
            Từ điển `data_from`, `data_to`, `days_with_data`, `n_articles` và `dense_data_from`
            (ngày đạt `DENSE_MIN_ARTICLES_PER_DAY` bài đầu tiên sau ngày thường cuối cùng còn thưa;
            bỏ qua cuối tuần và ngày mới nhất còn dở dang).
        """
        if self._range_cache is not None:
            return dict(self._range_cache)
        row = self._rows(
            "SELECT min(pub_date) AS data_from, max(pub_date) AS data_to, "
            "count(DISTINCT pub_date) AS days_with_data, count(*) AS n_articles, "
            "count(*) FILTER (WHERE is_enriched) AS n_enriched_articles, "
            "min(pub_date) FILTER (WHERE is_enriched) AS enriched_from "
            "FROM articles"
        )[0]
        dense = self._rows(f"""
            WITH daily AS (
                SELECT pub_date AS d, count(*) AS n
                FROM articles
                WHERE is_enriched
                GROUP BY 1
            )
            SELECT min(d) AS dense_from FROM daily
            WHERE n >= {DENSE_MIN_ARTICLES_PER_DAY}
              AND d > coalesce((SELECT max(d) FROM daily
                                WHERE n < {DENSE_MIN_ARTICLES_PER_DAY}
                                  AND dayofweek(d) BETWEEN 1 AND 5
                                  AND d < (SELECT max(d) FROM daily)),
                               DATE '0001-01-01')
        """)[0]["dense_from"]
        row["dense_data_from"] = dense
        self._range_cache = row
        return dict(row)

    def _universe_entities(self, universe: str) -> list[str]:
        """Trả danh sách `entity_id` (`TICKER:XXX`) của rổ mã `universe`.

        Raises:
            ValueError: Khi rổ không tồn tại hoặc rỗng.
        """
        entry = self.universes.get(universe.lower())
        tickers = (entry or {}).get("tickers") or []
        if not tickers:
            known = ", ".join(sorted(self.universes)) or "(chưa cấu hình)"
            raise ValueError(f"Rổ '{universe}' không tồn tại hoặc rỗng; hiện có: {known}")
        return [f"TICKER:{t.upper()}" for t in tickers]

    def universe_info(self, universe: str | None, today: date | None = None) -> dict[str, Any] | None:
        """Trả thông tin độ cũ và cảnh báo của rổ `universe`, hoặc None khi không dùng rổ."""
        if not universe:
            return None
        entry = self.universes.get(universe.lower()) or {}
        info = universe_review_info(entry, self._universe_policy["review_policy"],
                                    self._universe_policy["watch_flags"], today)
        return {"name": universe.lower(), "source": entry.get("source"), **info}

    def _as_of(self, value: str | date | None) -> date:
        """Trả ngày mốc phân tích; mặc định là ngày mới nhất có dữ liệu."""
        d = _to_date(value)
        if d is not None:
            return d
        latest = self.data_range()["data_to"]
        return latest or datetime.now(timezone(timedelta(hours=7))).date()

    def resolve_target(self, target: str) -> dict[str, Any]:
        """Phân giải đối tượng phân tích thành tập thực thể và từ khoá.

        Thứ tự: tên chủ đề trong `themes.json` (có thể kèm tiền tố `theme:`), mã thực thể đầy đủ
        (`KIND:CODE`), mã cổ phiếu 3 ký tự, mã thực thể khớp phần `CODE`, cuối cùng là từ khoá tự do.

        Args:
            target: Chuỗi do analyst nhập (ví dụ `HPG`, `MACRO_GEO:MY`, `dau_tu_cong`, `Dung Quất`).

        Returns:
            Từ điển `label`, `mode`, `entities`, `keywords`.
        """
        raw = target.strip()
        if "," in raw:
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            if len(parts) >= 2:
                subs = [self.resolve_target(p) for p in parts]
                ents: list[str] = []
                kws: list[str] = []
                for sub in subs:
                    for e in sub["entities"]:
                        if e not in ents:
                            ents.append(e)
                    for kw in sub["keywords"]:
                        if kw not in kws:
                            kws.append(kw)
                return {
                    "label": ", ".join(s["label"] for s in subs),
                    "mode": "multi",
                    "entities": ents,
                    "keywords": kws,
                }
        key = raw.lower().removeprefix("theme:")
        if key in self.themes:
            th = self.themes[key]
            return {"label": th.get("label", key), "mode": "theme",
                    "entities": [e.upper() for e in th.get("entities", [])],
                    "keywords": list(th.get("keywords", []))}
        if ":" in raw:
            return {"label": raw.upper(), "mode": "entity", "entities": [raw.upper()], "keywords": []}
        up = raw.upper()
        if len(up) == 3 and up.isascii() and up.isalnum():
            if up not in NON_TICKER_3CHAR:
                has_ticker = self._rows(
                    "SELECT 1 FROM article_entities_all WHERE entity_id = ? LIMIT 1",
                    [f"TICKER:{up}"],
                )
                if has_ticker:
                    return {"label": up, "mode": "ticker", "entities": [f"TICKER:{up}"], "keywords": []}
            other_code_hits = [r["entity_id"] for r in self._rows(
                "SELECT DISTINCT entity_id FROM article_entities_all WHERE split_part(entity_id, ':', 2) = ?",
                [up],
            )]
            if other_code_hits:
                return {"label": raw, "mode": "entity", "entities": sorted(other_code_hits), "keywords": []}
            if up not in NON_TICKER_3CHAR and (self._catalog_tickers is None or up in self._catalog_tickers):
                return {"label": up, "mode": "ticker", "entities": [f"TICKER:{up}"], "keywords": []}
            return {"label": raw, "mode": "keyword", "entities": [], "keywords": [raw]}
        code = up.replace(" ", "_")
        hits = [r["entity_id"] for r in self._rows(
            "SELECT DISTINCT entity_id FROM article_entities_all WHERE split_part(entity_id, ':', 2) = ?",
            [code])]
        if hits:
            return {"label": raw, "mode": "entity", "entities": sorted(hits), "keywords": []}
        folded_code = _fold_vn(raw).upper().replace(" ", "_")
        if folded_code and folded_code != code:
            hits_folded = [r["entity_id"] for r in self._rows(
                "SELECT DISTINCT entity_id FROM article_entities_all WHERE split_part(entity_id, ':', 2) = ?",
                [folded_code])]
            if hits_folded:
                return {"label": raw, "mode": "entity", "entities": sorted(hits_folded), "keywords": []}
        return {"label": raw, "mode": "keyword", "entities": [], "keywords": [raw]}

    @staticmethod
    def _match_clause(sel: dict[str, Any], narrow: list[str] | None = None,
                      alias: str = "a") -> tuple[str, list[Any]]:
        """Dựng mệnh đề WHERE chọn bài theo thực thể hoặc từ khoá không phân biệt dấu thanh.

        Args:
            sel: Kết quả `resolve_target`.
            narrow: Từ khoá bắt buộc xuất hiện thêm trong tiêu đề, tóm tắt, luận điểm hoặc hàm ý (AND).
            alias: Bí danh bảng `articles` trong câu SQL.

        Returns:
            Bộ (mệnh đề SQL, tham số).
        """
        parts: list[str] = []
        params: list[Any] = []
        text_cols = (f"{alias}.search_text",)
        if sel["entities"]:
            ph = ", ".join("?" for _ in sel["entities"])
            parts.append(f"{alias}.article_id IN (SELECT article_id FROM article_entities "
                         f"WHERE entity_id IN ({ph}))")
            params.extend(sel["entities"])
        for kw in sel["keywords"]:
            kw_fold = _fold_vn(kw)
            if not kw_fold:
                continue
            parts.append("(" + " OR ".join(f"{col} LIKE ?" for col in text_cols) + ")")
            params.extend([f"%{kw_fold}%"] * len(text_cols))
        clause = "(" + " OR ".join(parts) + ")" if parts else "FALSE"
        for kw in narrow or []:
            kw_fold = _fold_vn(kw)
            if not kw_fold:
                continue
            clause += " AND (" + " OR ".join(f"{col} LIKE ?" for col in text_cols) + ")"
            params.extend([f"%{kw_fold}%"] * len(text_cols))
        return clause, params

    def _stories(self, where: str, params: list[Any], order: str = "first_published",
                 limit: int | None = None) -> list[dict[str, Any]]:
        """Gộp các bài thỏa điều kiện thành story (cùng tiêu đề chuẩn hoá) và trả danh sách."""
        sql = (f"SELECT {STORY_COLUMNS} FROM articles a WHERE {where} "
               f"GROUP BY story_key ORDER BY {order}")
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self._rows(sql, params)

    def status(self) -> dict[str, Any]:
        """Đọc và kiểm tra trạng thái toàn vẹn của hồ dữ liệu từ latest.json.

        Returns:
            Từ điển thông tin độ tươi, số lượng phân vùng, bản ghi và khoảng ngày có dữ liệu.
        """
        manifest_file = self.root / "_manifest" / "latest.json"
        if not manifest_file.exists():
            return {
                "status": "error",
                "message": f"Thiếu tệp {manifest_file}",
                "root": str(self.root),
            }

        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        latest_day = data.get("day") or data.get("date_to") or data.get("latest_date") or ""
        updated_at = data.get("updated_at", "")
        total_unique = data.get("total_unique_articles", 0)
        total_partitions = data.get("total_partitions", 0)

        is_stale = False
        if updated_at:
            try:
                dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                hours_old = (now - dt).total_seconds() / 3600.0
                is_stale = hours_old > 26.0
            except Exception:
                is_stale = False

        rng = self.data_range()
        pit = self._rows("""
            SELECT count(*) AS n,
                   count(*) FILTER (WHERE is_enriched) AS n_enriched,
                   count(first_seen_at) AS n_first_seen,
                   count(story_id) AS n_story,
                   count(*) FILTER (WHERE published_at_precision = 'date') AS n_date_only,
                   max(available_at) AS newest_available_at
            FROM articles""")[0]
        if not self.cutoff and rng.get("n_articles"):
            total_unique = max(int(total_unique or 0), int(rng["n_articles"]))
        years = {d.year for d in (rng["data_from"], rng["data_to"]) if d}
        if len(years) == 2:
            years = set(range(min(years), max(years) + 1))
        dense = rng.get("dense_data_from")
        cal_years = {y for y in years if not dense or y >= dense.year}
        return {
            "status": "ok",
            "obt_schema": data.get("obt_schema") or "obt/1",
            "freshness": data.get("freshness"),
            "cutoff": self.cutoff,
            "cache_hit": self.cache_hit,
            "pit_coverage": {
                "enriched_articles": pit["n_enriched"],
                "enriched_share": round(pit["n_enriched"] / pit["n"], 4) if pit["n"] else None,
                "first_seen_share": round(pit["n_first_seen"] / pit["n"], 4) if pit["n"] else None,
                "story_share": round(pit["n_story"] / pit["n"], 4) if pit["n"] else None,
                "date_only_articles": pit["n_date_only"],
                "newest_available_at": str(pit["newest_available_at"]) if pit["newest_available_at"] else None,
            },
            "warnings": lakehouse_pit.calendar_warnings(self.calendar, cal_years),
            "storage_root": str(self.root),
            "latest_day": latest_day,
            "updated_at": updated_at,
            "total_partitions": total_partitions,
            "total_unique_articles": total_unique,
            "intraday_delta_rows": self.intraday_delta_rows,
            "is_stale": is_stale,
            "data_from": str(rng["data_from"]) if rng["data_from"] else None,
            "dense_data_from": str(rng["dense_data_from"]) if rng.get("dense_data_from") else None,
            "data_to": str(rng["data_to"]) if rng["data_to"] else None,
            "days_with_data": rng["days_with_data"],
        }

    def query_ticker(
        self,
        symbol: str,
        limit: int = 20,
        sentiment: str | None = None,
        *,
        include_mentions: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Truy vấn các bài viết liên quan đến mã cổ phiếu kèm vai trò và xuất xứ nhận diện.

        Args:
            symbol: Mã cổ phiếu (ví dụ: 'HPG', 'VCB').
            limit: Số lượng bài viết tối đa.
            sentiment: Lọc theo sắc thái ('pos', 'neg', 'neu') nếu cần.
            include_mentions: Khi True, lấy cả thực thể `mentioned` và `CODE_ONLY`.

        Returns:
            Danh sách từ điển các bài báo thỏa mãn điều kiện.
        """
        sym = symbol.strip().upper()
        ent_view = "article_entities_all" if (
            self.include_mentions if include_mentions is None else include_mentions
        ) else "article_entities"
        params: list[Any] = [f"TICKER:{sym}"]
        sent_filter = ""
        if sentiment:
            score = {"pos": 1, "positive": 1, "neg": -1, "negative": -1,
                     "neu": 0, "neutral": 0}.get(sentiment.lower())
            sent_filter = "AND a.sent_score = ?"
            params.append(score)
        params.append(limit)
        sql = f"""
            SELECT a.article_id, a.published_at, a.title, a.symbols, a.summary, a.key_points,
                   a.implication, a.sentiment, a.time_sensitivity, a.intent_source,
                   e.role AS entity_role, e.provenance AS entity_provenance,
                   a.source_domain, a.url
            FROM articles a
            JOIN {ent_view} e ON e.article_id = a.article_id AND e.entity_id = ?
            WHERE TRUE
              {sent_filter}
            ORDER BY a.published_at DESC
            LIMIT ?
        """
        return self._rows(sql, params)

    def query_urgent(self, limit: int = 30, *, urgent_only: bool = False) -> list[dict[str, Any]]:
        """Lọc các bài viết đã qua LLM có độ nhạy thời gian khẩn cấp (`urgent` hoặc `today`).

        Args:
            limit: Số bài viết tối đa.
            urgent_only: Khi True, chỉ lấy bài `urgent`/`urg` thay vì gộp cả `today`.

        Returns:
            Danh sách bài viết cấp thiết sắp ưu tiên `is_urgent` trước, mới nhất trước.
        """
        pred = "is_urgent" if urgent_only else "is_hot"
        sql = f"""
            SELECT article_id, published_at, title, symbols, summary, key_points, implication,
                   sentiment, time_sensitivity, is_urgent, source_domain
            FROM articles
            WHERE is_enriched AND {pred}
            ORDER BY is_urgent DESC, published_at DESC
            LIMIT ?
        """
        return self._rows(sql, [limit])

    def query_sector_pulse(self, days: int = 14) -> list[dict[str, Any]]:
        """Thống kê tổng số tin tức đã làm giàu và phân bổ sắc thái toàn thị trường theo phiên.

        Args:
            days: Số phiên/ngày gần nhất trả về.

        Returns:
            Danh sách thống kê số lượng bài pos, neg, neu theo phiên giao dịch.
        """
        sql = """
            SELECT
                strftime(trade_date, '%Y-%m-%d') AS trade_date,
                count(*) AS total_articles,
                count(CASE WHEN sent_score = 1 THEN 1 END) AS pos_count,
                count(CASE WHEN sent_score = -1 THEN 1 END) AS neg_count,
                count(CASE WHEN sent_score = 0 THEN 1 END) AS neu_count
            FROM articles
            WHERE is_enriched
            GROUP BY 1
            ORDER BY 1 DESC
            LIMIT ?
        """
        return self._rows(sql, [int(days)])

    def query_custom_sql(self, sql: str) -> list[dict[str, Any]]:
        """Thực thi câu lệnh SQL DuckDB tùy biến chỉ đọc dưới allowlist và khoá truy cập tệp ngoài.

        Có thể dùng `{articles}` (`raw_articles` đã áp mốc cắt PIT nếu có `--cutoff`) hoặc trực tiếp
        các view `articles`, `article_entities`, `article_entities_all`.

        Args:
            sql: Câu lệnh SQL SELECT/WITH đơn lẻ.

        Returns:
            Danh sách kết quả dạng từ điển.

        Raises:
            ValueError: Nếu câu lệnh không hợp lệ, chứa từ khóa ghi/xóa hoặc đọc tệp ngoài.
        """
        _validate_readonly_sql(sql)
        self._lock_external_access()
        resolved = sql.replace("{articles}", "raw_articles").replace("{entities}", "article_entities")
        try:
            return self._rows(resolved)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "external access is disabled" in msg.lower() or "permission error" in msg.lower():
                raise ValueError(
                    "Chỉ cho phép truy vấn đọc dữ liệu nội bộ, DuckDB đã khoá truy cập tệp ngoài"
                ) from exc
            raise

    def lookup_entities(self, text: str, limit: int = 20) -> list[dict[str, Any]]:
        """Tìm mã thực thể không phân biệt dấu thanh theo chuỗi `text`.

        Args:
            text: Chuỗi cần tìm (có dấu hoặc không dấu; khoảng trắng đổi thành `_`).
            limit: Số dòng tối đa.

        Returns:
            Danh sách `entity_id`, `kind`, `n_articles`, `last_date`.
        """
        raw_pat = f"%{text.strip().upper().replace(' ', '_')}%"
        fold_pat = f"%{_fold_vn(text).upper().replace(' ', '_')}%"
        return self._rows("""
            SELECT e.entity_id, e.kind, count(*) AS n_articles, max(a.pub_date) AS last_date
            FROM article_entities e JOIN articles a USING (article_id)
            WHERE e.entity_id LIKE ? OR e.entity_id LIKE ?
            GROUP BY 1, 2 ORDER BY n_articles DESC LIMIT ?
        """, [raw_pat, fold_pat, limit])

    def timeline(self, target: str, date_from: str | None = None, date_to: str | None = None,
                 days: int = 90, grain: str = "week", keywords: list[str] | None = None,
                 max_stories: int = 60) -> dict[str, Any]:
        """Dựng dòng thời gian story và chuỗi thống kê theo kỳ cho một đối tượng.

        Story là nhóm bài cùng tiêu đề chuẩn hoá; khi vượt `max_stories`, giữ các story lan toả
        nhất (nhiều nguồn, khẩn cấp) rồi sắp lại theo thời gian.

        Args:
            target: Mã, thực thể, chủ đề hoặc từ khoá.
            date_from: Ngày bắt đầu; mặc định `date_to - days`.
            date_to: Ngày kết thúc; mặc định ngày mới nhất có dữ liệu.
            days: Độ dài cửa sổ khi không có `date_from`.
            grain: Đơn vị gộp kỳ (`day`, `week`, `month`).
            keywords: Từ khoá thu hẹp (điều kiện AND), dùng cho luận điểm hoặc dự án cụ thể.
            max_stories: Số story tối đa trả về.

        Returns:
            Từ điển `target`, `window`, `coverage`, `periods`, `peak_period`, `stories`,
            `stories_total`.
        """
        if grain not in ("day", "week", "month"):
            raise ValueError("grain phải là day, week hoặc month")
        end = self._as_of(date_to)
        start = _to_date(date_from) or end - timedelta(days=days - 1)
        sel = self.resolve_target(target)
        clause, params = self._match_clause(sel, keywords)
        where = f"{clause} AND a.pub_date BETWEEN ? AND ?"
        params = params + [start, end]

        periods = self._rows(f"""
            SELECT date_trunc('{grain}', a.pub_date)::DATE AS period,
                   count(*) AS n_articles,
                   count(DISTINCT a.story_key) AS n_stories,
                   count(DISTINCT a.source_domain) AS n_sources,
                   count(*) FILTER (WHERE a.sent_score = 1) AS pos,
                   count(*) FILTER (WHERE a.sent_score = -1) AS neg,
                   count(*) FILTER (WHERE a.sent_score = 0) AS neu,
                   count(*) FILTER (WHERE a.is_hot) AS hot,
                   round(avg(a.sent_score), 3) AS net_sent
            FROM articles a WHERE {where}
            GROUP BY 1 ORDER BY 1
        """, params)
        stories = self._stories(where, params)
        total = len(stories)
        if total > max_stories:
            indexed = list(enumerate(stories))
            keep = sorted(
                indexed,
                key=lambda pair: (
                    -pair[1].get("n_independent_sources", pair[1]["n_sources"]),
                    not pair[1].get("is_urgent", False),
                    not pair[1]["is_hot"],
                    -pair[0],
                ),
            )[:max_stories]
            stories = sorted((pair[1] for pair in keep), key=lambda s: s["first_published"])
        peak = max(periods, key=lambda p: p["n_articles"]) if periods else None
        rng = self.data_range()
        return {
            "target": sel,
            "window": {"from": start, "to": end, "grain": grain, "narrow_keywords": keywords or []},
            "coverage": {"data_from": rng["data_from"], "data_to": rng["data_to"],
                         "window_starts_before_data": bool(rng["data_from"] and start < rng["data_from"]),
                         "dense_data_from": rng.get("dense_data_from"),
                         "window_starts_before_dense": _starts_before(start, rng.get("dense_data_from"))},
            "periods": periods,
            "peak_period": peak,
            "stories_total": total,
            "stories": stories,
        }

    def _top_sector_entities(self, entity_ids: list[str], as_of: date, k: int = 2) -> list[str]:
        """Trả các thực thể ngành (GICS) đồng xuất hiện nhiều nhất với tập thực thể trong 365 ngày."""
        if not entity_ids:
            return []
        ph = ", ".join("?" for _ in entity_ids)
        kinds = ", ".join(f"'{k_}'" for k_ in SECTOR_KINDS)
        rows = self._rows(f"""
            SELECT e2.entity_id, count(*) AS n
            FROM article_entities e1
            JOIN article_entities e2 USING (article_id)
            JOIN articles a USING (article_id)
            WHERE e1.entity_id IN ({ph}) AND e2.kind IN ({kinds})
              AND a.pub_date BETWEEN ? AND ?
            GROUP BY 1 ORDER BY n DESC LIMIT ?
        """, entity_ids + [as_of - timedelta(days=365), as_of, k])
        return [r["entity_id"] for r in rows]

    def event_window(self, target: str, on: str, before: int = 3, after: int = 2,
                     related: bool = True, max_related: int = 15,
                     basis: str = "trade_date") -> dict[str, Any]:
        """Gom tin quanh một phiên biến động giá để đối chiếu thông tin đồng thời điểm.

        Args:
            target: Mã cổ phiếu hoặc đối tượng (hỗ trợ nhiều mã phân tách dấu phẩy).
            on: Ngày/phiên biến động (`YYYY-MM-DD`).
            before: Số ngày lịch trước ngày biến động.
            after: Số ngày lịch sau ngày biến động.
            related: Có lấy thêm tin ngành và vĩ mô cùng cửa sổ hay không.
            max_related: Số story liên quan tối đa mỗi nhóm.
            basis: `trade_date` (phiên giao dịch: sau 14:45 ICT và ngày nghỉ sang phiên kế) hoặc `pub_date`.

        Returns:
            Từ điển `target`, `window`, `direct`, `sector_entities`, `sector`, `macro`,
            `no_direct_news`. Mỗi story có `offset_days` so với phiên biến động.
        """
        if basis not in ("trade_date", "pub_date"):
            raise ValueError("basis phải là trade_date hoặc pub_date")
        col = basis
        day = _to_date(on)
        start, end = day - timedelta(days=before), day + timedelta(days=after)
        sel = self.resolve_target(target)
        clause, params = self._match_clause(sel)
        direct = self._stories(f"{clause} AND a.{col} BETWEEN ? AND ?", params + [start, end])
        direct_keys = {s["story_key"] for s in direct}

        holidays = self.calendar["holidays"]

        def _next_session(d: date) -> date:
            cur = d
            while cur.weekday() >= 5 or cur in holidays:
                cur = cur + timedelta(days=1)
            return cur

        def _offset(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            for r in rows:
                pub_str = str(r["first_published"] or "")
                pub_d = _to_date(pub_str)
                if basis == "trade_date" and pub_d is not None:
                    if len(pub_str) >= 16 and pub_str[11:16] >= ATC_CUTOFF:
                        pub_d = pub_d + timedelta(days=1)
                    eff_d = _next_session(pub_d)
                    r["session_date"] = eff_d
                    r["offset_days"] = (eff_d - day).days
                else:
                    r["offset_days"] = (pub_d - day).days if pub_d else 0
            return rows

        out: dict[str, Any] = {
            "target": sel,
            "window": {"event_date": day, "from": start, "to": end, "basis": basis},
            "direct": _offset(direct),
            "no_direct_news": not direct,
            "sector_entities": [],
            "sector": [],
            "macro": [],
        }
        if not related:
            return out
        sectors = self._top_sector_entities(sel["entities"], day)
        out["sector_entities"] = sectors
        if sectors:
            ph = ", ".join("?" for _ in sectors)
            rows = self._stories(
                f"a.article_id IN (SELECT article_id FROM article_entities WHERE entity_id IN ({ph})) "
                f"AND a.{col} BETWEEN ? AND ?",
                sectors + [start, end], order="n_independent_sources DESC, first_published")
            out["sector"] = _offset([r for r in rows if r["story_key"] not in direct_keys][:max_related])
        kinds = ", ".join(f"'{k}'" for k in MACRO_KINDS)
        rows = self._stories(
            f"a.article_id IN (SELECT article_id FROM article_entities WHERE kind IN ({kinds})) "
            f"AND a.is_hot AND a.{col} BETWEEN ? AND ?",
            [day - timedelta(days=1), day], order="n_independent_sources DESC, first_published")
        out["macro"] = _offset([r for r in rows if r["story_key"] not in direct_keys][:max_related])
        return out

    def buzz(self, on: str | None = None, lookback: int = 20, kind: str = "TICKER",
             top: int = 10, min_articles: int = BUZZ_MIN_ARTICLES, z_min: float = 2.0,
             universe: str | None = None, basis: str = "trade_date") -> dict[str, Any]:
        """Xếp hạng thực thể có lượng tin đột biến so với mức nền của chính nó.

        Mức nền là `lookback` phiên/ngày có dữ liệu đã làm giàu liền trước (ngày thiếu tin của thực
        thể tính là 0). Khi ngày xét nằm sau mốc đổi chế độ gán thực thể (`config/regimes.json`),
        mức nền chỉ lấy các ngày từ mốc đó. `z = (n_today - mean) / max(sd, 0.5, sqrt(mean + 1))`;
        kèm `share_today` và `mean_share` (tỷ trọng trên tổng tin đã làm giàu của phiên) để chuẩn
        hoá biến động quy mô thu thập.

        Args:
            on: Ngày/phiên xét; mặc định ngày mới nhất có dữ liệu.
            lookback: Số phiên/ngày có dữ liệu làm mức nền.
            kind: Loại thực thể (`TICKER`, `IND_GICS3`, `MACRO_THEME`... hoặc `ALL`).
            top: Số dòng trả về.
            min_articles: Số bài tối thiểu trong phiên để được xét.
            z_min: Ngưỡng gắn cờ đột biến.
            universe: Tên rổ trong `config/universes.json` (ví dụ `vn30`) để giới hạn mã xét.
            basis: `trade_date` (phiên giao dịch) hoặc `pub_date` (ngày đăng).

        Returns:
            Từ điển `as_of`, `baseline`, `rows` (mỗi dòng có `z`, `flag`, `n_today`, `mean_n`,
            `share_today`, `mean_share`, `share_ratio`, `urgent_share`, `hot_share`, `net_sent`,
            `base_sent`, `sent_delta`, `n_sources`, `n_stories`, `top_titles`).
        """
        if basis not in ("trade_date", "pub_date"):
            raise ValueError("basis phải là trade_date hoặc pub_date")
        col = basis
        self._materialize()
        day = self._as_of(on)
        kind_filter = "" if kind.upper() == "ALL" else "AND e.kind = ?"
        kind_params: list[Any] = [] if kind.upper() == "ALL" else [kind.upper()]
        if universe:
            members = self._universe_entities(universe)
            kind_filter += f" AND e.entity_id IN ({', '.join('?' for _ in members)})"
            kind_params.extend(members)
        base_from = self.regime_from if self.regime_from and day >= self.regime_from else None
        base_filter = f"AND {col} >= ?" if base_from else ""
        base_params: list[Any] = [base_from] if base_from else []
        day_total_row = self._rows(
            f"SELECT count(DISTINCT article_id) AS n FROM articles WHERE is_enriched AND {col} = ?",
            [day],
        )[0]
        day_total = int(day_total_row["n"] or 0)
        rows = self._rows(f"""
            WITH days AS (
                SELECT {col} AS d, count(DISTINCT article_id) AS day_n
                FROM articles
                WHERE is_enriched AND {col} < ? {base_filter}
                GROUP BY 1
                ORDER BY d DESC LIMIT ?
            ),
            today AS (
                SELECT e.entity_id,
                       count(DISTINCT a.article_id) AS n_today,
                       count(DISTINCT a.story_key) AS n_stories,
                       count(DISTINCT a.source_domain) AS n_sources,
                       round(avg(a.sent_score), 3) AS net_sent,
                       round(avg(CASE WHEN a.is_urgent THEN 1.0 ELSE 0.0 END), 3) AS urgent_share,
                       round(avg(CASE WHEN a.is_hot THEN 1.0 ELSE 0.0 END), 3) AS hot_share
                FROM article_entities e JOIN articles a USING (article_id)
                WHERE a.is_enriched AND a.{col} = ? {kind_filter}
                GROUP BY 1 HAVING count(DISTINCT a.article_id) >= ?
            ),
            base_counts AS (
                SELECT e.entity_id, a.{col} AS d, count(DISTINCT a.article_id) AS n,
                       sum(a.sent_score) AS s, count(a.sent_score) AS ns
                FROM article_entities e JOIN articles a USING (article_id)
                WHERE a.is_enriched
                  AND a.{col} IN (SELECT d FROM days)
                  AND e.entity_id IN (SELECT entity_id FROM today)
                GROUP BY 1, 2
            ),
            grid AS (
                SELECT t.entity_id,
                       coalesce(b.n, 0) AS n,
                       CASE WHEN days.day_n > 0 THEN coalesce(b.n, 0)::DOUBLE / days.day_n ELSE 0.0 END AS sh
                FROM today t CROSS JOIN days
                LEFT JOIN base_counts b ON b.entity_id = t.entity_id AND b.d = days.d
            ),
            stats AS (
                SELECT entity_id,
                       avg(n) AS mean_n,
                       stddev_pop(n) AS sd_n,
                       avg(sh) AS mean_share
                FROM grid GROUP BY 1
            ),
            bsent AS (
                SELECT entity_id, sum(s) / nullif(sum(ns), 0) AS base_sent FROM base_counts GROUP BY 1
            )
            SELECT t.*, round(s.mean_n, 2) AS mean_n, round(s.sd_n, 2) AS sd_n,
                   round(s.mean_share, 4) AS mean_share, round(b.base_sent, 3) AS base_sent
            FROM today t
            LEFT JOIN stats s USING (entity_id)
            LEFT JOIN bsent b USING (entity_id)
        """, [day, *base_params, lookback, day, *kind_params, min_articles])
        n_base = self._rows(
            f"SELECT count(DISTINCT {col}) AS n FROM articles WHERE is_enriched AND {col} < ? {base_filter}",
            [day, *base_params])[0]["n"]
        n_base = min(n_base, lookback)
        base_ok = n_base >= BUZZ_MIN_BASELINE_DAYS
        for r in rows:
            mean = r["mean_n"] if r["mean_n"] is not None else 0.0
            sd = max(r["sd_n"] or 0.0, Z_SD_FLOOR, (mean + 1.0) ** 0.5)
            r["z"] = round((r["n_today"] - mean) / sd, 2) if n_base else None
            r["share_today"] = round(r["n_today"] / day_total, 4) if day_total else None
            r["share_ratio"] = _ratio(r["share_today"], r.get("mean_share"))
            r["sent_delta"] = (round(r["net_sent"] - r["base_sent"], 3)
                               if r["net_sent"] is not None and r["base_sent"] is not None else None)
            r["flag"] = base_ok and r["z"] is not None and r["z"] >= z_min
        warnings: list[str] = []
        if day_total == 0:
            warnings.append(f"Phiên {day} chưa ghi nhận bài viết đã làm giàu trong Lakehouse.")
        if base_from:
            warnings.append(f"Mức nền chỉ tính từ {base_from} (đổi chế độ gán thực thể).")
        if not base_ok:
            warnings.append(f"Mức nền chỉ có {n_base} ngày (< {BUZZ_MIN_BASELINE_DAYS}); không bật cờ đột biến.")
        rows.sort(key=lambda r: (r["z"] if r["z"] is not None else -1e9, r["n_today"]), reverse=True)
        rows = rows[:top]
        for r in rows:
            r["top_titles"] = self._rows(f"""
                SELECT arg_min(a.title, {_REP_ORDER_SQL}) AS title,
                       count(DISTINCT a.source_domain) AS n_sources,
                       arg_min(a.sentiment, {_REP_ORDER_SQL}) AS sentiment,
                       bool_or(a.is_urgent) AS is_urgent,
                       bool_or(a.is_hot) AS is_hot
                FROM articles a
                WHERE a.is_enriched AND a.{col} = ? AND a.article_id IN
                      (SELECT article_id FROM article_entities WHERE entity_id = ?)
                GROUP BY a.story_key ORDER BY n_sources DESC LIMIT 3
            """, [day, r["entity_id"]])
        return {
            "as_of": day,
            "baseline": {"days_used": n_base, "days_target": lookback,
                         "sufficient": n_base >= lookback, "z_sd_floor": Z_SD_FLOOR,
                         "basis": basis, "day_total_articles": day_total,
                         "regime_from": base_from, "warnings": warnings},
            "params": {"kind": kind.upper(), "min_articles": min_articles, "z_min": z_min,
                       "basis": basis, "universe": universe, "universe_info": self.universe_info(universe)},
            "rows": rows,
        }

    def _series_rows(self, clause: str, cparams: list[Any], col: str, s: date, e: date,
                     g: str) -> list[dict[str, Any]]:
        """Thống kê sắc thái của bài đã làm giàu theo kỳ `g` (`day`/`week`) gom theo cột ngày `col`.

        Args:
            clause: Mệnh đề WHERE chọn bài (bí danh `a`).
            cparams: Tham số của `clause`.
            col: `pub_date` hoặc `trade_date`; cận dưới áp lên `col`, cận trên áp lên `pub_date`.
            s: Ngày bắt đầu.
            e: Ngày kết thúc (theo ngày đăng).
            g: Độ hạt `day` hoặc `week`.

        Returns:
            Danh sách dòng theo kỳ có `n_articles`, `pos`, `neg`, `neu`, `net_sent`, `urgent*`, `hot*`.
        """
        return self._rows(f"""
            SELECT date_trunc('{g}', a.{col})::DATE AS period,
                   count(*) AS n_articles,
                   count(*) FILTER (WHERE a.sent_score = 1) AS pos,
                   count(*) FILTER (WHERE a.sent_score = -1) AS neg,
                   count(*) FILTER (WHERE a.sent_score = 0) AS neu,
                   round(avg(a.sent_score), 3) AS net_sent,
                   count(*) FILTER (WHERE a.is_urgent) AS urgent,
                   count(*) FILTER (WHERE a.is_urgent AND a.sent_score = 1) AS urgent_pos,
                   count(*) FILTER (WHERE a.is_urgent AND a.sent_score = -1) AS urgent_neg,
                   round(avg(a.sent_score) FILTER (WHERE a.is_urgent), 3) AS urgent_net_sent,
                   count(*) FILTER (WHERE a.is_hot) AS hot,
                   count(*) FILTER (WHERE a.is_hot AND a.sent_score = 1) AS hot_pos,
                   count(*) FILTER (WHERE a.is_hot AND a.sent_score = -1) AS hot_neg,
                   round(avg(a.sent_score) FILTER (WHERE a.is_hot), 3) AS hot_net_sent
            FROM articles a WHERE a.is_enriched AND {clause} AND a.{col} >= ? AND a.pub_date <= ?
            GROUP BY 1 ORDER BY 1
        """, cparams + [s, e])

    def sentiment_pulse(self, date_to: str | None = None, days: int = 30, grain: str = "day",
                        target: str | None = None, history_days: int = 365,
                        sectors_top: int = 11, basis: str = "trade_date",
                        universe: str | None = None) -> dict[str, Any]:
        """Đo tâm lý tin tức theo kỳ, so với phân vị lịch sử, kèm phân rã theo ngành.

        Với `basis="trade_date"` kỳ là phiên giao dịch: tin từ 14:45 ICT trở đi, cuối tuần hoặc ngày
        nghỉ lễ HOSE trong `config/trading_calendar.json` được tính vào phiên giao dịch kế tiếp. Mỗi kỳ
        có thêm `effect_net_sent`: trung bình `sent_score` theo story, trọng số `urgency_w * ln(1 + n_sources)`,
        để tin cấp thiết và tin lan tỏa nhiều báo nặng hơn tin PR đơn lẻ.

        Args:
            date_to: Ngày kết thúc; mặc định ngày mới nhất có dữ liệu.
            days: Độ dài cửa sổ quan sát.
            grain: `day` hoặc `week`.
            target: Đối tượng tùy chọn (ngành, mã, chủ đề); None là toàn thị trường.
            history_days: Độ dài lịch sử dùng tính phân vị.
            sectors_top: Số ngành GICS cấp 3 hiển thị trong phân rã.
            basis: `trade_date` (phiên giao dịch) hoặc `pub_date` (ngày lịch).
            universe: Tên rổ trong `config/universes.json` để giới hạn theo mã.

        Returns:
            Từ điển `scope`, `window`, `series`, `latest`, `history`, `sectors`, `coverage`.
        """
        if grain not in ("day", "week"):
            raise ValueError("grain phải là day hoặc week")
        if basis not in ("trade_date", "pub_date"):
            raise ValueError("basis phải là trade_date hoặc pub_date")
        end = self._as_of(date_to)
        start = end - timedelta(days=days - 1)
        hist_start = end - timedelta(days=history_days - 1)
        if target:
            sel = self.resolve_target(target)
            clause, cparams = self._match_clause(sel)
        else:
            sel, clause, cparams = None, "TRUE", []
        if universe:
            members = self._universe_entities(universe)
            clause += (" AND a.article_id IN (SELECT article_id FROM article_entities "
                       f"WHERE entity_id IN ({', '.join('?' for _ in members)}))")
            cparams = cparams + members
        col = basis

        def _effect(s: date, e: date, g: str) -> dict[Any, float | None]:
            rows = self._rows(f"""
                WITH st AS (
                    SELECT date_trunc('{g}', a.{col})::DATE AS period, a.story_key,
                           avg(a.sent_score) AS s, max(a.urgency_w) AS w,
                           count(DISTINCT a.source_domain) AS ns
                    FROM articles a WHERE a.is_enriched AND {clause} AND a.{col} >= ? AND a.pub_date <= ?
                    GROUP BY 1, 2
                )
                SELECT period, round(sum(s * w * ln(1 + ns)) / nullif(sum(w * ln(1 + ns)), 0), 3) AS eff
                FROM st WHERE s IS NOT NULL GROUP BY 1
            """, cparams + [s, e])
            return {r["period"]: r["eff"] for r in rows}

        def _series(s: date, e: date, g: str) -> list[dict[str, Any]]:
            out = self._series_rows(clause, cparams, col, s, e, g)
            eff = _effect(s, e, g)
            for r in out:
                r["effect_net_sent"] = eff.get(r["period"])
            return out

        series = _series(start, end, grain)
        history = [r for r in _series(hist_start, end, grain)
                   if r["n_articles"] >= MIN_DAY_ARTICLES_FOR_PULSE]
        hist_net = [r["net_sent"] for r in history if r["net_sent"] is not None]
        hist_hot = [r["hot_net_sent"] for r in history if r["hot_net_sent"] is not None]
        latest = series[-1] if series else None
        if latest:
            latest = {**latest,
                      "net_sent_pctile": _percentile_rank(latest["net_sent"], hist_net),
                      "hot_net_sent_pctile": _percentile_rank(latest["hot_net_sent"], hist_hot)}
        kinds = ", ".join(f"'{k}'" for k in SECTOR_KINDS)
        sectors = self._rows(f"""
            SELECT e.entity_id, count(*) AS n_articles,
                   count(*) FILTER (WHERE a.sent_score = 1) AS pos,
                   count(*) FILTER (WHERE a.sent_score = -1) AS neg,
                   round(avg(a.sent_score), 3) AS net_sent,
                   count(*) FILTER (WHERE a.is_urgent) AS urgent,
                   count(*) FILTER (WHERE a.is_hot) AS hot
            FROM article_entities e JOIN articles a USING (article_id)
            WHERE a.is_enriched AND e.kind IN ({kinds}) AND {clause} AND a.pub_date BETWEEN ? AND ?
            GROUP BY 1 ORDER BY n_articles DESC LIMIT ?
        """, cparams + [start, end, sectors_top])
        rng = self.data_range()
        return {
            "scope": sel["label"] if sel else "Toàn thị trường",
            "window": {"from": start, "to": end, "grain": grain},
            "series": series,
            "latest": latest,
            "history": {"from": hist_start, "periods_used": len(hist_net),
                        "min_articles_per_period": MIN_DAY_ARTICLES_FOR_PULSE},
            "sectors": sectors,
            "coverage": {"basis": basis, "universe": universe,
                         "universe_info": self.universe_info(universe),
                         "enriched_only": True,
                         "enriched_from": rng.get("enriched_from"),
                         "dense_data_from": rng.get("dense_data_from"),
                         "history_starts_before_dense": _starts_before(
                             hist_start, rng.get("dense_data_from"))},
        }

    @staticmethod
    def _effective_days(as_of: date, window: int, data_from: date | None) -> int:
        """Trả số ngày lịch của cửa sổ `window` kết thúc ở `as_of` thực sự nằm trong vùng có dữ liệu."""
        if data_from is None:
            return 0
        start = max(as_of - timedelta(days=window - 1), data_from)
        return max((as_of - start).days + 1, 0)

    def theme_trend(self, themes: list[str] | None = None, kind: str | None = None,
                    as_of: str | None = None, top: int = 20) -> dict[str, Any]:
        """Đo tốc độ nóng/nguội của chủ đề qua lượng tin 7, 30 và 90 ngày.

        Trạng thái theo tỷ lệ tốc độ `m7_30 = (n7/7)/(n30/30)`: `Tăng tốc` khi ≥ 1.5,
        `Hạ nhiệt` khi ≤ 0.67, còn lại `Ổn định`; `Ít dữ liệu` khi n90 < 3; `Chưa đủ lịch sử` khi
        dữ liệu chưa phủ quá 7 ngày. Tốc độ chia cho số ngày cửa sổ thực sự có dữ liệu.

        Args:
            themes: Danh sách chủ đề/thực thể; None dùng toàn bộ `themes.json` (hoặc theo `kind`).
            kind: Loại thực thể để xếp hạng thay cho `themes.json` (ví dụ `MACRO_THEME`).
            as_of: Ngày mốc; mặc định ngày mới nhất có dữ liệu.
            top: Số chủ đề tối đa khi dùng `kind`.

        Returns:
            Từ điển `as_of`, `coverage`, `rows` sắp theo `m7_30` giảm dần.
        """
        self._materialize()
        day = self._as_of(as_of)
        if themes:
            targets = themes
        elif kind:
            targets = [r["entity_id"] for r in self._rows("""
                SELECT e.entity_id, count(*) AS n FROM article_entities e JOIN articles a USING (article_id)
                WHERE a.is_enriched AND e.kind = ? AND a.pub_date BETWEEN ? AND ?
                GROUP BY 1 ORDER BY n DESC LIMIT ?
            """, [kind.upper(), day - timedelta(days=89), day, top])]
        else:
            targets = list(self.themes.keys())
        rng = self.data_range()
        data_from = rng.get("enriched_from") or rng["data_from"]
        regime = self.regime_from if self.regime_from and day >= self.regime_from else None
        d7, d30, d90 = day - timedelta(days=6), day - timedelta(days=29), day - timedelta(days=89)
        tot_win = self._rows("""
            SELECT
                count(*) FILTER (WHERE pub_date >= ?) AS tot7,
                count(*) FILTER (WHERE pub_date >= ?) AS tot30,
                count(*) AS tot90
            FROM articles
            WHERE is_enriched AND pub_date BETWEEN ? AND ?
        """, [d7, d30, d90, day])[0]
        rows = []
        for t in targets:
            sel = self.resolve_target(t)
            clause, params = self._match_clause(sel)
            t_from = data_from
            if regime and sel["entities"]:
                clause += " AND a.pub_date >= ?"
                params = params + [regime]
                t_from = max(data_from, regime) if data_from else regime
            r = self._rows(f"""
                SELECT
                    count(*) FILTER (WHERE a.pub_date >= ?) AS n7,
                    count(*) FILTER (WHERE a.pub_date >= ?) AS n30,
                    count(*) AS n90,
                    count(DISTINCT a.story_key) FILTER (WHERE a.pub_date >= ?) AS stories7,
                    round(avg(a.sent_score) FILTER (WHERE a.pub_date >= ?), 3) AS net_sent7,
                    round(avg(a.sent_score) FILTER (WHERE a.pub_date >= ?), 3) AS net_sent30,
                    max(a.pub_date) AS last_date
                FROM articles a
                WHERE a.is_enriched AND {clause} AND a.pub_date BETWEEN ? AND ?
            """, [d7, d30, d7, d7, d30] + params + [d90, day])[0]
            eff7, eff30, eff90 = (self._effective_days(day, n, t_from) for n in (7, 30, 90))
            rate7 = r["n7"] / eff7 if eff7 else None
            rate30 = r["n30"] / eff30 if eff30 else None
            rate90 = r["n90"] / eff90 if eff90 else None
            m7_30 = _ratio(rate7, rate30) if eff30 > eff7 else None
            m30_90 = _ratio(rate30, rate90) if eff90 > eff30 else None
            sh7 = (r["n7"] / tot_win["tot7"]) if tot_win["tot7"] else None
            sh30 = (r["n30"] / tot_win["tot30"]) if tot_win["tot30"] else None
            sh90 = (r["n90"] / tot_win["tot90"]) if tot_win["tot90"] else None
            share_m7_30 = _ratio(sh7, sh30) if eff30 > eff7 else None
            share_m30_90 = _ratio(sh30, sh90) if eff90 > eff30 else None
            if eff30 <= eff7:
                state = "Chưa đủ lịch sử"
            elif r["n90"] < 3:
                state = "Ít dữ liệu"
            elif m7_30 is not None and m7_30 >= 1.5:
                state = "Tăng tốc"
            elif m7_30 is not None and m7_30 <= 0.67:
                state = "Hạ nhiệt"
            else:
                state = "Ổn định"
            if sel["entities"]:
                ph = ", ".join("?" for _ in sel["entities"])
                prim_sql = (f"max(CASE WHEN a.article_id IN (SELECT article_id FROM article_entities "
                            f"WHERE entity_id IN ({ph})) THEN 1 ELSE 0 END)")
                prim_params: list[Any] = list(sel["entities"])
            else:
                prim_sql, prim_params = "0", []
            latest = self._rows(f"""
                SELECT arg_min(a.title, {_REP_ORDER_SQL}) AS title, min(a.published_at) AS published_at,
                       count(DISTINCT a.source_domain) AS n_sources,
                       {prim_sql} AS primary_match, bool_or(a.is_urgent) AS is_urgent, bool_or(a.is_hot) AS is_hot
                FROM articles a WHERE a.is_enriched AND {clause} AND a.pub_date BETWEEN ? AND ?
                GROUP BY a.story_key
                ORDER BY primary_match DESC, is_urgent DESC, is_hot DESC, n_sources DESC, published_at DESC LIMIT 3
            """, prim_params + params + [d7, day])
            row = {"theme": t, "label": sel["label"], "mode": sel["mode"], **r,
                   "m7_30": m7_30, "m30_90": m30_90,
                   "share_m7_30": share_m7_30, "share_m30_90": share_m30_90,
                   "state": state, "top_titles_7d": latest}
            if t_from != data_from:
                row["regime_from"] = t_from
            rows.append(row)
        rows.sort(key=lambda x: (x["m7_30"] if x["m7_30"] is not None else -1, x["n7"]), reverse=True)
        rows = rows[:top]
        span = (rng["data_to"] - data_from).days + 1 if data_from and rng["data_to"] else 0
        before_dense = _starts_before(d90, rng.get("dense_data_from"))
        return {"as_of": day,
                "coverage": {"data_from": rng["data_from"], "enriched_from": data_from,
                             "data_to": rng["data_to"],
                             "span_days": span,
                             "sufficient_for_90d": bool(span >= 90 and not before_dense),
                             "dense_data_from": rng.get("dense_data_from"),
                             "window_starts_before_dense": before_dense,
                             "entity_regime_from": regime},
                "rows": rows}

    def cooccur(self, target: str, days: int = 365, as_of: str | None = None,
                kinds: list[str] | None = None, top: int = 15,
                keywords: list[str] | None = None, min_support: int = 3) -> dict[str, Any]:
        """Liệt kê thực thể thường xuất hiện cùng đối tượng, kèm độ nâng (lift) chuẩn hoá.

        `lift = (n_co / n_target) / (n_entity / n_entity_articles)` tính trên tập bài đã làm giàu
        có gắn ít nhất một thực thể để tránh phóng đại lift do bài thiếu thực thể.

        Args:
            target: Đối tượng gốc (sự kiện, chủ đề, thực thể địa chính trị, ngành, mã).
            days: Cửa sổ lịch sử.
            as_of: Ngày mốc; mặc định ngày mới nhất có dữ liệu.
            kinds: Loại thực thể cần liệt kê; mặc định `TICKER` và `IND_GICS3`.
            top: Số dòng tối đa mỗi loại.
            keywords: Từ khoá thu hẹp đối tượng gốc.
            min_support: Số bài đồng xuất hiện tối thiểu (`n_co >= min_support`).

        Returns:
            Từ điển `target`, `window`, `n_target_articles`, `n_entity_articles`, `by_kind`.
        """
        self._materialize()
        day = self._as_of(as_of)
        start = day - timedelta(days=days - 1)
        kinds = [k.upper() for k in (kinds or ["TICKER", "IND_GICS3"])]
        sel = self.resolve_target(target)
        clause, params = self._match_clause(sel, keywords)
        n_all = self._rows(
            "SELECT count(DISTINCT e.article_id) AS n "
            "FROM article_entities e JOIN articles a USING (article_id) "
            "WHERE a.is_enriched AND a.pub_date BETWEEN ? AND ?",
            [start, day],
        )[0]["n"]
        n_target = self._rows(
            f"SELECT count(DISTINCT a.article_id) AS n FROM articles a "
            f"WHERE a.is_enriched AND {clause} AND a.pub_date BETWEEN ? AND ? "
            f"AND a.article_id IN (SELECT article_id FROM article_entities)",
            params + [start, day],
        )[0]["n"]
        exclude = sel["entities"] or ["__none__"]
        ph = ", ".join("?" for _ in exclude)
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for k in kinds:
            rows = self._rows(f"""
                WITH hit AS (
                    SELECT a.* FROM articles a
                    WHERE a.is_enriched AND {clause} AND a.pub_date BETWEEN ? AND ?
                ),
                co AS (
                    SELECT e.entity_id, count(*) AS n_co, count(DISTINCT h.story_key) AS n_stories,
                           max(h.pub_date) AS last_date, round(avg(h.sent_score), 3) AS net_sent,
                           arg_max(h.title, h.published_at) AS latest_title
                    FROM hit h JOIN article_entities e USING (article_id)
                    WHERE e.kind = ? AND e.entity_id NOT IN ({ph})
                    GROUP BY 1
                    HAVING count(*) >= ?
                ),
                base AS (
                    SELECT e.entity_id, count(*) AS n_entity
                    FROM article_entities e JOIN articles a USING (article_id)
                    WHERE a.is_enriched AND e.kind = ? AND a.pub_date BETWEEN ? AND ?
                    GROUP BY 1
                )
                SELECT co.*, base.n_entity FROM co JOIN base USING (entity_id)
                ORDER BY n_co DESC LIMIT ?
            """, params + [start, day, k, *exclude, int(min_support), k, start, day, top])
            for r in rows:
                r["lift"] = (round((r["n_co"] / n_target) / (r["n_entity"] / n_all), 2)
                             if n_target and n_all and r["n_entity"] else None)
            by_kind[k] = rows
        return {"target": sel, "window": {"from": start, "to": day, "min_support": int(min_support)},
                "n_target_articles": n_target, "n_entity_articles": n_all,
                "n_all_articles": n_all, "by_kind": by_kind}

    def brief(self, on: str | None = None, watchlist: list[str] | None = None,
              lookback_days: int = 1, top_spread: int = 10, top_macro: int = 12) -> dict[str, Any]:
        """Dựng gói dữ liệu bản tin sáng ba tầng từ các bài đã làm giàu: watchlist, vĩ mô, tin lan toả.

        Args:
            on: Ngày bản tin; mặc định ngày mới nhất có dữ liệu.
            watchlist: Danh sách mã cổ phiếu hoặc đối tượng theo dõi.
            lookback_days: Số ngày lịch trước `on` được gộp (tin qua đêm).
            top_spread: Số story lan toả nhất.
            top_macro: Số story vĩ mô.

        Returns:
            Từ điển `as_of`, `window`, `cutoff`, `watchlist`, `macro`, `spread`, `buzz`.
        """
        self._materialize()
        day = self._as_of(on)
        start = day - timedelta(days=lookback_days)
        win = [start, day]
        wl: dict[str, Any] = {}
        for t in watchlist or []:
            sel = self.resolve_target(t)
            clause, params = self._match_clause(sel)
            wl[sel["label"]] = self._stories(
                f"a.is_enriched AND {clause} AND a.pub_date BETWEEN ? AND ?",
                params + win,
                order="is_urgent DESC, is_hot DESC, n_independent_sources DESC, first_published DESC",
            )
        kinds = ", ".join(f"'{k}'" for k in MACRO_KINDS)
        macro = self._stories(
            f"a.is_enriched AND a.article_id IN (SELECT article_id FROM article_entities_all "
            f"WHERE kind IN ({kinds}) AND role = 'primary' AND provenance IN ('BOTH', 'LLM_ONLY')) "
            f"AND a.pub_date BETWEEN ? AND ?",
            win,
            order="is_urgent DESC, is_hot DESC, n_independent_sources DESC, first_published DESC",
            limit=top_macro,
        )
        spread = [
            s for s in self._stories(
                "a.is_enriched AND a.pub_date BETWEEN ? AND ?",
                win,
                order="n_independent_sources DESC, n_sources DESC, n_articles DESC, first_published",
                limit=top_spread * 2,
            )
            if s["n_sources"] >= 2
        ][:top_spread]
        buzz = self.buzz(on=str(day), top=5)
        return {"as_of": day, "window": {"from": start, "to": day}, "cutoff": self.cutoff,
                "watchlist": wl, "macro": macro, "spread": spread,
                "buzz": {"baseline": buzz["baseline"], "rows": [r for r in buzz["rows"] if r["flag"]]}}


def _json_default(obj: Any) -> Any:
    """Chuyển kiểu không tuần tự hoá được (ngày, mảng numpy, Decimal) sang kiểu JSON."""
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if hasattr(obj, "tolist"):
        return obj.tolist()
    if hasattr(obj, "item"):
        return obj.item()
    return str(obj)


def _dump(data: Any) -> str:
    """Tuần tự hoá kết quả thành JSON tiếng Việt có thụt lề."""
    return json.dumps(data, indent=2, ensure_ascii=False, default=_json_default)


def _format_table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    """Định dạng danh sách dòng thành bảng văn bản dễ đọc."""
    if not rows:
        return "Không có dữ liệu phù hợp."
    header = " | ".join(cols)
    sep = " | ".join(["---"] * len(cols))
    lines = [header, sep]
    for r in rows:
        row_str = " | ".join(str(r.get(c, "")).replace("\n", " ")[:60] for c in cols)
        lines.append(row_str)
    return "\n".join(lines)


def _csv(value: str | None) -> list[str] | None:
    """Tách chuỗi phân tách bằng dấu phẩy thành danh sách, bỏ phần tử rỗng."""
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()]


def build_parser() -> argparse.ArgumentParser:
    """Dựng bộ phân tích tham số dòng lệnh cho mọi lens."""
    parser = argparse.ArgumentParser(
        description="Động cơ DuckDB nhúng truy vấn Lakehouse cho fpts-market-intel"
    )
    parser.add_argument("--root", help="Đường dẫn gốc Lakehouse tùy chọn")
    parser.add_argument("--master-db", default="auto", help="Đường dẫn news_research_master.db cho Intraday Delta")
    parser.add_argument("--include-mentions", action="store_true",
                        help="Bao gồm cả thực thể nhắc phụ (mentioned) và CODE_ONLY")
    parser.add_argument("--cutoff", help="Mốc point-in-time ICT YYYY-MM-DDTHH:MM; chỉ dùng bài có available_at trước mốc")
    parser.add_argument("--no-cache", action="store_true", help="Không đọc/ghi cache cục bộ")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("status", help="Kiểm tra độ tươi dữ liệu và số lượng bài")
    sub.add_parser("check-env", help="Kiểm tra trình thông dịch Python, duckdb và đường dẫn Lakehouse")

    rr = sub.add_parser("request-refresh", help="Ghi tín hiệu yêu cầu làm tươi ưu tiên vào ops.db")
    rr.add_argument("--target", required=True, help="Mã cổ phiếu hoặc chủ đề cần ưu tiên")
    rr.add_argument("--reason", default="analyst_on_demand", help="Lý do yêu cầu")
    rr.add_argument("--ops-db", help="Đường dẫn ops.db tùy chọn")

    t_p = sub.add_parser("ticker", help="Soi tin tức theo mã cổ phiếu")
    t_p.add_argument("--symbol", required=True, help="Mã cổ phiếu (VD: HPG)")
    t_p.add_argument("--limit", type=int, default=15, help="Số bài tối đa")
    t_p.add_argument("--sentiment", choices=["pos", "neg", "neu"], help="Lọc sắc thái")
    t_p.add_argument("--include-mentions", action="store_true", default=argparse.SUPPRESS,
                     help="Bao gồm cả thực thể nhắc phụ (mentioned) và CODE_ONLY")
    t_p.add_argument("--json", action="store_true", help="Xuất dạng JSON")

    u_p = sub.add_parser("urgent", help="Lọc tin tức khẩn cấp (urgent, today)")
    u_p.add_argument("--limit", type=int, default=20, help="Số bài tối đa")
    u_p.add_argument("--urgent-only", action="store_true", help="Chỉ lấy bài urgent/urg, không gộp today")
    u_p.add_argument("--json", action="store_true", help="Xuất dạng JSON")

    s_p = sub.add_parser("sector", help="Thống kê sắc thái thị trường 14 phiên gần nhất")
    s_p.add_argument("--days", type=int, default=14, help="Số phiên trả về")
    s_p.add_argument("--json", action="store_true", help="Xuất dạng JSON")

    q_p = sub.add_parser("query", help="Chạy câu SQL DuckDB tùy biến")
    q_p.add_argument("--sql", required=True, help="Câu SQL ({articles}, articles, article_entities)")
    q_p.add_argument("--json", action="store_true", help="Xuất dạng JSON")

    l_p = sub.add_parser("lookup", help="Tìm mã thực thể theo chuỗi")
    l_p.add_argument("--text", required=True, help="Chuỗi cần tìm (VD: lai suat, MY, ngan hang)")
    l_p.add_argument("--limit", type=int, default=20)

    sub.add_parser("themes-list", help="Liệt kê chủ đề cấu hình trong config/themes.json")

    tl = sub.add_parser("timeline", help="Dòng thời gian story theo đối tượng")
    tl.add_argument("--target", required=True, help="Mã, thực thể, chủ đề hoặc từ khoá")
    tl.add_argument("--from", dest="date_from", help="Ngày bắt đầu YYYY-MM-DD")
    tl.add_argument("--to", dest="date_to", help="Ngày kết thúc YYYY-MM-DD")
    tl.add_argument("--days", type=int, default=90, help="Độ dài cửa sổ khi thiếu --from")
    tl.add_argument("--grain", choices=["day", "week", "month"], default="week")
    tl.add_argument("--keywords", help="Từ khoá thu hẹp, phân tách dấu phẩy")
    tl.add_argument("--max-stories", type=int, default=60)

    w = sub.add_parser("window", help="Tin quanh một phiên biến động giá")
    w.add_argument("--target", required=True, help="Mã cổ phiếu (hỗ trợ nhiều mã cách dấu phẩy) hoặc đối tượng")
    w.add_argument("--date", required=True, help="Ngày/phiên biến động YYYY-MM-DD")
    w.add_argument("--before", type=int, default=3)
    w.add_argument("--after", type=int, default=2)
    w.add_argument("--basis", choices=["trade_date", "pub_date"], default="trade_date",
                   help="Gom theo phiên giao dịch (sau 14:45 và ngày nghỉ sang phiên kế) hoặc ngày đăng")
    w.add_argument("--no-related", action="store_true", help="Bỏ tin ngành và vĩ mô")

    b = sub.add_parser("buzz", help="Thực thể có lượng tin đột biến")
    b.add_argument("--date", help="Ngày/phiên xét YYYY-MM-DD")
    b.add_argument("--lookback", type=int, default=20)
    b.add_argument("--kind", default="TICKER", help="TICKER, IND_GICS3, MACRO_THEME, ... hoặc ALL")
    b.add_argument("--top", type=int, default=10)
    b.add_argument("--min-articles", type=int, default=BUZZ_MIN_ARTICLES)
    b.add_argument("--universe", help="Rổ mã trong config/universes.json (vn30, vn100)")
    b.add_argument("--z-min", type=float, default=2.0)
    b.add_argument("--basis", choices=["trade_date", "pub_date"], default="trade_date",
                   help="Gom theo phiên giao dịch hoặc ngày đăng")

    p = sub.add_parser("pulse", help="Tâm lý tin tức theo kỳ và phân vị lịch sử")
    p.add_argument("--to", dest="date_to")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--grain", choices=["day", "week"], default="day")
    p.add_argument("--target", help="Đối tượng tùy chọn; bỏ trống là toàn thị trường")
    p.add_argument("--history-days", type=int, default=365)
    p.add_argument("--basis", choices=["trade_date", "pub_date"], default="trade_date",
                   help="Gom theo phiên giao dịch (sau 14:45 sang phiên kế) hoặc ngày đăng")
    p.add_argument("--universe", help="Rổ mã trong config/universes.json (vn30, vn100)")

    th = sub.add_parser("themes", help="Chủ đề đang nóng lên hay nguội đi (7/30/90 ngày)")
    th.add_argument("--themes", help="Danh sách chủ đề/thực thể, phân tách dấu phẩy")
    th.add_argument("--kind", help="Xếp hạng theo loại thực thể thay cho themes.json")
    th.add_argument("--as-of")
    th.add_argument("--top", type=int, default=20)

    c = sub.add_parser("cooccur", help="Thực thể thường xuất hiện cùng đối tượng")
    c.add_argument("--target", required=True)
    c.add_argument("--days", type=int, default=365)
    c.add_argument("--as-of")
    c.add_argument("--kinds", default="TICKER,IND_GICS3")
    c.add_argument("--top", type=int, default=15)
    c.add_argument("--min-support", type=int, default=3, help="Số bài đồng xuất hiện tối thiểu")
    c.add_argument("--keywords", help="Từ khoá thu hẹp, phân tách dấu phẩy")

    br = sub.add_parser("brief", help="Gói dữ liệu bản tin sáng ba tầng")
    br.add_argument("--date")
    br.add_argument("--watchlist", help="Mã theo dõi, phân tách dấu phẩy")
    br.add_argument("--lookback-days", type=int, default=1)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Điểm vào dòng lệnh của lakehouse_client."""
    if sys.platform == "win32" and sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    args = build_parser().parse_args(argv)

    if args.action == "check-env":
        diag = check_python_environment(args.root)
        print(_dump(diag))
        return 0 if diag["ok"] else 1

    if args.action == "request-refresh":
        try:
            print(_dump(request_priority_refresh(args.target, reason=args.reason, ops_db=args.ops_db)))
            return 0
        except Exception as exc:
            print(f"Lỗi ghi yêu cầu làm tươi: {exc}", file=sys.stderr)
            return 1

    inc_mentions = bool(getattr(args, "include_mentions", False))
    try:
        client = NewsLakehouseClient(
            root=args.root,
            include_mentions=inc_mentions,
            master_db=args.master_db,
            cutoff=args.cutoff,
            cache=not args.no_cache,
        )
    except Exception as exc:
        print(f"Lỗi khởi tạo Lakehouse Client: {exc}", file=sys.stderr)
        return 1

    try:
        if args.action == "status":
            print(_dump(client.status()))
        elif args.action == "ticker":
            results = client.query_ticker(symbol=args.symbol, limit=args.limit,
                                          sentiment=args.sentiment,
                                          include_mentions=inc_mentions)
            if args.json:
                print(_dump(results))
            else:
                print(f"--- Kết quả cho mã {args.symbol.upper()} ({len(results)} bài) ---")
                print(_format_table(results, ["published_at", "title", "sentiment", "time_sensitivity"]))
        elif args.action == "urgent":
            results = client.query_urgent(limit=args.limit, urgent_only=bool(args.urgent_only))
            if args.json:
                print(_dump(results))
            else:
                print(f"--- Danh sách tin tức khẩn cấp ({len(results)} bài) ---")
                print(_format_table(results, ["published_at", "title", "symbols", "sentiment",
                                              "time_sensitivity"]))
        elif args.action == "sector":
            results = client.query_sector_pulse(days=args.days)
            if args.json:
                print(_dump(results))
            else:
                print("--- Thống kê sắc thái thị trường theo phiên ---")
                print(_format_table(results, ["trade_date", "total_articles", "pos_count",
                                              "neg_count", "neu_count"]))
        elif args.action == "query":
            results = client.query_custom_sql(args.sql)
            if args.json:
                print(_dump(results))
            elif results:
                print(_format_table(results, list(results[0].keys())[:5]))
            else:
                print("Truy vấn thành công nhưng không có kết quả.")
        elif args.action == "lookup":
            print(_dump(client.lookup_entities(args.text, args.limit)))
        elif args.action == "themes-list":
            print(_dump(client.themes))
        elif args.action == "timeline":
            print(_dump(client.timeline(args.target, args.date_from, args.date_to, args.days,
                                        args.grain, _csv(args.keywords), args.max_stories)))
        elif args.action == "window":
            print(_dump(client.event_window(args.target, args.date, args.before, args.after,
                                            related=not args.no_related, basis=args.basis)))
        elif args.action == "buzz":
            print(_dump(client.buzz(args.date, args.lookback, args.kind, args.top,
                                    args.min_articles, args.z_min, args.universe, basis=args.basis)))
        elif args.action == "pulse":
            print(_dump(client.sentiment_pulse(args.date_to, args.days, args.grain, args.target,
                                               args.history_days, basis=args.basis,
                                               universe=args.universe)))
        elif args.action == "themes":
            print(_dump(client.theme_trend(_csv(args.themes), args.kind, args.as_of, args.top)))
        elif args.action == "cooccur":
            print(_dump(client.cooccur(args.target, args.days, args.as_of, _csv(args.kinds),
                                       args.top, _csv(args.keywords), min_support=args.min_support)))
        elif args.action == "brief":
            print(_dump(client.brief(args.date, _csv(args.watchlist), args.lookback_days)))
    except Exception as exc:
        print(f"Lỗi truy vấn: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
