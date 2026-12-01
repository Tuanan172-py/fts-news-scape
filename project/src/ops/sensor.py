"""Đo bài chờ phân tích và quyết định thời điểm mở đợt Article Lane."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.ops.store import VN_TZ, now_vn, parse_iso

_TIER_CTX: tuple | None = None


def _tier_context():
    """Tải và lưu bộ đệm danh mục thực thể phục vụ phân tầng ưu tiên Tier-1.

    Returns:
        Bộ bốn (tier_of_fn, reg, watched, industries), hoặc None khi không nạp được.
    """
    global _TIER_CTX
    if _TIER_CTX is not None:
        return _TIER_CTX
    try:
        from scripts.article_pack import tier_of, watchlist_universe
        from src.agent.entities import load_registry

        reg = load_registry()
        watched, industries = watchlist_universe(reg)
        _TIER_CTX = (tier_of, reg, watched, industries)
        return _TIER_CTX
    except Exception:  # noqa: BLE001 — môi trường kiểm thử tối giản không có danh mục
        return None


@dataclass
class SensorReading:
    """Kết quả đo bài chờ trong phạm vi ngày theo dõi.

    Attributes:
        per_date: Số bài chờ theo ngày xuất bản, cũ trước.
        oldest_fetched_at: Thời điểm cào của bài chờ lâu nhất.
        backlog_all: Tổng bài chờ mọi ngày (chỉ để báo cáo).
        tier1_per_date: Số bài chờ thuộc tầng ưu tiên Tier-1 theo ngày xuất bản.
        priority_per_date: Số bài chờ khớp yêu cầu ưu tiên theo ngày xuất bản.
    """

    per_date: list[tuple[str, int]] = field(default_factory=list)
    oldest_fetched_at: datetime | None = None
    backlog_all: int | None = None
    tier1_per_date: list[tuple[str, int]] = field(default_factory=list)
    priority_per_date: list[tuple[str, int]] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Tổng bài chờ trong phạm vi theo dõi."""
        return sum(n for _, n in self.per_date)

    @property
    def tier1_total(self) -> int:
        """Tổng số bài chờ thuộc tầng ưu tiên Tier-1 trong phạm vi theo dõi."""
        return sum(n for _, n in self.tier1_per_date)

    @property
    def target_date(self) -> str | None:
        """Chọn ngày mục tiêu cho đợt kế tiếp, chống đói tin mới trong ngày.

        Returns:
            Chuỗi ngày YYYY-MM-DD hoặc None khi không có bài chờ.
        """
        for d, n_prio in reversed(self.priority_per_date):
            if n_prio > 0:
                return d
        for d, n_t1 in reversed(self.tier1_per_date):
            if n_t1 > 0:
                return d
        non_empty = [(d, n) for d, n in self.per_date if n > 0]
        if not non_empty:
            return None
        if non_empty[0][1] < 25:
            for d, n in reversed(non_empty[1:]):
                if n >= 25:
                    return d
        return non_empty[0][0]

    def oldest_age_minutes(self, now: datetime | None = None) -> float | None:
        """Tính tuổi của bài chờ lâu nhất.

        Args:
            now: Thời điểm so sánh.

        Returns:
            Số phút, hoặc None khi không có bài chờ.
        """
        if self.oldest_fetched_at is None:
            return None
        return ((now or now_vn()) - self.oldest_fetched_at).total_seconds() / 60.0


def scope_dates(lookback_days: int, now: datetime | None = None) -> list[str]:
    """Liệt kê các ngày xuất bản trong phạm vi theo dõi, cũ trước.

    Args:
        lookback_days: Số ngày lùi lại ngoài hôm nay.
        now: Thời điểm tham chiếu.

    Returns:
        Danh sách chuỗi YYYY-MM-DD.
    """
    today = (now or now_vn()).date()
    return [(today - timedelta(days=i)).isoformat()
            for i in range(max(0, int(lookback_days)), -1, -1)]


def _compile_priority_matchers(targets: list[str] | None) -> list[re.Pattern[str] | str]:
    """Biên dịch danh sách từ khóa mục tiêu ưu tiên thành bộ khớp không dấu."""
    if not targets:
        return []
    try:
        from src.agent.entities import _fold
    except Exception:  # noqa: BLE001
        _fold = lambda s: (s or "").lower()  # noqa: E731
    matchers: list[re.Pattern[str] | str] = []
    seen: set[str] = set()
    for raw in targets:
        tok = str(raw or "").strip()
        if not tok:
            continue
        if ":" in tok:
            prefix, suffix = tok.split(":", 1)
            if prefix.isupper() and suffix.strip():
                tok = suffix.strip()
        folded = _fold(tok).strip()
        if not folded or folded in seen:
            continue
        seen.add(folded)
        if len(folded) <= 5 and folded.isascii() and folded.isalnum():
            matchers.append(re.compile(rf"\b{re.escape(folded)}\b"))
        else:
            matchers.append(folded)
    return matchers


def _title_matches_priority(title: str, matchers: list[re.Pattern[str] | str]) -> bool:
    """Kiểm tra tiêu đề bài viết có khớp ít nhất một mục tiêu ưu tiên hay không."""
    if not matchers or not title:
        return False
    try:
        from src.agent.entities import _fold
        folded = _fold(title)
    except Exception:  # noqa: BLE001
        folded = title.lower()
    for m in matchers:
        if isinstance(m, re.Pattern):
            if m.search(folded):
                return True
        elif m in folded:
            return True
    return False


def read_pending(db_path: Path, lookback_days: int, *, now: datetime | None = None,
                 with_backlog: bool = False,
                 exclude: set[str] | None = None,
                 priority_targets: list[str] | None = None) -> SensorReading:
    """Đếm bài chờ theo đúng bộ chọn của `article_pack.load_candidates`.

    Bài trong `exclude` (đang thuộc một đợt chưa xong hoặc đã hết lượt thử) không
    được tính, kể cả vào tuổi bài chờ lâu nhất, nên luật tuổi T2 không bắn lại vô hạn
    vì một bài không bao giờ qua được cổng DoD.

    Args:
        db_path: Đường dẫn `monocle.db`.
        lookback_days: Số ngày lùi lại ngoài hôm nay.
        now: Thời điểm tham chiếu.
        with_backlog: Đếm thêm tổng bài chờ mọi ngày.
        exclude: Định danh bài phải bỏ qua.
        priority_targets: Danh sách mã cổ phiếu hoặc chủ đề đang có yêu cầu ưu tiên.

    Returns:
        SensorReading.
    """
    from scripts.article_pack import load_candidates

    reading = SensorReading()
    prio_matchers = _compile_priority_matchers(priority_targets)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        oldest: datetime | None = None
        t_ctx = None
        for d in scope_dates(lookback_days, now):
            rows = load_candidates(conn, date=d, limit=1_000_000, only_pending=True,
                                   exclude=exclude, with_content=False)
            reading.per_date.append((d, len(rows)))
            n_t1 = 0
            n_prio = 0
            if rows:
                if t_ctx is None:
                    t_ctx = _tier_context()
                for r in rows:
                    try:
                        title = r["title"] or ""
                    except (IndexError, KeyError, TypeError):
                        title = ""
                    if t_ctx is not None:
                        tier_of_fn, reg, watched, industries = t_ctx
                        if tier_of_fn(title, reg, watched, industries)[0] == 1:
                            n_t1 += 1
                    if prio_matchers and _title_matches_priority(title, prio_matchers):
                        n_prio += 1
            reading.tier1_per_date.append((d, n_t1))
            if prio_matchers:
                reading.priority_per_date.append((d, n_prio))
            ids = [r["article_id"] for r in rows]
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                row = conn.execute(f"SELECT MIN(fetched_at) FROM articles "
                                   f"WHERE url_title_hash IN ({marks})", chunk).fetchone()
                ts = parse_iso(row[0]) if row else None
                if ts and (oldest is None or ts < oldest):
                    oldest = ts
        reading.oldest_fetched_at = oldest
        if with_backlog:
            reading.backlog_all = len(load_candidates(conn, date=None, limit=10_000_000,
                                                      only_pending=True, exclude=exclude,
                                                      with_content=False))
    finally:
        conn.close()
    return reading


def in_windows(now: datetime, windows: list[str]) -> str | None:
    """Kiểm tra thời điểm có nằm trong một khung giờ `HH:MM-HH:MM` không.

    Args:
        now: Thời điểm kiểm tra.
        windows: Danh sách khung giờ.

    Returns:
        Chuỗi khung giờ khớp, hoặc None.
    """
    minutes = now.hour * 60 + now.minute
    for w in windows:
        try:
            a, b = w.split("-")
            ah, am = (int(x) for x in a.split(":"))
            bh, bm = (int(x) for x in b.split(":"))
        except ValueError:
            continue
        if ah * 60 + am <= minutes <= bh * 60 + bm:
            return w
    return None


def cooldown_active(until: str | None, *, now: datetime | None = None) -> bool:
    """Cho biết sensor còn trong thời gian nghỉ sau đợt hỏng hay không.

    Args:
        until: Mốc hết nghỉ dạng ISO, hoặc None khi không có.
        now: Thời điểm xét, mặc định là hiện tại.

    Returns:
        True khi `until` còn ở tương lai.
    """
    return bool(until) and (now or now_vn()) < parse_iso(until)


def decide(reading: SensorReading, cfg: dict, *, now: datetime | None = None,
           force: bool = False,
           priority_requests: list[Any] | None = None) -> tuple[bool, str, str]:
    """Áp các luật kích hoạt yêu cầu ưu tiên, T1 khối lượng, T0 Tier-1, T2 tuổi, T3 khung giờ.

    Args:
        reading: Kết quả đo bài chờ.
        cfg: Mục `sensor` của cấu hình.
        now: Thời điểm đánh giá.
        force: Bỏ qua luật, mở đợt khi còn bài chờ.
        priority_requests: Danh sách yêu cầu ưu tiên đang chờ xử lý từ `ops_priority_requests`.

    Returns:
        Bộ ba (mở đợt, mã luật, lý do).
    """
    now = now or now_vn()
    if now.tzinfo is None:
        now = now.replace(tzinfo=VN_TZ)
    n = reading.total
    if n <= 0:
        return False, "", "Không có bài chờ trong phạm vi theo dõi."
    if force:
        return True, "manual", f"Người vận hành yêu cầu ({n} bài chờ)."
    if priority_requests:
        targets: list[str] = []
        for req in priority_requests:
            try:
                tok = str(req["target"])
            except (KeyError, TypeError, IndexError):
                tok = str(req)
            tok = tok.strip()
            if tok and tok not in targets:
                targets.append(tok)
        label = ", ".join(targets[:3])
        if len(targets) > 3:
            label += f" +{len(targets) - 3}"
        return True, "priority_request", f"Yêu cầu ưu tiên ({label or 'on-demand'}): {n} bài chờ."
    threshold = int(cfg.get("threshold", 100))
    if n >= threshold:
        return True, "T1", f"Đủ ngưỡng khối lượng ({n} ≥ {threshold} bài)."
    express_windows = cfg.get("express_windows") or ["08:30-11:30", "13:00-15:15"]
    express_min = int(cfg.get("express_tier1_threshold", 1))
    exp_win = in_windows(now, express_windows)
    if exp_win and reading.tier1_total >= express_min:
        return (True, "T0",
                f"Tin ưu tiên Tier-1 trong giờ giao dịch {exp_win} "
                f"({reading.tier1_total} bài Tier-1, tổng {n} bài).")
    h0, h1 = (cfg.get("age_rule_hours") or [0, 24])[:2]
    age = reading.oldest_age_minutes(now)
    max_age = float(cfg.get("max_age_minutes", 90))
    if age is not None and age > max_age and h0 <= now.hour < h1:
        return True, "T2", f"Bài chờ lâu nhất {age:.0f} phút > {max_age:.0f} phút ({n} bài)."
    window = in_windows(now, cfg.get("flush_windows") or [])
    if window:
        return True, "T3", f"Khung giờ vét {window} ({n} bài)."
    age_txt = f", lâu nhất {age:.0f} phút" if age is not None else ""
    return False, "", f"Chưa đủ điều kiện ({n}/{threshold} bài{age_txt})."
