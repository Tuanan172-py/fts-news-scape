"""Phân giải đồ thị tri thức tài chính đa bước (1-hop thực thể ẩn và 2-hop chuỗi giá trị)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.agent.entities import _fold, load_registry, strip_legal_affixes

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_KG_PATH = PROJECT_ROOT / "config" / "entities" / "knowledge_graph.yaml"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

_HONORIFIC_STRIP_RE = re.compile(
    r"^(?:ông|bà|anh|chị|chủ\s+tịch|phó\s+chủ\s+tịch|tổng\s+giám\s+đốc|phó\s+tổng\s+giám\s+đốc"
    r"|tgđ|ceo|cfo|tỷ\s+phú|đại\s+gia|tiến\s+sĩ|ts|thạc\s+sĩ|bầu)\b[\s:.\-]*",
    re.IGNORECASE,
)


def strip_person_honorifics(surface: str) -> str:
    """Loại bỏ danh xưng và chức danh đứng trước tên nhân vật.

    Args:
        surface: Chuỗi tên nhân vật nguyên bản trong văn bản.

    Returns:
        Chuỗi họ tên đã loại bỏ danh xưng.
    """
    s = (surface or "").strip()
    for _ in range(3):
        nxt = _HONORIFIC_STRIP_RE.sub("", s).strip()
        if nxt == s:
            break
        s = nxt
    return s


def _today_vn() -> str:
    """Trả về ngày hiện tại theo múi giờ Việt Nam (UTC+7) định dạng YYYY-MM-DD."""
    return datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d")


def _date_in_range(as_of: str | None, valid_from: str | None, valid_to: str | None) -> bool:
    """Kiểm tra mốc thời gian bài viết có nằm trong khoảng hiệu lực của quan hệ hay không.

    Args:
        as_of: Chuỗi ngày xuất bản bài viết (ISO 8601).
        valid_from: Ngày bắt đầu hiệu lực (YYYY-MM-DD hoặc None).
        valid_to: Ngày kết thúc hiệu lực (YYYY-MM-DD hoặc None).

    Returns:
        True nếu mốc thời gian nằm trong khoảng hiệu lực.
    """
    vf_str = str(valid_from).strip() if valid_from is not None else ""
    vt_str = str(valid_to).strip() if valid_to is not None else ""
    s = str(as_of).strip() if as_of is not None else ""
    if not _ISO_DATE_RE.match(s):
        if vt_str:
            return False
        if vf_str and _ISO_DATE_RE.match(vf_str):
            return _today_vn() >= vf_str[:10]
        return True
    d = s[:10]
    if vf_str and _ISO_DATE_RE.match(vf_str) and d < vf_str[:10]:
        return False
    if vt_str and _ISO_DATE_RE.match(vt_str) and d > vt_str[:10]:
        return False
    return True


class FinancialKG:
    """Đồ thị tri thức tài chính phục vụ phân giải 1-hop và lan truyền chuỗi giá trị 2-hop.

    Attributes:
        doc: Dữ liệu cấu hình đồ thị tri thức đã nạp từ YAML.
    """

    def __init__(self, doc: dict[str, Any] | None = None) -> None:
        """Khởi tạo chỉ mục tra cứu nhanh cho nhân vật, công ty con, dự án và chuỗi giá trị.

        Args:
            doc: Từ điển cấu hình đồ thị tri thức.
        """
        self.doc = doc or {}
        self._person_index: dict[str, dict[str, Any]] = {}
        self._enterprise_index: dict[str, list[tuple[str, str, str | None, str | None]]] = {}
        self._value_chain_by_trigger: dict[str, list[dict[str, Any]]] = {}

        for p in self.doc.get("persons") or []:
            names = [p.get("canonical_name") or ""] + list(p.get("aliases") or [])
            for name in names:
                for cand in (name, strip_person_honorifics(name)):
                    key = _fold(cand)
                    if key:
                        self._person_index.setdefault(key, p)

        for sub in self.doc.get("subsidiaries") or []:
            parent_eid = sub.get("parent_entity_id")
            sub_id = sub.get("id") or "SUB"
            if not parent_eid:
                continue
            vf = sub.get("valid_from")
            vt = sub.get("valid_to")
            entry = (parent_eid, f"kg_1hop:{sub_id}->OWNED_BY->{parent_eid}", vf, vt)
            names = [sub.get("canonical_name") or ""] + list(sub.get("aliases") or [])
            seen_keys: set[str] = set()
            for name in names:
                for cand in (name, strip_legal_affixes(name)):
                    key = _fold(cand)
                    if key and key not in seen_keys:
                        seen_keys.add(key)
                        self._enterprise_index.setdefault(key, []).append(entry)

        for prj in self.doc.get("projects") or []:
            prj_id = prj.get("id") or "PRJ"
            stakeholders = prj.get("stakeholders") or []
            if not stakeholders:
                continue
            primary_stakeholder = stakeholders[0].get("entity_id")
            if not primary_stakeholder:
                continue
            vf = stakeholders[0].get("valid_from") or prj.get("valid_from")
            vt = stakeholders[0].get("valid_to") or prj.get("valid_to")
            entry = (primary_stakeholder, f"kg_1hop:{prj_id}->PROJECT->{primary_stakeholder}", vf, vt)
            names = [prj.get("canonical_name") or ""] + list(prj.get("aliases") or [])
            seen_keys = set()
            for name in names:
                key = _fold(name)
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    self._enterprise_index.setdefault(key, []).append(entry)

        for edge in self.doc.get("value_chain_edges") or []:
            trig = edge.get("trigger_id")
            impacts = list(edge.get("impacts") or [])
            if trig and impacts:
                self._value_chain_by_trigger[str(trig)] = impacts

    def resolve_person(
        self, surface: str, *, as_of: str | None = None
    ) -> tuple[str | None, str | None]:
        """Phân giải bề mặt tên nhân vật sang mã cổ phiếu niêm yết tại thời điểm bài viết.

        Args:
            surface: Chuỗi tên nhân vật trong bài viết.
            as_of: Ngày xuất bản bài viết (YYYY-MM-DD hoặc ISO).

        Returns:
            Cặp (entity_id, chuỗi mô tả đường dẫn KG) hoặc (None, None) nếu không khớp.
        """
        cleaned = strip_person_honorifics(surface)
        for cand in (surface, cleaned):
            key = _fold(cand)
            if not key:
                continue
            person = self._person_index.get(key)
            if not person:
                continue
            pid = person.get("id") or "PER"
            for r in person.get("roles") or []:
                if _date_in_range(as_of, r.get("valid_from"), r.get("valid_to")):
                    eid = r.get("entity_id")
                    role_name = r.get("role") or "Role"
                    if eid:
                        return str(eid), f"kg_1hop:{pid}->HOLDS_ROLE({role_name})->{eid}"
        return None, None

    def resolve_enterprise(
        self, surface: str, *, as_of: str | None = None
    ) -> tuple[str | None, str | None]:
        """Phân giải tên công ty con chưa niêm yết hoặc dự án trọng điểm sang mã cổ phiếu mẹ.

        Args:
            surface: Chuỗi bề mặt thương hiệu con hoặc tên dự án.
            as_of: Ngày xuất bản bài viết phục vụ kiểm tra hiệu lực thời gian.

        Returns:
            Cặp (entity_id, chuỗi mô tả đường dẫn KG) hoặc (None, None) nếu không khớp.
        """
        for cand in (surface, strip_legal_affixes(surface)):
            key = _fold(cand)
            if not key:
                continue
            for parent_eid, via_kg, vf, vt in self._enterprise_index.get(key) or ():
                if _date_in_range(as_of, vf, vt):
                    return parent_eid, via_kg
        return None, None

    def propagate_value_chain(
        self,
        direct_entity_ids: set[str],
        *,
        shock_polarity: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lan truyền tác động 2-hop từ cú sốc vĩ mô hoặc hàng hóa sang các mã cổ phiếu nhạy cảm.

        Args:
            direct_entity_ids: Tập mã thực thể 1-hop đã nhận diện trực tiếp trong bài.
            shock_polarity: Sắc thái của cú sốc gốc ('pos', 'neg', 'neu', 'positive', 'negative', 'neutral').

        Returns:
            Danh sách các thực thể chịu tác động bậc 2 kèm chiều hướng sắc thái kỳ vọng và cơ chế.
        """
        pol_map = {"pos": 1, "positive": 1, "+": 1, "neg": -1, "negative": -1, "-": -1, "neu": 0, "neutral": 0, "0": 0}
        shock_sign = pol_map.get(str(shock_polarity or "pos").strip().lower(), 1)

        out: list[dict[str, Any]] = []
        seen_targets: set[str] = set(direct_entity_ids)
        for trig in sorted(direct_entity_ids):
            impacts = self._value_chain_by_trigger.get(trig) or []
            for imp in impacts:
                target_eid = imp.get("entity_id")
                if not target_eid or target_eid in seen_targets:
                    continue
                elast = int(imp.get("elasticity_sign", 1))
                prod = shock_sign * elast
                exp_pol = "pos" if prod > 0 else ("neg" if prod < 0 else "neu")
                seen_targets.add(target_eid)
                out.append({
                    "entity_id": target_eid,
                    "hop": 2,
                    "via_trigger": trig,
                    "elasticity_sign": elast,
                    "expected_polarity": exp_pol,
                    "sensitivity": imp.get("sensitivity", "medium"),
                    "mechanism": imp.get("mechanism", ""),
                    "via_kg": f"kg_2hop:{trig}->INPUT_COST_EXPOSURE({elast:+d})->{target_eid}",
                })
        return out


KnowledgeGraphResolver = FinancialKG


@lru_cache(maxsize=1)
def load_kg(path: Path | None = None) -> FinancialKG:
    """Nạp và lưu đệm thể hiện FinancialKG từ tệp YAML cấu hình chuẩn.

    Args:
        path: Đường dẫn tệp YAML tùy chọn. Mặc định dùng config/entities/knowledge_graph.yaml.

    Returns:
        Thể hiện FinancialKG đã khởi tạo chỉ mục.
    """
    p = Path(path) if path else DEFAULT_KG_PATH
    if not p.exists():
        return FinancialKG({})
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        doc = {}
    return FinancialKG(doc)


def expand_kg_entities(
    resolved: list[Any],
    *,
    title: str = "",
    paragraphs: list[str] | None = None,
    article_sentiment: str | None = None,
    as_of: str | None = None,
    kg: FinancialKG | None = None,
    registry: Any | None = None,
) -> list[Any]:
    """Bổ sung phân giải 1-hop và lan truyền chuỗi giá trị 2-hop cho danh sách thực thể.

    Args:
        resolved: Danh sách các đối tượng ResolvedEntity từ IntentResolver.
        title: Tiêu đề bài viết.
        paragraphs: Danh sách đoạn văn bài viết.
        article_sentiment: Sắc thái chung của bài viết ('pos'|'neg'|'neu' hoặc 'positive'|'negative'|'neutral').
        as_of: Ngày xuất bản bài viết phục vụ kiểm tra hiệu lực thời gian.
        kg: Thể hiện FinancialKG tùy chọn.
        registry: Thể hiện EntityRegistry tùy chọn.

    Returns:
        Danh sách ResolvedEntity đã được làm giàu thêm các thực thể 1-hop và 2-hop từ KG.
    """
    _ = (title, paragraphs)
    from src.agent.intent_resolve import ResolvedEntity

    kg_inst = kg or load_kg()
    if registry is None:
        try:
            registry = load_registry()
        except Exception:
            registry = None

    out: list[Any] = []
    direct_ids: set[str] = set()

    for item in resolved or []:
        if getattr(item, "in_list", False) and getattr(item, "entity_id", None):
            direct_ids.add(item.entity_id)
            out.append(item)
            continue

        surf = getattr(item, "surface", "")
        grp = getattr(item, "group", "")
        eid = via = None
        if grp == "PER":
            eid, via = kg_inst.resolve_person(surf, as_of=as_of)
        elif grp in ("COM", "TIC"):
            eid, via = kg_inst.resolve_enterprise(surf, as_of=as_of)

        if eid and (registry is None or registry.get(eid) is not None):
            etype = registry.get(eid)["type"] if registry and registry.get(eid) else "TICKER"
            item.entity_id = eid
            item.type = etype
            item.method = "alias"
            item.in_list = True
            item.via_kg = via
            direct_ids.add(eid)
        out.append(item)

    propagated = kg_inst.propagate_value_chain(direct_ids, shock_polarity=article_sentiment)
    for prop in propagated:
        target_eid = prop["entity_id"]
        if registry is not None and registry.get(target_eid) is None:
            continue
        code = target_eid.split(":", 1)[-1]
        out.append(
            ResolvedEntity(
                surface=code,
                group="TIC",
                entity_id=target_eid,
                type="TICKER",
                method="kg_2hop",
                in_list=True,
                in_title=False,
                role="mentioned",
                polarity=prop["expected_polarity"],
                via_kg=prop["via_kg"],
            )
        )
    return out
