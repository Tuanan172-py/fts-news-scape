"""Route urgent and official corporate-disclosure stories to per-user read-only Telegram watchlists."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.agent.entities import _fold, load_registry
from src.analytics.signals import trade_date_of
from src.core.models import VN_TZ
from src.core.user_manifest import load_user_manifest
from src.ops import notify
from src.ops.store import OpsStore, iso, parse_iso
from src.research_db import master as master_mod

WATERMARK_KEY = "watchlist_alerts:synced_at"
_LEGAL_DISCLOSURE_RE = re.compile(r"^\s*[A-Z0-9]{3}\s*:\s+\S")
_CORRECTION_RE = re.compile(
    r"(?:\bđính\s+chính\b|\bsửa\s+đổi\s+bổ\s+sung\b|\bthay\s+thế\s+thông\s+báo\b|\bhủy\s+bỏ\s+thông\s+báo\b)",
    re.IGNORECASE,
)

LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_watchlist_alert_ledger (
  user_id TEXT NOT NULL,
  story_id TEXT NOT NULL,
  is_correction INTEGER NOT NULL DEFAULT 0,
  session_date TEXT NOT NULL,
  sent_at TEXT NOT NULL,
  PRIMARY KEY (user_id, story_id, is_correction)
);
CREATE INDEX IF NOT EXISTS idx_watchlist_ledger_session
  ON ops_watchlist_alert_ledger(user_id, session_date);
"""


def parse_subscriber_chat_map(raw: str | None) -> dict[str, str]:
    """Parse `NEWS_SCAPE_SUB_TG_CHAT_MAP` from JSON or `User:chat_id,User2:chat_id` syntax.

    Args:
        raw: Raw configuration string from secrets or environment variables.

    Returns:
        Mapping from user account name to Telegram chat identifier string.
    """
    text = (raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v).strip() for k, v in obj.items() if str(k).strip() and str(v).strip()}
        except ValueError:
            return {}
    out: dict[str, str] = {}
    for item in text.split(","):
        part = item.strip()
        if ":" not in part:
            continue
        user, chat = part.split(":", 1)
        if user.strip() and chat.strip():
            out[user.strip()] = chat.strip()
    return out


def _ensure_ledger(store: OpsStore) -> None:
    """Ensure `ops_watchlist_alert_ledger` exists in `ops.db`.

    Args:
        store: Operations store instance.
    """
    with store.conn() as c:
        c.executescript(LEDGER_SCHEMA)


def _broad_noise_ok(reg: Any, matched_eids: set[str], title: str) -> bool:
    """Verify that broad macro or asset-class matches appear in the article title.

    Args:
        reg: Loaded `EntityRegistry`.
        matched_eids: Matched primary entity identifiers for one subscriber.
        title: Raw article title.

    Returns:
        True when at least one specific entity matched or a broad entity alias appears in `title`.
    """
    broad_types = {"MACRO_GEO", "MACRO_THEME", "ASSET_CLASS"}
    matched_types = {
        (reg.get(eid) or {}).get("type") for eid in matched_eids if reg.get(eid)
    }
    if any(t not in broad_types for t in matched_types):
        return True
    folded_title = _fold(title or "")
    for eid in matched_eids:
        ent = reg.get(eid)
        if ent:
            for alias in ent.get("aliases") or ():
                if len(alias) >= 2 and _fold(alias) in folded_title:
                    return True
    return False


def _is_pr_branding(categories: str | None) -> bool:
    """Report whether an article carries the `PR_BRANDING` event-kind marker.

    Args:
        categories: Raw `categories` string stored on the article row.

    Returns:
        True when `PR_BRANDING` is present.
    """
    return "PR_BRANDING" in (categories or "").upper()


def dispatch_watchlist_alerts(
    store: OpsStore,
    *,
    cfg: dict[str, Any] | None = None,
    secrets: dict[str, str] | None = None,
    master_db: Path | None = None,
    reg: Any = None,
    tg_client: Any = None,
    subscriptions_dir: Path | None = None,
    now: datetime | None = None,
    max_age_hours: float = 12.0,
) -> dict[str, Any]:
    """Route newly synced urgent or official disclosure stories to subscribed users via a read-only bot.

    Operates with zero LLM tokens and strict isolation from the operator control bot: uses only
    `NEWS_SCAPE_SUB_TG_TOKEN` and `NEWS_SCAPE_SUB_TG_CHAT_MAP`, enforces Core-Consensus primary
    non-`CODE_ONLY` entity matching, drops `PR_BRANDING`, caps alerts per user per trading session,
    and re-alerts when an official correction arrives on a previously sent story.

    Args:
        store: Operations store holding watermarks and `ops_watchlist_alert_ledger`.
        cfg: The `watchlist_alerts` configuration block.
        secrets: Loaded secrets dictionary.
        master_db: Optional override path to `news_research_master.db`.
        reg: Optional preloaded `EntityRegistry` (used in tests).
        tg_client: Optional prebuilt Telegram sender (used in tests).
        subscriptions_dir: Optional directory containing `manifest.yaml`.
        now: Reference Vietnam timestamp.
        max_age_hours: Maximum capture age eligible for push notifications.

    Returns:
        Summary dictionary with `sent`, `users_notified`, `stories_considered`, and `watermark`.
    """
    acfg = cfg or {}
    if not acfg.get("enabled", True):
        return {"status": "disabled", "sent": 0, "users_notified": 0, "stories_considered": 0}

    sec = secrets or {}
    chat_map = parse_subscriber_chat_map(sec.get("NEWS_SCAPE_SUB_TG_CHAT_MAP"))
    sub_token = (sec.get("NEWS_SCAPE_SUB_TG_TOKEN") or "").strip()
    if tg_client is None:
        if not sub_token or not chat_map:
            return {"status": "unconfigured", "sent": 0, "users_notified": 0, "stories_considered": 0}
        tg_client = notify.TelegramClient(sub_token)
    elif not chat_map:
        return {"status": "unconfigured", "sent": 0, "users_notified": 0, "stories_considered": 0}

    manifest = load_user_manifest(subscriptions_dir)
    if not manifest.get("enabled", True):
        return {"status": "manifest_disabled", "sent": 0, "users_notified": 0, "stories_considered": 0}
    default_on = bool(manifest.get("default", True))
    user_switches = manifest.get("users") or {}
    active_users = {
        u for u in chat_map if bool(user_switches.get(u, default_on))
    }
    if not active_users:
        return {"status": "no_active_users", "sent": 0, "users_notified": 0, "stories_considered": 0}

    _ensure_ledger(store)
    ref_now = now or datetime.now(VN_TZ)
    fresh_from = (ref_now - timedelta(hours=max_age_hours)).isoformat(timespec="seconds")
    since_iso = store.get_state(WATERMARK_KEY) or ""
    max_per_session = max(1, int(acfg.get("max_per_session", 5)))
    allow_correction = bool(acfg.get("re_alert_on_correction", True))

    registry = reg if reg is not None else load_registry()
    conn = master_mod.open_master(master_db)
    try:
        rows = conn.execute(
            "SELECT a.article_id, a.title, a.url, a.source_domain, "
            "COALESCE(a.published_at, a.fetched_at) AS pub_ts, a.summary, a.implication, "
            "a.sentiment, a.time_sensitivity, a.categories, a.synced_at, "
            "COALESCE(s.story_id, a.article_id) AS sid, COALESCE(s.story_role, 'canonical') AS srole, "
            "COALESCE(s.n_sources, 1) AS n_src "
            "FROM articles a LEFT JOIN article_story s ON s.article_id = a.article_id "
            "WHERE a.synced_at > ? AND a.fetched_at >= ? "
            "AND a.time_sensitivity IN ('urgent', 'today') "
            "ORDER BY COALESCE(a.published_at, a.fetched_at), a.article_id",
            (since_iso, fresh_from),
        ).fetchall()
        if not rows:
            return {"status": "idle", "sent": 0, "users_notified": 0, "stories_considered": 0,
                    "watermark": since_iso}

        new_watermark = max(str(r[10] or "") for r in rows)
        aids = [r[0] for r in rows]
        ents_by_aid: dict[str, set[str]] = defaultdict(set)
        for i in range(0, len(aids), 400):
            chunk = aids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for aid, eid in conn.execute(
                f"SELECT article_id, entity_id FROM article_entities "
                f"WHERE article_id IN ({marks}) AND in_list = 1 "
                f"AND COALESCE(role, 'primary') = 'primary' "
                f"AND COALESCE(provenance, 'BOTH') <> 'CODE_ONLY'",
                chunk,
            ):
                if eid:
                    ents_by_aid[aid].add(eid)
    finally:
        conn.close()

    by_story: dict[str, list[tuple]] = defaultdict(list)
    for r in rows:
        if _is_pr_branding(r[9]):
            continue
        ts_label = r[8] or ""
        title = r[1] or ""
        is_official_or_corr = bool(_LEGAL_DISCLOSURE_RE.match(title) or _CORRECTION_RE.search(title))
        if ts_label == "urgent" or is_official_or_corr:
            by_story[r[11]].append(r)

    sent_total = 0
    send_failures = 0
    notified_users: set[str] = set()
    stamp = iso(ref_now)

    for sid, members in by_story.items():
        non_copy = [m for m in members if m[12] != "copy"] or members
        rep = max(non_copy, key=lambda m: (len(m[5] or "") + len(m[6] or ""), m[4] or ""))
        aid, title, url, domain, pub_ts, summary, implication, _sent, ts_label, _cat, _sync, _, _, n_src = rep
        is_corr = 1 if any(_CORRECTION_RE.search(m[1] or "") for m in members) else 0
        if is_corr and not allow_correction:
            is_corr = 0

        # Core-Consensus primary entities across non-copy members of the story.
        ent_counts: dict[str, int] = {}
        for m in non_copy:
            for eid in ents_by_aid.get(m[0], set()):
                ent_counts[eid] = ent_counts.get(eid, 0) + 1
        thresh = max(1, (len(non_copy) + 1) // 2)
        story_eids = {eid for eid, cnt in ent_counts.items() if cnt >= thresh} or ents_by_aid.get(aid, set())
        if not story_eids:
            continue

        dt_pub = parse_iso(pub_ts) or ref_now
        sess_day = trade_date_of(dt_pub).isoformat()

        for user in sorted(active_users):
            user_watch = registry.resolve_subscription(user)
            matched = story_eids & user_watch
            if not matched or not _broad_noise_ok(registry, matched, title):
                continue

            with store.conn() as c:
                already = c.execute(
                    "SELECT 1 FROM ops_watchlist_alert_ledger "
                    "WHERE user_id = ? AND story_id = ? AND is_correction = ?",
                    (user, sid, is_corr),
                ).fetchone()
                if already:
                    continue
                if not is_corr:
                    prior_any = c.execute(
                        "SELECT 1 FROM ops_watchlist_alert_ledger WHERE user_id = ? AND story_id = ?",
                        (user, sid),
                    ).fetchone()
                    if prior_any:
                        continue
                used_in_session = int(
                    c.execute(
                        "SELECT COUNT(*) FROM ops_watchlist_alert_ledger "
                        "WHERE user_id = ? AND session_date = ?",
                        (user, sess_day),
                    ).fetchone()[0]
                    or 0
                )
                if used_in_session >= max_per_session and not is_corr:
                    continue

            codes = sorted({
                (registry.get(e) or {}).get("code") or e.split(":")[-1] for e in matched
            })
            head_tag = "[ĐÍNH CHÍNH WATCHLIST]" if is_corr else (
                "[TIN KHẨN WATCHLIST]" if ts_label == "urgent" else "[CBTT WATCHLIST]"
            )
            hhmm = (pub_ts or "")[11:16] or (pub_ts or "")[:10]
            indep_n = max(len({m[3] for m in non_copy if m[3]}), int(n_src or 1))
            src_note = f"{domain}, {indep_n} nguồn" if indep_n > 1 else str(domain or "")
            msg = (
                f"{head_tag} {', '.join(codes[:4])}\n"
                f"{hhmm} · {title} ({src_note})\n"
                f"Tóm tắt: {(summary or '')[:220]}\n"
                f"Hàm ý: {(implication or '')[:200]}\n"
                f"{url or ''}"
            ).strip()
            try:
                tg_client.send(chat_map[user], msg)
            except Exception as exc:  # noqa: BLE001 — subscriber send error must not block others
                send_failures += 1
                store.emit(
                    "watchlist.alert_failed",
                    f"{user}/{sid}: {exc}"[:300],
                    level="warn",
                )
                continue

            with store.conn() as c:
                c.execute(
                    "INSERT OR IGNORE INTO ops_watchlist_alert_ledger "
                    "(user_id, story_id, is_correction, session_date, sent_at) VALUES (?, ?, ?, ?, ?)",
                    (user, sid, is_corr, sess_day, stamp),
                )
            sent_total += 1
            notified_users.add(user)

    effective_watermark = since_iso
    if send_failures == 0:
        store.set_state(WATERMARK_KEY, new_watermark)
        effective_watermark = new_watermark
    return {
        "status": "ok" if send_failures == 0 else "partial_error",
        "sent": sent_total,
        "send_failures": send_failures,
        "users_notified": len(notified_users),
        "stories_considered": len(by_story),
        "watermark": effective_watermark,
    }
