"""Bộ phát cảnh báo chất xúc tác tức thì từ luồng CDC `delivery_events` cho chuyên viên phân tích."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from loguru import logger

from src.agent.article_contract import (
    PR_NOISE_EVENT_KINDS,
    compute_catalyst_score,
    safe_catalyst_score,
    unwrap_sentiment,
)
from src.agent.entities import EntityRegistry, _fold, load_registry
from src.core.config import get_data_paths, resolve_db_path
from src.db.store import ArticleStore
from src.ops.present import clip_lines
from src.ops.store import OpsStore, iso, now_vn
from src.users.compile import enabled_users_state

CURSOR_KEY = "catalyst_alert_seq"
DEFAULT_MIN_SCORE = 0.70
DEFAULT_SUPPRESS_SCORE = 0.15
_BROAD_MACRO_TYPES = {"MACRO_GEO", "MACRO_THEME", "ASSET_CLASS"}
_ELIGIBLE_PROVENANCE = {"BOTH", "LLM_ONLY"}

_DISPATCH_LOCK_GUARD = threading.Lock()
_DISPATCH_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCK = threading.Lock()


def _get_dispatch_lock(db_path: Path) -> threading.Lock:
    """Lấy khóa luồng riêng theo đường dẫn cơ sở dữ liệu."""
    key = str(db_path.resolve())
    with _DISPATCH_LOCK_GUARD:
        lock = _DISPATCH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DISPATCH_LOCKS[key] = lock
        return lock


def _loads(raw: Any) -> dict[str, Any]:
    """Giải mã chuỗi JSON thành từ điển an toàn."""
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except (TypeError, ValueError):
        return {}


def _passes_macro_title_guard(matched_eids: set[str], title: str, reg: EntityRegistry) -> bool:
    """Kiểm tra điều kiện lọc nhiễu cho nhóm thực thể vĩ mô hoặc loại tài sản.

    Args:
        matched_eids: Tập mã thực thể khớp đăng ký người dùng.
        title: Tiêu đề bài báo.
        reg: Sổ đăng ký thực thể dùng tra cứu loại và alias.

    Returns:
        True nếu có ít nhất một thực thể cụ thể hoặc alias vĩ mô xuất hiện trong tiêu đề.
    """
    matched_types = {reg.get(eid)["type"] for eid in matched_eids if reg.get(eid)}
    if any(t not in _BROAD_MACRO_TYPES for t in matched_types):
        return True
    title_folded = _fold(title or "")
    for eid in matched_eids:
        ent = reg.get(eid)
        if not ent:
            continue
        for alias in ent.get("aliases", []):
            if len(alias) >= 2 and _fold(alias) in title_folded:
                return True
    return False


def _load_recent_seen_jsonl(notif_dir: Path, max_files: int = 7) -> set[str]:
    """Đọc tập khóa đã phát cảnh báo từ các tệp JSONL gần đây khi không có `ops_store`."""
    seen: set[str] = set()
    if not notif_dir.exists():
        return seen
    files = sorted(notif_dir.glob("catalyst_alerts-*.jsonl"), reverse=True)[:max_files]
    for path in files:
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = _loads(line)
                dk = rec.get("dedup_key")
                if dk:
                    seen.add(str(dk))
        except OSError:
            continue
    return seen


def _enrich_event(conn: Any, ev: dict[str, Any]) -> dict[str, Any]:
    """Bổ sung các trường ngữ nghĩa và siêu dữ liệu còn thiếu từ CSDL vận hành."""
    aid = str(ev.get("article_id") or "")
    payload = dict(ev.get("payload") or {})

    title = payload.get("title")
    url = payload.get("url")
    source_domain = payload.get("source_domain")
    published_at = payload.get("published_at") or ev.get("published_at")
    if title is None or url is None or source_domain is None or published_at is None:
        try:
            art = conn.execute(
                "SELECT title, url, source_domain, published_at "
                "FROM articles WHERE url_title_hash = ?",
                (aid,),
            ).fetchone()
            if art:
                title = title if title is not None else art[0]
                url = url if url is not None else art[1]
                source_domain = source_domain if source_domain is not None else art[2]
                published_at = published_at if published_at is not None else art[3]
        except Exception:
            pass

    story_id = payload.get("story_id")
    story_n_sources = payload.get("story_n_sources")
    if story_id is None or story_n_sources is None:
        try:
            cm = conn.execute(
                "SELECT cm.cluster_id, sc.n_sources "
                "FROM cluster_members cm "
                "LEFT JOIN story_clusters sc ON sc.cluster_id = cm.cluster_id "
                "WHERE cm.article_id = ? LIMIT 1",
                (aid,),
            ).fetchone()
            if cm:
                if story_id is None:
                    story_id = cm[0]
                if story_n_sources is None and cm[1] is not None:
                    story_n_sources = max(1, int(cm[1]))
        except Exception:
            pass
    if story_n_sources is None:
        story_n_sources = 1

    entities = payload.get("entities")
    intent_source: dict[str, str] = {}
    if payload.get("l1_source") == "code_first":
        entities = []
    elif not entities:
        try:
            l1_row = conn.execute(
                "SELECT output_json FROM l1_outputs "
                "WHERE article_id = ? AND dod_pass = 1 "
                "AND COALESCE(l1_source, 'agent') <> 'code_first'",
                (aid,),
            ).fetchone()
            if l1_row and l1_row[0]:
                l1_obj = _loads(l1_row[0])
                meta = l1_obj.get("processing_metadata")
                if isinstance(meta, dict) and isinstance(meta.get("intent_source"), dict):
                    intent_source = meta["intent_source"]
                entities = l1_obj.get("entities") or []
        except Exception:
            entities = []
    if not isinstance(entities, list):
        entities = []

    sentiment = (
        unwrap_sentiment(payload.get("sentiment"))
        or unwrap_sentiment(ev.get("sentiment"))
        or unwrap_sentiment(payload.get("sn"))
    )
    time_sensitivity = (
        payload.get("time_sensitivity")
        or ev.get("time_sensitivity")
        or payload.get("ts")
    )
    event_kind = payload.get("event_kind") or payload.get("ek")
    quant_facts = payload.get("quant_facts") or payload.get("qf")
    summary = payload.get("summary")
    implication = payload.get("implication")
    catalyst_score = safe_catalyst_score(payload.get("catalyst_score"))

    need_ag = (
        not event_kind
        or implication is None
        or catalyst_score is None
        or quant_facts is None
        or not time_sensitivity
        or not sentiment
    )
    if need_ag:
        try:
            ag_row = conn.execute(
                "SELECT output_json FROM agent_outputs "
                "WHERE article_id = ? AND dod_pass = 1 ORDER BY id DESC LIMIT 1",
                (aid,),
            ).fetchone()
            if ag_row and ag_row[0]:
                ag_obj = _loads(ag_row[0])
                if not sentiment:
                    sentiment = unwrap_sentiment(ag_obj.get("sentiment")) or unwrap_sentiment(
                        ag_obj.get("sn")
                    )
                if not time_sensitivity:
                    time_sensitivity = ag_obj.get("time_sensitivity") or ag_obj.get("ts")
                if not event_kind:
                    event_kind = ag_obj.get("event_kind") or ag_obj.get("ek")
                if quant_facts is None:
                    quant_facts = ag_obj.get("quant_facts") or ag_obj.get("qf")
                if summary is None:
                    s_raw = ag_obj.get("summary") or ag_obj.get("s")
                    summary = s_raw.get("abstractive") if isinstance(s_raw, dict) else s_raw
                if implication is None:
                    im_raw = ag_obj.get("implication") or ag_obj.get("im")
                    implication = im_raw.get("text") if isinstance(im_raw, dict) else im_raw
                if catalyst_score is None:
                    ag_cs = safe_catalyst_score(ag_obj.get("catalyst_score"))
                    if ag_cs is not None:
                        catalyst_score = round(ag_cs, 3)
        except Exception:
            pass

    if quant_facts is None or not isinstance(quant_facts, list):
        quant_facts = []
    if event_kind is not None:
        event_kind = str(event_kind).strip().upper() or None

    if catalyst_score is None:
        has_prim = any(
            isinstance(e, dict)
            and (e.get("role") or "primary") == "primary"
            and e.get("in_list") is not False
            for e in entities
        ) if entities else True
        catalyst_score = compute_catalyst_score(
            {"ek": event_kind, "ts": time_sensitivity, "qf": quant_facts},
            n_sources=int(story_n_sources or 1),
            has_primary_entity=has_prim,
        )
    else:
        catalyst_score = round(float(catalyst_score), 3)

    return {
        "seq_id": int(ev["seq_id"]),
        "article_id": aid,
        "event_type": ev.get("event_type") or "gold_ready",
        "title": title or "",
        "url": url or "",
        "source_domain": source_domain or "",
        "published_at": published_at or "",
        "story_id": story_id,
        "story_n_sources": int(story_n_sources or 1),
        "sentiment": sentiment or "",
        "time_sensitivity": str(time_sensitivity or "").strip().lower(),
        "event_kind": event_kind or "OTHER",
        "catalyst_score": catalyst_score,
        "quant_facts": quant_facts,
        "entities": entities,
        "intent_source": intent_source,
        "summary": summary or "",
        "implication": implication or "",
    }


def _extract_primary_entities(
    entities: list[dict[str, Any]],
    intent_source: dict[str, str],
) -> tuple[set[str], dict[str, str]]:
    """Lọc thực thể chính đạt chuẩn in_list và provenance BOTH hoặc LLM_ONLY."""
    primary_eids: set[str] = set()
    ent_sentiments: dict[str, str] = {}
    for ent in entities:
        if not isinstance(ent, dict):
            continue
        eid = ent.get("entity_id")
        if not eid:
            continue
        if ent.get("in_list") is False:
            continue
        if str(ent.get("l1_source") or "").strip().lower() == "code_first":
            continue
        role = str(ent.get("role") or "primary").strip().lower()
        if role != "primary":
            continue
        eid_str = str(eid)
        prov = ent.get("provenance") or intent_source.get(eid_str)
        if prov is None or str(prov).strip().upper() not in _ELIGIBLE_PROVENANCE:
            continue
        primary_eids.add(eid_str)
        if ent.get("ent_sentiment"):
            ent_sentiments[eid_str] = str(ent["ent_sentiment"])
    return primary_eids, ent_sentiments


def format_catalyst_card(item: dict[str, Any]) -> str:
    """Định dạng bản ghi xúc tác thành thẻ cảnh báo ngắn gọn cho chuyên viên phân tích.

    Args:
        item: Từ điển dữ liệu cảnh báo đã khớp đăng ký người dùng.

    Returns:
        Chuỗi văn bản cảnh báo bắt đầu bằng `[XÚC TÁC ...]`.
    """
    prefix = "[XÚC TÁC KHẨN]" if item.get("is_urgent") else "[XÚC TÁC CAO]"
    tickers = ", ".join(item.get("tickers") or []) or "-"
    ek = item.get("event_kind") or "OTHER"
    score = float(item.get("catalyst_score") or 0.0)

    sent_map = item.get("ent_sentiment") or {}
    if isinstance(sent_map, dict) and sent_map:
        sent_txt = "; ".join(f"{k}: {v}" for k, v in sent_map.items())
    else:
        sent_txt = str(item.get("sentiment") or "neu")

    qf_parts: list[str] = []
    for qf in (item.get("quant_facts") or [])[:3]:
        if not isinstance(qf, dict):
            continue
        metric = qf.get("metric") or "FACT"
        span = qf.get("value_span") or ""
        delta = qf.get("delta") or ""
        if delta:
            qf_parts.append(f"{metric}: {span} ({delta})")
        elif span:
            qf_parts.append(f"{metric}: {span}")
    qf_txt = "; ".join(qf_parts) if qf_parts else "Không có"

    users_txt = ", ".join(item.get("users") or [])
    lines = [
        f"{prefix} {tickers} | {ek} | catalyst={score:.2f}",
        f"Tiêu đề: {item.get('title') or '-'}",
        f"Sắc thái: {sent_txt} | Dữ liệu: {qf_txt}",
        f"Hàm ý: {item.get('implication') or '-'}",
        f"Người dùng: {users_txt} | Nguồn: {item.get('url') or '-'}",
    ]
    return clip_lines("\n".join(lines), 3900)


def dispatch_catalyst_alerts(
    db_path: str | Path | None = None,
    *,
    ops_store: OpsStore | None = None,
    cfg: dict[str, Any] | None = None,
    data_dir: str | Path | None = None,
    registry: EntityRegistry | None = None,
    enabled: set[str] | None = None,
    manifest_path: str | Path | None = None,
    min_score: float | None = None,
    suppress_score: float | None = None,
    push_telegram: bool | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Đọc gia tăng sự kiện từ `delivery_events`, lọc nhiễu và phát cảnh báo xúc tác tức thì.

    Args:
        db_path: Đường dẫn `monocle.db`; mặc định lấy từ `resolve_db_path()`.
        ops_store: Kho vận hành `ops.db` dùng lưu con trỏ, trạng thái khử trùng và outbox.
        cfg: Từ điển cấu hình ops; đọc an toàn qua `.get(...)` với giá trị mặc định.
        data_dir: Thư mục gốc dữ liệu cô lập cho kiểm thử hoặc đa môi trường.
        registry: Sổ đăng ký thực thể tùy chọn.
        enabled: Tập người dùng được bật nhận cảnh báo; None tự nạp từ `enabled_users_state()`.
        manifest_path: Đường dẫn tệp `manifest.yaml` hoặc thư mục đăng ký tùy chọn.
        min_score: Ngưỡng điểm chất xúc tác tối thiểu để kích hoạt cảnh báo.
        suppress_score: Ngưỡng điểm tối đa bị triệt tiêu cùng loại `PR_CSR`.
        push_telegram: Bật đẩy bản tin cảnh báo vào `ops_alerts`.
        limit: Số sự kiện CDC tối đa mỗi lần quét.

    Returns:
        Từ điển thống kê gồm `scanned`, `alerted`, `suppressed`, `deduped`, `last_seq`,
        và danh sách `alert_cards`.
    """
    target_db = Path(db_path) if db_path is not None else resolve_db_path()
    if not target_db.exists():
        return {
            "scanned": 0,
            "alerted": 0,
            "suppressed": 0,
            "deduped": 0,
            "last_seq": 0,
            "alert_cards": [],
        }

    alerts_cfg = (cfg.get("alerts") if isinstance(cfg, dict) else None) or {}
    eff_min = float(min_score if min_score is not None else alerts_cfg.get("catalyst_min_score", DEFAULT_MIN_SCORE))
    eff_suppress = float(
        suppress_score
        if suppress_score is not None
        else alerts_cfg.get("catalyst_suppress_score", DEFAULT_SUPPRESS_SCORE)
    )
    eff_push = bool(
        push_telegram
        if push_telegram is not None
        else alerts_cfg.get("push_catalyst_alerts", False)
    )

    notif_dir = get_data_paths(data_dir).root / "notifications"
    lock = _get_dispatch_lock(target_db)

    with lock:
        article_store = ArticleStore(db_path=target_db, init_schema=False)
        if ops_store is not None:
            raw_cursor = ops_store.get_state(CURSOR_KEY, "0")
        else:
            try:
                raw_cursor = article_store.get_state(CURSOR_KEY) or "0"
            except Exception:
                raw_cursor = "0"
        try:
            last_seq = int(raw_cursor or 0)
        except ValueError:
            last_seq = 0

        events = article_store.list_delivery_events(since_seq=last_seq, limit=limit)
        if not events:
            return {
                "scanned": 0,
                "alerted": 0,
                "suppressed": 0,
                "deduped": 0,
                "last_seq": last_seq,
                "alert_cards": [],
            }

        reg = registry or load_registry()
        if enabled is not None:
            active_users = set(reg.subscriptions.keys()) & set(enabled)
        else:
            is_configured, eu = enabled_users_state(manifest_path=manifest_path)
            active_users = (
                (set(reg.subscriptions.keys()) & eu)
                if is_configured
                else set(reg.subscriptions.keys())
            )

        seen_fallback = _load_recent_seen_jsonl(notif_dir) if ops_store is None else set()
        seen_batch: set[str] = set()

        scanned = 0
        alerted = 0
        suppressed = 0
        deduped = 0
        alert_cards: list[str] = []
        jsonl_records: list[dict[str, Any]] = []
        max_seq = last_seq

        conn = article_store._connect_ro()
        try:
            for ev in events:
                scanned += 1
                seq_id = int(ev["seq_id"])
                if seq_id > max_seq:
                    max_seq = seq_id

                item = _enrich_event(conn, ev)
                ek = item["event_kind"]
                cs = item["catalyst_score"]
                ts_val = item["time_sensitivity"]
                is_urgent = ts_val in ("urgent", "urg")

                if ek in PR_NOISE_EVENT_KINDS or cs <= eff_suppress:
                    suppressed += 1
                    continue

                if not (cs >= eff_min or is_urgent):
                    continue

                primary_eids, ent_sent_map = _extract_primary_entities(
                    item["entities"], item["intent_source"]
                )
                if not primary_eids:
                    continue

                matched_users: list[str] = []
                matched_all_eids: set[str] = set()
                for user in sorted(active_users):
                    matched = primary_eids & reg.resolve_subscription(user)
                    if not matched:
                        continue
                    if not _passes_macro_title_guard(matched, item["title"], reg):
                        continue
                    matched_users.append(user)
                    matched_all_eids |= matched

                if not matched_users:
                    continue

                dedup_key = str(item["story_id"] or item["article_id"])
                already_seen = dedup_key in seen_batch or (
                    ops_store.is_catalyst_seen(dedup_key)
                    if ops_store is not None
                    else (dedup_key in seen_fallback)
                )
                if already_seen:
                    deduped += 1
                    continue

                seen_batch.add(dedup_key)
                tickers: list[str] = []
                display_sent: dict[str, str] = {}
                for eid in sorted(matched_all_eids):
                    ent_meta = reg.get(eid)
                    code = str(ent_meta.get("code") if ent_meta and ent_meta.get("code") else eid)
                    if code not in tickers:
                        tickers.append(code)
                    display_sent[code] = ent_sent_map.get(eid) or item["sentiment"] or "neu"

                record = {
                    "seq_id": seq_id,
                    "dedup_key": dedup_key,
                    "article_id": item["article_id"],
                    "story_id": item["story_id"],
                    "event_type": item["event_type"],
                    "event_kind": ek,
                    "time_sensitivity": ts_val,
                    "is_urgent": is_urgent,
                    "catalyst_score": cs,
                    "sentiment": item["sentiment"],
                    "ent_sentiment": display_sent,
                    "tickers": tickers,
                    "entity_ids": sorted(matched_all_eids),
                    "quant_facts": item["quant_facts"],
                    "implication": item["implication"],
                    "users": matched_users,
                    "title": item["title"],
                    "url": item["url"],
                    "source_domain": item["source_domain"],
                    "published_at": item["published_at"],
                    "alerted_at": iso(),
                }
                card_text = format_catalyst_card(record)
                record["card_text"] = card_text
                jsonl_records.append(record)
                alert_cards.append(card_text)

                if ops_store is not None:
                    ops_store.mark_catalyst_seen(
                        dedup_key,
                        article_id=item["article_id"],
                        story_id=item["story_id"],
                    )
                    if eff_push:
                        sev = "warn" if is_urgent else "info"
                        ops_store.alert(sev, card_text, dedup_key=f"catalyst:{dedup_key}")

                alerted += 1
        finally:
            conn.close()

        if jsonl_records:
            day = now_vn().date().isoformat()
            jsonl_path = notif_dir / f"catalyst_alerts-{day}.jsonl"
            log_path = notif_dir / f"catalyst_alerts-{day}.log"
            try:
                with _WRITE_LOCK:
                    notif_dir.mkdir(parents=True, exist_ok=True)
                    with jsonl_path.open("a", encoding="utf-8") as jf:
                        for rec in jsonl_records:
                            jf.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                    with log_path.open("a", encoding="utf-8") as lf:
                        for card in alert_cards:
                            lf.write(card + "\n\n")
            except OSError as exc:
                logger.warning("catalyst_alert write failed: {}", exc)

        if ops_store is not None:
            ops_store.set_state(CURSOR_KEY, str(max_seq))
        else:
            try:
                article_store.set_state(CURSOR_KEY, str(max_seq))
            except Exception:
                pass

        return {
            "scanned": scanned,
            "alerted": alerted,
            "suppressed": suppressed,
            "deduped": deduped,
            "last_seq": max_seq,
            "alert_cards": alert_cards,
        }
