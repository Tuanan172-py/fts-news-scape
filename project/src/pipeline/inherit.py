"""Kế thừa kết quả phân tích từ bài gốc cho bài chép lại trong cùng cụm (ADR 0016, ADR 0023)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from src.agent.entities import _fold, _locate_folded, load_registry
from src.agent.l1_router import TYPE_GROUP, _CATEGORY_KEYS
from src.db.store import ArticleStore

VN_TZ = timezone(timedelta(hours=7))
INHERITED = "inherited"
HOLD_HOURS = 48          # bài chép chờ bài gốc tối đa ngần này giờ rồi được trả về bộ chọn bài

_PASSING_L1 = "dod_pass = 1 AND COALESCE(l1_source, 'agent') <> 'code_first'"


def _loads(raw: str | None) -> dict:
    try:
        val = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}


def hold_cutoff(now: datetime | None = None) -> str:
    """Trả mốc thời gian ISO mà bài chép quyết định sau đó còn bị giữ lại chờ kế thừa.

    Args:
        now: Thời điểm hiện tại; mặc định lấy từ đồng hồ.

    Returns:
        Chuỗi ISO có múi giờ +07:00, cùng định dạng với `cluster_members.decided_at`.
    """
    now = now or datetime.now(VN_TZ)
    return (now - timedelta(hours=HOLD_HOURS)).isoformat(timespec="seconds")


def _reground_l1_for_copy(l1_doc: dict, copy_title: str, registry: Any | None = None) -> dict:
    """Neo lại bề mặt thực thể và trích dẫn L1 của bài gốc vào tiêu đề của bài chép.

    Khi biên tập viên trang đăng lại sửa tiêu đề nhưng giữ nguyên trên 95% nội dung thân bài,
    các thực thể ở tiêu đề bài gốc không còn nằm nguyên văn trong tiêu đề bài chép sẽ được
    đối chiếu qua dạng không dấu hoặc alias trong danh mục; nếu vẫn không có trong tiêu đề
    mới thì chuyển sang `inherited_body_entities` để bản ghi L1 luôn đạt chuẩn `check_l1_dod`.

    Args:
        l1_doc: Bản sao từ điển kết quả L1 của bài gốc.
        copy_title: Tiêu đề của bài chép lại.
        registry: Sổ đăng ký thực thể tùy chọn.

    Returns:
        Từ điển L1 đã được căn chỉnh khớp với `copy_title`.
    """
    raw_ents = l1_doc.get("entities")
    if not isinstance(raw_ents, list) or not raw_ents:
        return l1_doc

    # Nếu bản ghi giả lập trong unit test không có trường 'surface' thì giữ nguyên.
    if not any(isinstance(e, dict) and "surface" in e for e in raw_ents):
        return l1_doc

    title_str = copy_title or ""
    reg = registry
    detected_by_id: dict[str, dict] | None = None

    grounded_ents: list[dict] = []
    moved_body_ents: list[dict] = list(l1_doc.get("inherited_body_entities") or [])

    for e in raw_ents:
        if not isinstance(e, dict):
            continue
        surf = e.get("surface")
        if not surf:
            grounded_ents.append(e)
            continue
        if surf in title_str:
            grounded_ents.append(e)
            continue

        folded_surf = _fold(surf)
        loc_surf, _ = _locate_folded(folded_surf, title_str) if folded_surf else (None, None)
        if loc_surf and loc_surf in title_str:
            grounded_ents.append({**e, "surface": loc_surf})
            continue

        eid = e.get("entity_id")
        if eid:
            if detected_by_id is None:
                if reg is None:
                    try:
                        reg = load_registry()
                    except Exception:
                        reg = None
                detected_by_id = (
                    {d["entity_id"]: d for d in reg.detect(title_str) if d.get("surface") in title_str}
                    if reg is not None
                    else {}
                )
            det = detected_by_id.get(eid)
            if det and det.get("surface") in title_str:
                method = "exact_code" if det.get("via") == "code" else "alias"
                grounded_ents.append({**e, "surface": det["surface"], "method": method})
                continue

        moved_body_ents.append({**e, "role": "mentioned", "in_title": False})

    l1_doc["entities"] = grounded_ents
    if moved_body_ents:
        l1_doc["inherited_body_entities"] = moved_body_ents

    with_surface = [e for e in grounded_ents if e.get("surface") and e["surface"] in title_str]
    if with_surface:
        l1_doc["recognized"] = True
        l1_doc["citations"] = [{"source_span": with_surface[0]["surface"]}]
        if isinstance(l1_doc.get("categories"), dict):
            have_groups = {TYPE_GROUP.get(e.get("type")) for e in with_surface if e.get("in_list", True)}
            l1_doc["categories"] = {
                k: ("done" if k in have_groups else "none") for k in _CATEGORY_KEYS
            }
    elif not grounded_ents:
        l1_doc["recognized"] = False
        l1_doc["citations"] = []
        if isinstance(l1_doc.get("categories"), dict):
            l1_doc["categories"] = {k: "none" for k in _CATEGORY_KEYS}

    return l1_doc


def apply_inheritance(
    conn: sqlite3.Connection,
    now: datetime | None = None,
    *,
    registry: Any | None = None,
) -> dict[str, int]:
    """Ghi kết quả kế thừa cho mọi bài `copy` mà bài gốc đã có kết quả đạt chuẩn.

    Chỉ ghi khi bài chép chưa có kết quả mô hình đạt chuẩn và bài gốc có đủ hai lớp
    (nhận diện và nội dung) đạt cổng DoD. Dòng ghi mang `l1_source = 'inherited'`.

    Args:
        conn: Kết nối ghi tới DB vận hành, row_factory là sqlite3.Row hoặc tuple.
        now: Thời điểm hiện tại; mặc định lấy từ đồng hồ.
        registry: Sổ đăng ký thực thể tùy chọn phục vụ neo lại thực thể trên tiêu đề bài chép.

    Returns:
        Đếm: candidates, inherited, source_not_ready.
    """
    now_iso = (now or datetime.now(VN_TZ)).isoformat(timespec="seconds")
    stats = {"candidates": 0, "inherited": 0, "source_not_ready": 0}
    todo = conn.execute(
        "SELECT cm.article_id, json_extract(cm.evidence, '$.inherit_from') AS src, a.title "
        "FROM cluster_members cm JOIN articles a ON a.url_title_hash = cm.article_id "
        "WHERE cm.role = 'copy' AND NOT EXISTS ("
        f"  SELECT 1 FROM l1_outputs o WHERE o.article_id = cm.article_id AND o.{_PASSING_L1})"
    ).fetchall()
    stats["candidates"] = len(todo)
    for row in todo:
        article_id, src, title = row[0], row[1], row[2]
        l1 = conn.execute(
            f"SELECT output_json, recognized, model_used, confidence FROM l1_outputs "
            f"WHERE article_id = ? AND {_PASSING_L1}", (src,)).fetchone()
        ag = conn.execute(
            "SELECT output_json, model_used, confidence FROM agent_outputs "
            "WHERE article_id = ? AND dod_pass = 1 ORDER BY id DESC LIMIT 1", (src,)).fetchone()
        if l1 is None or ag is None:
            stats["source_not_ready"] += 1
            continue
        l1_doc = _loads(l1[0])
        l1_doc.update({"article_id": article_id, "title": title, "inherited_from": src})
        l1_doc = _reground_l1_for_copy(l1_doc, title or "", registry=registry)
        meta = l1_doc.setdefault("processing_metadata", {})
        meta.update({"agent_provider": INHERITED, "inherited_from": src, "timestamp": now_iso})
        recognized_int = 1 if l1_doc.get("recognized", bool(l1[1])) else 0
        ag_doc = _loads(ag[0])
        ag_doc.update({"article_id": article_id, "inherited_from": src})
        sha = conn.execute(
            "SELECT content_sha256 FROM article_versions WHERE url_title_hash = ? "
            "ORDER BY captured_at DESC, id DESC LIMIT 1", (article_id,)).fetchone()
        raw_sha = sha[0] if sha and sha[0] else ""
        ag_json = json.dumps(ag_doc, ensure_ascii=False)
        conn.execute(
            "INSERT OR REPLACE INTO l1_outputs (article_id, output_json, recognized, agent_provider, "
            "model_used, confidence, dod_pass, dod_reasons, created_at, l1_source) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (article_id, json.dumps(l1_doc, ensure_ascii=False), recognized_int, INHERITED, l1[2], l1[3],
             f"inherited_from={src}", now_iso, INHERITED))
        conn.execute(
            "INSERT OR REPLACE INTO agent_outputs (article_id, raw_sha256, work_item_id, output_json, "
            "agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at) "
            "VALUES (?, ?, NULL, ?, ?, ?, ?, 1, ?, ?)",
            (article_id, raw_sha, ag_json,
             INHERITED, ag[1], ag[2], f"inherited_from={src}", now_iso))
        ArticleStore.emit_delivery_event_on_conn(
            conn,
            {
                "article_id": article_id,
                "raw_sha256": raw_sha,
                "output_json": ag_json,
                "agent_provider": INHERITED,
                "model_used": ag[1],
                "confidence": ag[2],
                "dod_pass": 1,
                "created_at": now_iso,
            },
            event_type="gold_inherited",
        )
        stats["inherited"] += 1
    conn.commit()
    return stats
