"""Ánh xạ thực thể do mô hình nêu tên sang định danh chuẩn trong danh mục.

Ranh giới nghiệp vụ ở đây rất hẹp và cố ý: mô hình quyết định có thực thể nào
trong bài, còn module này chỉ tra cứu thứ mô hình đã chỉ ra. Nó không tự phát
hiện thêm, không tự suy diễn, không phủ quyết mô hình. Khi không tra được, nó ghi
nhận là ngoài danh mục thay vì đoán bừa.

Mỗi mã nhóm có một thuật toán tra riêng, và đó chính là lý do tách nhóm: mã chứng
khoán cần khớp chính xác kèm danh sách loại trừ từ viết tắt, tên doanh nghiệp cần
khớp tên gọi khác kèm rào cản hình thái, còn các nhóm đóng thì tra thẳng bảng.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from src.agent.entities import (
    CODE_STOPLIST,
     GENERIC_ALIAS_STOPLIST,
    EntityRegistry,
    _fold,
    strip_legal_affixes,
)
from src.agent.kg_resolver import FinancialKG, load_kg

# Mã nhóm mô hình phát ra, ánh xạ sang các loại thực thể được phép tra trong danh mục.
GROUP_TYPES: dict[str, tuple[str, ...]] = {
    "TIC": ("TICKER",),
    "COM": ("TICKER",),
    "PER": (),                       # phân giải qua FinancialKG (bảng lãnh đạo), ngoài KG giữ ngoài danh mục
    "FND": ("ETF", "SECURITY_OTHER"),
    "IDX": ("INDEX",),
    "EXC": ("EXCHANGE",),
    "IND": ("INDUSTRY_GICS3", "INDUSTRY_GICS2", "INDUSTRY_GICS1"),
    "GEO": ("MACRO_GEO",),
    "THM": ("MACRO_THEME",),
    "AST": ("ASSET_CLASS",),
    "INS": ("INSTITUTION",),
}

VALID_GROUPS = frozenset(GROUP_TYPES)

# Nhóm `PER` chỉ tra các lãnh đạo chủ chốt đã định nghĩa trong FinancialKG; các cá nhân
# khác vẫn rơi vào ngoài danh mục theo đúng thiết kế thu thập dữ liệu.
GROUPS_WITHOUT_RESOLVER = frozenset({"PER"})

_CODE_RE = re.compile(r"^[A-Z0-9]{3}$")
_DISCLOSURE_RE = re.compile(r"^([A-Z0-9]{3})\s*:")

_ROLE_MAP = {
    "P": "primary",
    "PRIMARY": "primary",
    "M": "mentioned",
    "MENTIONED": "mentioned",
}
_POLARITY_MAP = {
    "+": "pos",
    "pos": "pos",
    "positive": "pos",
    "-": "neg",
    "neg": "neg",
    "negative": "neg",
    "0": "neu",
    "neu": "neu",
    "neutral": "neu",
}


@dataclass
class ResolvedEntity:
    """Kết quả tra cứu một thực thể do mô hình nêu tên.

    Attributes:
        surface: Chuỗi bề mặt thực thể do mô hình trích xuất.
        group: Mã nhóm thực thể theo 11 mã chuẩn.
        entity_id: Mã định danh chuẩn trong danh mục hoặc None.
        type: Phân loại thực thể trong danh mục hoặc None.
        method: Phương pháp khớp ('exact_code', 'alias', 'semantic', 'kg_1hop', 'kg_2hop').
        in_list: Cờ xác nhận thực thể có trong danh mục chuẩn.
        in_title: Cờ xác nhận bề mặt xuất hiện trong tiêu đề.
        role: Vai trò thực thể trong bài ('primary' hoặc 'mentioned').
        polarity: Sắc thái gắn riêng với thực thể ('pos', 'neg', 'neu' hoặc None).
        via_kg: Đường dẫn phân giải qua đồ thị tri thức tài chính nếu có.
    """

    surface: str
    group: str
    entity_id: str | None = None
    type: str | None = None
    method: str = "semantic"
    in_list: bool = False
    in_title: bool = False
    role: str = "primary"
    polarity: str | None = None
    via_kg: str | None = None


@dataclass
class ResolveReport:
    """Thống kê tra cứu của một lô, dùng để theo dõi chất lượng theo nhóm."""

    total: dict[str, int] = field(default_factory=dict)
    resolved: dict[str, int] = field(default_factory=dict)

    def add(self, group: str, ok: bool) -> None:
        """Ghi nhận một lượt tra cứu.

        Args:
            group: Mã nhóm thực thể.
            ok: Tra cứu có ra định danh chuẩn hay không.
        """
        self.total[group] = self.total.get(group, 0) + 1
        if ok:
            self.resolved[group] = self.resolved.get(group, 0) + 1

    def rate(self, group: str) -> float:
        """Tính tỷ lệ tra cứu thành công của một nhóm.

        Args:
            group: Mã nhóm thực thể.

        Returns:
            Tỷ lệ từ 0 đến 1; trả về 0 khi nhóm chưa có lượt nào.
        """
        n = self.total.get(group, 0)
        return (self.resolved.get(group, 0) / n) if n else 0.0

    def summary(self) -> list[tuple[str, int, int, float]]:
        """Kết xuất thống kê theo nhóm để in báo cáo.

        Returns:
            Danh sách bộ gồm mã nhóm, số lượt tra, số lượt thành công và tỷ lệ.
        """
        return [(g, self.total[g], self.resolved.get(g, 0), self.rate(g))
                for g in sorted(self.total)]


class IntentResolver:
    """Tra cứu định danh chuẩn cho các thực thể mô hình đã nêu tên."""

    def __init__(self, registry: EntityRegistry, kg: FinancialKG | None = None):
        """Dựng bộ tra cứu, chỉ mục ngược đã cắt tiền tố pháp lý và kết nối đồ thị tri thức.

        Args:
            registry: Danh mục thực thể đã nạp.
            kg: Thể hiện đồ thị tri thức tài chính tùy chọn.
        """
        self.reg = registry
        self.kg = kg
        self._by_type_name: dict[str, dict[str, str]] = {}
        drop_bare = getattr(registry, "_drop_bare_alias", set())
        for eid, ent in registry.entities.items():
            etype = ent.get("type")
            bucket = self._by_type_name.setdefault(etype, {})
            names = [ent.get("canonical_name") or ""] + list(ent.get("aliases") or [])
            for name in names:
                key = _fold(name)
                if not key:
                    continue
                if eid in drop_bare and " " not in key:
                    continue
                bucket.setdefault(key, eid)
                if etype in ("TICKER", "ETF", "SECURITY_OTHER"):
                    stripped = _fold(strip_legal_affixes(name))
                    if stripped and len(stripped) >= 3 and stripped not in GENERIC_ALIAS_STOPLIST:
                        if not (eid in drop_bare and " " not in stripped):
                            bucket.setdefault(stripped, eid)

    def _lookup(self, surface: str, types: tuple[str, ...]) -> tuple[str | None, str | None]:
        """Tra một chuỗi trong các loại thực thể được phép, theo thứ tự ưu tiên.

        Args:
            surface: Chuỗi nguyên văn mô hình nêu.
            types: Các loại thực thể được phép khớp, xét theo thứ tự truyền vào.

        Returns:
            Cặp định danh và loại thực thể; cả hai là None khi không khớp.
        """
        key = _fold(surface)
        if not key:
            return None, None
        for t in types:
            eid = (self._by_type_name.get(t) or {}).get(key)
            if eid:
                return eid, t
        return None, None

    def resolve_one(
        self,
        surface: str,
        group: str,
        *,
        title: str = "",
        paragraphs: list[str] | None = None,
        published_at: str | None = None,
        role_hint: str | None = None,
        polarity_hint: str | None = None,
    ) -> ResolvedEntity:
        """Tra cứu một thực thể do mô hình nêu tên kèm kiểm tra ngữ cảnh và đồ thị tri thức.

        Args:
            surface: Chuỗi nguyên văn mô hình nêu.
            group: Mã nhóm mô hình gán.
            title: Tiêu đề bài, dùng để biết thực thể có xuất hiện ở tiêu đề không.
            paragraphs: Danh sách đoạn văn bài viết phục vụ kiểm tra ngữ cảnh và vai trò.
            published_at: Thời điểm xuất bản bài viết phục vụ phân giải KG theo thời gian.
            role_hint: Gợi ý vai trò từ 4-tuple ('P'|'M'|'primary'|'mentioned').
            polarity_hint: Gợi ý sắc thái thực thể từ 4-tuple ('+'|'-'|'0'|'pos'|'neg'|'neu').

        Returns:
            Kết quả tra cứu; `in_list` là False khi không có trong danh mục hoặc bị chặn.
        """
        surface = (surface or "").strip()
        group = (group or "").strip().upper()
        out = ResolvedEntity(surface=surface, group=group)
        out.in_title = bool(surface) and surface in (title or "")

        norm_role = _ROLE_MAP.get(str(role_hint or "").strip().upper())
        if norm_role:
            out.role = norm_role
        elif out.in_title or (paragraphs and surface and surface in (paragraphs[0] or "")) or group in ("IND", "THM", "INS"):
            out.role = "primary"
        else:
            out.role = "mentioned"

        if polarity_hint is not None:
            out.polarity = _POLARITY_MAP.get(str(polarity_hint).strip().lower())

        if not surface or group not in VALID_GROUPS:
            return out

        context_text = title if out.in_title else "\n".join([title or "", *(paragraphs or [])]).strip()

        if group == "PER":
            if self.kg is not None:
                eid, via_edge = self.kg.resolve_person(surface, as_of=published_at)
                if eid and eid in self.reg.entities:
                    ent = self.reg.entities[eid]
                    out.entity_id = ent["entity_id"]
                    out.type = ent["type"]
                    out.method = "alias"
                    out.in_list = True
                    out.via_kg = via_edge
            return out

        types = GROUP_TYPES[group]

        if group == "TIC":
            code = surface.upper()
            if _CODE_RE.match(code):
                disclosure = _DISCLOSURE_RE.match((title or "").strip())
                exempt = bool(disclosure and disclosure.group(1) == code)
                if code in CODE_STOPLIST and not exempt:
                    return out
                cand_eid = f"TICKER:{code}"
                ent = self.reg.entities.get(cand_eid)
                if ent:
                    if hasattr(self.reg, "is_blocked_surface") and self.reg.is_blocked_surface(cand_eid, surface, context_text):
                        return out
                    out.entity_id = ent["entity_id"]
                    out.type = ent["type"]
                    out.method = "exact_code"
                    out.in_list = True
                    return out
            types = ("TICKER",)

        eid, etype = self._lookup(surface, types)
        if not eid and group in ("COM", "TIC"):
            stripped = strip_legal_affixes(surface)
            if stripped and stripped != surface:
                eid, etype = self._lookup(stripped, ("TICKER",))

        if eid:
            if hasattr(self.reg, "is_blocked_surface") and self.reg.is_blocked_surface(eid, surface, context_text):
                eid, etype = None, None

        if eid and etype:
            out.entity_id = eid
            out.type = etype
            out.method = "alias" if group in ("TIC", "COM") else "semantic"
            out.in_list = True
            return out

        if group in ("COM", "TIC"):
            kg_inst = self.kg if self.kg is not None else load_kg()
            kg_eid, via_edge = kg_inst.resolve_enterprise(surface, as_of=published_at)
            if kg_eid and kg_eid in self.reg.entities:
                ent = self.reg.entities[kg_eid]
                out.entity_id = ent["entity_id"]
                out.type = ent["type"]
                out.method = "alias"
                out.in_list = True
                out.via_kg = via_edge

        return out

    def resolve_many(
        self,
        pairs,
        *,
        title: str = "",
        paragraphs: list[str] | None = None,
        published_at: str | None = None,
        report: ResolveReport | None = None,
    ) -> list[ResolvedEntity]:
        """Tra cứu danh sách thực thể (hỗ trợ cả 2-tuple và 4-tuple) và khử trùng lặp.

        Args:
            pairs: Chuỗi các bộ `[surface, group]` hoặc `[surface, group, role, polarity]`.
            title: Tiêu đề bài viết.
            paragraphs: Danh sách đoạn văn bài viết tùy chọn.
            published_at: Thời điểm xuất bản bài viết tùy chọn.
            report: Bộ đếm thống kê theo nhóm, nếu cần theo dõi.

        Returns:
            Danh sách kết quả tra cứu đã khử trùng lặp, giữ thứ tự xuất hiện.
        """
        seen: dict[tuple[str, str], ResolvedEntity] = {}
        out: list[ResolvedEntity] = []
        for pair in pairs or []:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            surface, group = str(pair[0] or "").strip(), str(pair[1] or "").strip().upper()
            role_hint = str(pair[2]).strip() if len(pair) >= 3 and pair[2] is not None else None
            pol_hint = str(pair[3]).strip() if len(pair) >= 4 and pair[3] is not None else None
            key = (surface.lower(), group)
            if not surface:
                continue
            if key in seen:
                existing = seen[key]
                if _ROLE_MAP.get(str(role_hint or "").upper()) == "primary":
                    existing.role = "primary"
                if existing.polarity is None and pol_hint is not None:
                    existing.polarity = _POLARITY_MAP.get(pol_hint.lower())
                continue
            r = self.resolve_one(
                surface,
                group,
                title=title,
                paragraphs=paragraphs,
                published_at=published_at,
                role_hint=role_hint,
                polarity_hint=pol_hint,
            )
            seen[key] = r
            if report is not None:
                report.add(group, r.in_list)
            out.append(r)
        return out


def reconcile(llm: list[ResolvedEntity], code_ids: set[str]) -> dict[str, str]:
    """Đối chiếu kết quả của mô hình với kết quả của tầng mã tất định.

    Args:
        llm: Danh sách thực thể mô hình nêu, đã tra cứu.
        code_ids: Tập định danh mà tầng mã tất định tìm được.

    Returns:
        Từ điển ánh xạ định danh sang nhãn `BOTH`, `LLM_ONLY` hoặc `CODE_ONLY`.
    """
    llm_ids = {e.entity_id for e in llm if e.entity_id}
    labels: dict[str, str] = {}
    for eid in llm_ids | code_ids:
        if eid in llm_ids and eid in code_ids:
            labels[eid] = "BOTH"
        elif eid in llm_ids:
            labels[eid] = "LLM_ONLY"
        else:
            labels[eid] = "CODE_ONLY"
    return labels


def reconcile_entities(
    llm: list[ResolvedEntity],
    code_detections: list[dict[str, Any]],
    *,
    article_sentiment: str | None = None,
) -> list[dict[str, Any]]:
    """Hợp nhất thực thể từ mô hình và tầng mã tất định kèm vai trò, nguồn gốc và sắc thái riêng.

    Args:
        llm: Danh sách ResolvedEntity đã qua IntentResolver (và KG nếu có).
        code_detections: Danh sách kết quả từ EntityRegistry.detect(title).
        article_sentiment: Sắc thái chung của bài viết để làm mặc định khi thực thể chưa có polarity.

    Returns:
        Danh sách từ điển thực thể hợp nhất phục vụ xuất bản đa phạm vi.
    """
    code_by_id = {d["entity_id"]: d for d in (code_detections or []) if d.get("entity_id")}
    code_ids = set(code_by_id)
    labels = reconcile(llm, code_ids)

    sent_expand = {"pos": "positive", "neg": "negative", "neu": "neutral"}
    default_sent = sent_expand.get(str(article_sentiment or "").lower(), article_sentiment)

    merged: list[dict[str, Any]] = []
    seen_eids: set[str] = set()

    for e in llm or []:
        if not (e.in_list and e.entity_id and e.type):
            continue
        if e.entity_id in seen_eids:
            continue
        seen_eids.add(e.entity_id)
        prov = labels.get(e.entity_id, "LLM_ONLY")
        if e.method == "kg_2hop":
            prov = "KG_2HOP"
        elif e.via_kg and prov == "LLM_ONLY":
            prov = "KG_1HOP"
        ent_sent = sent_expand.get(str(e.polarity or "").lower(), e.polarity) or default_sent
        row: dict[str, Any] = {
            "surface": e.surface,
            "entity_id": e.entity_id,
            "type": e.type,
            "method": e.method,
            "in_list": True,
            "role": e.role or ("primary" if e.in_title else "mentioned"),
            "provenance": prov,
        }
        if ent_sent:
            row["ent_sentiment"] = ent_sent
        if e.via_kg:
            row["via_kg"] = e.via_kg
        merged.append(row)

    for eid, d in code_by_id.items():
        if eid in seen_eids:
            continue
        seen_eids.add(eid)
        row = {
            "surface": d.get("surface") or d.get("code") or eid,
            "entity_id": eid,
            "type": d.get("type") or "TICKER",
            "method": "exact_code" if d.get("via") == "code" else "alias",
            "in_list": True,
            "role": "primary",
            "provenance": "CODE_ONLY",
        }
        if default_sent:
            row["ent_sentiment"] = default_sent
        merged.append(row)

    return merged
