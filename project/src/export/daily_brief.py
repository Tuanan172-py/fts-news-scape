"""Tổng hợp bản tin cuối ngày cá nhân hóa theo watchlist từng người dùng từ dữ liệu Gold."""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import requests
from loguru import logger

from src.agent.article_contract import (
    POLARITY_NORMALIZE,
    PR_NOISE_EVENT_KINDS,
    compute_catalyst_score,
    safe_catalyst_score,
    unwrap_sentiment,
)
from src.agent.dod import _extract_sig_numbers, _norm
from src.agent.entities import _fold, load_registry
from src.analytics.signals import load_hose_holidays, next_session
from src.core.config import load_settings, resolve_db_path
from src.core.models import VN_TZ
from src.core.staging import safe_atomic_write
from src.db.store import ArticleStore
from src.export.user_output import (
    _GATED_SQL,
    _TIME_RANK,
    _loads,
    _normalize_time_sensitivity,
    _safe_name,
)
from src.users.compile import resolve_output_root, validate_active_users

_BROAD_TYPES = frozenset({"MACRO_GEO", "MACRO_THEME", "ASSET_CLASS"})
_MACRO_ROLLUP_TYPES = frozenset({"MACRO_THEME", "MACRO_GEO", "IND_GICS3", "ASSET_CLASS"})

_REQUIRED_HEADINGS = (
    "# Bản tin cuối ngày —",
    "## Điểm nóng theo dõi",
    "## Roll-up chủ đề vĩ mô",
    "## Cần quan sát",
)

_CITE_TAIL_RE = re.compile(r"\(([A-Za-z0-9_.:-]+(?:\s*,\s*[A-Za-z0-9_.:-]+)*)\)\s*\.?\s*$")
_CITE_PARENS_RE = re.compile(r"\(([A-Za-z0-9_.:-]+(?:\s*,\s*[A-Za-z0-9_.:-]+)*)\)")
_TICKER_TOKEN_RE = re.compile(r"\b([A-Z]{3})\b")
_COMMON_UPPER_ALLOW = frozenset({
    "VND", "USD", "EUR", "JPY", "CNY", "GBP", "CHF", "AUD", "CAD", "SGD",
    "KRW", "THB", "HKD", "TWD", "RMB", "MYR", "IDR", "INR",
    "GDP", "GNP", "CPI", "PPI", "PMI", "PCE", "NFP", "ISM", "FDI", "FII",
    "ODA", "PPP", "BOT", "FOB", "CIF", "WTI", "LNG", "LPG", "HRC",
    "FED", "ECB", "BOJ", "BOE", "RBA", "IMF", "WTO", "ADB", "BIS", "WBG",
    "NHN", "SBV", "SSC", "VSD", "BCT", "BTC", "EVN", "PVN", "TKV", "VNI",
    "VNX", "KRX", "DXY", "OMO", "HOSE", "HNX", "HSX", "UPC", "OTC",
    "ETF", "IPO", "KCN", "ICT", "SME", "ESG", "CSR", "MOU", "LOI",
    "ROE", "ROA", "ROI", "ROS", "NIM", "CAR", "NPL", "LDR", "CIR",
    "EPS", "DPS", "BPS", "NAV", "AUM", "FCF", "PBT", "PAT", "EBT",
    "REV", "TAX", "VAT", "CIT", "PIT", "CAS", "GIC", "PRO", "NEW", "ACT",
    "CEO", "CFO", "COO", "CTO", "CIO", "BOD", "AGM", "EGM",
    "YOY", "QOQ", "MOM", "YTD", "MTD", "QTD", "TTM",
})

_EMPTY_HOTSPOTS_PLACEHOLDER = "- Không có tin chạm watchlist trong ngày."
_EMPTY_MACRO_PLACEHOLDER = "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày."
_EMPTY_WATCH_PLACEHOLDER = "- Không có sự kiện khẩn cấp hoặc phiên kế tiếp cần theo dõi đặc biệt."

_SYSTEM_PROMPT = (
    "Bạn là chuyên viên phân tích tài chính cao cấp của phòng Research.\n"
    "Hãy tổng hợp bản tin cuối ngày bằng tiếng Việt súc tích, chỉ dùng dữ liệu trong JSON đầu vào.\n"
    "Quy tắc bắt buộc:\n"
    "1. Giữ đúng 4 tiêu đề Markdown:\n"
    "   # Bản tin cuối ngày — <user> — <date>\n"
    "   ## Điểm nóng theo dõi\n"
    "   ## Roll-up chủ đề vĩ mô\n"
    "   ## Cần quan sát\n"
    "2. Mọi gạch đầu dòng dữ liệu phải kết thúc bằng trích dẫn (<article_id>) có thật trong danh sách đầu vào.\n"
    "   - Mục Roll-up chủ đề vĩ mô: tổng hợp theo chủ đề/ngành nếu `has_macro_rollups` là true; chỉ ghi dòng thay thế chuẩn khi `has_macro_rollups` là false.\n"
    "   - Mục Cần quan sát: nêu các bài thuộc `watch_next_24h_ids` kèm (<article_id>); chỉ ghi dòng thay thế chuẩn khi `watch_next_24h_ids` rỗng.\n"
    "   Nếu mục nào không có dữ liệu theo điều kiện trên, ghi đúng dòng thay thế chuẩn:\n"
    f"   - Mục Điểm nóng theo dõi: {_EMPTY_HOTSPOTS_PLACEHOLDER}\n"
    f"   - Mục Roll-up chủ đề vĩ mô: {_EMPTY_MACRO_PLACEHOLDER}\n"
    f"   - Mục Cần quan sát: {_EMPTY_WATCH_PLACEHOLDER}\n"
    "3. Không bịa đặt số liệu, không nhắc mã cổ phiếu ngoài watchlist_codes, không sao chép nguyên văn summary.\n"
    "4. Chỉ trả về nội dung Markdown thuần, không bọc code fence."
)


def _resolve_date_str(target_date: str | None) -> str:
    """Chuẩn hóa tham số ngày đích sang chuỗi ISO YYYY-MM-DD theo múi giờ Việt Nam."""
    if not target_date or target_date == "today":
        return datetime.now(VN_TZ).strftime("%Y-%m-%d")
    return str(target_date)[:10]


def _format_quant_facts(qfacts: Any) -> str:
    """Định dạng danh sách số liệu định lượng thành chuỗi ngắn gọn phục vụ tổng hợp."""
    if not isinstance(qfacts, list) or not qfacts:
        return ""
    parts: list[str] = []
    for item in qfacts:
        if isinstance(item, dict):
            metric = str(item.get("metric") or "").strip()
            span = str(item.get("value_span") or item.get("value") or "").strip()
            delta = str(item.get("delta") or "").strip()
        elif isinstance(item, (list, tuple)) and len(item) >= 3:
            metric = str(item[1] or "").strip()
            span = str(item[2] or "").strip()
            delta = str(item[3] or "").strip() if len(item) > 3 else ""
        else:
            continue
        seg = f"{metric}: {span}" if metric and span else (span or metric)
        if delta and delta not in ("0", "none", "None"):
            seg = f"{seg} ({delta})" if seg else delta
        if seg:
            parts.append(seg)
    return "; ".join(parts)


def _filter_entities(l1_json: str, *, include_mentions: bool = False) -> tuple[set[str], dict[str, str]]:
    """Lọc thực thể hợp lệ từ JSON L1 và trả về ánh xạ sắc thái theo từng thực thể."""
    doc = _loads(l1_json)
    labels = ((doc.get("processing_metadata") or {}).get("intent_source") or {})
    eids: set[str] = set()
    pol_map: dict[str, str] = {}
    for e in (doc.get("entities") or []):
        eid = e.get("entity_id")
        if not (e.get("in_list") and eid):
            continue
        if not include_mentions:
            role = str(e.get("role") or "").strip().lower()
            prov = str(e.get("provenance") or labels.get(eid) or "").strip().upper()
            if role in ("mentioned", "m") or prov == "CODE_ONLY":
                continue
        eids.add(eid)
        raw_pol = e.get("ent_sentiment") or e.get("polarity")
        if raw_pol is not None and str(raw_pol).strip():
            pol_map[eid] = POLARITY_NORMALIZE.get(str(raw_pol).strip().lower(), str(raw_pol).strip())
    return eids, pol_map


def _passes_noise_filter(registry, matched_eids: set[str], title: str) -> bool:
    """Áp bộ lọc thực thể diện rộng: yêu cầu bí danh xuất hiện trong tiêu đề nếu thiếu mã cụ thể."""
    matched_types = {
        (registry.get(eid) or {}).get("type", "")
        for eid in matched_eids
        if registry.get(eid)
    }
    if any(t and t not in _BROAD_TYPES for t in matched_types):
        return True
    title_folded = _fold(title or "")
    for eid in matched_eids:
        ent = registry.get(eid)
        if not ent:
            continue
        for alias in ent.get("aliases", []):
            if len(alias) >= 2 and _fold(alias) in title_folded:
                return True
    return False


def _query_signal_context(conn: sqlite3.Connection, subs: set[str], day: str) -> list[dict]:
    """Truy vấn chỉ báo chú ý bất thường từ bảng signal_daily (an toàn nếu thiếu bảng)."""
    if not subs:
        return []
    try:
        d = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        return []
    lo = (d - timedelta(days=6)).isoformat()
    hi = next_session(d, load_hose_holidays()).isoformat()
    ids = sorted(subs)
    out: list[dict] = []
    try:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            cur = conn.execute(
                f"SELECT trade_date, entity_id, n_articles, n_stories, ama_z, net_sent_story, sent_shift "
                f"FROM signal_daily WHERE trade_date BETWEEN ? AND ? AND entity_id IN ({marks})",
                [lo, hi, *chunk],
            )
            names = [c[0] for c in cur.description]
            for row in cur.fetchall():
                out.append(dict(zip(names, row)))
    except sqlite3.OperationalError:
        return []
    out.sort(key=lambda r: (r.get("trade_date") or "", r.get("ama_z") or -1e9), reverse=True)
    return out[:10]


def pack_brief_context(
    conn: sqlite3.Connection,
    registry,
    user: str,
    target_date: str | None = "today",
    *,
    include_mentions: bool = False,
) -> dict[str, Any]:
    """Gom dữ liệu Gold trong ngày theo danh mục người dùng thành ngữ cảnh bản tin tất định.

    Args:
        conn: Kết nối chỉ đọc tới cơ sở dữ liệu SQLite.
        registry: Sổ đăng ký thực thể EntityRegistry.
        user: Tên định danh người dùng trong manifest.
        target_date: Ngày đích ('YYYY-MM-DD' hoặc 'today').
        include_mentions: Giữ thực thể vai trò mentioned/CODE_ONLY nếu True.

    Returns:
        Từ điển ngữ cảnh đã khử trùng theo cụm câu chuyện và xếp hạng xúc tác.
    """
    day = _resolve_date_str(target_date)
    subs = registry.resolve_subscription(user)
    watchlist_codes = sorted({
        (registry.get(eid) or {}).get("code") or eid.split(":", 1)[-1]
        for eid in subs
    })
    watchlist_eids = sorted(subs)

    other_tickers: set[str] = set()
    for eid, ent in getattr(registry, "entities", {}).items():
        if ent.get("type") in ("TICKER", "ETF", "SECURITY_OTHER"):
            code = str(ent.get("code") or eid.split(":", 1)[-1]).upper()
            if code and code not in watchlist_codes:
                other_tickers.add(code)

    sql = _GATED_SQL + " WHERE substr(COALESCE(NULLIF(a.published_at, ''), a.fetched_at), 1, 10) = ?"
    cur = conn.execute(sql, [day])
    col_names = [c[0] for c in cur.description]
    raw_rows = [dict(zip(col_names, r)) for r in cur.fetchall()]

    pr_excluded_count = 0
    by_story: dict[str, tuple[tuple, dict[str, Any]]] = {}

    for r in raw_rows:
        eset, pol_map = _filter_entities(r.get("l1_json") or "", include_mentions=include_mentions)
        matched = eset & subs
        if not matched:
            continue
        title = str(r.get("title") or "").strip()
        if not _passes_noise_filter(registry, matched, title):
            continue

        ag = _loads(r.get("agent_json"))
        event_kind = str(ag.get("event_kind") or ag.get("ek") or "").strip()
        if event_kind.upper() in PR_NOISE_EVENT_KINDS:
            pr_excluded_count += 1
            continue

        summ = ag.get("summary") or {}
        impl = ag.get("implication") or {}
        summary_val = summ if isinstance(summ, str) else (summ.get("abstractive") or "")
        raw_kp = ag.get("key_points") or (summ.get("key_points") if isinstance(summ, dict) else []) or []
        key_points = [str(k).strip() for k in raw_kp if str(k).strip()]
        implication_val = impl if isinstance(impl, str) else (impl.get("text") or "")
        time_sens = _normalize_time_sensitivity(ag)
        sentiment_val = unwrap_sentiment(ag.get("sentiment")) or unwrap_sentiment(ag.get("sn"))
        horizon = str(ag.get("horizon") or ag.get("hz") or "").strip()
        story_id = str(r.get("story_id") or r["article_id"])
        story_n_sources = int(r.get("story_n_sources") or 1)
        raw_qf = ag.get("quant_facts") or ag.get("qf")
        qf_str = _format_quant_facts(raw_qf)

        raw_cat = safe_catalyst_score(ag.get("catalyst_score"))
        if raw_cat is not None:
            cat_score = round(raw_cat, 3)
        elif r.get("agent_json"):
            cat_score = compute_catalyst_score(
                ag,
                n_sources=story_n_sources,
                has_primary_entity=bool(matched),
            )
        else:
            cat_score = 0.0

        matched_codes = sorted({
            (registry.get(eid) or {}).get("code") or eid.split(":", 1)[-1]
            for eid in matched
        })
        ent_sent_parts = []
        for eid in sorted(matched):
            if eid in pol_map:
                code = (registry.get(eid) or {}).get("code") or eid.split(":", 1)[-1]
                ent_sent_parts.append(f"{code}:{pol_map[eid]}")
        ent_sentiment = "; ".join(dict.fromkeys(ent_sent_parts))

        item = {
            "article_id": r["article_id"],
            "title": title,
            "url": r.get("url") or "",
            "source_domain": r.get("source_domain") or "",
            "published_at": r.get("published_at") or r.get("fetched_at") or "",
            "matched_entities": sorted(matched),
            "matched_codes": matched_codes,
            "summary": summary_val,
            "key_points": key_points,
            "implication": implication_val,
            "sentiment": sentiment_val,
            "time_sensitivity": time_sens,
            "event_kind": event_kind,
            "horizon": horizon,
            "catalyst_score": cat_score,
            "quant_facts": raw_qf if isinstance(raw_qf, list) else [],
            "quant_facts_str": qf_str,
            "ent_sentiment": ent_sentiment,
            "story_id": story_id,
            "story_n_sources": story_n_sources,
            "gold_status": "GOLD" if r.get("agent_json") else "L1_ONLY",
        }
        story_role = str(r.get("story_role") or "").lower()
        dedup_rank = (
            1 if item["gold_status"] == "GOLD" else 0,
            1 if story_role == "canonical" else 0,
            cat_score,
            -_TIME_RANK.get(time_sens, 9),
        )
        prev = by_story.get(story_id)
        if prev is None or dedup_rank > prev[0]:
            by_story[story_id] = (dedup_rank, item)

    items = [pair[1] for pair in by_story.values()]
    items.sort(
        key=lambda it: (
            -float(it["catalyst_score"]),
            _TIME_RANK.get(it["time_sensitivity"], 9),
            -int(it["story_n_sources"]),
            it["article_id"],
        )
    )

    hotspots = items[:7]

    macro_groups: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"code": "", "name": "", "items": [], "article_ids": []}
    )
    for it in items:
        for eid in it["matched_entities"]:
            ent = registry.get(eid) or {}
            etype = ent.get("type") or ""
            if etype in _MACRO_ROLLUP_TYPES:
                code = str(ent.get("code") or eid.split(":", 1)[-1])
                grp = macro_groups[code]
                grp["code"] = code
                grp["name"] = str(ent.get("canonical_name") or code)
                if it["article_id"] not in grp["article_ids"]:
                    grp["article_ids"].append(it["article_id"])
                    grp["items"].append(it)

    macro_rollups = sorted(
        macro_groups.values(),
        key=lambda g: (-len(g["article_ids"]), g["code"]),
    )
    watch_next_24h = [
        it for it in items
        if it["time_sensitivity"] in ("urgent", "today", "urg") or it["horizon"] == "act"
    ]
    signal_context = _query_signal_context(conn, subs, day)

    text_pool: list[str] = [day]
    for it in items:
        text_pool.extend([
            it["title"],
            it["summary"],
            it["implication"],
            it["quant_facts_str"],
            it["published_at"],
            str(it["catalyst_score"]),
            *it["key_points"],
        ])
        n_sources = it.get("story_n_sources")
        if n_sources is not None and not isinstance(n_sources, bool):
            text_pool.append(str(n_sources))
        cs = it.get("catalyst_score")
        if isinstance(cs, (int, float)) and not isinstance(cs, bool) and math.isfinite(float(cs)):
            text_pool.extend([f"{cs:.1f}", f"{cs:.2f}", f"{cs:.3f}", f"{cs:g}"])
    for sig in signal_context:
        for val in sig.values():
            if val is not None:
                text_pool.append(str(val))
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                    text_pool.extend([f"{val:.1f}", f"{val:.2f}", f"{val:.3f}", f"{val:g}"])
    allowed_numbers = _extract_sig_numbers("\n".join(text_pool), include_scaled=True)

    return {
        "user": user,
        "date": day,
        "watchlist_codes": watchlist_codes,
        "watchlist_eids": watchlist_eids,
        "other_tickers": sorted(other_tickers),
        "items": items,
        "hotspots": hotspots,
        "macro_rollups": macro_rollups,
        "watch_next_24h": watch_next_24h,
        "signal_context": signal_context,
        "valid_article_ids": [it["article_id"] for it in items],
        "allowed_numbers": sorted(allowed_numbers),
        "pr_excluded_count": pr_excluded_count,
    }


def _condense_item_bullet(item: dict[str, Any]) -> str:
    """Tạo câu gạch đầu dòng cô đọng không chép nguyên văn summary và có dẫn article_id."""
    codes = ", ".join(item.get("matched_codes") or []) or "Watchlist"
    ek = item.get("event_kind") or "NEWS"
    implication = (item.get("implication") or "").strip()
    kps = item.get("key_points") or []
    qf = (item.get("quant_facts_str") or "").strip()

    parts = [f"**{codes}** [{ek}]"]
    if qf:
        parts.append(f"Số liệu: {qf}.")
    elif kps:
        parts.append(f"{kps[0].rstrip('.')}.")
    else:
        title = (item.get("title") or "").strip().rstrip(".")
        if title:
            parts.append(f"{title}.")
    if implication:
        parts.append(implication.rstrip(".") + ".")
    body = " ".join(parts).strip()
    return f"- {body} ({item['article_id']})"


def render_deterministic_brief(ctx: dict[str, Any]) -> str:
    """Kết xuất bản tin cuối ngày Markdown hoàn toàn từ dữ liệu đã nạp (0 token).

    Args:
        ctx: Từ điển ngữ cảnh do `pack_brief_context` tạo.

    Returns:
        Chuỗi văn bản Markdown tuân thủ cấu trúc bản tin chuẩn.
    """
    user = ctx["user"]
    day = ctx["date"]
    lines: list[str] = [
        f"# Bản tin cuối ngày — {user} — {day}",
        "",
        "## Điểm nóng theo dõi",
    ]
    hotspots = ctx.get("hotspots") or []
    if not hotspots:
        lines.append(_EMPTY_HOTSPOTS_PLACEHOLDER)
    else:
        for it in hotspots:
            lines.append(_condense_item_bullet(it))

    lines.extend(["", "## Roll-up chủ đề vĩ mô"])
    rollups = ctx.get("macro_rollups") or []
    if not rollups:
        lines.append(_EMPTY_MACRO_PLACEHOLDER)
    else:
        for grp in rollups:
            label = grp.get("name") or grp.get("code") or "Vĩ mô"
            first_it = grp["items"][0]
            note = (first_it.get("implication") or first_it.get("title") or "").strip().rstrip(".")
            aids = ", ".join(grp["article_ids"])
            lines.append(f"- **{label}**: {note}. ({aids})")

    lines.extend(["", "## Cần quan sát"])
    watch = ctx.get("watch_next_24h") or []
    if not watch:
        lines.append(_EMPTY_WATCH_PLACEHOLDER)
    else:
        for it in watch[:5]:
            codes = ", ".join(it.get("matched_codes") or []) or "Watchlist"
            ts_label = it.get("time_sensitivity") or "today"
            note = (it.get("implication") or it.get("title") or "").strip().rstrip(".")
            lines.append(f"- **{codes}** [{ts_label}]: {note}. ({it['article_id']})")

    return "\n".join(lines) + "\n"


def _build_llm_payload(ctx: dict[str, Any]) -> str:
    """Đóng gói JSON gọn gửi mô hình ngôn ngữ tổng hợp bản tin."""
    compact_items = [
        {
            "article_id": it["article_id"],
            "matched_codes": it["matched_codes"],
            "title": it["title"],
            "summary": it["summary"],
            "key_points": it["key_points"],
            "implication": it["implication"],
            "event_kind": it["event_kind"],
            "horizon": it["horizon"],
            "time_sensitivity": it["time_sensitivity"],
            "catalyst_score": it["catalyst_score"],
            "quant_facts": it["quant_facts_str"],
            "ent_sentiment": it["ent_sentiment"],
            "story_n_sources": it["story_n_sources"],
        }
        for it in (ctx.get("items") or [])[:15]
    ]
    payload = {
        "user": ctx["user"],
        "date": ctx["date"],
        "watchlist_codes": ctx["watchlist_codes"],
        "items": compact_items,
        "watch_next_24h_ids": [it["article_id"] for it in (ctx.get("watch_next_24h") or [])],
        "has_macro_rollups": bool(ctx.get("macro_rollups")),
        "signal_context": ctx.get("signal_context") or [],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _strip_md_fence(text: str) -> str:
    """Loại bỏ lớp vỏ markdown code block nếu mô hình trả về kèm rào chắn."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            return "\n".join(lines[1:-1]).strip() + "\n"
    return raw + ("\n" if raw and not raw.endswith("\n") else "")


def _call_agy_brief(system_prompt: str, user_payload: str) -> str:
    """Gọi Antigravity CLI một lượt với hồ sơ cô lập để tổng hợp bản tin."""
    from src.agent.agy_runner import (
        build_sandbox_profile,
        discover_agy_models,
        resolve_agy,
        resolve_agy_model,
    )

    agy_bin = resolve_agy()
    available = discover_agy_models(agy_bin=agy_bin)
    model_id, _meta = resolve_agy_model(available=available)
    with tempfile.TemporaryDirectory(
        prefix="daily_brief_agy_", ignore_cleanup_errors=True
    ) as tmp:
        tmp_dir = Path(tmp)
        profile_dir = tmp_dir / "profile"
        work_dir = tmp_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        build_sandbox_profile(
            profile_dir,
            system_prompt,
            work_dir,
            agent_name="daily-brief-synthesizer",
            description="Tổng hợp bản tin cuối ngày cá nhân hóa theo watchlist",
            instruction_guard="Chỉ trả về tài liệu Markdown hoàn chỉnh, không gọi công cụ.",
        )
        cmd = [
            agy_bin,
            "-p=",
            "--agent",
            "daily-brief-synthesizer",
            "--model",
            model_id,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--print-timeout=120s",
            "--disable-slash-commands",
        ]
        env = os.environ.copy()
        env["USERPROFILE"] = str(profile_dir)
        env["HOME"] = str(profile_dir)
        env["ANTIGRAVITY_APP_DATA_DIR"] = str(profile_dir / ".gemini" / "antigravity-cli")
        env["PYTHONUTF8"] = "1"
        ndjson_input = json.dumps(
            {"event": "user", "message": {"content": user_payload}},
            ensure_ascii=False,
        ) + "\n"
        proc = subprocess.run(
            cmd,
            input=ndjson_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(work_dir),
            env=env,
            timeout=150,
        )
        stderr_text = proc.stderr or ""
        stdout_text = proc.stdout or ""
        if proc.returncode != 0 or "AGY_ERROR" in stderr_text:
            raise RuntimeError(f"agy failed rc={proc.returncode}: {stderr_text[:200]}")
        if "print timeout" in stderr_text.lower():
            raise RuntimeError(f"agy timeout: {stderr_text[:200]}")

        raw_response = ""
        for line in stdout_text.splitlines():
            line_str = line.strip()
            if not line_str.startswith("{"):
                continue
            try:
                ev = json.loads(line_str)
            except json.JSONDecodeError:
                continue
            ev_type = ev.get("type") or ev.get("event")
            if ev_type == "result":
                res_data = ev.get("result") or ev.get("data", {}) or ev
                raw_response = res_data.get("response") or res_data.get("content") or ""
        if not raw_response.strip():
            raise RuntimeError(f"agy empty result: {(stderr_text or stdout_text)[:200]}")
        return _strip_md_fence(raw_response)


def _call_openrouter_brief(system_prompt: str, user_payload: str) -> str:
    """Gọi OpenRouter Chat Completions API với danh sách mô hình dự phòng."""
    from src.agent.openrouter_runner import (
        DEFAULT_BASE_URL,
        DEFAULT_FALLBACK_MODELS,
        DEFAULT_MODEL,
        OPENROUTER_ENV,
    )

    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key and OPENROUTER_ENV.exists():
        for line in OPENROUTER_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                api_key = line.split("=", 1)[1].strip().strip("'\"")
                break
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY unavailable")

    base_url = (os.getenv("ROUTER_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    models = [DEFAULT_MODEL, *DEFAULT_FALLBACK_MODELS]
    last_err = ""
    for model in models:
        try:
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "temperature": 0.1,
                    "max_tokens": 1500,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                },
                timeout=90,
            )
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}"
                continue
            data = resp.json()
            content = (
                ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            )
            if content.strip():
                return _strip_md_fence(content)
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
    raise RuntimeError(f"OpenRouter brief failed: {last_err}")


def synthesize_llm_brief(
    ctx: dict[str, Any],
    *,
    provider: str = "auto",
    llm_fn: Callable[[str, str], str] | None = None,
) -> str:
    """Tổng hợp bản tin cuối ngày bằng LLM hoặc hàm gọi mô hình được tiêm vào để kiểm thử.

    Args:
        ctx: Từ điển ngữ cảnh do `pack_brief_context` tạo.
        provider: Nguồn cung cấp mô hình (`auto`, `agy`, hoặc `openrouter`).
        llm_fn: Hàm tùy chọn nhận `(system_prompt, user_payload)` trả về Markdown.

    Returns:
        Văn bản Markdown do mô hình tạo ra (hoặc bản deterministic nếu không có tin).
    """
    if not ctx.get("items"):
        return render_deterministic_brief(ctx)

    payload = _build_llm_payload(ctx)
    if llm_fn is not None:
        return _strip_md_fence(llm_fn(_SYSTEM_PROMPT, payload))

    if provider == "agy":
        return _call_agy_brief(_SYSTEM_PROMPT, payload)
    if provider == "openrouter":
        return _call_openrouter_brief(_SYSTEM_PROMPT, payload)

    try:
        return _call_agy_brief(_SYSTEM_PROMPT, payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("agy brief fallback to openrouter: {}", exc)
        return _call_openrouter_brief(_SYSTEM_PROMPT, payload)


def check_brief_dod(md_text: str, ctx: dict[str, Any]) -> tuple[bool, list[str]]:
    """Kiểm định chất lượng bản tin cuối ngày theo tiêu chuẩn dod-gatekeeper#brief.

    Args:
        md_text: Văn bản Markdown đầu ra cần kiểm định.
        ctx: Ngữ cảnh gốc do `pack_brief_context` tạo.

    Returns:
        Tuple `(ok, reasons)` với danh sách lý do từ chối nếu không đạt.
    """
    reasons: list[str] = []
    text = (md_text or "").strip()
    if not text:
        return False, ["empty_brief: văn bản bản tin rỗng"]

    for heading in _REQUIRED_HEADINGS:
        if heading not in text:
            reasons.append(f"missing_heading: thiếu tiêu đề bắt buộc '{heading}'")

    valid_ids = set(ctx.get("valid_article_ids") or [])
    has_items = bool(ctx.get("items"))

    bullet_lines: list[str] = []
    empty_section_placeholders = {
        "## Điểm nóng theo dõi": (
            _EMPTY_HOTSPOTS_PLACEHOLDER.rstrip("."),
            not (ctx.get("hotspots") or []),
        ),
        "## Roll-up chủ đề vĩ mô": (
            _EMPTY_MACRO_PLACEHOLDER.rstrip("."),
            not (ctx.get("macro_rollups") or []),
        ),
        "## Cần quan sát": (
            _EMPTY_WATCH_PLACEHOLDER.rstrip("."),
            not (ctx.get("watch_next_24h") or []),
        ),
    }

    cited_any = False
    current_section = ""
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if ln.startswith("## "):
            current_section = ln
            continue
        if not ln.startswith("- "):
            continue
        bullet_lines.append(ln)
        spec = empty_section_placeholders.get(current_section)
        if spec is not None:
            expected_placeholder, section_is_empty = spec
            if section_is_empty and ln.rstrip(".") == expected_placeholder:
                continue
        m_tail = _CITE_TAIL_RE.search(ln)
        line_ids: list[str] = []
        if m_tail:
            for tok in m_tail.group(1).split(","):
                t = tok.strip()
                if t:
                    line_ids.append(t)
        if not line_ids:
            reasons.append(f"missing_citation: dòng luận điểm thiếu (article_id): {ln[:80]}")
            continue
        cited_any = True
        for aid in line_ids:
            if aid not in valid_ids:
                reasons.append(f"hallucinated_article_id: '{aid}' không có trong dữ liệu ngày")

    if has_items and not bullet_lines:
        reasons.append("missing_bullets: không có dòng luận điểm nào dù có dữ liệu trong ngày")

    if has_items and not cited_any:
        reasons.append("no_valid_citations: bản tin có dữ liệu nhưng không trích dẫn article_id nào")

    allowed_tickers = {c.upper() for c in (ctx.get("watchlist_codes") or [])}
    ctx_corpus = "\n".join(
        [
            *(it.get("title") or "" for it in (ctx.get("items") or [])),
            *(it.get("summary") or "" for it in (ctx.get("items") or [])),
            *(it.get("implication") or "" for it in (ctx.get("items") or [])),
            *(it.get("quant_facts_str") or "" for it in (ctx.get("items") or [])),
            *(it.get("event_kind") or "" for it in (ctx.get("items") or [])),
            *(valid_ids),
        ]
    )
    ctx_upper_tokens = set(_TICKER_TOKEN_RE.findall(ctx_corpus))
    known_other_tickers = {t.upper() for t in (ctx.get("other_tickers") or [])}
    full_ticker_catalog = len(known_other_tickers) >= 50

    for ln in text.splitlines():
        if ln.strip().startswith("#"):
            continue
        clean_ln = _CITE_TAIL_RE.sub("", ln)
        for tok in _TICKER_TOKEN_RE.findall(clean_ln):
            if tok in allowed_tickers or tok in _COMMON_UPPER_ALLOW or tok in ctx_upper_tokens:
                continue
            if tok in known_other_tickers or (not full_ticker_catalog and tok.isalpha()):
                reasons.append(f"out_of_watchlist_ticker: mã '{tok}' nằm ngoài watchlist người dùng")

    allowed_nums = set(ctx.get("allowed_numbers") or [])
    prose_lines = []
    for ln in text.splitlines():
        if ln.strip().startswith("#"):
            continue
        prose_lines.append(_CITE_PARENS_RE.sub("", ln))
    prose_nums = _extract_sig_numbers("\n".join(prose_lines), include_scaled=False)
    date_digits = re.sub(r"\D", "", str(ctx.get("date") or ""))
    for num in sorted(prose_nums):
        if num == date_digits:
            continue
        if num not in allowed_nums:
            reasons.append(f"ungrounded_number: số liệu '{num}' không xuất hiện trong dữ liệu Gold")

    norm_summaries = [
        _norm(it.get("summary") or "")
        for it in (ctx.get("items") or [])
        if len((it.get("summary") or "").split()) >= 8
    ]
    for ln in bullet_lines:
        norm_ln = _norm(ln)
        for ns in norm_summaries:
            if ns and ns in norm_ln:
                reasons.append("verbatim_summary_copy: luận điểm sao chép nguyên văn summary Gold")
                break

    return (not reasons), reasons


def generate_briefs(
    store: ArticleStore,
    registry,
    *,
    target_date: str | None = "today",
    users: set[str] | list[str] | None = None,
    mode: str = "auto",
    provider: str = "auto",
    output_root: str | Path | None = None,
    include_mentions: bool = False,
    llm_fn: Callable[[str, str], str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Sinh và xuất tệp bản tin cuối ngày cho danh sách người dùng đang hoạt động.

    Args:
        store: Kho dữ liệu SQLite ArticleStore.
        registry: Sổ đăng ký thực thể EntityRegistry.
        target_date: Ngày đích cần tổng hợp ('today' hoặc 'YYYY-MM-DD').
        users: Tập tên người dùng cần chạy; None sẽ lấy từ `enabled_users()`.
        mode: Chế độ sinh bản tin ('auto', 'llm', hoặc 'deterministic').
        provider: Nhà cung cấp LLM ('auto', 'agy', hoặc 'openrouter').
        output_root: Thư mục gốc xuất tệp giao hàng (mặc định qua `resolve_output_root`).
        include_mentions: Bao gồm thực thể vai trò mentioned/CODE_ONLY nếu True.
        llm_fn: Hàm LLM giả lập phục vụ kiểm thử.

    Returns:
        Từ điển ánh xạ tên người dùng sang siêu dữ liệu tệp kết quả và trạng thái DoD.
    """
    day = _resolve_date_str(target_date)
    out_root = resolve_output_root(output_root)
    active = sorted(validate_active_users(users, reg=registry))
    results: dict[str, dict[str, Any]] = {}

    conn = store._connect_ro()
    try:
        for user in active:
            ctx = pack_brief_context(
                conn,
                registry,
                user,
                day,
                include_mentions=include_mentions,
            )
            used_mode = mode
            md_text = ""
            dod_ok = False
            dod_reasons: list[str] = []

            if mode == "deterministic" or not ctx.get("items"):
                used_mode = "deterministic"
                md_text = render_deterministic_brief(ctx)
                dod_ok, dod_reasons = check_brief_dod(md_text, ctx)
            elif mode == "llm":
                md_text = synthesize_llm_brief(ctx, provider=provider, llm_fn=llm_fn)
                dod_ok, dod_reasons = check_brief_dod(md_text, ctx)
            else:
                try:
                    candidate = synthesize_llm_brief(ctx, provider=provider, llm_fn=llm_fn)
                    ok, reasons = check_brief_dod(candidate, ctx)
                    if ok:
                        used_mode = "llm"
                        md_text = candidate
                        dod_ok, dod_reasons = ok, reasons
                    else:
                        logger.warning("LLM brief failed DoD for {}: {}; fallback deterministic", user, reasons)
                        used_mode = "deterministic"
                        md_text = render_deterministic_brief(ctx)
                        dod_ok, dod_reasons = check_brief_dod(md_text, ctx)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("LLM brief error for {}: {}; fallback deterministic", user, exc)
                    used_mode = "deterministic"
                    md_text = render_deterministic_brief(ctx)
                    dod_ok, dod_reasons = check_brief_dod(md_text, ctx)

            if not dod_ok:
                raise ValueError(f"Brief DoD failed for {user}: {dod_reasons}")

            target_path = out_root / _safe_name(user) / f"brief-{day}.md"
            actual_path, was_locked = safe_atomic_write(
                target_path,
                md_text,
                encoding="utf-8",
                fallback_on_lock=True,
            )
            results[user] = {
                "path": str(actual_path),
                "locked": was_locked,
                "mode": used_mode,
                "items": len(ctx["items"]),
                "pr_excluded": ctx["pr_excluded_count"],
                "dod_pass": dod_ok,
            }
    finally:
        conn.close()
    return results


def default_store_and_registry() -> tuple[ArticleStore, Any]:
    """Khởi tạo ArticleStore và EntityRegistry từ cấu hình môi trường hiện hành."""
    settings = load_settings()
    db_path = settings.get("database", {}).get("path") or str(resolve_db_path())
    return ArticleStore(db_path=db_path), load_registry()
