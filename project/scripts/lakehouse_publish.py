"""Xuất kho dữ liệu Lakehouse Parquet ZSTD và manifest SHA-256 từ DB vận hành ở chế độ chỉ đọc."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.stdio import force_utf8_stdio                 # noqa: E402
from src.export.lakehouse_publisher import (                # noqa: E402
    publish_lakehouse,
    verify_manifest,
)

force_utf8_stdio()


def main(argv: list[str] | None = None) -> int:
    """Thực thi xuất Lakehouse Parquet và kiểm chứng manifest tùy chọn.

    Args:
        argv: Danh sách tham số dòng lệnh; mặc định đọc từ `sys.argv`.

    Returns:
        Mã thoát 0 khi thành công, 1 khi kiểm chứng manifest thất bại.
    """
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=None, help="đường dẫn tệp SQLite monocle.db nguồn (mở chỉ đọc)")
    ap.add_argument("--target", default=None, help="thư mục đích Lakehouse")
    ap.add_argument("--rebuild", action="store_true", help="dựng lại toàn bộ các phân vùng Parquet")
    ap.add_argument("--dry-run", action="store_true", help="chỉ tính kế hoạch xuất, không ghi đĩa")
    ap.add_argument("--days", type=int, default=None, help="giới hạn số ngày gần nhất cần xuất")
    ap.add_argument("--skip-pit", action="store_true", help="bỏ qua xuất bảng pit_features")
    ap.add_argument("--skip-signals", action="store_true", help="bỏ qua xuất bảng signal_daily")
    ap.add_argument("--verify", action="store_true", help="kiểm chứng SHA-256 và số dòng sau khi xuất")
    ap.add_argument("--json", action="store_true", dest="as_json", help="in kết quả dạng JSON")
    args = ap.parse_args(argv)

    started = time.monotonic()
    result = publish_lakehouse(
        db_path=args.db,
        target=args.target,
        rebuild=args.rebuild,
        dry_run=args.dry_run,
        days=args.days,
        skip_pit=args.skip_pit,
        skip_signals=args.skip_signals,
    )

    exit_code = 0
    if args.verify and not args.dry_run:
        verification = verify_manifest(result["target"])
        result["verification"] = verification
        if not verification["ok"]:
            exit_code = 1

    result["elapsed_seconds"] = round(time.monotonic() - started, 3)

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"Trạng thái : {result['status']} ({result['elapsed_seconds']}s)")
        print(f"Đích xuất  : {result['target']}")
        for ds in ("articles", "pit_features", "signal_daily"):
            info = result.get(ds) or {}
            print(
                f"  {ds:12}: ghi={len(info.get('written', []))}, "
                f"giữ_nguyên={len(info.get('unchanged', []))}, "
                f"xóa={len(info.get('removed', []))}"
            )
        if "verification" in result:
            v = result["verification"]
            print(f"Xác thực   : {'PASS' if v['ok'] else 'FAIL'} ({v['checked_files']} tệp)")
            for err in v["errors"]:
                print(f"  LỖI: {err}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
