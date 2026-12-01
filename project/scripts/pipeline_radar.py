"""Bộ công cụ CLI trinh sát, quan sát và kiểm soát trạng thái vận hành News-Scape."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Cấu hình UTF-8 cho Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.core.config import get_data_paths, resolve_harness_db  # noqa: E402
from src.db.preflight import probe_write, resolve_db_path  # noqa: E402

_INIT_DATA_ROOT = PROJECT_ROOT / "data"
_INIT_ARTICLE_TASK_DIR = _INIT_DATA_ROOT / "agent_tasks" / "article"
_INIT_USER_OUTPUT_DIR = PROJECT_ROOT.parent / "users" / "output"
_INIT_HARNESS_DB = PROJECT_ROOT.parent / "harness.db"
DATA_ROOT = _INIT_DATA_ROOT
ARTICLE_TASK_DIR = _INIT_ARTICLE_TASK_DIR
USER_OUTPUT_DIR = _INIT_USER_OUTPUT_DIR
MANIFEST_YAML = PROJECT_ROOT / "config" / "entities" / "manifest.yaml"
HARNESS_DB = _INIT_HARNESS_DB
PY = '& "C:\\venvs\\news-scape\\Scripts\\python.exe"'


def _article_task_dir() -> Path:
    if Path(ARTICLE_TASK_DIR) != _INIT_ARTICLE_TASK_DIR:
        return Path(ARTICLE_TASK_DIR)
    return get_data_paths().article_tasks


def _user_output_dir() -> Path:
    if Path(USER_OUTPUT_DIR) != _INIT_USER_OUTPUT_DIR:
        return Path(USER_OUTPUT_DIR)
    return get_data_paths().users_output


def _harness_db() -> Path:
    if Path(HARNESS_DB) != _INIT_HARNESS_DB:
        return Path(HARNESS_DB)
    return resolve_harness_db()


def get_db_connection() -> sqlite3.Connection:
    """Mở kết nối chỉ đọc tới đúng cơ sở dữ liệu mà bước nạp ghi vào.

    Returns:
        Kết nối SQLite ở chế độ `mode=ro`.
    """
    uri = f"file:{resolve_db_path().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _local_naive(ts: str) -> datetime:
    """Đổi chuỗi ISO có hoặc không có múi giờ thành giờ máy không kèm múi giờ.

    Args:
        ts: Chuỗi thời điểm dạng ISO.

    Returns:
        Thời điểm theo giờ máy.
    """
    clean = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean)
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def latest_wave() -> dict | None:
    """Đọc mô tả của đợt Article Lane được đóng gói gần nhất.

    Returns:
        Nội dung tệp `wave_<mã>.json` mới nhất, hoặc None khi chưa có đợt nào.
    """
    task_dir = _article_task_dir()
    if not task_dir.exists():
        return None
    entries: list[tuple[float, Path]] = []
    try:
        with os.scandir(task_dir) as it:
            for entry in it:
                name = entry.name
                if name.startswith("wave_") and name.endswith(".json"):
                    try:
                        entries.append((entry.stat().st_mtime, Path(entry.path)))
                    except OSError:
                        continue
    except OSError:
        return None
    if not entries:
        return None
    entries.sort(key=lambda x: x[0], reverse=True)
    best = None
    for _, fp in entries[:5]:
        try:
            m = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if m.get("wave") and (best is None
                              or m.get("created_epoch", 0) > best.get("created_epoch", 0)):
            best = m
    return best


def wave_state(conn: sqlite3.Connection, manifest: dict) -> dict:
    """Xác định đợt đang ở nửa nào của vòng đời và lệnh kế tiếp của nó.

    Bốn trạng thái theo đúng thứ tự vòng đời: còn lô chưa có đầu ra (chạy chương
    trình điều phối), có bài gửi đi mà chưa nhận được bản ghi (vá), đủ bản ghi nhưng
    cơ sở dữ liệu chưa đủ (hoàn tất), và đã xong.

    Args:
        conn: Kết nối SQLite chỉ đọc.
        manifest: Mô tả đợt do bước đóng gói sinh ra.

    Returns:
        Từ điển số đo của đợt kèm khoá `phase` và `next` (lệnh kế tiếp, rỗng khi xong).
    """
    from scripts import article_run as ar

    wave = manifest["wave"]
    have, missing = ar.pending_batches(wave)
    ids = ar.wave_article_ids(wave)
    n = len(ids)
    received = ar.wave_received_ids(wave) if have else set()
    cov = ar.coverage_of(conn, ids) if ids else {"l1_ok": set(), "gold_ok": set()}
    st = {"wave": wave, "n": n, "batches": len(have) + len(missing),
          "have": len(have), "missing": missing, "received": len(received),
          "l1_ok": len(cov["l1_ok"]), "gold_ok": len(cov["gold_ok"]),
          "created_at": manifest.get("created_at", "?")}

    finish = f"{PY} scripts/article_run.py --wave {wave} --finish"
    if missing:
        kind = "repair" if all("_r" in b[len(f"article_{wave}_"):] for b in missing) else "conductor"
        st["phase"] = f"{len(missing)} lô chưa có đầu ra mô hình"
        st["next"] = (f"Chạy trọn data/agent_tasks/article/wave_{wave}.{kind}.ts trong MỘT "
                      f"lệnh run_code (preset news-scape-conductor), rồi: {finish}")
    elif n and len(received) < n:
        st["phase"] = f"{n - len(received)} bài đã gửi mà chưa nhận được bản ghi"
        st["next"] = f"{PY} scripts/article_run.py --wave {wave} --repair"
    elif n and min(st["l1_ok"], st["gold_ok"]) / n < ar.MIN_COVERAGE:
        st["phase"] = "đủ bản ghi nhưng cơ sở dữ liệu chưa đủ"
        st["next"] = finish
    else:
        st["phase"] = "đã xong"
        st["next"] = ""
    return st


def _ops_excluded_ids(ops_db_path: Path, max_attempts: int) -> tuple[set[str], bool]:
    """Đọc danh sách bài đang giữ chỗ hoặc hết lượt thử từ `ops.db` ở chế độ chỉ đọc.

    Args:
        ops_db_path: Đường dẫn tới `ops.db`.
        max_attempts: Ngưỡng số lần thử tối đa trước khi loại bài.

    Returns:
        Cặp `(tập_article_id_bị_loại, cờ_tồn_tại_ops_db)`.
    """
    if not ops_db_path.exists():
        return set(), False
    try:
        from src.ops.store import RELEASED_WAVE_STATUSES

        conn = sqlite3.connect(f"file:{ops_db_path.as_posix()}?mode=ro", uri=True)
        try:
            marks = ",".join("?" * len(RELEASED_WAVE_STATUSES))
            rows = conn.execute(
                f"SELECT DISTINCT article_id FROM ops_wave_articles "
                f"WHERE wave_id IN (SELECT wave_id FROM ops_waves WHERE status NOT IN ({marks})) "
                "UNION "
                "SELECT article_id FROM ops_article_attempts WHERE attempts >= ?",
                (*RELEASED_WAVE_STATUSES, max_attempts),
            ).fetchall()
            return {r[0] for r in rows}, True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — radar chỉ đọc không được chết vì ops.db
        return set(), False


def ops_summary() -> dict | None:
    """Đọc trạng thái control plane từ `ops.db` ở chế độ chỉ đọc.

    Returns:
        Từ điển trạng thái daemon, hoặc None khi chưa có `ops.db`.
    """
    try:
        from src.ops.breakers import BreakerState
        from src.ops.config import resolve_paths
        from src.ops.order import load_order
        from src.ops.store import ACTIVE_WAVE_STATUSES, now_vn, parse_iso

        paths = resolve_paths()
        if not paths.ops_db.exists():
            return None
        conn = sqlite3.connect(f"file:{paths.ops_db.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            def _state(k: str) -> str | None:
                row = conn.execute("SELECT value FROM ops_state WHERE key = ?", (k,)).fetchone()
                return row[0] if row else None

            hb_ts = parse_iso(_state("heartbeat_at"))
            age = (now_vn() - hb_ts).total_seconds() if hb_ts else None
            unsent = conn.execute(
                "SELECT COUNT(*) FROM ops_alerts WHERE sent_at IS NULL"
            ).fetchone()[0]
            marks = ",".join("?" * len(ACTIVE_WAVE_STATUSES))
            active_row = conn.execute(
                f"SELECT * FROM ops_waves WHERE status IN ({marks}) "
                "ORDER BY opened_at DESC LIMIT 1",
                ACTIVE_WAVE_STATUSES,
            ).fetchone()
            active = dict(active_row) if active_row is not None else None
            breaker_rows = conn.execute(
                "SELECT provider, state, consecutive_failures, last_class, reopen_at, reason "
                "FROM provider_breakers WHERE state != 'CLOSED'"
            ).fetchall()
            open_breakers = [
                BreakerState(
                    provider=r["provider"],
                    state=r["state"],
                    consecutive_failures=r["consecutive_failures"],
                    last_class=r["last_class"],
                    reopen_at=r["reopen_at"],
                    reason=r["reason"],
                )
                for r in breaker_rows
            ]
            return {
                "alive": age is not None and age < 180,
                "age": age,
                "level": load_order(paths.standing_order).effective_level(),
                "paused": _state("paused") == "1",
                "active": active,
                "open_breakers": open_breakers,
                "unsent": unsent,
            }
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — radar không được chết vì tầng vận hành
        return None


def cmd_status(args: argparse.Namespace) -> None:
    """Truy vấn điểm chạm hiện tại của Article Lane và đề xuất đúng lệnh kế tiếp.

    Article Lane là đường xử lý duy nhất. Radar không đọc và không khuyến nghị gì
    thuộc lane L1/Gold cũ (`l1_tasks`, hàng đợi `work_items`, packet `agent_tasks/l1`),
    vì mọi khuyến nghị ấy dẫn phía điều phối đi sai đường.

    Args:
        args: Tham số dòng lệnh đã phân tích.
    """
    from scripts.article_pack import (
        ANALYZED_L1,
        date_bounds,
        load_candidates,
        thin_ids_for_rows,
    )

    as_json = bool(getattr(args, "json", False))
    full_deleted = bool(getattr(args, "full_deleted", False))
    target_date = args.date or f"{datetime.now():%Y-%m-%d}"
    lo, hi = date_bounds(target_date)

    if not as_json:
        print("=" * 80)
        print(f" 🛰️  NEWS-SCAPE PIPELINE RADAR — ARTICLE LANE — [{target_date}]")
        print("=" * 80)

    probe = probe_write()
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT max(last_run_ts) FROM scraper_heartbeat WHERE scraper_name NOT LIKE '%-%'")
    ref_ts_str = (cur.fetchone() or [None])[0]
    if not ref_ts_str:
        cur.execute("SELECT max(fetched_at) FROM articles")
        ref_ts_str = (cur.fetchone() or [None])[0]
    scrape_delay_minutes = None
    if ref_ts_str:
        try:
            scrape_delay_minutes = max(0, int(
                (datetime.now() - _local_naive(ref_ts_str)).total_seconds() / 60))
        except ValueError:
            pass

    # Tổng hợp số liệu theo NGÀY ĐĂNG trong một lần quét CTE theo khoảng chỉ mục.
    cur.execute(f"""
        WITH today AS (
            SELECT url_title_hash FROM articles
            WHERE published_at >= ? AND published_at < ?
        )
        SELECT
            (SELECT count(*) FROM today),
            (SELECT count(*) FROM today t WHERE EXISTS (
                SELECT 1 FROM l1_outputs o
                WHERE o.article_id = t.url_title_hash AND {ANALYZED_L1}
            )),
            (SELECT count(*) FROM today t WHERE EXISTS (
                SELECT 1 FROM agent_outputs o
                WHERE o.article_id = t.url_title_hash AND o.dod_pass = 1
            )),
            (SELECT count(*) FROM today t WHERE EXISTS (
                SELECT 1 FROM l1_outputs o
                WHERE o.article_id = t.url_title_hash AND o.l1_source = 'inherited'
            )),
            (SELECT max(o.created_at) FROM today t
             CROSS JOIN agent_outputs o ON o.article_id = t.url_title_hash
             WHERE o.dod_pass = 1)
    """, (lo, hi))
    crawled_count, l1_cov, gold_cov, inherited_today, last_gold_ts = cur.fetchone()
    covered = {"l1_outputs": int(l1_cov or 0), "agent_outputs": int(gold_cov or 0)}
    inherited_today = int(inherited_today or 0)

    # Cùng một câu truy vấn với bước đóng gói, tách bài mỏng song song và đối chiếu ops.db.
    _candidates = load_candidates(
        conn, date=target_date, limit=1_000_000,
        only_pending=True, exclude_thin=False, with_content=False,
    )
    thin_ids = thin_ids_for_rows(conn, _candidates)
    thin_today = len(thin_ids)
    non_thin_ids = {
        (r["article_id"] if isinstance(r, (sqlite3.Row, dict)) else r[0])
        for r in _candidates
    } - thin_ids
    pending_total = len(non_thin_ids)

    excluded_all: set[str] = set()
    ops_exists = False
    try:
        from src.ops.config import load_config, resolve_paths

        _ops_paths = resolve_paths()
        _max_att = int(load_config().get("wave", {}).get("max_attempts_per_article", 2))
        excluded_all, ops_exists = _ops_excluded_ids(_ops_paths.ops_db, _max_att)
    except Exception:  # noqa: BLE001
        excluded_all, ops_exists = set(), False

    excluded_today = len(non_thin_ids & excluded_all)
    pending_today = len(non_thin_ids - excluded_all)

    source_deleted = "(metadata_json LIKE '%\"source_deleted\": true%' " \
                     "OR metadata_json LIKE '%\"source_deleted\":true%')"
    # Tăng vọt 404/410 tập trung ở MỘT domain hầu như luôn là site đổi cấu trúc URL
    # hoặc selector chứ không phải tin bị gỡ thật. Mặc định gộp chung cửa sổ 3 ngày
    # để chỉ đọc `metadata_json` một lượt duy nhất (< 5s).
    if full_deleted:
        cur.execute(f"""
            SELECT source_domain, sum(CASE WHEN {source_deleted} THEN 1 ELSE 0 END), count(1)
            FROM articles WHERE published_at >= ? AND published_at < ? GROUP BY source_domain
        """, (lo, hi))
        deleted_by_domain = [(r[0], int(r[1] or 0), int(r[2] or 0)) for r in cur.fetchall() if r[1]]
        source_deleted_count = sum(r[1] for r in deleted_by_domain)
        cur.execute(f"SELECT count(1) FROM articles WHERE {source_deleted}")
        source_deleted_total = int(cur.fetchone()[0])
        deleted_scope_label = "tổng tích lũy"
    else:
        since_3d = (datetime.strptime(target_date[:10], "%Y-%m-%d").date() - timedelta(days=3)).isoformat()
        cur.execute(f"""
            SELECT source_domain,
                   (published_at >= ?) AS is_today,
                   sum(CASE WHEN {source_deleted} THEN 1 ELSE 0 END),
                   count(1)
            FROM articles
            WHERE published_at >= ? AND published_at < ?
            GROUP BY source_domain, is_today
        """, (lo, since_3d, hi))
        deleted_by_domain = []
        source_deleted_count = 0
        source_deleted_total = 0
        for dom, is_today, n_del, n_tot in cur.fetchall():
            nd = int(n_del or 0)
            source_deleted_total += nd
            if is_today and nd:
                source_deleted_count += nd
                deleted_by_domain.append((dom, nd, int(n_tot or 0)))
        deleted_scope_label = "3 ngày gần nhất"

    # Sổ lỗi derive Bronze→Silver (ADR 0007). Dead-letter là nội dung không bao giờ
    # tới được bước phân tích hay người dùng.
    try:
        cur.execute("""
            SELECT sum(CASE WHEN dead_letter=0 THEN 1 ELSE 0 END),
                   sum(CASE WHEN dead_letter=1 THEN 1 ELSE 0 END)
            FROM silver_failures
        """)
        _r = cur.fetchone()
        silver_blocking, silver_dead = int(_r[0] or 0), int(_r[1] or 0)
    except sqlite3.OperationalError:
        silver_blocking = silver_dead = 0

    # Độ phủ thu thập (rule 10): sitemap độc lập báo bao nhiêu bài so với kho đang có.
    try:
        cur.execute("""
            SELECT source_domain, sum(ref_n), sum(missing_n)
            FROM capture_coverage WHERE day >= date(?, '-1 day') GROUP BY source_domain
            ORDER BY source_domain
        """, (target_date,))
        coverage = [(r[0], int(r[1] or 0), int(r[2] or 0)) for r in cur.fetchall()]
        cur.execute("SELECT count(1) FROM discovered_urls WHERE state='discovered'")
        capture_pending = int(cur.fetchone()[0])
        cur.execute("SELECT count(1) FROM silver_failures WHERE dead_letter=1 "
                    "AND last_error LIKE '%raw_missing%'")
        raw_lost = int(cur.fetchone()[0])
    except sqlite3.OperationalError:
        coverage, capture_pending, raw_lost = [], 0, 0

    # Trùng lặp theo cụm câu chuyện (ADR 0016) và tín hiệu chú ý bất thường của phiên gần nhất.
    try:
        cur.execute("""
            SELECT cm.role, count(1)
            FROM articles a
            CROSS JOIN cluster_members cm ON cm.article_id = a.url_title_hash
            WHERE a.published_at >= ? AND a.published_at < ?
            GROUP BY cm.role
        """, (lo, hi))
        dup_roles = {r[0]: r[1] for r in cur.fetchall()}
        cur.execute("""
            SELECT trade_date, entity_id, ama_z, n_articles, n_sources FROM signal_daily
            WHERE trade_date = (SELECT max(trade_date) FROM signal_daily)
              AND n_articles >= 3 AND n_sources >= 2 AND ama_z IS NOT NULL
            ORDER BY ama_z DESC LIMIT 3
        """)
        attention = cur.fetchall()
    except sqlite3.OperationalError:
        dup_roles, attention = {}, []

    manifest = latest_wave()
    wave = wave_state(conn, manifest) if manifest else None
    conn.close()

    ops = ops_summary()

    recs: list[tuple[str, str, str]] = []
    daemon_owns_waves = bool(ops and ops["alive"] and ops["level"] != "L0"
                             and not ops["paused"])
    if ops is not None and not ops["alive"]:
        recs.append(("HIGH", "ops_daemon không chạy: không ai tự mở đợt hay báo sự cố.",
                     "schtasks /Run /TN news-scape-ops"))

    if not probe.ok:
        recs.append(("MEDIUM", f"Phiên này không ghi được DB ({probe.reason}). Chuẩn bị đợt "
                               f"và chạy mô hình vẫn làm được; `--finish` và giao hàng phải "
                               f"chạy với danger-full-access.",
                     f"{PY} scripts/article_run.py --where"))

    if scrape_delay_minutes is not None and scrape_delay_minutes > 120:
        recs.append(("HIGH", f"Khoảng trống cào tin {scrape_delay_minutes // 60}h (máy sleep "
                             f"hoặc scheduler dừng). Cào vét bù ngay.",
                     f"{PY} scripts/run_once.py"))
    elif scrape_delay_minutes is not None and scrape_delay_minutes > 45:
        recs.append(("MEDIUM", f"Cào tin chậm ({scrape_delay_minutes} phút chưa có nhịp mới).",
                     f"{PY} scripts/run_once.py"))

    if coverage:
        red_cov = [(d, 100.0 * m / r) for d, r, m in coverage if r and 100.0 * m / r > 2.0]
        if red_cov:
            recs.append(("HIGH", f"Thu thập thiếu so với sitemap ở {len(red_cov)} nguồn "
                                 f"(vượt ngưỡng 2%); {capture_pending:,} URL chờ cào bù.",
                         f"{PY} scripts/capture_reconcile.py run --limit 100 --budget 600"))

    if silver_dead and raw_lost:
        recs.append(("HIGH", f"{raw_lost} bài còn trong kho nhưng đã mất tệp Bronze (raw_missing). "
                             f"Cào lại theo URL để phục hồi raw.",
                     f"{PY} scripts/capture_reconcile.py recapture --limit 100 --budget 600"))
    elif silver_dead:
        recs.append(("HIGH", f"{silver_dead} tệp Bronze DEAD-LETTER ở Silver: nội dung không "
                             f"bao giờ tới được bước phân tích. Đây là mất dữ liệu thật.",
                     "SELECT meta_path, attempts, last_error FROM silver_failures "
                     "WHERE dead_letter=1; — sửa gốc rồi xoá hàng đó để derive thử lại"))
    elif silver_blocking:
        recs.append(("MEDIUM", f"{silver_blocking} tệp Bronze đang chặn watermark Silver.",
                     "SELECT meta_path, attempts, last_error FROM silver_failures "
                     "WHERE dead_letter=0;"))

    for dom, deleted, total in deleted_by_domain:
        if deleted > 10 and total and (deleted / total) > 0.3:
            recs.append(("HIGH", f"Domain {dom}: {deleted}/{total} bài trả 404/410 — nghi site "
                                 f"đổi cấu trúc URL/selector, không phải tin bị gỡ thật.",
                         f"{PY} scripts/validate_capture.py {dom.split('.')[0]}"))

    # Một đợt tại một thời điểm: đợt gần nhất chưa xong thì không mở đợt mới.
    wave_open = bool(wave and wave["next"])
    if daemon_owns_waves and (wave_open or pending_today):
        recs.append(("INFO", f"ops_daemon ({ops['level']}) đang giữ việc mở và chạy đợt; "
                             f"không mở đợt tay song song.",
                     f"{PY} scripts/ops_daemon.py status"))
    elif wave_open:
        recs.append(("HIGH", f"Đợt {wave['wave']}: {wave['phase']}.", wave["next"]))
    elif pending_today:
        new_wave = f"W{datetime.now():%m%d%H%M}"
        # Không truyền `--batch`: `article_pack` tự chọn cỡ lô theo số bài thật để
        # đợt gọn trong một sóng song song. Ghim số cứng ở đây sẽ đè mất lựa chọn ấy.
        recs.append(("HIGH", f"{pending_today:,} bài đăng ngày {target_date} chờ phân tích.",
                     f"{PY} scripts/article_run.py --wave {new_wave} --date {target_date} "
                     f"--limit {pending_today}"))

    if not wave_open and covered["agent_outputs"]:
        files = list(_user_output_dir().glob(f"*/{target_date}.xlsx"))
        newest = max((f.stat().st_mtime for f in files), default=0.0)
        stale = False
        if files and last_gold_ts:
            try:
                stale = _local_naive(last_gold_ts).timestamp() > newest
            except ValueError:
                pass
        if not files or stale:
            why = ("chưa xuất tệp giao hàng" if not files
                   else "tệp giao hàng cũ hơn kết quả phân tích mới nhất")
            recs.append(("HIGH", f"Đã có bài phân tích ngày {target_date} nhưng {why}.",
                         f"{PY} scripts/write_user_output.py --date {target_date}"))

    if not recs:
        recs.append(("INFO", "Ngày này đã xử lý và giao hàng xong.", "Không cần thao tác thêm."))

    if as_json:
        payload = {
            "date": target_date,
            "crawled_count": crawled_count,
            "l1_covered": covered["l1_outputs"],
            "gold_covered": covered["agent_outputs"],
            "pending_eligible": pending_today,
            "pending_total": pending_total,
            "thin_today": thin_today,
            "ops_excluded_today": excluded_today,
            "ops_excluded_total": len(excluded_all),
            "ops_db_exists": ops_exists,
            "source_deleted_today": source_deleted_count,
            "source_deleted_window_count": source_deleted_total,
            "source_deleted_scope": deleted_scope_label,
            "silver_blocking": silver_blocking,
            "silver_dead": silver_dead,
            "capture_pending": capture_pending,
            "raw_lost": raw_lost,
            "inherited_today": inherited_today,
            "scrape_delay_minutes": scrape_delay_minutes,
            "wave": wave,
            "recommendations": [
                {"priority": p, "description": d, "command": c}
                for p, d, c in recs
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    pct = (100.0 * covered["l1_outputs"] / crawled_count) if crawled_count else 0.0
    print("1. DỮ LIỆU TẠI KHO")
    print(f"   • Bài đăng trong ngày            : {crawled_count:,}")
    print(f"   • Đã phân tích (mô hình, đạt)    : {covered['l1_outputs']:,}/{crawled_count:,} "
          f"({pct:.1f}%) · nội dung đạt {covered['agent_outputs']:,}")
    excl_suffix = f" (đang giữ chỗ/hết lượt trong ops.db: {excluded_today:,})" if ops_exists else ""
    print(f"   • Chờ phân tích (khả dụng cho đợt): {pending_today:,} bài có gói Silver, "
          f"chưa được mô hình phân tích (bản code-first không tính){excl_suffix}")
    if thin_today:
        print(f"   • Bài mỏng chờ Silver             : {thin_today:,} bài không đủ hai "
              f"đoạn đạt độ dài trích dẫn, packer loại khỏi đợt (không tốn token)")
    print(f"   • Bài bị nguồn xóa (404/410)     : {source_deleted_count:,} bài đăng hôm nay / "
          f"{source_deleted_total:,} ({deleted_scope_label})")
    _silver_tag = "🟢" if not (silver_blocking or silver_dead) else (
        "🔴" if silver_dead else "🟡")
    print(f"   • Bronze kẹt ở Silver (ADR 0007) : {_silver_tag} {silver_blocking:,} đang chặn "
          f"watermark / {silver_dead:,} dead-letter")
    if coverage:
        red_cov = [(d, 100.0 * m / r) for d, r, m in coverage if r and 100.0 * m / r > 2.0]
        cov_tag = "🔴" if red_cov else "🟢"
        worst = ", ".join(f"{d.split('.')[0]} thiếu {p:.0f}%" for d, p in
                          sorted(red_cov, key=lambda x: -x[1])[:4]) or "đủ trong ngưỡng 2%"
        print(f"   • Độ phủ thu thập (2 ngày)       : {cov_tag} {worst} · chờ cào bù "
              f"{capture_pending:,}")
    else:
        print("   • Độ phủ thu thập                : ⚪ chưa đối chiếu sitemap "
              "(scripts/capture_reconcile.py reconcile)")
    if dup_roles:
        print(f"   • Trùng lặp trong ngày           : {dup_roles.get('copy', 0):,} bài chép "
              f"(đã kế thừa {inherited_today:,}) · {dup_roles.get('candidate', 0):,} bài cùng sự kiện")
    if attention:
        top = ", ".join(f"{r[1].split(':')[-1]} z={r[2]:.0f} ({r[3]} bài/{r[4]} nguồn)"
                        for r in attention)
        print(f"   • Chú ý bất thường (phiên {attention[0][0]}): {top}")
    if scrape_delay_minutes is not None:
        delay_str = (f"{scrape_delay_minutes} phút" if scrape_delay_minutes < 60
                     else f"{scrape_delay_minutes // 60}h {scrape_delay_minutes % 60}m")
        freshness_tag = ("🟢 Tươi mới" if scrape_delay_minutes <= 30 else
                         "🟡 Chậm nhẹ" if scrape_delay_minutes <= 120 else
                         "🔴 Gián đoạn / Khoảng trống đêm")
        print(f"   • Độ tươi cào tin                : {freshness_tag} (cách đây {delay_str})")
    print(f"   • Cơ sở dữ liệu                  : {'✅' if probe.ok else '❌'} {probe.reason} "
          f"— {probe.path}")
    print()

    print("2. ĐỢT ARTICLE LANE GẦN NHẤT")
    if wave:
        n = wave["n"] or 1
        print(f"   • Mã đợt      : {wave['wave']} (đóng gói {wave['created_at']}) · "
              f"{wave['n']:,} bài · {wave['batches']} lô gồm cả lô vá")
        print(f"   • Đầu ra      : {wave['have']}/{wave['batches']} lô · nhận "
              f"{wave['received']:,}/{wave['n']:,} bài")
        print(f"   • Vào DB      : nhận diện {wave['l1_ok']:,} ({wave['l1_ok'] / n:.1%}) · "
              f"nội dung {wave['gold_ok']:,} ({wave['gold_ok'] / n:.1%})")
        print(f"   • Trạng thái  : {wave['phase']}")
    else:
        print("   • Chưa có đợt nào được đóng gói.")
    print()

    print("3. VẬN HÀNH TỰ CHỦ (ops_daemon, ADR 0012)")
    if ops is None:
        print("   • Chưa cài: python scripts/ops_daemon.py once · scripts/ops_install.ps1")
    else:
        alive = ("🟢 sống" if ops["alive"] else
                 (f"🔴 im lặng {ops['age'] / 60:.0f} phút" if ops["age"] is not None
                  else "⚪ chưa chạy"))
        print(f"   • Daemon      : {alive} · mức {ops['level']}"
              f"{' · TẠM DỪNG' if ops['paused'] else ''}")
        if ops["active"]:
            a = ops["active"]
            print(f"   • Đợt tự động : {a['wave_id']} · {a['status']}/{a['step']}")
        for b in ops["open_breakers"]:
            print(f"   • Breaker     : {b.provider} {b.state} ({b.reason}) mở lại "
                  f"{b.reopen_at or 'khi reset'}")
        print(f"   • Cảnh báo    : {ops['unsent']} chưa gửi · bảng điều khiển: "
              f"python scripts/ops_console.py")
    print()

    print("4. ĐIỂM CHẠM & LỆNH KẾ TIẾP")
    for priority, desc, cmd in recs:
        icon = "🔴" if priority == "HIGH" else ("🟡" if priority == "MEDIUM" else "🟢")
        print(f"   {icon} [{priority}] {desc}")
        print(f"      👉 {cmd}")
    print()
    print("   Mọi lệnh chạy với cwd = project/. Đường xử lý duy nhất là Article Lane")
    print("   (article_run.py). Không dùng l1_route, l1_ingest --code-first, requeue hay")
    print("   agent_l1/agent_gold: lane L1/Gold cũ đã ngừng.")
    print("=" * 80 + "\n")


def _utc_window(date: str) -> tuple[str, str]:
    """Đổi một ngày theo đồng hồ máy thành khoảng mốc UTC để tra sổ cái.

    Args:
        date: Ngày dạng YYYY-MM-DD theo giờ địa phương.

    Returns:
        Cặp mốc đầu và cuối dạng ISO UTC, cùng định dạng với cột `ts` của sổ cái.
    """
    start = datetime.strptime(date, "%Y-%m-%d").astimezone()
    end = start + timedelta(days=1)
    fmt = lambda d: d.astimezone(timezone.utc).isoformat(timespec="seconds")
    return fmt(start), fmt(end)


def _ledger_rows(date: str | None, wave: str | None) -> list[sqlite3.Row]:
    """Đọc các dòng sổ cái token theo ngày hoặc theo đợt.

    Args:
        date: Ngày cần lọc dạng YYYY-MM-DD, bỏ qua khi đã chỉ định đợt.
        wave: Mã đợt cần lọc.

    Returns:
        Danh sách dòng sổ cái, rỗng khi chưa có sổ cái hoặc không dòng nào khớp.
    """
    hdb = _harness_db()
    if not hdb.exists():
        return []
    conn = sqlite3.connect(f"file:{hdb.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if wave:
            sql, params = "SELECT * FROM token_ledger WHERE wave = ?", (wave,)
        else:
            # Sổ cái ghi mốc theo UTC, còn người vận hành nghĩ theo ngày của đồng hồ
            # máy. So thẳng `substr(ts,1,10)` với ngày máy là sai đúng bảy tiếng: mọi
            # đợt chạy trước 07:00 giờ VN bị ghi vào ngày hôm trước theo UTC, nên
            # radar báo "chưa có dòng nào" cho một ngày vừa chạy xong. Vì vậy đổi
            # ngày địa phương thành một khoảng UTC rồi mới so.
            lo, hi = _utc_window(date)
            sql, params = ("SELECT * FROM token_ledger WHERE ts >= ? AND ts < ?",
                           (lo, hi))
        rows = list(conn.execute(sql + " ORDER BY id", params))
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    # Sổ cái ghi ảnh chụp tích luỹ cho mỗi đợt, nên phải khử trước khi cộng. Dùng
    # chung đúng một định nghĩa với `token_ledger.py` để hai công cụ không bao giờ
    # nói hai con số khác nhau về cùng một đợt.
    from scripts.token_ledger import latest_snapshots

    return latest_snapshots(rows)


def cmd_token(args: argparse.Namespace) -> None:
    """Báo cáo token và chi phí thật của đường xử lý bài đăng.

    Lệnh này từng nhân số bài với hai định mức chết — 450 token mỗi bài tầng L1 và
    1.470 tầng Gold — rồi nhân tiếp với một đơn giá gõ thẳng trong mã. Cả ba con số
    đều sai: hai định mức lệch thực tế 21 đến 41 lần, còn đơn giá thì không phân biệt
    ba rổ token mà nhà cung cấp tính riêng. Tệ hơn cả sai số là việc nó **không biết
    bộ nhớ đệm tồn tại**, trong khi token trúng cache rẻ hơn token mới năm mươi lần;
    radar và sổ cái vì thế đưa ra hai con số mâu thuẫn cho cùng một đợt.

    Nay mọi con số đến từ hai nguồn đo thật: sổ cái `token_ledger` cho các đợt đã
    chốt, và checkpoint phiên DSH cho phần đang chạy. Không còn định mức nào.

    Args:
        args: Tham số dòng lệnh đã phân tích.
    """
    from scripts.token_ledger import worker_calls
    from src.agent.prefix import cached_prefix_tokens
    from src.telemetry.dsh_usage import billed_usd, is_peak, iter_sessions, load_pricing
    target_date = args.date or f"{datetime.now():%Y-%m-%d}"
    wave = getattr(args, "wave", None)
    scope = f"đợt {wave}" if wave else f"ngày {target_date}"
    pricing = load_pricing()

    print("=" * 96)
    print(f" 🪙  TOKEN & CHI PHÍ THẬT — {scope}")
    print("=" * 96)
    print("Thước đo: `quota` đếm cả token trúng cache; `USD` là tiền thật theo ba rổ "
          "rời rạc. Hai thước lệch nhau rất xa và không thay thế được nhau.")
    print()

    rows = _ledger_rows(target_date, wave)
    if rows:
        print("1. ĐỢT ĐÃ CHỐT SỔ")
        print("-" * 96)
        print(f"{'thời điểm':17} {'đợt':>6} {'bài':>5} {'miss':>10} {'hit':>11} "
              f"{'out':>9} {'quota':>11} {'lượt':>5} {'USD':>9}")
        for r in rows:
            print(f"{r['ts'][:16]:17} {str(r['wave'] or '-'):>6} {r['n_items']:>5} "
                  f"{r['miss_tokens']:>10,} {r['hit_tokens']:>11,} "
                  f"{r['out_tokens']:>9,} {r['quota_tokens']:>11,} "
                  f"{r['turns_max']:>5} ${r['billed_usd']:>8.4f}")

        miss = sum(r["miss_tokens"] for r in rows)
        hit = sum(r["hit_tokens"] for r in rows)
        out = sum(r["out_tokens"] for r in rows)
        items = sum(r["n_items"] for r in rows)
        usd = sum(r["billed_usd"] for r in rows)
        reasoning = sum(r["reasoning_tokens"] or 0 for r in rows)
        print("-" * 96)
        print(f"CỘNG {len(rows)} dòng · {items:,} bài · quota {miss + hit + out:,} "
              f"token · ${usd:.4f}")

        print()
        print("2. PHÂN RÃ HOÁ ĐƠN THEO RỔ")
        print("-" * 96)
        # Mỗi dòng tính theo khung giá của chính nó. Dùng khung giá lúc chạy báo cáo
        # sẽ thổi phồng một đợt off-peak đem ra xem vào giờ cao điểm đúng gấp đôi.
        def _table(row) -> dict:
            window = "peak" if row["peak_window"] else "off_peak"
            return pricing["models"]["deepseek-flash"][window]

        cost = {"miss": 0.0, "hit": 0.0, "out": 0.0}
        for r in rows:
            t = _table(r)
            cost["miss"] += r["miss_tokens"] * t["input_cache_miss"] / 1e6
            cost["hit"] += r["hit_tokens"] * t["input_cache_hit"] / 1e6
            cost["out"] += r["out_tokens"] * t["output"] / 1e6
        table = _table(rows[-1])
        buckets = (("đầu vào mới (miss)", miss, cost["miss"]),
                   ("đầu vào tái dùng (hit)", hit, cost["hit"]),
                   ("đầu ra", out, cost["out"]))
        total_cost = sum(cost.values())
        for label, tok, money in buckets:
            share = (money / total_cost * 100) if total_cost else 0.0
            print(f"   {label:26} {tok:>12,} token  ${money:>9.4f}  "
                  f"{share:>5.1f}% hoá đơn")
        if miss + hit:
            print(f"   {'tỷ lệ trúng cache':26} {hit / (miss + hit):>12.1%}")
        if reasoning:
            print(f"   ⚠️ reasoning {reasoning:,} token: suy luận chưa tắt cho worker")

        print()
        print("3. BỘ NHỚ ĐỆM CÓ THẬT SỰ TRÚNG KHÔNG")
        print("-" * 96)
        pfx = cached_prefix_tokens()
        # Đếm theo LƯỢT GỌI worker đọc từ mô tả đợt. Đếm theo số phiên là tính cả
        # phiên Conductor — phiên ấy mang persona khác nên không đọc tiền tố của
        # worker, và sàn sẽ đòi một khoản cache không bao giờ tồn tại.
        floor = 0
        for r in rows:
            calls = worker_calls(r["wave"]) or max(0, r["n_sessions"] - 1)
            floor += pfx * max(0, calls - 1)
        if floor:
            gap = max(0, floor - hit)
            verdict = "ĐẠT" if not gap else f"HỤT {gap:,} token"
            print(f"   tiền tố tĩnh {pfx:,} token · sàn tối thiểu {floor:,} · "
                  f"đo được {hit:,} → {verdict}")
            if gap:
                delta = gap * (table["input_cache_miss"]
                               - table["input_cache_hit"]) / 1e6
                print(f"   ≈ ${delta:.4f} trả thừa. Kiểm `build_article_prefix.py "
                      f"--check` trước; persona lệch prefix là nguyên nhân hay gặp nhất.")
        else:
            print("   chưa đủ hai lượt gọi để đối chiếu")

        est_miss = sum(r["est_miss"] or 0 for r in rows)
        est_out = sum(r["est_out"] or 0 for r in rows)
        if est_miss or est_out:
            print()
            print("4. SAI SỐ DỰ TOÁN")
            print("-" * 96)
            for label, est, act in (("đầu vào mới", est_miss, miss),
                                    ("đầu ra", est_out, out)):
                if not est:
                    continue
                print(f"   {label:14} dự toán {est:>10,} · thật {act:>10,} · "
                      f"lệch {(act - est) / est * 100:>+7.1f}%")

        if items:
            print()
            print(f"Mỗi bài: {(miss + hit + out) / items:,.0f} token quota · "
                  f"${usd / items:.6f}")
    else:
        print(f"Chưa có dòng sổ cái nào cho {scope}.")
        print("Sau mỗi đợt, `article_run.py --wave <mã> --finish` sẽ ghi sổ.")

    # Khi xem theo đợt, ngày của phiên phải là ngày của chính đợt ấy. Lấy hôm nay
    # thì một đợt chạy tuần trước luôn hiện "không có phiên nào", nghe như mất dữ
    # liệu trong khi chỉ là so nhầm ngày.
    session_date = target_date
    if wave and rows:
        try:
            session_date = (datetime.fromisoformat(rows[-1]["ts"])
                            .astimezone().strftime("%Y-%m-%d"))
        except (TypeError, ValueError):
            pass
    today = [s for s in iter_sessions("news-scape")
             if datetime.fromtimestamp(s.mtime).strftime("%Y-%m-%d") == session_date]
    print()
    print(f"5. PHIÊN DSH NGÀY {session_date} (gồm cả phần chưa chốt sổ)")
    print("-" * 96)
    if not today:
        print("   Không có phiên nào sửa đổi trong ngày.")
    else:
        print(f"   {'phiên':14} {'miss':>10} {'hit':>11} {'out':>9} {'lượt':>5} "
              f"{'áp suất':>8}")
        for s in today[:12]:
            print(f"   {s.session_id[:12]:14} {s.uncached_input:>10,} "
                  f"{s.cache_read:>11,} {s.output:>9,} {s.turns:>5} "
                  f"{s.pressure_ratio:>7.1%}")
        live_usd = sum(billed_usd(s.uncached_input, s.cache_read, s.output,
                                  pricing=pricing) for s in today)
        worst = max(today, key=lambda s: s.pressure_ratio)
        print(f"   {len(today)} phiên · ${live_usd:.4f} · áp suất cao nhất "
              f"{worst.pressure_ratio:.1%}")
        thresholds = pricing.get("watch_thresholds") or {}
        amber = float(thresholds.get("context_pressure_amber", 0.25))
        red = float(thresholds.get("context_pressure_red", 0.40))
        # Lời khuyên hành động chỉ có nghĩa cho HÔM NAY. In nó khi đang xem một
        # ngày đã qua là hô "dừng ngay" về một phiên đóng từ tuần trước.
        live = session_date == datetime.now().strftime("%Y-%m-%d")
        if not live:
            print(f"   ⓘ  ngày đã qua — áp suất ở trên là số lịch sử, không phải "
                  f"trạng thái đang chạy")
        elif worst.pressure_ratio >= red:
            print("   🔴 vượt ngưỡng đỏ: dừng ngay sau lô hiện tại.")
        elif worst.pressure_ratio >= amber:
            print("   🟡 vượt ngưỡng vàng: xong đợt này thì đóng phiên, "
                  "không mở đợt mới.")
    print("=" * 96)
    print()


def cmd_users(args: argparse.Namespace) -> None:
    """Quan sát và phát hiện các thay đổi đăng ký người dùng mới / thiếu hụt thực thể."""
    print(f"================================================================================")
    print(f" 👥  NEWS-SCAPE USER WATCHLIST & ENTITY MONITOR")
    print(f"================================================================================")

    if not MANIFEST_YAML.exists():
        print(f"❌ Không tìm thấy tệp manifest tại: {MANIFEST_YAML}")
        return

    import yaml
    with open(MANIFEST_YAML, "r", encoding="utf-8") as f:
        manifest = yaml.safe_load(f) or {}

    users = manifest.get("users", {})
    active_users = [u for u, is_active in users.items() if is_active]
    inactive_users = [u for u, is_active in users.items() if not is_active]

    print(f"1. DANH SÁCH NGƯỜI DÙNG TRONG HỆ THỐNG:")
    print(f"   • Đang kích hoạt (Active) : {len(active_users)} ({', '.join(active_users)})")
    print(f"   • Đang tạm dừng (Inactive): {len(inactive_users)} ({', '.join(inactive_users) if inactive_users else 'Không có'})")
    print()

    # Kiểm tra xem có file subscription excel mới nào chưa được kích hoạt không
    subs_dir = PROJECT_ROOT.parent / "users" / "subscriptions"
    if subs_dir.exists():
        excel_files = glob.glob(str(subs_dir / "*_news.xlsx"))
        unregistered = []
        for ef in excel_files:
            uname = os.path.basename(ef).replace("_news.xlsx", "")
            if uname.startswith("_") or uname.lower() in ("template", "_template"):
                continue
            if uname not in users:
                unregistered.append(uname)

        print(f"2. PHÁT HIỆN TẬP TIN ĐĂNG KÝ MỚI (SUBSCRIPTION DISCOVERY):")
        if unregistered:
            print(f"   ⚠️  Phát hiện {len(unregistered)} người dùng có file đăng ký nhưng CHƯA khai báo trong manifest.yaml:")
            for u in unregistered:
                print(f"      👉 User: '{u}' -> Cần thêm vào config/entities/manifest.yaml")
        else:
            print(f"   ✅ Toàn bộ file đăng ký đã được đồng bộ chuẩn với manifest.yaml.")
    print(f"================================================================================\n")


def main() -> None:
    """Điểm nhập lệnh điều phối CLI."""
    parser = argparse.ArgumentParser(description="Hệ thống Công cụ Giám sát & Quản trị Tự động News-Scape.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Lệnh status
    p_status = subparsers.add_parser("status", help="Truy vấn điểm chạm hiện tại và đề xuất hành động kế tiếp.")
    p_status.add_argument("--date", help="Ngày cần quan sát (YYYY-MM-DD), mặc định là hôm nay.")
    p_status.add_argument("--json", action="store_true", help="Xuất trạng thái dạng JSON.")
    p_status.add_argument(
        "--full-deleted",
        action="store_true",
        help="Quét toàn bộ lịch sử bài bị nguồn xóa thay vì 3 ngày gần nhất.",
    )

    # Lệnh token
    p_token = subparsers.add_parser("token", help="Đo lường token burn và đánh giá tiết kiệm chi phí.")
    p_token.add_argument("--date", help="Ngày cần đo lường (YYYY-MM-DD), mặc định là hôm nay.")
    p_token.add_argument("--wave", help="Chỉ xem một đợt, bỏ qua bộ lọc ngày.")

    # Lệnh users
    subparsers.add_parser("users", help="Quan sát và tra soát trạng thái người dùng & danh mục theo dõi.")

    args = parser.parse_args()
    if args.command == "status":
        cmd_status(args)
    elif args.command == "token":
        cmd_token(args)
    elif args.command == "users":
        cmd_users(args)


if __name__ == "__main__":
    main()
