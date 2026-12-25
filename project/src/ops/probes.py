"""Measure pipeline health every minute and emit alerts on state transitions."""

from __future__ import annotations

import json
import shutil
import socket
import sqlite3
import time
from datetime import timedelta
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from src.ops.order import load_order
from src.ops.present import alert_card
from src.ops.store import OpsStore, now_vn, parse_iso


@dataclass
class ProbeResult:
    """Result of one health probe.

    Attributes:
        name: Probe name.
        ok: True when healthy.
        severity: Alert level when unhealthy.
        message: Description.
    """

    name: str
    ok: bool
    severity: str
    message: str


def probe_capture(db_path: Path, cfg: dict) -> ProbeResult:
    """Check the freshness of article capture within the monitored hours.

    Args:
        db_path: Path of `monocle.db`.
        cfg: The `probes` section of the configuration.

    Returns:
        The ProbeResult.
    """
    now = now_vn()
    h0, h1 = (cfg.get("capture_hours") or [0, 24])[:2]
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            row = conn.execute("SELECT MAX(fetched_at) FROM articles").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return ProbeResult("capture", False, "error", f"Không đọc được DB: {exc}")
    last = parse_iso(row[0]) if row else None
    if last is None:
        return ProbeResult("capture", False, "error", "Chưa có bài nào được cào.")
    age = (now - last).total_seconds() / 60
    limit = float(cfg.get("capture_stale_minutes", 30))
    if age > limit and h0 <= now.hour < h1:
        return ProbeResult("capture", False, "error",
                           f"Cào tin đứng {age:.0f} phút (> {limit:.0f}). Bài mới nhất {row[0]}.")
    return ProbeResult("capture", True, "info", f"Bài mới nhất cách {age:.0f} phút.")


def probe_db(db_probe: Callable[[], tuple[bool, str]]) -> ProbeResult:
    """Check that the operations DB is still writable.

    Args:
        db_probe: Write-test function returning (passed, reason).

    Returns:
        The ProbeResult.
    """
    ok, reason = db_probe()
    return ProbeResult("db", ok, "critical", "DB ghi được." if ok else f"DB không ghi được: {reason}")


def probe_disk(data_dir: Path, min_free_gb: float) -> ProbeResult:
    """Check the free space of the data drive.

    Args:
        data_dir: Data directory.
        min_free_gb: Minimum free space threshold in GB.

    Returns:
        The ProbeResult.
    """
    free = shutil.disk_usage(data_dir).free / 1e9
    return ProbeResult("disk", free >= min_free_gb, "error", f"Còn trống {free:.1f} GB.")


def probe_dead_letter(db_path: Path, store: OpsStore, delta_alert: int) -> ProbeResult:
    """Compare the Bronze dead-letter count with the start-of-day baseline.

    Args:
        db_path: Path of `monocle.db`.
        store: Operations store, which holds the start-of-day baseline.
        delta_alert: Increase within the day that triggers an alert.

    Returns:
        The ProbeResult.
    """
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            n = conn.execute("SELECT COUNT(*) FROM silver_failures WHERE dead_letter = 1"
                             ).fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return ProbeResult("dead_letter", True, "info", "Chưa có bảng silver_failures.")
    key = f"dead_letter_base:{now_vn().date().isoformat()}"
    base = store.get_state(key)
    if base is None:
        store.set_state(key, str(n))
        base = str(n)
    delta = n - int(base)
    ok = delta < delta_alert
    return ProbeResult("dead_letter", ok, "error",
                       f"Bronze dead-letter {n:,} (tăng {delta} trong ngày). "
                       f"Xem: pipeline_radar.py status.")


def probe_coverage(db_path: Path, red_pct: float = 2.0, days: int = 2,
                   grace_minutes: float = 30.0) -> ProbeResult:
    """Measure capture coverage against the sitemap (rule 10: missing more than 2% in one day is red).

    Args:
        db_path: Path of `monocle.db`.
        red_pct: Threshold percentage of missing articles.
        days: Number of most recent days to examine.
        grace_minutes: A URL found by reconcile counts as missing only after the backfill
            had this long to capture it.

    Returns:
        The ProbeResult; unhealthy when a (day, source) pair exceeds the missing threshold.
    """
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            rows = conn.execute(
                "SELECT source_domain, SUM(ref_n), SUM(missing_n) FROM capture_coverage "
                "WHERE day >= date('now', ?, 'localtime') GROUP BY source_domain",
                (f"-{days - 1} days",)).fetchall()
            pending = conn.execute("SELECT COUNT(*) FROM discovered_urls "
                                   "WHERE state = 'discovered'").fetchone()[0]
            # `missing_n` is a snapshot taken when reconcile ran: it counts articles published
            # minutes earlier that the backfill captures right after. Only URLs of the window
            # that are still not captured count as a gap, so normal crawl lag stays green.
            cols = {r[1] for r in conn.execute("PRAGMA table_info(discovered_urls)")}
            still: dict[str, int] | None = None
            if "last_seen_at" in cols:
                from datetime import timedelta

                from src.ops.store import now_vn
                cutoff = (now_vn() - timedelta(minutes=grace_minutes)).isoformat(timespec="seconds")
                aged = "AND first_seen_at <= ? " if "first_seen_at" in cols else ""
                still = dict(conn.execute(
                    "SELECT source_domain, COUNT(*) FROM discovered_urls "
                    "WHERE state IN ('discovered', 'dead_letter') "
                    "AND substr(last_seen_at, 1, 10) >= date('now', ?, 'localtime') " + aged
                    + "GROUP BY source_domain",
                    (f"-{days - 1} days",) + ((cutoff,) if aged else ())).fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return ProbeResult("coverage", True, "info", "Chưa có bảng độ phủ thu thập.")
    if still is not None:
        rows = [(d, r, min(m or 0, still.get(d, 0))) for d, r, m in rows]
    bad = [(d, 100.0 * m / r) for d, r, m in rows if r and 100.0 * m / r > red_pct]
    if not bad:
        return ProbeResult("coverage", True, "warn", f"Độ phủ đạt, {pending:,} URL chờ cào bù.")
    worst = ", ".join(f"{d} thiếu {pct:.0f}%" for d, pct in sorted(bad, key=lambda x: -x[1])[:3])
    return ProbeResult("coverage", False, "warn",
                       f"Thu thập thiếu so với sitemap: {worst}; {pending:,} URL chờ cào bù.")


def probe_capture_channels(db_path: Path, *, stale_hours: float = 24.0, cap_hours: float = 6.0,
                           now=None, paused: dict[str, str] | None = None) -> ProbeResult:
    """Check that every reference channel still reconciles and no listing hits its page cap.

    `probe_coverage` reads only rows that exist, so a source whose sitemap broke would stay
    silent forever. This probe looks for the missing rows instead.

    Args:
        db_path: Path of `monocle.db`.
        stale_hours: A reference domain without a coverage row checked within this many hours is unhealthy.
        cap_hours: A pagination cap hit within this many hours is unhealthy.
        now: Reference time.
        paused: Reference domains the operator paused because the source broke its own
            channel, mapped to the reason. They are reported, not counted as unhealthy, and
            the message asks to unpause one that reconciles again.

    Returns:
        The ProbeResult named `capture_channels`.
    """
    from src.pipeline.reconcile import REFERENCE_DOMAINS

    now = now or now_vn()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            checked = dict(conn.execute(
                "SELECT source_domain, MAX(checked_at) FROM capture_coverage GROUP BY 1").fetchall())
            caps = conn.execute("SELECT key, value FROM pipeline_state "
                                "WHERE key LIKE 'pagination_cap:%'").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return ProbeResult("capture_channels", True, "info", f"Chưa đo được kênh đối soát: {exc}")
    problems = []
    paused = paused or {}
    notes = []
    for domain in REFERENCE_DOMAINS:
        last = parse_iso(checked.get(domain) or "")
        fresh = last is not None and (now - last).total_seconds() <= stale_hours * 3600
        if domain in paused:
            notes.append(f"{domain} đối soát lại được, gỡ khỏi paused" if fresh
                         else f"tạm dừng {domain}: {paused[domain]}")
            continue
        if not fresh:
            when = f"lần cuối {last:%d/%m %H:%M}" if last else "chưa từng chạy"
            problems.append(f"đối soát {domain} không có dữ liệu ({when})")
    for key, value in caps:
        try:
            info = json.loads(value or "{}")
        except ValueError:
            continue
        at = parse_iso(info.get("at") or "")
        if at and (now - at).total_seconds() <= cap_hours * 3600:
            problems.append(f"{key.split(':', 1)[1]} chạm trần phân trang lúc {at:%H:%M}")
    if not problems:
        active = len(REFERENCE_DOMAINS) - len([d for d in REFERENCE_DOMAINS if d in paused])
        msg = f"{active} kênh đối soát hoạt động, không chạm trần phân trang."
        return ProbeResult("capture_channels", True, "warn",
                           msg + (" " + "; ".join(notes) + "." if notes else ""))
    return ProbeResult("capture_channels", False, "warn", "; ".join(problems[:4]))


def probe_order(order_path: Path) -> ProbeResult:
    """Check the expiry of the standing order.

    Args:
        order_path: Path of the standing order.

    Returns:
        The ProbeResult.
    """
    order = load_order(order_path)
    if not order.exists:
        return ProbeResult("order", False, "warn",
                           "Chưa có mandate: daemon ở L0, chỉ báo khi đủ ngưỡng.")
    hours = order.hours_left()
    if hours <= 0:
        return ProbeResult("order", False, "warn",
                           f"Mandate hết hạn ({order.valid_until}): daemon về L0.")
    if hours <= 72:
        # The mandate renews itself while healthy; under 3 days left means renewal is blocked.
        return ProbeResult("order", False, "warn",
                           f"Mandate {order.level} còn {hours:.0f} giờ (hạn {order.valid_until}) "
                           f"và chưa được gia hạn.")
    return ProbeResult("order", True, "info", f"{order.level} tới {order.valid_until}.")


def _onedrive_running() -> bool:
    """Report whether the `OneDrive.exe` process is running.

    Returns:
        True when the process is found.
    """
    import psutil

    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower() == "onedrive.exe":
            return True
    return False


def probe_publish(target: Path | None, cfg: dict,
                  onedrive_running: Callable[[], bool] = _onedrive_running,
                  now: float | None = None, *, name: str = "publish",
                  write_test: bool = True) -> ProbeResult:
    """Check the health of the SharePoint publish directory per ADR 0020 section 2.6.

    Four conditions: OneDrive.exe is running; the target directory exists (and passes a
    write/delete check on `_manifest/.probe` when `write_test` is enabled); no OneDrive
    conflict fork (`-DESKTOP-` or `-<hostname>`) or `*.partial` file is older than 2 hours;
    and `latest.json` is not older than `stale_hours`.

    Args:
        target: Target directory; None when `NEWS_SCAPE_PUBLISH_DIR` is not set.
        cfg: The `publish` section of the configuration.
        onedrive_running: Function that checks the OneDrive process; replaceable in tests.
        now: Epoch seconds; None uses the system time.
        name: Probe name, `publish` for the sandbox and `research` for production.
        write_test: Whether to test writability; production passes False so the probe never
            creates files in the folder the Research team reads.

    Returns:
        The ProbeResult; unhealthy when at least one condition fails.
    """
    if target is None:
        return ProbeResult(name, False, "error",
                           "Publisher bật nhưng chưa đặt thư mục đích.")
    now = time.time() if now is None else now
    problems = []
    try:
        if not onedrive_running():
            problems.append("OneDrive.exe không chạy")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"không kiểm được OneDrive.exe ({exc})")
    if write_test:
        probe = target / "_manifest" / ".probe"
        try:
            probe.parent.mkdir(parents=True, exist_ok=True)
            probe.write_text("probe", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            problems.append(f"đích không ghi được ({exc})")
    elif not target.is_dir():
        problems.append("thư mục đích không tồn tại")
    stale = []
    host_upper = socket.gethostname().upper()
    host_markers = (f"-{host_upper}.", f"-{host_upper}-") if host_upper else ()
    try:
        for p in target.rglob("*"):
            fname = p.name
            upper = fname.upper()
            is_conflict = "-DESKTOP-" in upper or any(m in upper for m in host_markers)
            if (is_conflict or fname.endswith(".partial")) and p.is_file() and now - p.stat().st_mtime > 2 * 3600:
                stale.append(p.relative_to(target).as_posix())
    except OSError:
        pass
    if stale:
        problems.append(f"{len(stale)} tệp xung đột hoặc partial cũ, ví dụ {stale[0]}")
    latest = target / "_manifest" / "latest.json"
    limit_h = float(cfg.get("stale_hours", 26))
    if not latest.is_file():
        problems.append("chưa có latest.json")
    else:
        age_h = (now - latest.stat().st_mtime) / 3600
        try:
            updated = parse_iso(json.loads(latest.read_text(encoding="utf-8")).get("updated_at"))
            if updated is not None:
                age_h = (now - updated.timestamp()) / 3600
        except (OSError, ValueError, AttributeError):
            pass
        if age_h > limit_h:
            problems.append(f"latest.json cũ {age_h:.0f} giờ (> {limit_h:.0f})")
    if problems:
        return ProbeResult(name, False, "error", "Xuất bản: " + "; ".join(problems) + ".")
    return ProbeResult(name, True, "info", "Thư mục xuất bản khoẻ.")


# Operator action when a probe is abnormal, and the command to inspect further.
PROBE_ACTION = {
    "capture": ("bài mới không được thu thập", "kiểm morninger, thử /capture restart", "/log 15"),
    "db": ("đợt không nạp được bản ghi", "kiểm quyền ghi monocle.db và khoá DB", "/log 15"),
    "disk": ("đợt không đóng gói được", "giải phóng dung lượng ổ dữ liệu", "/status"),
    "dead_letter": ("bài Bronze không vào được Silver", "xem pipeline_radar.py status", "/status"),
    "coverage": ("bài của một số nguồn chưa được thu thập đủ",
                 "chờ cào bù, xem capture_reconcile.py status", "/status"),
    "capture_channels": ("tin bị sót sau sự cố không được phát hiện và cào bù",
                         "chạy capture_reconcile.py status, kiểm sitemap nguồn bị nêu", "/status"),
    "yield": ("một nguồn tin có thể đã đổi giao diện hoặc chặn truy cập, tin bị sót im lặng",
              "xem domain_validator và nhật ký scraper của nguồn bị nêu", "/log 15"),
    "order": ("daemon sắp về L0 và dừng tự mở đợt", "gia hạn bằng /order extend 30", "/mandate"),
    "research": ("chuyên viên Research không thấy tin mới trên FRA - Data/news",
                 "xem research_publish.py status, kiểm OneDrive", "/log 15"),
    "publish": ("chuyên viên không thấy dữ liệu mới trên SharePoint",
                "xem docs/operations/publisher.md mục Xử lý sự cố", "/log 15"),
    "analysis_lag": ("tin mới cào trong phiên bị dồn hàng chờ chưa qua phân tích",
                     "kiểm breaker provider, nhả đợt PARKED kẹt hoặc gọi /run", "/status"),
}


def probe_analysis_lag(
    db_path: Path,
    cfg: dict | None = None,
    *,
    now=None,
    exclude: set[str] | None = None,
) -> ProbeResult:
    """Measure intraday analysis latency and alert when hot articles stall without DoD progress.

    Checks articles captured within `window_hours` against passing rows in `agent_outputs` and
    `l1_outputs`. Flags an error when at least `min_captured` articles arrived while zero
    articles completed analysis and the oldest hot article exceeds `max_hot_lag_minutes`, or a
    warning when the hot-lane waiting age breaches `max_hot_lag_minutes` inside `hours`.

    Args:
        db_path: Path of `monocle.db`.
        cfg: The `analysis_lag` section under `probes`.
        now: Reference timestamp in Vietnam time.
        exclude: Optional set of reserved or exhausted article identifiers to skip.

    Returns:
        The ProbeResult named `analysis_lag`.
    """
    from src.agent.article_contract import analyzed_l1_sql

    cfg = cfg or {}
    ref_now = now or now_vn()
    window_h = float(cfg.get("window_hours", 6.0))
    max_lag_m = float(cfg.get("max_hot_lag_minutes", 45.0))
    min_cap = int(cfg.get("min_captured", 10))
    h0, h1 = (cfg.get("hours") or [7, 22])[:2]
    cutoff_iso = (ref_now - timedelta(hours=window_h)).isoformat(timespec="seconds")
    skip = exclude or set()

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            has_ag = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_outputs'"
            ).fetchone() is not None
            has_l1 = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='l1_outputs'"
            ).fetchone() is not None
            if not has_ag or not has_l1:
                return ProbeResult("analysis_lag", True, "info", "Chưa có bảng đầu ra phân tích.")
            cap_rows = conn.execute(
                "SELECT url_title_hash, fetched_at FROM articles WHERE fetched_at >= ?",
                (cutoff_iso,),
            ).fetchall()
            analyzed_recent = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT article_id) FROM agent_outputs "
                    "WHERE dod_pass = 1 AND created_at >= ?",
                    (cutoff_iso,),
                ).fetchone()[0]
                or 0
            )
            pending_ts: list[float] = []
            if cap_rows:
                aids = [r[0] for r in cap_rows if r[0] and r[0] not in skip]
                done_ids: set[str] = set()
                l1_cond = analyzed_l1_sql("o")
                for i in range(0, len(aids), 500):
                    part = aids[i:i + 500]
                    marks = ",".join("?" * len(part))
                    sql = (
                        f"SELECT o.article_id FROM l1_outputs o "
                        f"JOIN agent_outputs g ON g.article_id = o.article_id "
                        f"WHERE o.article_id IN ({marks}) AND {l1_cond} AND g.dod_pass = 1"
                    )
                    for row in conn.execute(sql, part):
                        done_ids.add(row[0])
                for aid, f_raw in cap_rows:
                    if not aid or aid in skip or aid in done_ids:
                        continue
                    ts = parse_iso(f_raw)
                    if ts is not None:
                        pending_ts.append(max(0.0, (ref_now - ts).total_seconds() / 60.0))
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return ProbeResult("analysis_lag", True, "info", f"Chưa đo được độ trễ phân tích: {exc}")

    n_cap = len(cap_rows)
    n_hot = len(pending_ts)
    oldest_m = max(pending_ts) if pending_ts else 0.0
    in_hours = h0 <= ref_now.hour < h1
    if in_hours and n_cap >= min_cap and analyzed_recent == 0 and oldest_m > max_lag_m:
        return ProbeResult(
            "analysis_lag",
            False,
            "error",
            f"Đứng phân tích {window_h:.0f}h qua: cào {n_cap} bài, 0 bài qua DoD, "
            f"cũ nhất {oldest_m:.0f} phút (> {max_lag_m:.0f}).",
        )
    if in_hours and n_hot > 0 and oldest_m > max_lag_m:
        return ProbeResult(
            "analysis_lag",
            False,
            "warn",
            f"Làn nóng chờ {n_hot} bài, cũ nhất {oldest_m:.0f} phút (> {max_lag_m:.0f}); "
            f"qua DoD {analyzed_recent} bài/{window_h:.0f}h.",
        )
    return ProbeResult(
        "analysis_lag",
        True,
        "info",
        f"Làn nóng chờ {n_hot} bài (cũ nhất {oldest_m:.0f} phút), qua DoD {analyzed_recent} bài/{window_h:.0f}h.",
    )


def source_yield(conn: sqlite3.Connection, now, *, window_minutes: int = 120,
                 lookback_days: int = 10) -> dict[str, tuple[int, list[int]]]:
    """Count captured articles per source in a window and in the same window of past weekdays.

    Capture time (`fetched_at`) measures the crawler, not the newsroom, so a source that
    stops yielding is visible even when nothing raises an error.

    Args:
        conn: Read-only connection to `monocle.db`.
        now: Window end, Vietnam time.
        window_minutes: Window length.
        lookback_days: Number of past weekdays in the baseline.

    Returns:
        Dict source_domain -> (current count, baseline counts, one per past weekday).
    """
    def counts(end) -> dict[str, int]:
        start = end - timedelta(minutes=window_minutes)
        return dict(conn.execute(
            "SELECT source_domain, COUNT(*) FROM articles WHERE fetched_at >= ? AND fetched_at < ? "
            "GROUP BY source_domain",
            (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds"))).fetchall())

    current = counts(now)
    days: list[dict[str, int]] = []
    d = now
    while len(days) < lookback_days:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            days.append(counts(d))
    domains = set(current).union(*days) if days else set(current)
    return {dom: (current.get(dom, 0), [day.get(dom, 0) for day in days]) for dom in domains}


def probe_yield(db_path: Path, cfg: dict | None = None, now=None) -> ProbeResult:
    """Flag sources whose capture yield fell far below the same hours of past weekdays.

    A source is flagged when its baseline mean is at least `min_mean` articles and either its
    z-score is below `z_threshold` or the current count is zero while at most one baseline
    day in ten was zero (bursty sources often have empty windows). The deviation floor is
    `sqrt(mean)` (Poisson), so a quiet but regular source is not flagged by noise. The probe
    runs on weekdays within `hours` only, since weekend and night yields are too low to judge.

    Args:
        db_path: Path of `monocle.db`.
        cfg: The `yield` section of `probes`; keys `window_minutes`, `lookback_days`,
            `min_mean`, `z_threshold`, `hours`.
        now: Reference time.

    Returns:
        The ProbeResult named `yield`.
    """
    cfg = cfg or {}
    now = now or now_vn()
    h0, h1 = (cfg.get("hours") or [8, 17])[:2]
    if now.weekday() >= 5 or not h0 <= now.hour < h1:
        return ProbeResult("yield", True, "info", "Ngoài khung giờ đo sản lượng nguồn.")
    min_mean = float(cfg.get("min_mean", 3))
    z_thr = float(cfg.get("z_threshold", -2.5))
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
        try:
            data = source_yield(conn, now, window_minutes=int(cfg.get("window_minutes", 120)),
                                lookback_days=int(cfg.get("lookback_days", 10)))
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return ProbeResult("yield", True, "info", f"Chưa đo được sản lượng nguồn: {exc}")
    low = []
    for dom, (cur, base) in sorted(data.items()):
        if not base:
            continue
        mean = sum(base) / len(base)
        if mean < min_mean:
            continue
        var = sum((x - mean) ** 2 for x in base) / len(base)
        sd = max(var ** 0.5, mean ** 0.5)
        z = (cur - mean) / sd
        zero_share = sum(1 for x in base if x == 0) / len(base)
        if (cur == 0 and zero_share <= 0.1) or z < z_thr:
            low.append((z, f"{dom} {cur} bài (thường {mean:.0f}, z={z:.1f})"))
    if not low:
        return ProbeResult("yield", True, "warn", f"{len(data)} nguồn có sản lượng bình thường.")
    low.sort()
    return ProbeResult("yield", False, "warn", "Sản lượng thấp bất thường: "
                       + "; ".join(m for _, m in low[:5]))


def apply_edges(store: OpsStore, results: list[ProbeResult]) -> list[ProbeResult]:
    """Emit alerts when a probe changes between healthy and unhealthy.

    Args:
        store: Operations store.
        results: Probe results.

    Returns:
        The probes that just changed state.
    """
    changed = []
    for r in results:
        key = f"probe:{r.name}"
        prev = store.get_state(key)
        cur = "ok" if r.ok else "bad"
        if prev == cur:
            continue
        store.set_state(key, cur)
        if prev is None and r.ok:
            continue
        changed.append(r)
        if r.ok:
            store.emit(f"probe.{r.name}.recovered", r.message, actor="daemon")
            store.alert("info", f"Phép đo {r.name} đã hồi phục: {r.message}",
                        dedup_key=f"probe:{r.name}:ok")
        else:
            store.emit(f"probe.{r.name}.failed", r.message, level=r.severity
                       if r.severity in ("warn", "error", "critical") else "warn",
                       actor="daemon")
            impact, action, view = PROBE_ACTION.get(
                r.name, ("chưa rõ", "xem nhật ký", "/log 15"))
            store.alert(r.severity, alert_card(
                r.severity if r.severity in ("critical", "error", "warn") else "warn",
                f"Phép đo {r.name} bất thường: {r.message}", impact, action, view),
                dedup_key=f"probe:{r.name}:bad")
    return changed
