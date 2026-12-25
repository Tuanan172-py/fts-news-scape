"""Export per-user news watchlist reports."""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from src.agent.article_contract import analyzed_l1_sql
from src.agent.entities import _fold
from src.core.models import VN_TZ
from src.core.staging import safe_atomic_write
from src.export import checkpoint as ckpt
from src.export.radar_sheet import radar_rows
from src.export.xlsx_delivery import write_delivery_xlsx
from src.users.compile import DEFAULT_OUTPUT_ROOT

# Only articles analyzed by the model enter the delivery; code-first rows are excluded (ADR 0010 D4).
_GATED_SQL = f"""
SELECT a.url_title_hash AS article_id, a.title, a.url, a.source_domain,
       a.published_at, a.fetched_at,
       a.content_text, a.symbols, a.categories,
       l1.output_json AS l1_json, l1.l1_source AS l1_source,
       ag.output_json AS agent_json
FROM articles a
JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND {analyzed_l1_sql("l1")}
LEFT JOIN (
    SELECT o.article_id, o.output_json
    FROM agent_outputs o
    JOIN (SELECT article_id, MAX(id) AS id FROM agent_outputs
          WHERE dod_pass = 1 GROUP BY article_id) latest
      ON latest.id = o.id
) ag ON ag.article_id = a.url_title_hash
"""

FINAL_COLUMNS = [
    "date", "matched_entities", "title", "summary", "key_points",
    "implication", "time_sensitivity",
    "sentiment", "gold_status", "url", "source_domain",
    "article_id", "agent_provider", "model_used",
    # Three columns that expose the recognition source, appended at the END so the meaning
    # and order of existing columns do not change and current consumers keep working.
    # `intent_llm` holds entities the model recognized, `intent_code` holds entities the
    # deterministic code layer matched, `intent_source` is the reconciliation label.
    # The value of this group is the LLM_ONLY label: what the model sees and the hard
    # dictionary does not, such as sub-brands, industries inferred from context and macro themes.
    "intent_llm", "intent_code", "intent_source",
]

MASTER_COLUMNS = FINAL_COLUMNS + ["l1_source", "noise_signals"]

# Reading priority: urgent news first; unknown or empty values last.
_TIME_RANK = {"urgent": 0, "today": 1, "this_week": 2, "this_month": 3, "archive": 4}
L1_COLUMNS = ["article_id", "date", "title", "entities", "categories", "agent_provider", "model_used"]
AGENT_COLUMNS = ["article_id", "date", "summary", "implication",
                 "sentiment", "time_sensitivity",
                 "agent_provider", "model_used"]

_SAFE = re.compile(r"[^0-9A-Za-z._-]")


def _safe_name(name: str) -> str:
    """Convert a user name into a file-system-safe directory name.

    Args:
        name: User name.

    Returns:
        Name with unsafe characters replaced by underscores, or `_unknown_user` when empty.
    """
    return _SAFE.sub("_", str(name)) or "_unknown_user"


def _loads(s):
    """Parse a JSON string leniently.

    Args:
        s: JSON string, or None.

    Returns:
        Parsed object, or an empty dict if the string is empty or invalid.
    """
    try:
        return json.loads(s) if s else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _parse_row_dt(r: dict) -> datetime | None:
    """Parse the publication time of a row into Vietnam time.

    Args:
        r: Row dict with `published_at` or `fetched_at`.

    Returns:
        Timezone-aware datetime, or None if the time is missing or invalid.
    """
    raw = (r.get("published_at") or r.get("fetched_at") or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=VN_TZ)
        return dt.astimezone(VN_TZ)
    except Exception:
        return None


def _row_datetime_str(r: dict) -> str:
    """Format the publication time of a row as 'YYYY-MM-DD HH:MM'.

    Args:
        r: Row dict with `published_at` or `fetched_at`.

    Returns:
        Formatted time, or a truncated raw value or `unknown-date` when unparseable.
    """
    dt = _parse_row_dt(r)
    if dt is not None:
        return dt.strftime("%Y-%m-%d %H:%M")
    return (r.get("published_at") or r.get("fetched_at") or "")[:16] or "unknown-date"


def _row_date(r: dict) -> str:
    """Format the publication date of a row as 'YYYY-MM-DD'.

    Args:
        r: Row dict with `published_at` or `fetched_at`.

    Returns:
        Formatted date, or a truncated raw value or `unknown-date` when unparseable.
    """
    dt = _parse_row_dt(r)
    if dt is not None:
        return dt.strftime("%Y-%m-%d")
    return (r.get("published_at") or r.get("fetched_at") or "")[:10] or "unknown-date"


def _atomic_write_csv(path: Path, columns: list[str], rows: list[dict], *, force: bool = False) -> tuple[Path, bool]:
    """Write data to a CSV file through a safe atomic write.

    Args:
        path: Target file path.
        columns: Column headers.
        rows: Row dicts.
        force: Overwrite even when the content is unchanged.

    Returns:
        Tuple of the path actually saved and the flag that a lock forced a fallback copy.
    """
    def _write(f):
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)

    if not force and path.exists():
        import io
        buf = io.StringIO()
        _write(buf)
        new_bytes = buf.getvalue().encode("utf-8-sig")
        try:
            if path.stat().st_size == len(new_bytes):
                with open(path, "rb") as ef:
                    if ef.read() == new_bytes:
                        return path, False
        except Exception:
            pass

    return safe_atomic_write(path, _write, encoding="utf-8-sig", fallback_on_lock=True)


class UserOutputWriter:
    """Write per-user news report files.

    Attributes:
        store: SQLite data store.
        reg: EntityRegistry.
        output_root: Root directory that stores the published report files.
        enabled: User accounts enabled to receive news; None enables every user.
    """

    def __init__(self, store, registry, *, output_root: str | Path = DEFAULT_OUTPUT_ROOT,
                 enabled: set[str] | None = None):
        """Initialize the UserOutputWriter.

        Args:
            store: SQLite data store.
            registry: EntityRegistry.
            output_root: Root directory of the export.
            enabled: Optional set of user accounts that are switched on.
        """
        self.store = store
        self.reg = registry
        self.output_root = Path(output_root)
        self.enabled = set(enabled) if enabled is not None else None  # None = every user

    # -- query gated ----------------------------------------------------------
    def gated_rows(self, *, date: str | None = None, days: int | None = None) -> list[dict]:
        """Query the articles that passed the L1 gate from the database.

        Args:
            date: Filter by a date ('YYYY-MM-DD'), 'today' or 'all'.
            days: Number of most recent days from now.

        Returns:
            Article data dicts with the L1 and agent results.
        """
        where_clauses = []
        params = []
        if date and date != "all":
            d = f"{datetime.now(VN_TZ):%Y-%m-%d}" if date == "today" else date
            where_clauses.append("substr(COALESCE(NULLIF(a.published_at, ''), a.fetched_at), 1, 10) = ?")
            params.append(d)
        elif days:
            cutoff = f"{datetime.now(VN_TZ) - timedelta(days=days):%Y-%m-%d}"
            where_clauses.append("substr(COALESCE(NULLIF(a.published_at, ''), a.fetched_at), 1, 10) >= ?")
            params.append(cutoff)

        sql = _GATED_SQL
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)

        conn = self.store._connect_ro()
        try:
            rows = [dict(r) for r in conn.execute(sql, params)]
            has_cm = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cluster_members'"
            ).fetchone() is not None
            if has_cm and rows:
                aids = [r["article_id"] for r in rows]
                cm_map: dict[str, tuple[str, str, str]] = {}
                for i in range(0, len(aids), 500):
                    chunk = aids[i:i + 500]
                    marks = ",".join("?" * len(chunk))
                    for aid, cid, role, ev in conn.execute(
                        f"SELECT article_id, cluster_id, role, COALESCE(evidence, '{{}}') "
                        f"FROM cluster_members WHERE article_id IN ({marks})",
                        chunk,
                    ):
                        cm_map[aid] = (cid or "", role or "canonical", ev or "{}")
                for r in rows:
                    cid, role, ev = cm_map.get(r["article_id"], ("", "canonical", "{}"))
                    r["cluster_id"] = cid
                    r["cluster_role"] = role
                    r["cluster_evidence"] = ev
        finally:
            conn.close()
        return rows

    # -- flatten --------------------------------------------------------------
    def _entity_ids(self, l1_json: str) -> set[str]:
        """Extract the primary in-catalog entity ids from an L1 result.

        Filters out `role == 'mentioned'` and `provenance == 'CODE_ONLY'` records
        introduced in schema v1.1 so user workbooks remain focused on primary
        subjects, while keeping legacy v1.0 records (without `role`) intact.

        Args:
            l1_json: JSON string of the L1 recognition result.

        Returns:
            Set of primary entity ids marked `in_list`.
        """
        d = _loads(l1_json)
        return {
            e.get("entity_id")
            for e in (d.get("entities") or [])
            if e.get("in_list")
            and e.get("entity_id")
            and (e.get("role") or "primary") == "primary"
            and (e.get("provenance") or "BOTH") != "CODE_ONLY"
        }

    def _codes(self, entity_ids) -> str:
        """Convert entity ids into a deduplicated string of codes.

        Args:
            entity_ids: Entity ids to convert.

        Returns:
            Codes joined by semicolons; the entity id is used when no code exists.
        """
        out = []
        for eid in sorted(entity_ids):
            e = self.reg.get(eid)
            out.append(e["code"] if e and e.get("code") else eid)
        return "; ".join(dict.fromkeys(out))

    def _intent_columns(self, l1_json: str) -> dict[str, str]:
        """Split the entities of an article into columns by recognition source.

        The reconciliation labels are written into the metadata by `article_expand.py`
        when records are expanded, so this method only presents them and computes nothing
        new. An article processed through the legacy path has no labels and the three
        columns stay empty instead of being guessed.

        Args:
            l1_json: JSON string of the entity recognition result of the article.

        Returns:
            Dict with the three columns `intent_llm`, `intent_code` and `intent_source`.
        """
        d = _loads(l1_json)
        labels = ((d.get("processing_metadata") or {}).get("intent_source") or {})
        if not isinstance(labels, dict) or not labels:
            return {"intent_llm": "", "intent_code": "", "intent_source": ""}

        llm, code = [], []
        for eid, label in sorted(labels.items()):
            ent = self.reg.get(eid)
            shown = (ent.get("code") if ent and ent.get("code") else eid)
            etype = (ent.get("type") if ent else "") or ""
            tag = f"{shown} [{etype}]" if etype else shown
            if label in ("BOTH", "LLM_ONLY"):
                llm.append(tag)
            if label in ("BOTH", "CODE_ONLY"):
                code.append(tag)

        counts = {}
        for label in labels.values():
            counts[label] = counts.get(label, 0) + 1
        source = "; ".join(f"{k}:{v}" for k, v in sorted(counts.items()))

        return {
            "intent_llm": "; ".join(dict.fromkeys(llm)),
            "intent_code": "; ".join(dict.fromkeys(code)),
            "intent_source": source,
        }

    def _final_row(self, r: dict, matched: set[str]) -> dict:
        """Flatten a gated row into a delivery row.

        Args:
            r: Row from `gated_rows`.
            matched: Entity ids of the article that the user watches.

        Returns:
            Delivery row dict keyed by FINAL_COLUMNS.
        """
        ag = _loads(r.get("agent_json"))
        summ = ag.get("summary") or {}
        impl = ag.get("implication") or {}
        sent = ag.get("sentiment") or {}
        meta = ag.get("processing_metadata") or {}

        # Support both the v2-lean schema (flat strings) and v1 (nested objects).
        summary_val = summ if isinstance(summ, str) else (summ.get("abstractive") or "")
        raw_key_points = ag.get("key_points") or (summ.get("key_points") if isinstance(summ, dict) else []) or []
        key_points_formatted = "\n".join(f"- {p}" for p in raw_key_points if p) if raw_key_points else ""
        implication_val = impl if isinstance(impl, str) else (impl.get("text") or "")
        time_sens_val = ag.get("time_sensitivity") or ""
        sentiment_val = ag.get("sentiment") if isinstance(ag.get("sentiment"), str) else (sent.get("polarity") or sent.get("overall") or "")

        return {
            "date": _row_datetime_str(r),
            "matched_entities": self._codes(matched),
            "title": r.get("title") or "",
            "summary": summary_val,
            "key_points": key_points_formatted,
            "implication": implication_val,
            "time_sensitivity": time_sens_val,
            "sentiment": sentiment_val,
            "gold_status": "GOLD" if r.get("agent_json") else "L1_ONLY",
            "url": r.get("url") or "",
            "source_domain": r.get("source_domain") or "",
            "article_id": r["article_id"],
            "agent_provider": meta.get("agent_provider") or ag.get("agent_provider") or "",
            "model_used": meta.get("model_used") or ag.get("model_used") or "",
            **self._intent_columns(r.get("l1_json")),
        }

    def _build_event_and_flat_rows(self, user_entries: list[dict]) -> tuple[list[dict], list[dict]]:
        """Build the leading event-summary rows and visually grouped flat rows for one user day.

        Suppresses verbatim `copy` rows on `Watchlist News` when another member of the same
        cluster is present on the same day, orders adjacent `P2` / cluster rows together by their
        newest timestamp, and selects the richest summary alongside the latest arrival update on
        `Sự kiện Watchlist`.

        Args:
            user_entries: Deduplicated per-article dicts holding `raw`, `final`, `matched`, and `ts`.

        Returns:
            Pair of `(flat_rows_for_watchlist_news, event_rows_for_leading_sheet)`.
        """
        by_aid = {e["aid"]: e for e in user_entries}
        clusters: dict[str, list[dict]] = {}
        for e in user_entries:
            cid = str(e["raw"].get("cluster_id") or "") or f"solo:{e['aid']}"
            clusters.setdefault(cid, []).append(e)

        # Resolve visual-group anchor to keep unmerged legal/press pairs adjacent on the flat sheet.
        group_of_cid: dict[str, str] = {}
        for cid, members in clusters.items():
            anchor_cid = cid
            for m in members:
                ev = _loads(m["raw"].get("cluster_evidence"))
                anc_aid = str(ev.get("visual_anchor") or "")
                if anc_aid and anc_aid in by_aid:
                    cand_cid = str(by_aid[anc_aid]["raw"].get("cluster_id") or "") or f"solo:{anc_aid}"
                    anchor_cid = cand_cid
                    break
            group_of_cid[cid] = anchor_cid

        group_max_ts: dict[str, float] = {}
        for cid, members in clusters.items():
            gkey = group_of_cid[cid]
            top_ts = max((m["ts"] for m in members), default=0.0)
            if top_ts > group_max_ts.get(gkey, -1.0):
                group_max_ts[gkey] = top_ts

        # Suppress verbatim `copy` rows on the flat sheet only when a non-copy sibling is in the day bucket.
        flat_candidates: list[tuple[tuple, dict]] = []
        for cid, members in clusters.items():
            has_non_copy = any(m["raw"].get("cluster_role") != "copy" for m in members)
            copy_outlets = sorted({
                str(m["final"].get("source_domain") or "")
                for m in members
                if m["raw"].get("cluster_role") == "copy" and m["final"].get("source_domain")
            })
            gkey = group_of_cid[cid]
            g_ts = group_max_ts.get(gkey, 0.0)
            c_ts = max((m["ts"] for m in members), default=0.0)
            for m in members:
                is_copy = m["raw"].get("cluster_role") == "copy"
                if is_copy and has_non_copy:
                    continue
                frow = dict(m["final"])
                if not is_copy and copy_outlets and frow.get("source_domain"):
                    extra_n = len([s for s in copy_outlets if s != frow["source_domain"]])
                    if extra_n > 0:
                        frow["source_domain"] = f"{frow['source_domain']} (+{extra_n} đăng lại)"
                skey = (
                    -g_ts,
                    -c_ts,
                    frow.get("matched_entities") or "",
                    0 if m["raw"].get("cluster_role") == "canonical" else 1,
                    -m["ts"],
                    frow.get("title") or "",
                )
                flat_candidates.append((skey, frow))
        flat_candidates.sort(key=lambda item: item[0])
        flat_rows = [item[1] for item in flat_candidates]

        event_items: list[tuple[tuple, dict]] = []
        for cid, members in clusters.items():
            ordered_time = sorted(members, key=lambda m: (m["ts"], m["aid"]))
            first_m = ordered_time[0]
            last_m = ordered_time[-1]

            # Richest representative: prefer full Gold analysis and richest summary + key points.
            def _richness(m: dict) -> tuple:
                f = m["final"]
                is_non_copy = 1 if m["raw"].get("cluster_role") != "copy" else 0
                is_gold = 1 if f.get("gold_status") == "GOLD" else 0
                text_len = len(f.get("summary") or "") + len(f.get("key_points") or "")
                return (is_non_copy, is_gold, text_len, -m["ts"])

            rep = max(members, key=_richness)
            rep_f = rep["final"]

            core_members = [
                m for m in members
                if not _loads(m["raw"].get("cluster_evidence")).get("is_roundup")
                and m["raw"].get("cluster_role") != "copy"
            ] or members
            ent_counts: dict[str, int] = {}
            for cm in core_members:
                for eid in cm["matched"]:
                    ent_counts[eid] = ent_counts.get(eid, 0) + 1
            threshold = max(1, (len(core_members) + 1) // 2)
            consensus_eids = {eid for eid, cnt in ent_counts.items() if cnt >= threshold} or rep["matched"]

            indep_sources = sorted({
                str(m["final"].get("source_domain") or "")
                for m in members
                if m["raw"].get("cluster_role") != "copy" and m["final"].get("source_domain")
            })
            all_sources = sorted({
                str(m["final"].get("source_domain") or "")
                for m in members
                if m["final"].get("source_domain")
            })
            n_indep = max(len(indep_sources), 1 if all_sources else 0)

            latest_update = ""
            non_copy_chron = [m for m in ordered_time if m["raw"].get("cluster_role") != "copy"]
            if len(non_copy_chron) >= 2:
                newest_nc = non_copy_chron[-1]
                if newest_nc["aid"] != rep["aid"]:
                    nf = newest_nc["final"]
                    hhmm = str(nf.get("date") or "")[11:16] or str(nf.get("date") or "")[:10]
                    snippet = nf.get("summary") or nf.get("title") or ""
                    latest_update = f"[{hhmm} · {nf.get('source_domain')}] {snippet}"[:320]

            framing_lines = []
            for m in ordered_time[:6]:
                mf = m["final"]
                hhmm = str(mf.get("date") or "")[11:16] or str(mf.get("date") or "")[:10]
                role_tag = " (bản chép)" if m["raw"].get("cluster_role") == "copy" else ""
                sent_tag = mf.get("sentiment") or "neutral"
                framing_lines.append(
                    f"- [{hhmm} · {mf.get('source_domain')} · {sent_tag}{role_tag}] {mf.get('title')}"
                )

            best_ts = min(
                (m["final"].get("time_sensitivity") or "archive" for m in members if m["final"].get("time_sensitivity")),
                key=lambda val: _TIME_RANK.get(val, 99),
                default=rep_f.get("time_sensitivity") or "",
            )
            sent_votes = [
                m["final"].get("sentiment")
                for m in core_members
                if m["final"].get("sentiment")
            ]
            if sent_votes and len(set(sent_votes)) > 1:
                sent_val = f"{rep_f.get('sentiment') or sent_votes[0]} (mixed)"
            else:
                sent_val = rep_f.get("sentiment") or (sent_votes[0] if sent_votes else "")

            ev_row = {
                "last_date": last_m["final"].get("date") or "",
                "first_date": first_m["final"].get("date") or "",
                "matched_entities": self._codes(consensus_eids),
                "headline": rep_f.get("title") or "",
                "time_sensitivity": best_ts,
                "sentiment": sent_val,
                "independent_sources": n_indep,
                "total_articles": len(members),
                "sources_list": "; ".join(all_sources),
                "summary": rep_f.get("summary") or "",
                "latest_update": latest_update,
                "parallel_headlines": "\n".join(framing_lines),
                "implication": rep_f.get("implication") or "",
                "url": rep_f.get("url") or "",
                "event_id": "" if cid.startswith("solo:") else cid,
            }
            ev_key = (-last_m["ts"], ev_row["matched_entities"], ev_row["headline"])
            event_items.append((ev_key, ev_row))

        event_items.sort(key=lambda item: item[0])
        return flat_rows, [item[1] for item in event_items]

    def _l1_row(self, r: dict) -> dict:
        """Flatten the L1 result of a gated row for the L1 audit file.

        Args:
            r: Row from `gated_rows`.

        Returns:
            Row dict keyed by L1_COLUMNS.
        """
        d = _loads(r.get("l1_json"))
        meta = d.get("processing_metadata") or {}
        ents = "; ".join(f"{e.get('entity_id')}({e.get('type')})"
                         for e in (d.get("entities") or []) if e.get("in_list"))
        cats = "; ".join(f"{k}={v}" for k, v in (d.get("categories") or {}).items() if v != "none")
        return {"article_id": r["article_id"], "date": _row_date(r), "title": r.get("title"),
                "entities": ents, "categories": cats,
                "agent_provider": meta.get("agent_provider") or "",
                "model_used": meta.get("model_used") or ""}

    def _agent_row(self, r: dict) -> dict:
        """Flatten the agent result of a gated row for the agent audit file.

        Args:
            r: Row from `gated_rows`.

        Returns:
            Row dict keyed by AGENT_COLUMNS.
        """
        ag = _loads(r.get("agent_json"))
        summ = ag.get("summary") or {}
        impl = ag.get("implication") or {}
        sent = ag.get("sentiment") or {}
        meta = ag.get("processing_metadata") or {}
        summary_val = summ if isinstance(summ, str) else (summ.get("abstractive") or "")
        impl_val = impl if isinstance(impl, str) else (impl.get("text") or "")
        sentiment_val = ag.get("sentiment") if isinstance(ag.get("sentiment"), str) else (sent.get("polarity") or sent.get("overall") or "")
        return {"article_id": r["article_id"], "date": _row_date(r),
                "summary": summary_val, "implication": impl_val,
                "sentiment": sentiment_val,
                "time_sensitivity": ag.get("time_sensitivity") or "",
                "agent_provider": meta.get("agent_provider") or ag.get("agent_provider") or "",
                "model_used": meta.get("model_used") or ag.get("model_used") or ""}

    def _silver_noise_signals(self, matched_eids: set[str], r: dict) -> str:
        """Collect alias frequency signals for monitoring.

        Args:
            matched_eids: Entity ids matched in the article.
            r: Row from `gated_rows`.

        Returns:
            Semicolon-separated `key=value` signal string.
        """
        title_lower = (r.get("title") or "").lower()
        body_lower = (r.get("content_text") or "").lower()
        symbols = (r.get("symbols") or "").upper()
        alias_title = alias_body = 0
        code_in_symbols = 0
        for eid in matched_eids:
            ent = self.reg.get(eid)
            if not ent:
                continue
            code = (ent.get("code") or "").upper()
            if code and code in {t.strip() for t in symbols.replace(";", ",").split(",")}:
                code_in_symbols += 1
            for a in ent.get("aliases", []):
                if len(a) < 2:
                    continue
                al = a.lower()
                if al in title_lower:
                    alias_title += 1
                alias_body += body_lower.count(al)
        return (f"alias_title={alias_title};alias_body={alias_body};"
                f"body_len={len(body_lower)};code_in_symbols={code_in_symbols};"
                f"cats={(r.get('categories') or '').replace(';', '|')}")

    def _passes_noise_filter(self, matched_eids: set[str], r: dict) -> bool:
        """Check whether an article passes the macro-entity noise filter.

        Args:
            matched_eids: Entity ids matched in the article.
            r: Row from `gated_rows`.

        Returns:
            True if the article has a specific entity or an alias of a broad entity appears in the title.
        """
        broad_types = {"MACRO_GEO", "MACRO_THEME", "ASSET_CLASS"}
        matched_types = {self.reg.get(eid)["type"] for eid in matched_eids if self.reg.get(eid)}
        # At least one specific entity (TICKER, ETF, INDUSTRY, INDEX, EXCHANGE, INSTITUTION) passes at once.
        if any(t not in broad_types for t in matched_types):
            return True
        # Only broad entities: an alias of the entity must appear in the title.
        # _fold is used instead of .lower() because the recognition layer matches on the
        # diacritic-free form; lowercasing alone would wrongly drop articles that match an
        # accent-less alias, which hits the MACRO/ASSET groups users subscribe to most
        # (VANG, DAU_THO, LAI_SUAT, TY_GIA, MY).
        title_folded = _fold(r.get("title") or "")
        for eid in matched_eids:
            ent = self.reg.get(eid)
            if ent:
                for a in ent.get("aliases", []):
                    if len(a) >= 2 and _fold(a) in title_folded:
                        return True
        return False

    def _radar_rows(self, user: str, day: str) -> list[dict]:
        """Read the signal rows of a user watchlist for the attention-radar sheet.

        Args:
            user: User name.
            day: Delivery date as ISO `YYYY-MM-DD`.

        Returns:
            Signal rows; empty when there is no subscription or the table has no data.
        """
        conn = self.store._connect_ro()
        try:
            return radar_rows(conn, self.reg.resolve_subscription(user), day)
        finally:
            conn.close()

    # -- route + write --------------------------------------------------------
    def write(self, *, date: str | None = None, days: int | None = None,
              write_master: bool = True, force: bool = False) -> dict[str, int]:
        """Route the news data and write the Excel delivery files for users.

        Args:
            date: Publication date to process ('YYYY-MM-DD', 'today', 'all').
            days: Number of most recent days to export.
            write_master: Whether to write the aggregate _master CSV files.
            force: Overwrite the report file even when there are no new articles.

        Returns:
            Dict with the number of articles exported per user.
        """
        rows = self.gated_rows(date=date, days=days)
        # bucket[(user, date)] = list of (final_row, l1_row, agent_row, article_id)
        bucket: dict[tuple[str, str], list[tuple]] = {}
        matched_article_ids: set[str] = set()
        locked: list[tuple[Path, Path]] = []      # (stale target file, snapshot written instead)

        for r in rows:
            eset = self._entity_ids(r["l1_json"])
            if not eset:
                continue
            subs = self.reg.subscribers_for(eset)
            if self.enabled is not None:
                subs &= self.enabled
            for user in subs:
                matched = eset & self.reg.resolve_subscription(user)
                if not matched:
                    continue
                if not self._passes_noise_filter(matched, r):
                    continue
                matched_article_ids.add(r["article_id"])
                key = (user, _row_date(r))
                frow = self._final_row(r, matched)
                dt_obj = _parse_row_dt(r)
                ts_val = dt_obj.timestamp() if dt_obj is not None else 0.0
                bucket.setdefault(key, []).append(
                    (frow, self._l1_row(r), self._agent_row(r), r["article_id"],
                     ts_val, r, set(matched)))


        # Write the master audit files when enabled (flat form: users/output/_master/{YYYY-MM-DD}.csv).
        if write_master and rows:
            master_bucket: dict[str, list[tuple]] = {}
            for r in rows:
                d = _row_date(r)
                eset = self._entity_ids(r["l1_json"])
                has_ag = bool(r.get("agent_json"))
                mrow = self._final_row(r, eset)
                mrow["noise_signals"] = self._silver_noise_signals(eset, r)
                master_bucket.setdefault(d, []).append(
                    (mrow, self._l1_row(r), self._agent_row(r), r["article_id"], has_ag))
            for d, items in master_bucket.items():
                seen, finals, l1s, agents, aids = set(), [], [], [], []
                for frow, l1row, arow, aid, has_ag in items:
                    if aid in seen:
                        continue
                    seen.add(aid); finals.append(frow); l1s.append(l1row); aids.append(aid)
                    if has_ag:
                        agents.append(arow)
                mbase = self.output_root / "_master"
                for mpath, mcols, mrows in ((mbase / f"{d}.csv", MASTER_COLUMNS, finals),
                                            (mbase / f"{d}_L1.csv", L1_COLUMNS, l1s),
                                            (mbase / f"{d}_agent.csv", AGENT_COLUMNS, agents)):
                    actual, was_locked = _atomic_write_csv(mpath, mcols, mrows, force=force)
                    if was_locked:
                        locked.append((mpath, actual))

        counts: dict[str, int] = {}
        for (user, d), items in sorted(bucket.items()):
            # Deduplicate by article_id (full rewrite keeps the write idempotent), then group and sort for reading.
            seen, user_entries, aids = set(), [], []
            for frow, _l1row, _arow, aid, ts_val, raw_r, matched_set in items:
                if aid in seen:
                    continue
                seen.add(aid)
                aids.append(aid)
                user_entries.append({
                    "aid": aid,
                    "ts": ts_val,
                    "raw": raw_r,
                    "final": frow,
                    "matched": matched_set,
                })
            finals, event_rows = self._build_event_and_flat_rows(user_entries)
            user_dir = self.output_root / _safe_name(user)
            # The only deliverable: flat and monochrome. CSV is not delivered (US-101) because
            # it cannot store width, freeze, filter or wrap, so users would reformat it daily.
            file_path = user_dir / f"{d}.xlsx"
            statuses = {e["aid"]: e["final"]["gold_status"] for e in user_entries}
            new = ckpt.filter_new(user_dir, d, aids)
            upgraded = ckpt.filter_upgraded(user_dir, d, statuses)     # L1_ONLY -> GOLD

            # Idempotency guard: when the file exists and there is no new or upgraded article,
            # skip the write to avoid conflicts and parallel file forks on OneDrive/SharePoint.
            if not force and file_path.exists() and not new and not upgraded:
                counts[user] = counts.get(user, 0) + len(finals)
                continue

            actual, was_locked = write_delivery_xlsx(
                file_path, finals, radar_rows=self._radar_rows(user, d),
                event_rows=event_rows)
            n_l1_only = sum(1 for v in statuses.values() if v == "L1_ONLY")
            if was_locked:
                # The target file did NOT change, so nothing was delivered. Do not mark the
                # checkpoint; the next run rewrites it and still reports new/upgraded correctly.
                locked.append((file_path, actual))
                logger.warning(
                    "user={} date={}: '{}' đang bị khoá bởi tiến trình khác (Excel/OneDrive) → "
                    "file đích VẪN LÀ BẢN CŨ; {} dòng mới nằm ở snapshot '{}'. "
                    "Không mark checkpoint.",
                    user, d, file_path.name, len(finals), actual.name)
            else:
                ckpt.mark_written(user_dir, d, aids, statuses)         # mark only AFTER the replace
                logger.info("done user={} date={} rows={} (new={} upgraded={} l1_only={}) file={}",
                            user, d, len(finals), len(new), len(upgraded), n_l1_only, actual.name)
            counts[user] = counts.get(user, 0) + len(finals)

        if locked:
            logger.warning(
                "[FILE LOCK] {} file output KHÔNG cập nhật được vì đang mở ở tiến trình khác: {}. "
                "Đóng file (Excel / Explorer preview / OneDrive đang sync) rồi chạy lại — output "
                "là artifact máy sinh, không mở trong lúc pipeline chạy.",
                len(locked), ", ".join(t.name for t, _ in locked))

        orphan_count = len(rows) - len(matched_article_ids)
        if orphan_count > 0:
            logger.info("diagnostics: {} bài đạt tiêu chuẩn export nhưng không có user nào đăng ký (orphan)", orphan_count)

        if not counts:
            logger.info("done: không có article đạt L1 khớp subscription (date={} days={})", date, days)
            if date == "today":
                all_rows = self.gated_rows(date="all")
                if all_rows:
                    logger.warning(
                        "[LƯU Ý BACKLOG] '--date today' trả về 0 bài, nhưng có {} bài đạt L1 ở các ngày trước "
                        "(gần nhất: {}). Gợi ý: chạy với --days 30 hoặc --date all.",
                        len(all_rows), _row_date(all_rows[-1])
                    )
        return counts
