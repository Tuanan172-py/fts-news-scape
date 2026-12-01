"""Xuất báo cáo tổng hợp theo dõi tin tức theo từng người dùng."""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from src.agent.article_contract import (
    POLARITY_NORMALIZE,
    PR_NOISE_EVENT_KINDS,
    TIME_MAP,
    compute_catalyst_score,
    safe_catalyst_score,
    unwrap_sentiment,
)
from src.agent.entities import _fold
from src.core.models import VN_TZ
from src.core.staging import safe_atomic_write
from src.export import checkpoint as ckpt
from src.export.radar_sheet import radar_rows
from src.export.xlsx_delivery import write_delivery_xlsx
from src.users.compile import DEFAULT_OUTPUT_ROOT, resolve_output_root

_GATED_SQL = """
SELECT a.url_title_hash AS article_id, a.title, a.url, a.source_domain,
       a.published_at, a.fetched_at,
       a.content_text, a.symbols, a.categories,
       l1.output_json AS l1_json, l1.l1_source AS l1_source,
       ag.output_json AS agent_json,
       cm.cluster_id AS story_id,
       cm.role AS story_role,
       sc.n_sources AS story_n_sources
FROM articles a
JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
LEFT JOIN (
    SELECT o.article_id, o.output_json
    FROM agent_outputs o
    JOIN (SELECT article_id, MAX(id) AS id FROM agent_outputs
          WHERE dod_pass = 1 GROUP BY article_id) latest
      ON latest.id = o.id
) ag ON ag.article_id = a.url_title_hash
LEFT JOIN cluster_members cm ON cm.article_id = a.url_title_hash
LEFT JOIN story_clusters sc ON sc.cluster_id = cm.cluster_id
"""

FINAL_COLUMNS = [
    "date", "matched_entities", "title", "summary", "key_points",
    "implication", "time_sensitivity",
    "sentiment", "gold_status", "url", "source_domain",
    "article_id", "agent_provider", "model_used",
    # Ba cột minh bạch nguồn nhận diện, nối thêm vào CUỐI nên không đổi nghĩa hay
    # thứ tự của cột nào đang có; người tiêu thụ hiện tại không vỡ.
    # `intent_llm` là thực thể do mô hình tự nhận ra, `intent_code` là thực thể do
    # tầng mã tất định khớp được, `intent_source` là nhãn đối chiếu giữa hai bên.
    # Giá trị của cặp này nằm ở nhãn LLM_ONLY: đó chính là phần mô hình thấy mà từ
    # điển cứng không thấy, gồm thương hiệu con, ngành suy ra từ ngữ cảnh và chủ đề vĩ mô.
    "intent_llm", "intent_code", "intent_source",
    "event_kind", "horizon", "catalyst_score", "ent_sentiment",
    "quant_facts", "story_id", "story_n_sources",
]

MASTER_COLUMNS = FINAL_COLUMNS + ["l1_source", "noise_signals", "quant_facts_json"]

# Thứ tự ưu tiên đọc: tin gấp lên trước. Giá trị lạ/rỗng xuống cuối.
_TIME_RANK = {"urgent": 0, "today": 1, "this_week": 2, "this_month": 3, "archive": 4}
L1_COLUMNS = ["article_id", "date", "title", "entities", "categories", "agent_provider", "model_used"]
AGENT_COLUMNS = ["article_id", "date", "summary", "implication",
                 "sentiment", "time_sensitivity",
                 "agent_provider", "model_used"]

_SAFE = re.compile(r"[^0-9A-Za-z._-]")


def _safe_name(name: str) -> str:
    return _SAFE.sub("_", str(name)) or "_unknown_user"


def _normalize_time_sensitivity(ag: dict) -> str:
    """Chuẩn hóa độ nhạy thời gian từ khóa `time_sensitivity` hoặc khóa gọn `ts`."""
    raw = str(ag.get("time_sensitivity") or ag.get("ts") or "").strip()
    if not raw:
        return ""
    return TIME_MAP.get(raw.lower(), raw)


def _loads(s):
    try:
        return json.loads(s) if s else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _parse_row_dt(r: dict) -> datetime | None:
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
    dt = _parse_row_dt(r)
    if dt is not None:
        return dt.strftime("%Y-%m-%d %H:%M")
    return (r.get("published_at") or r.get("fetched_at") or "")[:16] or "unknown-date"


def _row_date(r: dict) -> str:
    dt = _parse_row_dt(r)
    if dt is not None:
        return dt.strftime("%Y-%m-%d")
    return (r.get("published_at") or r.get("fetched_at") or "")[:10] or "unknown-date"


def _atomic_write_csv(path: Path, columns: list[str], rows: list[dict], *, force: bool = False) -> tuple[Path, bool]:
    """Ghi dữ liệu ra tệp CSV qua cơ chế nguyên tử an toàn.

    Args:
        path: Đường dẫn tệp đích cần ghi.
        columns: Danh sách tiêu đề cột.
        rows: Danh sách các dòng dữ liệu từ điển.
        force: Ép buộc ghi đè ngay cả khi nội dung không đổi.

    Returns:
        Tuple chứa đường dẫn tệp thực tế đã lưu và cờ báo tệp có bị khóa phải tạo bản sao dự phòng hay không.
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
    """Bộ xuất dữ liệu báo cáo tin tức phân phối theo người dùng.

    Attributes:
        store: Kho dữ liệu cơ sở SQLite.
        reg: Sổ đăng ký thực thể EntityRegistry.
        output_root: Thư mục gốc lưu trữ tệp báo cáo xuất bản.
        enabled: Tập hợp tài khoản người dùng được kích hoạt nhận tin.
    """

    def __init__(
        self,
        store,
        registry,
        *,
        output_root: str | Path | None = None,
        enabled: set[str] | None = None,
        include_mentions: bool = False,
        exclude_pr_csr: bool = False,
    ):
        """Khởi tạo UserOutputWriter.

        Args:
            store: Kho dữ liệu cơ sở SQLite.
            registry: Sổ đăng ký thực thể EntityRegistry.
            output_root: Đường dẫn thư mục gốc xuất dữ liệu (None dùng resolve_output_root).
            enabled: Tập hợp tài khoản người dùng được bật tùy chọn.
            include_mentions: Giữ lại thực thể vai trò mentioned và nguồn CODE_ONLY nếu True.
            exclude_pr_csr: Loại bỏ bài PR_CSR khỏi danh sách giao hàng người dùng nếu True.
        """
        self.store = store
        self.reg = registry
        self.output_root = resolve_output_root(output_root)
        self.enabled = set(enabled) if enabled is not None else None  # None = mọi user
        self.include_mentions = bool(include_mentions)
        self.exclude_pr_csr = bool(exclude_pr_csr)
        self.last_locked: list[tuple[Path, Path]] = []

    # -- query gated ----------------------------------------------------------
    def gated_rows(self, *, date: str | None = None, days: int | None = None) -> list[dict]:
        """Truy vấn các bài viết đã vượt qua cổng kiểm định L1 từ cơ sở dữ liệu.

        Args:
            date: Lọc theo ngày cụ thể dạng 'YYYY-MM-DD', 'today', hoặc 'all'.
            days: Số ngày gần nhất tính từ thời điểm hiện tại.

        Returns:
            Danh sách từ điển dữ liệu bài viết kèm kết quả L1 và Agent.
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
        finally:
            conn.close()
        return rows

    # -- flatten --------------------------------------------------------------
    def _entity_ids(self, l1_json: str, *, include_mentions: bool | None = None) -> set[str]:
        """Trích xuất tập entity_id hợp lệ từ kết quả nhận diện L1 theo chính sách nguồn."""
        d = _loads(l1_json)
        inc = self.include_mentions if include_mentions is None else bool(include_mentions)
        labels = ((d.get("processing_metadata") or {}).get("intent_source") or {})
        out: set[str] = set()
        for e in (d.get("entities") or []):
            eid = e.get("entity_id")
            if not (e.get("in_list") and eid):
                continue
            if not inc:
                role = str(e.get("role") or "").strip().lower()
                prov = str(e.get("provenance") or labels.get(eid) or "").strip().upper()
                if role in ("mentioned", "m") or prov == "CODE_ONLY":
                    continue
            out.add(eid)
        return out

    def _codes(self, entity_ids) -> str:
        """Chuyển đổi danh sách entity_id thành chuỗi các mã định danh đã khử trùng."""
        out = []
        for eid in sorted(entity_ids):
            e = self.reg.get(eid)
            out.append(e["code"] if e and e.get("code") else eid)
        return "; ".join(dict.fromkeys(out))

    def _intent_columns(self, l1_json: str) -> dict[str, str]:
        """Tách thực thể của một bài thành hai cột theo nguồn nhận diện.

        Nhãn đối chiếu do `article_expand.py` ghi sẵn vào siêu dữ liệu khi bung bản
        ghi, nên ở đây chỉ là việc trình bày lại, không tính toán gì thêm. Bài xử lý
        bằng đường cũ không có nhãn thì ba cột để trống thay vì đoán.

        Args:
            l1_json: Chuỗi JSON kết quả nhận diện thực thể của bài.

        Returns:
            Từ điển ba cột `intent_llm`, `intent_code` và `intent_source`.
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

    @staticmethod
    def _format_quant_facts(qfacts) -> str:
        """Định dạng mảng số liệu định lượng thành chuỗi tóm tắt dễ đọc trên Excel."""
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
            text = f"{metric}: {span}" if metric and span else (span or metric)
            if delta and delta not in ("0", "none", "None"):
                text = f"{text} ({delta})" if text else delta
            if text:
                parts.append(text)
        return "; ".join(parts)

    def _matched_ent_sentiment(self, l1_doc: dict, matched: set[str], fallback_sent: str) -> str:
        """Tạo chuỗi sắc thái gắn theo từng thực thể khớp danh mục theo dõi."""
        pol_by_eid: dict[str, str] = {}
        for e in (l1_doc.get("entities") or []):
            eid = e.get("entity_id")
            if not eid or eid not in matched:
                continue
            raw_pol = e.get("ent_sentiment") or e.get("polarity")
            if raw_pol is not None and str(raw_pol).strip():
                pol = POLARITY_NORMALIZE.get(str(raw_pol).strip().lower(), str(raw_pol).strip())
                pol_by_eid[eid] = pol
        if pol_by_eid:
            out: list[str] = []
            for eid in sorted(pol_by_eid):
                ent = self.reg.get(eid) if self.reg is not None else None
                code = ent.get("code") if ent and ent.get("code") else eid.split(":", 1)[-1]
                out.append(f"{code}:{pol_by_eid[eid]}")
            return "; ".join(dict.fromkeys(out))
        if fallback_sent:
            return POLARITY_NORMALIZE.get(fallback_sent.strip().lower(), fallback_sent.strip())
        return ""

    def _final_row(self, r: dict, matched: set[str], *, include_quant_json: bool = False) -> dict:
        ag = _loads(r.get("agent_json"))
        l1_doc = _loads(r.get("l1_json"))
        summ = ag.get("summary") or {}
        impl = ag.get("implication") or {}
        meta = ag.get("processing_metadata") or {}

        # Hỗ trợ cả schema v2-lean (chuỗi phẳng) lẫn v1 (object lồng nhau)
        summary_val = summ if isinstance(summ, str) else (summ.get("abstractive") or "")
        raw_key_points = ag.get("key_points") or (summ.get("key_points") if isinstance(summ, dict) else []) or []
        key_points_formatted = "\n".join(f"- {p}" for p in raw_key_points if p) if raw_key_points else ""
        implication_val = impl if isinstance(impl, str) else (impl.get("text") or "")
        time_sens_val = _normalize_time_sensitivity(ag)
        sentiment_val = unwrap_sentiment(ag.get("sentiment")) or unwrap_sentiment(ag.get("sn"))
        event_kind_val = str(ag.get("event_kind") or ag.get("ek") or "").strip()
        horizon_val = str(ag.get("horizon") or ag.get("hz") or "").strip()
        story_id_val = r.get("story_id") or r["article_id"]
        story_n_sources = int(r.get("story_n_sources") or 1)
        raw_qf = ag.get("quant_facts") or ag.get("qf")
        quant_facts_str = self._format_quant_facts(raw_qf)

        raw_cat = safe_catalyst_score(ag.get("catalyst_score"))
        if raw_cat is not None:
            catalyst_val: float | str = round(raw_cat, 3)
        elif r.get("agent_json"):
            catalyst_val = compute_catalyst_score(
                ag,
                n_sources=story_n_sources,
                has_primary_entity=bool(matched),
            )
        else:
            catalyst_val = ""

        row = {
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
            "event_kind": event_kind_val,
            "horizon": horizon_val,
            "catalyst_score": catalyst_val,
            "ent_sentiment": self._matched_ent_sentiment(l1_doc, matched, str(sentiment_val or "")),
            "quant_facts": quant_facts_str,
            "story_id": story_id_val,
            "story_n_sources": story_n_sources,
        }
        if include_quant_json:
            row["quant_facts_json"] = json.dumps(raw_qf, ensure_ascii=False) if raw_qf else ""
        return row

    @staticmethod
    def _sort_key(r: dict, frow: dict) -> tuple:
        """Tạo khóa sắp xếp theo độ ưu tiên hành động: đẩy PR_CSR xuống cuối, catalyst cao lên đầu.

        Args:
            r: Dòng dữ liệu thô từ truy vấn giao hàng.
            frow: Dòng đã làm phẳng tương ứng.

        Returns:
            Bộ khoá sắp xếp tất định.
        """
        is_pr = 1 if (frow.get("event_kind") or "").strip().upper() in PR_NOISE_EVENT_KINDS else 0
        raw_cat = safe_catalyst_score(frow.get("catalyst_score"))
        cat_val = raw_cat if raw_cat is not None else -1.0
        time_rank = _TIME_RANK.get(frow.get("time_sensitivity") or "", 9)
        dt = _parse_row_dt(r)
        ts_val = dt.timestamp() if dt is not None else 0.0
        return (is_pr, -cat_val, time_rank, -ts_val, frow.get("matched_entities") or "", frow.get("title") or "")

    def _l1_row(self, r: dict) -> dict:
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
        ag = _loads(r.get("agent_json"))
        summ = ag.get("summary") or {}
        impl = ag.get("implication") or {}
        meta = ag.get("processing_metadata") or {}
        summary_val = summ if isinstance(summ, str) else (summ.get("abstractive") or "")
        impl_val = impl if isinstance(impl, str) else (impl.get("text") or "")
        sentiment_val = unwrap_sentiment(ag.get("sentiment")) or unwrap_sentiment(ag.get("sn"))
        return {"article_id": r["article_id"], "date": _row_date(r),
                "summary": summary_val, "implication": impl_val,
                "sentiment": sentiment_val,
                "time_sensitivity": _normalize_time_sensitivity(ag),
                "agent_provider": meta.get("agent_provider") or ag.get("agent_provider") or "",
                "model_used": meta.get("model_used") or ag.get("model_used") or ""}

    def _silver_noise_signals(self, matched_eids: set[str], r: dict) -> str:
        """Thu thập các chỉ số tín hiệu tần suất xuất hiện alias phục vụ quan sát."""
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
        """Kiểm tra bài viết có thỏa mãn điều kiện lọc nhiễu thực thể vĩ mô và PR_CSR hay không."""
        if self.exclude_pr_csr:
            ag = _loads(r.get("agent_json"))
            ek = str(ag.get("event_kind") or ag.get("ek") or "").strip().upper()
            if ek in PR_NOISE_EVENT_KINDS:
                return False
        broad_types = {"MACRO_GEO", "MACRO_THEME", "ASSET_CLASS"}
        matched_types = {self.reg.get(eid)["type"] for eid in matched_eids if self.reg.get(eid)}
        # Nếu có ít nhất 1 entity cụ thể (TICKER, ETF, INDUSTRY, INDEX, EXCHANGE, INSTITUTION) -> Pass luôn
        if any(t not in broad_types for t in matched_types):
            return True
        # Chỉ có broad entities -> alias của entity phải xuất hiện ngay trong title
        # _fold (khong chi .lower()): tang nhan dien khop tren ban DA BO DAU, neu o day chi ha
        # chu thuong thi bai khop qua alias khong dau se bi rot oan — dung nhom MACRO/ASSET ma
        # nguoi dung dang ky nhieu (VANG, DAU_THO, LAI_SUAT, TY_GIA, MY).
        title_folded = _fold(r.get("title") or "")
        for eid in matched_eids:
            ent = self.reg.get(eid)
            if ent:
                for a in ent.get("aliases", []):
                    if len(a) >= 2 and _fold(a) in title_folded:
                        return True
        return False

    def _radar_rows(self, user: str, day: str) -> list[dict]:
        """Đọc dòng tín hiệu theo watchlist của người dùng cho sheet Radar chú ý.

        Args:
            user: Tên người dùng.
            day: Ngày giao hàng ISO `YYYY-MM-DD`.

        Returns:
            Danh sách dòng tín hiệu; rỗng khi không có đăng ký hay bảng chưa có dữ liệu.
        """
        conn = self.store._connect_ro()
        try:
            return radar_rows(conn, self.reg.resolve_subscription(user), day, registry=self.reg)
        finally:
            conn.close()

    # -- route + write --------------------------------------------------------
    def write(self, *, date: str | None = None, days: int | None = None,
              write_master: bool = True, force: bool = False) -> dict[str, int]:
        """Định tuyến và xuất dữ liệu tin tức ra tệp giao hàng Excel cho người dùng.

        Args:
            date: Ngày xuất bản cần xử lý ('YYYY-MM-DD', 'today', 'all').
            days: Số ngày gần nhất cần xuất.
            write_master: Có xuất các tệp CSV tổng hợp _master hay không.
            force: Ép buộc ghi đè tệp báo cáo ngay cả khi không có bài mới.

        Returns:
            Từ điển thống kê số lượng bài viết đã xuất cho từng người dùng.
        """
        rows = self.gated_rows(date=date, days=days)
        # bucket[(user, date)] = list of (final_row, l1_row, agent_row, article_id)
        bucket: dict[tuple[str, str], list[tuple]] = {}
        matched_article_ids: set[str] = set()
        locked: list[tuple[Path, Path]] = []      # (file đích stale, snapshot đã ghi thay)
        self.last_locked = []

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
                bucket.setdefault(key, []).append(
                    (frow, self._l1_row(r), self._agent_row(r), r["article_id"],
                     self._sort_key(r, frow)))


        # Ghi master audit nếu được bật (dạng phẳng: users/output/_master/{YYYY-MM-DD}.csv)
        if write_master and rows:
            master_bucket: dict[str, list[tuple]] = {}
            for r in rows:
                d = _row_date(r)
                eset = self._entity_ids(r["l1_json"], include_mentions=True)
                has_ag = bool(r.get("agent_json"))
                mrow = self._final_row(r, eset, include_quant_json=True)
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
            # dedupe theo article_id (rewrite toàn tập → idempotent), rồi sắp thứ tự đọc.
            seen, finals, l1s, agents, aids = set(), [], [], [], []
            for frow, l1row, arow, aid, _sk in sorted(items, key=lambda t: t[4]):
                if aid in seen:
                    continue
                seen.add(aid); finals.append(frow); l1s.append(l1row); agents.append(arow); aids.append(aid)
            user_dir = self.output_root / _safe_name(user)
            # Deliverable duy nhất, phẳng, ĐƠN SẮC. CSV bỏ từ 2026-09-08 (US-101): nó không
            # lưu được width/freeze/filter/wrap nên người dùng phải định dạng lại mỗi ngày.
            file_path = user_dir / f"{d}.xlsx"
            statuses = {row["article_id"]: row["gold_status"] for row in finals}
            new = ckpt.filter_new(user_dir, d, aids)
            upgraded = ckpt.filter_upgraded(user_dir, d, statuses)     # L1_ONLY → GOLD

            # Idempotency Guard: Nếu file đã tồn tại và không có bài mới hay nâng cấp, bỏ qua không ghi đè
            # để chống xung đột và fork file song song trên OneDrive/SharePoint
            if not force and file_path.exists() and not new and not upgraded:
                counts[user] = counts.get(user, 0) + len(finals)
                continue

            actual, was_locked = write_delivery_xlsx(
                file_path, finals, radar_rows=self._radar_rows(user, d))
            n_l1_only = sum(1 for v in statuses.values() if v == "L1_ONLY")
            if was_locked:
                # File đích KHÔNG đổi → chưa giao hàng. Không mark checkpoint, để lần chạy sau
                # ghi lại và vẫn báo đúng new/upgraded thay vì tưởng đã xong.
                locked.append((file_path, actual))
                logger.warning(
                    "user={} date={}: '{}' đang bị khoá bởi tiến trình khác (Excel/OneDrive) → "
                    "file đích VẪN LÀ BẢN CŨ; {} dòng mới nằm ở snapshot '{}'. "
                    "Không mark checkpoint.",
                    user, d, file_path.name, len(finals), actual.name)
            else:
                ckpt.mark_written(user_dir, d, aids, statuses)         # mark SAU khi replace
                logger.info("done user={} date={} rows={} (new={} upgraded={} l1_only={}) file={}",
                            user, d, len(finals), len(new), len(upgraded), n_l1_only, actual.name)
            counts[user] = counts.get(user, 0) + len(finals)

        self.last_locked = list(locked)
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
