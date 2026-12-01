"""Xuất tệp báo cáo giao hàng cho từng người dùng."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.agent.entities import load_registry           # noqa: E402
from src.core.config import load_settings              # noqa: E402
from src.core.stdio import force_utf8_stdio            # noqa: E402
from src.db.store import ArticleStore                  # noqa: E402
from src.export.user_output import UserOutputWriter    # noqa: E402
from src.users.compile import resolve_output_root, validate_active_users  # noqa: E402

force_utf8_stdio()


def main(argv: list[str]) -> int:
    """Điều phối xuất tệp báo cáo Excel cá nhân hóa theo người dùng."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="'today' hoặc YYYY-MM-DD (mặc định: mọi ngày)")
    ap.add_argument("--days", type=int, help="N ngày gần nhất")
    ap.add_argument("--users", help="lọc user, phân tách bằng dấu phẩy (mặc định: manifest)")
    ap.add_argument("--output-root", default=None, help="thư mục gốc lưu tệp giao hàng (mặc định: resolve_output_root)")
    ap.add_argument("--include-mentions", action="store_true",
                    help="bao gồm thực thể vai trò mentioned và nguồn CODE_ONLY")
    ap.add_argument("--exclude-pr-csr", action="store_true",
                    help="loại bỏ tin PR_CSR khỏi danh sách giao hàng")
    ap.add_argument("--force", action="store_true", help="ép ghi đè toàn bộ file deliverable kể cả khi không có bài mới")
    ap.add_argument("--where", action="store_true",
                    help="chỉ in hợp đồng đường dẫn rồi thoát, không đọc CSDL")
    args = ap.parse_args(argv)

    out_root = resolve_output_root(args.output_root)
    requested = (
        {u.strip() for u in args.users.split(",") if u.strip()}
        if args.users is not None
        else None
    )

    if args.where:
        try:
            active_where = validate_active_users(requested)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(f"output_root   : {out_root}")
        print(f"deliverable   : {out_root}/<user>/<YYYY-MM-DD>.xlsx")
        print(f"users bật     : {', '.join(sorted(active_where)) or '(không có)'}")
        print("lưu ý          : đường dẫn động theo --output-root / NEWS_SCAPE_PUBLISH_DIR / MONOCLE_DATA_DIR")
        return 0

    db_path = load_settings().get("database", {}).get("path", "data/monocle.db")
    reg = load_registry()
    try:
        enabled = validate_active_users(requested, reg=reg)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    writer = UserOutputWriter(
        ArticleStore(db_path=db_path),
        reg,
        output_root=out_root,
        enabled=enabled,
        include_mentions=args.include_mentions,
        exclude_pr_csr=args.exclude_pr_csr,
    )
    counts = writer.write(date=args.date, days=args.days, force=args.force)
    total = sum(counts.values())
    print(f"done: {len(counts)} user, {total} dòng final. " + ", ".join(
        f"{u}={n}" for u, n in sorted(counts.items())))
    if getattr(writer, "last_locked", None):
        pairs = ", ".join(f"{t.name}->{a.name}" for t, a in writer.last_locked)
        print(f"[FILE_LOCK_WARNING] {len(writer.last_locked)} tệp đang mở, đã ghi snapshot: {pairs}")
    print(f"output_root: {writer.output_root}")
    for user in sorted(counts):
        print(f"  {user}: {writer.output_root / user}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
