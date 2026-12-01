"""Tổng hợp ứng viên thực thể ngoài danh mục từ l1_outputs và article_mentions cho entity-curator (0 token)."""
from __future__ import annotations

import argparse
import glob
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.agent.entities import (  # noqa: E402
    CODE_STOPLIST,
    GENERIC_ALIAS_STOPLIST,
    EntityRegistry,
    _fold,
    load_registry,
    strip_legal_affixes,
)
from src.core.config import get_data_paths, resolve_data_path  # noqa: E402
from src.core.staging import safe_json_dump  # noqa: E402
from src.core.stdio import force_utf8_stdio  # noqa: E402
from src.db.preflight import resolve_db_path  # noqa: E402

force_utf8_stdio()

_INIT_MENTIONS_DIR = PROJECT_ROOT / "data" / "article_mentions"
_INIT_PROPOSALS_OUT = PROJECT_ROOT / "data" / "proposals" / "entity_catalog_candidates.json"
_INIT_TASK_OUT = PROJECT_ROOT / "data" / "agent_tasks" / "curator" / "curator_batch.task.json"
DEFAULT_MENTIONS_DIR = _INIT_MENTIONS_DIR
DEFAULT_PROPOSALS_OUT = _INIT_PROPOSALS_OUT
DEFAULT_TASK_OUT = _INIT_TASK_OUT

_GROUP_TO_TYPE_AND_SHEET: dict[str, tuple[str, str, str]] = {
    "TIC": ("TICKER", "TICKER", "Securities"),
    "COM": ("TICKER", "TICKER", "Securities"),
    "FND": ("ETF", "ETF", "Securities"),
    "IDX": ("INDEX", "INDEX", "Indices"),
    "EXC": ("EXCHANGE", "EXCHANGE", "Exchanges"),
    "IND": ("INDUSTRY_GICS3", "IND_GICS3", "Industries"),
    "GEO": ("MACRO_GEO", "MACRO_GEO", "Nations"),
    "THM": ("MACRO_THEME", "MACRO_THEME", "Themes"),
    "AST": ("ASSET_CLASS", "ASSET_CLASS", "Assets"),
    "INS": ("INSTITUTION", "INSTITUTION", "Institutions"),
}

_HONORIFIC_NOISE_RE = ("bà ", "ông ", "anh ", "chị ", "cô ")


def _is_candidate_noise(surface: str, group: str, titles: list[str], reg: EntityRegistry) -> bool:
    """Kiểm tra ứng viên thực thể ngoài danh mục có phải là nhiễu hình thái hoặc từ viết tắt chung."""
    s = (surface or "").strip()
    if len(s) < 2 or s.isdigit():
        return True
    folded = _fold(s)
    if not folded or folded in GENERIC_ALIAS_STOPLIST:
        return True
    if s.upper() in CODE_STOPLIST:
        return True
    if group != "PER" and any(folded.startswith(p) for p in _HONORIFIC_NOISE_RE):
        return True

    sample_ctx = "\n".join(titles[:5]) if titles else s
    if folded in ("my", "nga"):
        eid = "MACRO_GEO:MY" if folded == "my" else "MACRO_GEO:NGA"
        if reg.is_blocked_surface(eid, s, sample_ctx):
            return True
    for guard_eid in ("IND_GICS3:NUOC", "IND_GICS2:QUY", "IND_GICS3:DIEN", "IND_GICS3:GIAY"):
        if reg.is_blocked_surface(guard_eid, s, sample_ctx):
            return True
    return False


def _slug_code(surface: str) -> str:
    """Sinh mã định danh in hoa không dấu từ bề mặt ứng viên."""
    core = strip_legal_affixes(surface) or surface
    folded = _fold(core).upper()
    tokens = [t for t in folded.replace("-", " ").split() if t.isalnum()]
    if not tokens:
        return "UNKNOWN"
    return "_".join(tokens)[:32]


def collect_unlisted_candidates(
    conn: sqlite3.Connection | None,
    mentions_dir: Path | None,
    reg: EntityRegistry,
    *,
    min_freq: int = 3,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Thu thập, lọc nhiễu và xếp hạng các ứng viên thực thể chưa có trong danh mục.

    Args:
        conn: Kết nối đọc tới cơ sở dữ liệu `monocle.db` (hoặc None nếu chỉ quét thư mục mentions).
        mentions_dir: Thư mục chứa các tệp `*.mentions.json`.
        reg: Thể hiện `EntityRegistry` hiện hành để loại trừ thực thể đã có và lọc nhiễu.
        min_freq: Tần suất xuất hiện tối thiểu để đề xuất.
        limit: Số lượng ứng viên tối đa xuất ra.

    Returns:
        Danh sách ứng viên đã chuẩn hóa kèm bằng chứng `evidence_article_ids` và `evidence_titles`.
    """
    existing_folded: set[str] = set()
    for ent in reg.entities.values():
        for name in [ent.get("canonical_name") or "", *(ent.get("aliases") or [])]:
            k = _fold(name)
            if k:
                existing_folded.add(k)

    buckets: dict[str, dict[str, Any]] = {}

    def _record(surface: str, group: str, article_id: str, title: str) -> None:
        s = (surface or "").strip()
        if not s:
            return
        key = _fold(s)
        if not key or key in existing_folded:
            return
        b = buckets.setdefault(
            key,
            {
                "surfaces": Counter(),
                "groups": Counter(),
                "article_ids": [],
                "titles": [],
                "seen_aids": set(),
            },
        )
        b["surfaces"][s] += 1
        if group:
            b["groups"][group.upper()] += 1
        if article_id and article_id not in b["seen_aids"]:
            b["seen_aids"].add(article_id)
            b["article_ids"].append(article_id)
            if title and title not in b["titles"]:
                b["titles"].append(title)

    if conn is not None:
        try:
            rows = conn.execute(
                "SELECT o.article_id, o.output_json, COALESCE(a.title, '') "
                "FROM l1_outputs o LEFT JOIN articles a ON a.url_title_hash = o.article_id "
                "WHERE o.dod_pass = 1"
            ).fetchall()
            for aid, raw_json, art_title in rows:
                try:
                    doc = json.loads(raw_json) if raw_json else {}
                except (TypeError, ValueError):
                    continue
                title = doc.get("title") or art_title or ""
                for cand in doc.get("unlisted_candidates") or []:
                    _record(str(cand), "COM", str(aid), title)
        except sqlite3.Error:
            pass

    if mentions_dir and mentions_dir.exists():
        for path_str in sorted(glob.glob(str(mentions_dir / "*.mentions.json"))):
            try:
                items = json.loads(Path(path_str).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(items, list):
                continue
            for art in items:
                if not isinstance(art, dict):
                    continue
                aid = str(art.get("article_id") or "")
                title = str(art.get("title") or "")
                for m in art.get("mentions") or []:
                    if not isinstance(m, dict) or m.get("in_list"):
                        continue
                    _record(str(m.get("surface") or ""), str(m.get("group") or "COM"), aid, title)

    proposals: list[dict[str, Any]] = []
    for _key, b in buckets.items():
        freq = sum(b["surfaces"].values())
        if freq < min_freq:
            continue
        best_surface = b["surfaces"].most_common(1)[0][0]
        dom_group = b["groups"].most_common(1)[0][0] if b["groups"] else "COM"
        if dom_group == "PER":
            continue
        if _is_candidate_noise(best_surface, dom_group, b["titles"], reg):
            continue

        etype, prefix, sheet = _GROUP_TO_TYPE_AND_SHEET.get(
            dom_group, ("TICKER", "TICKER", "Securities")
        )
        code = _slug_code(best_surface)
        prop_eid = f"{prefix}:{code}"
        if prop_eid in reg.entities:
            continue

        proposals.append({
            "surface": best_surface,
            "dominant_group": dom_group,
            "proposed_entity_id": prop_eid,
            "type": etype,
            "canonical_name": _fold(best_surface).upper(),
            "aliases": sorted(b["surfaces"].keys()),
            "target_sheet": sheet,
            "frequency": freq,
            "evidence_article_ids": b["article_ids"][:10],
            "evidence_titles": b["titles"][:5],
            "confidence": round(min(0.95, 0.60 + 0.05 * min(freq, 7)), 2),
            "human_decision": "pending",
        })

    proposals.sort(key=lambda x: (-x["frequency"], x["surface"]))
    return proposals[:limit]


def main(argv: list[str] | None = None) -> int:
    """Chạy giao diện dòng lệnh gom ứng viên thực thể ngoài danh mục cho entity-curator.

    Args:
        argv: Danh sách tham số dòng lệnh; mặc định lấy từ `sys.argv`.

    Returns:
        Mã thoát 0 khi hoàn tất.
    """
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", help="Đường dẫn monocle.db; mặc định tự phân giải")
    ap.add_argument("--mentions-dir", default=None,
                    help="Thư mục chứa *.mentions.json")
    ap.add_argument("--min-freq", type=int, default=3,
                    help="Tần suất xuất hiện tối thiểu để đưa vào danh sách đề xuất")
    ap.add_argument("--limit", type=int, default=50,
                    help="Số lượng ứng viên tối đa")
    ap.add_argument("--out", default=None,
                    help="Đường dẫn tệp đề xuất JSON đầu ra")
    ap.add_argument("--task-out", default=None,
                    help="Đường dẫn tệp task packet cho entity-curator")
    ap.add_argument("--dry-run", action="store_true",
                    help="Chỉ thống kê, không ghi tệp đề xuất ra đĩa")
    ap.add_argument("--json", action="store_true",
                    help="In kết quả dưới dạng JSON")
    args = ap.parse_args(argv)

    dp = get_data_paths()
    mentions_dir = (
        Path(args.mentions_dir) if args.mentions_dir
        else (Path(DEFAULT_MENTIONS_DIR) if Path(DEFAULT_MENTIONS_DIR) != _INIT_MENTIONS_DIR else dp.mentions)
    )
    proposals_out = (
        Path(args.out) if args.out
        else (Path(DEFAULT_PROPOSALS_OUT) if Path(DEFAULT_PROPOSALS_OUT) != _INIT_PROPOSALS_OUT
              else dp.proposals / "entity_catalog_candidates.json")
    )
    task_out = (
        Path(args.task_out) if args.task_out
        else (Path(DEFAULT_TASK_OUT) if Path(DEFAULT_TASK_OUT) != _INIT_TASK_OUT
              else resolve_data_path("agent_tasks/curator/curator_batch.task.json"))
    )

    try:
        reg = load_registry()
    except Exception:
        reg = EntityRegistry([])
    db_path = Path(args.db) if args.db else resolve_db_path()
    conn: sqlite3.Connection | None = None
    if db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        except sqlite3.Error:
            conn = None

    try:
        candidates = collect_unlisted_candidates(
            conn,
            mentions_dir,
            reg,
            min_freq=args.min_freq,
            limit=args.limit,
        )
    finally:
        if conn is not None:
            conn.close()

    if not args.dry_run and candidates:
        safe_json_dump(candidates, proposals_out, indent=2)
        task_packet = {
            "layer": "ENTITY_CURATOR",
            "min_freq": args.min_freq,
            "candidate_count": len(candidates),
            "candidates": [
                {
                    "surface": c["surface"],
                    "frequency": c["frequency"],
                    "sample_titles": c["evidence_titles"],
                    "sample_article_ids": c["evidence_article_ids"],
                }
                for c in candidates
            ],
        }
        safe_json_dump(task_packet, task_out, indent=2)

    if args.json:
        print(json.dumps({"count": len(candidates), "candidates": candidates}, ensure_ascii=False))
    else:
        tag = "[DRY-RUN] " if args.dry_run else ""
        print(f"{tag}curate_entities_pack: tìm thấy {len(candidates)} ứng viên (min_freq={args.min_freq})")
        for c in candidates[:10]:
            print(f"  - {c['surface']} ({c['proposed_entity_id']}, freq={c['frequency']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
