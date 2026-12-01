"""Định nghĩa cấu trúc dữ liệu v2-lean và bộ kiểm định schema cho phản hồi từ LLM."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

try:
    from pydantic import BaseModel, Field, ValidationError
    HAS_PYDANTIC = True
except ImportError:
    HAS_PYDANTIC = False

EVENT_KIND_CODES: tuple[str, ...] = (
    "EARN", "DIV_CAP", "MA_OWN", "OPS_PROJ", "DEBT_CRED", "REG_LEGAL",
    "MGMT_GOV", "MACRO_POL", "ANALYST_REC", "MKT_FLOW", "PR_CSR", "OTHER",
)
HORIZON_CODES: tuple[str, ...] = ("act", "gui", "rec")
IMPLICATION_MIN_CHARS = 40

_EVENT_KIND_PATTERN = "^(" + "|".join(EVENT_KIND_CODES) + ")$"
_HORIZON_PATTERN = "^(" + "|".join(HORIZON_CODES) + ")$"


if HAS_PYDANTIC:
    class StructuredAnalysis(BaseModel):
        """Cấu trúc dữ liệu phân tích chuẩn v2-lean cho tin tức tài chính."""

        summary: str = Field(min_length=1, description="Tóm tắt ngắn gọn nội dung")
        sentiment: str = Field(
            pattern="^(pos|neg|neu)$",
            description="Sắc thái: pos (tích cực), neg (tiêu cực), neu (trung tính)",
        )
        implication: str = Field(
            min_length=IMPLICATION_MIN_CHARS,
            description="Hàm ý tác động tới doanh nghiệp, dòng tiền hoặc thị giá (>= 40 ký tự)",
        )
        key_points: list[str] = Field(
            min_length=1,
            description="Mảng các luận điểm độc lập",
        )
        event_kind: str | None = Field(
            default=None,
            pattern=_EVENT_KIND_PATTERN,
            description="Mã loại sự kiện tùy chọn theo chuẩn ADR 0024",
        )
        horizon: str | None = Field(
            default=None,
            pattern=_HORIZON_PATTERN,
            description="Chân trời thời gian tùy chọn (act, gui, rec)",
        )
else:
    @dataclass
    class StructuredAnalysis:
        """Cấu trúc dữ liệu phân tích chuẩn v2-lean (chế độ dataclass fallback)."""

        summary: str
        sentiment: str
        implication: str
        key_points: list[str]
        event_kind: str | None = None
        horizon: str | None = None

        def model_dump_json(self, indent: int | None = None) -> str:
            """Xuất đối tượng phân tích ra chuỗi JSON định dạng."""
            return json.dumps(asdict(self), ensure_ascii=False, indent=indent)


def extract_json_block(text: str) -> str:
    """Bóc tách chuỗi JSON (object hoặc array) từ khối markdown hoặc văn bản thô.

    Args:
        text: Chuỗi văn bản trả về từ mô hình ngôn ngữ.

    Returns:
        Chuỗi con JSON đã làm sạch để giải mã cú pháp.
    """
    cleaned = (text or "").strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, re.IGNORECASE)
    if match:
        cleaned = match.group(1).strip()

    obj_start = cleaned.find("{")
    arr_start = cleaned.find("[")
    candidates = [idx for idx in (obj_start, arr_start) if idx != -1]
    if not candidates:
        return cleaned

    start = min(candidates)
    closer = "}" if cleaned[start] == "{" else "]"
    end = cleaned.rfind(closer)
    if end > start:
        return cleaned[start:end + 1].strip()
    return cleaned


def validate_structured_output(raw_output: str) -> StructuredAnalysis | None:
    """Xác thực chuỗi phản hồi thô theo hợp đồng dữ liệu JSON v2-lean.

    Args:
        raw_output: Chuỗi phản hồi từ mô hình ngôn ngữ.

    Returns:
        Đối tượng StructuredAnalysis hợp lệ, hoặc None nếu vi phạm hợp đồng.
    """
    json_str = extract_json_block(raw_output)
    try:
        data: dict[str, Any] = json.loads(json_str)
    except json.JSONDecodeError:
        return None

    if not isinstance(data, dict):
        return None

    summary = data.get("summary")
    sentiment = data.get("sentiment")
    implication = data.get("implication")
    key_points = data.get("key_points")
    event_kind = data.get("event_kind")
    horizon = data.get("horizon")

    if not isinstance(summary, str) or not summary.strip():
        return None

    if sentiment not in ("pos", "neg", "neu"):
        return None

    if not isinstance(implication, str) or len(implication.strip()) < IMPLICATION_MIN_CHARS:
        return None

    if not isinstance(key_points, list) or len(key_points) == 0:
        return None

    if not all(isinstance(k, str) and k.strip() for k in key_points):
        return None

    if event_kind is not None and event_kind not in EVENT_KIND_CODES:
        return None

    if horizon is not None and horizon not in HORIZON_CODES:
        return None

    normalized = {
        "summary": summary.strip(),
        "sentiment": sentiment,
        "implication": implication.strip(),
        "key_points": [k.strip() for k in key_points],
        "event_kind": event_kind,
        "horizon": horizon,
    }

    if HAS_PYDANTIC:
        try:
            return StructuredAnalysis.model_validate(normalized)
        except ValidationError:
            return None

    return StructuredAnalysis(**normalized)
