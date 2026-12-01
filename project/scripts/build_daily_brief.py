"""Sinh bản tin cuối ngày cá nhân hóa (brief-<date>.md) cho từng người dùng."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.core.stdio import force_utf8_stdio                    # noqa: E402
from src.export.daily_brief import (                           # noqa: E402
    _resolve_date_str,
    default_store_and_registry,
    generate_briefs,
)
from src.users.compile import resolve_output_root, validate_active_users  # noqa: E402

force_utf8_stdio()


def main(argv: list[str]) -> int:
    """Chạy trình tổng hợp bản tin cuối ngày theo tham số dòng lệnh.

    Args:
        argv: Danh sách đối số dòng lệnh.

    Returns:
        Mã thoát tiến trình (0 nếu thành công).
    """
    ap = argparse.ArgumentParser(description=(__doc__ or "").strip().splitlines()[0])
    ap.add_argument("--date", default="today", help="'today' hoặc YYYY-MM-DD (mặc định: today)")
    ap.add_argument("--users", help="lọc user phân tách dấu phẩy (mặc định: manifest)")
    ap.add_argument("--mode", choices=("auto", "llm", "deterministic"), default="auto",
                    help="chế độ tổng hợp bản tin (mặc định: auto)")
    ap.add_argument("--provider", choices=("auto", "agy", "openrouter"), default="auto",
                    help="nhà cung cấp LLM khi chạy chế độ llm/auto")
    ap.add_argument("--output-root", default=None, help="thư mục gốc lưu bản tin đầu ra")
    ap.add_argument("--include-mentions", action="store_true",
                    help="bao gồm thực thể vai trò mentioned và nguồn CODE_ONLY")
    ap.add_argument("--json", action="store_true", help="in kết quả dạng JSON")
    ap.add_argument("--where", action="store_true",
                    help="chỉ in hợp đồng đường dẫn rồi thoát, không đọc CSDL")
    args = ap.parse_args(argv)

    out_root = resolve_output_root(args.output_root)
    day = _resolve_date_str(args.date)
    requested_users = (
        {u.strip() for u in args.users.split(",") if u.strip()}
        if args.users is not None
        else None
    )

    if args.where:
        try:
            active = validate_active_users(requested_users)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        info = {
            "output_root": str(out_root),
            "deliverable": f"{out_root}/<user>/brief-{day}.md",
            "users_enabled": sorted(active),
        }
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        else:
            print(f"output_root   : {out_root}")
            print(f"deliverable   : {out_root}/<user>/brief-{day}.md")
            print(f"users bật     : {', '.join(sorted(active)) or '(không có)'}")
        return 0

    store, reg = default_store_and_registry()
    try:
        active = validate_active_users(requested_users, reg=reg)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    results = generate_briefs(
        store,
        reg,
        target_date=day,
        users=active,
        mode=args.mode,
        provider=args.provider,
        output_root=out_root,
        include_mentions=args.include_mentions,
    )

    if args.json:
        print(json.dumps({"date": day, "output_root": str(out_root), "results": results}, ensure_ascii=False))
    else:
        print(f"done: {len(results)} brief ({day}) -> {out_root}")
        for user, meta in sorted(results.items()):
            print(f"  {user}: mode={meta['mode']} items={meta['items']} path={meta['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
