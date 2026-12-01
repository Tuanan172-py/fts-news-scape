"""Thu thập các báo cáo thống kê định kỳ từ Tổng cục Thống kê (NSO)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.config import load_settings, resolve_data_path
from src.core.logging import setup_logging
from src.core.stdio import force_utf8_stdio
from src.crawler.http_client import HTTPClient
from src.db.store import ArticleStore
from src.pipeline.periodic_reports import RAW_REPORTS_DIR, SOURCE, PeriodicReportSource

force_utf8_stdio()


def _resolve_raw_dir(db_path: str) -> str:
    """Xác định thư mục lưu raw_reports tránh ghi vào OneDrive khi dùng DB ngoài."""
    if os.getenv("MONOCLE_DATA_DIR", "").strip():
        return str(resolve_data_path("raw_reports"))
    db_p = Path(db_path)
    if db_p.is_absolute():
        return str(db_p.parent / "raw_reports")
    return RAW_REPORTS_DIR


def cmd_list(store) -> int:
    """Liệt kê các báo cáo định kỳ đã thu thập cùng số lượng tệp đính kèm và đoạn Silver."""
    conn = store._connect_ro()
    try:
        rows = conn.execute(
            "SELECT report_type, period, revision, published_at, modified_at, "
            "capture_status, attachments_json, title FROM periodic_reports "
            "WHERE source=? ORDER BY period DESC, revision DESC", (SOURCE,)).fetchall()
    finally:
        conn.close()
    if not rows:
        print("(chưa có báo cáo nào trong DB)")
        return 0
    print(f"{'TYPE':<10} {'PERIOD':<9} {'REV':<4} {'PUBLISHED':<20} {'ATT':<4} {'CHUNKS':<7} STATUS")
    print("-" * 86)
    for r in rows:
        atts = json.loads(r["attachments_json"] or "[]")
        n = len(atts)
        chunks = sum(int(att.get("chunk_count") or 0) for att in atts if isinstance(att, dict))
        print(f"{r['report_type']:<10} {r['period']:<9} {r['revision']:<4} "
              f"{(r['published_at'] or '')[:19]:<20} {n:<4} {chunks:<7} {r['capture_status']}")
    print(f"\nTổng: {len(rows)} bản ghi")
    return 0


def main(argv: list[str]) -> int:
    """Điều phối thu thập báo cáo NSO và chắt lọc tệp đính kèm sang tầng Silver."""
    p = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    p.add_argument("--after", default="", help="ISO date, vd 2026-08-01 (sync tăng dần)")
    p.add_argument("--per-page", type=int, default=20)
    p.add_argument("--pages", type=int, default=1)
    p.add_argument("--limit", type=int, default=0, help="0 = không giới hạn")
    p.add_argument("--no-attachments", action="store_true",
                   help="bỏ qua tải .xlsx/.docx (chỉ Bronze HTML)")
    p.add_argument("--no-extract", action="store_true",
                   help="tắt tự động trích xuất đính kèm sang tầng Silver")
    p.add_argument("--backfill-silver", action="store_true",
                   help="trích xuất bù tầng Silver cho các bản ghi đã lưu trong DB")
    p.add_argument("--dry-run", action="store_true",
                   help="chỉ discover + parse kỳ, KHÔNG capture, KHÔNG ghi DB")
    p.add_argument("--list", action="store_true", help="liệt kê báo cáo đã có trong DB")
    a = p.parse_args(argv)

    settings = load_settings()
    setup_logging(settings["logging"]["level"], settings["logging"]["dir"])
    db_path = settings["database"]["path"]
    store = ArticleStore(db_path)

    if a.list:
        return cmd_list(store)

    http = HTTPClient(rate_limit_delay=settings["http"]["rate_limit"],
                      max_retries=settings["http"]["max_retries"])
    src = PeriodicReportSource(
        http,
        store,
        raw_dir=_resolve_raw_dir(db_path),
        timeout=settings["http"]["timeout"],
        fetch_attachments=not a.no_attachments,
        extract_attachments=not a.no_extract,
    )

    if a.backfill_silver:
        stats = src.backfill_silver()
        print("periodic-reports-silver: " + " ".join(f"{k}={v}" for k, v in stats.items()))
        return 0

    if a.dry_run:
        posts = src.discover(after=a.after, per_page=a.per_page, pages=a.pages)
        print(f"discovered={len(posts)}")
        for post in posts[: (a.limit or len(posts))]:
            ident = src.identify(post)
            title = ((post.get("title") or {}).get("rendered") or "")[:66]
            print(f"  {str(ident):<28} {post.get('date','')[:10]}  {title}")
        if src.errors:
            print("\nerrors:")
            for e in src.errors[:10]:
                print("  -", e)
        return 0

    summary = src.run(after=a.after, per_page=a.per_page, pages=a.pages, limit=a.limit)
    silver_info = getattr(src, "last_silver_summary", {})
    parts = [f"{k}={v}" for k, v in summary.items()]
    parts.extend(f"{k}={v}" for k, v in silver_info.items())
    print("periodic-reports: " + " ".join(parts))
    if src.errors:
        print(f"errors ({len(src.errors)}):")
        for e in src.errors[:10]:
            print("  -", e)
    # held_unparsed > 0 = có báo cáo không đọc được kỳ → cần người xem lại
    return 1 if summary["held_unparsed"] or summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
