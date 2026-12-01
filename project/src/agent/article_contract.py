"""Hợp đồng đầu ra của article-processor: nguồn hằng số, bộ bóc vỏ và bộ kiểm dùng chung mọi provider."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "article-compact-v2.schema.json"
CONTRACT_VERSION = "article-compact-v2"


def _load_schema() -> dict:
    """Nạp lược đồ bản ghi gọn từ tệp nguồn chân lý.

    Returns:
        Từ điển JSON Schema của bản ghi gọn.
    """
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


SCHEMA = _load_schema()
_REC = SCHEMA["$defs"]["record"]["properties"]

REQUIRED_KEYS = tuple(SCHEMA["$defs"]["record"]["required"])
OPTIONAL_KEYS = ("ek", "hz", "qf")
ALLOWED_KEYS = frozenset(REQUIRED_KEYS) | frozenset(OPTIONAL_KEYS)

GROUP_CODES = tuple(_REC["e"]["items"]["prefixItems"][1]["enum"])
ROLE_CODES = tuple(_REC["e"]["items"]["prefixItems"][2]["enum"])
ENTITY_POLARITY_CODES = tuple(_REC["e"]["items"]["prefixItems"][3]["enum"])

SENTIMENT_CODES = tuple(_REC["sn"]["enum"])
TIME_CODES = tuple(_REC["ts"]["enum"])
EVENT_KIND_CODES = tuple(_REC["ek"]["enum"])
HORIZON_CODES = tuple(_REC["hz"]["enum"])
QF_METRIC_CODES = tuple(_REC["qf"]["items"]["prefixItems"][1]["enum"])
QF_MAX = int(_REC["qf"]["maxItems"])

K_MIN, K_MAX = _REC["k"]["minItems"], _REC["k"]["maxItems"]
C_MIN, C_MAX = _REC["c"]["minItems"], _REC["c"]["maxItems"]
IM_MIN_CHARS = _REC["im"]["minLength"]

# Tham số lấy mẫu chuẩn (ADR 0017 D5). Provider không hỗ trợ tham số nào thì ghi
# `unsupported` vào meta thay vì tự đổi giá trị.
SAMPLING = {"temperature": 0, "seed": 20261005}

MIN_CITATION_CHARS = 20
MAX_SUMMARY_SENTENCES = 3

SENTIMENT_MAP = {"pos": "positive", "neg": "negative", "neu": "neutral"}
TIME_MAP = {"urg": "urgent", "today": "today", "week": "this_week",
            "month": "this_month", "arch": "archive"}
ROLE_MAP = {"P": "primary", "M": "mentioned", "PRIMARY": "primary", "MENTIONED": "mentioned"}
ENTITY_POLARITY_MAP = {
    "+": "positive", "-": "negative", "0": "neutral",
    "pos": "positive", "neg": "negative", "neu": "neutral",
    "positive": "positive", "negative": "negative", "neutral": "neutral",
}
POLARITY_NORMALIZE = {
    "+": "+", "-": "-", "0": "0",
    "pos": "+", "neg": "-", "neu": "0",
    "positive": "+", "negative": "-", "neutral": "0",
}
PR_NOISE_EVENT_KINDS: frozenset[str] = frozenset({"PR_CSR", "PR_BRANDING"})

EK_WEIGHTS: dict[str, float] = {
    "EARN": 0.85,
    "DIV_CAP": 0.80,
    "MA_OWN": 0.85,
    "OPS_PROJ": 0.75,
    "DEBT_CRED": 0.80,
    "REG_LEGAL": 0.90,
    "MGMT_GOV": 0.65,
    "MACRO_POL": 0.80,
    "ANALYST_REC": 0.55,
    "MKT_FLOW": 0.25,
    "PR_CSR": 0.05,
    "OTHER": 0.20,
}
TS_WEIGHTS: dict[str, float] = {
    "urg": 1.00, "urgent": 1.00,
    "today": 0.85,
    "week": 0.55, "this_week": 0.55,
    "month": 0.35, "this_month": 0.35,
    "arch": 0.15, "archive": 0.15,
}

_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+(?=[A-ZÀ-ỸĐ])")
_VIETNAMESE_DIACRITICS_RE = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]",
    re.IGNORECASE,
)
_NUMERIC_VALUE_RE = re.compile(r"([+-]?\d+(?:[.,]\d+)*)")


def parse_vn_numeric_value(span: str) -> float | None:
    """Chuyển đổi chuỗi số liệu tài chính tiếng Việt sang giá trị số thực chuẩn hóa.

    Args:
        span: Chuỗi số liệu nguyên văn (ví dụ: '3.200 tỷ đồng', '14,1%', '1.500 đồng/cp').

    Returns:
        Giá trị số thực đã nhân hệ số đơn vị (tỷ = 1e9, triệu = 1e6, nghìn = 1e3) hoặc None.
    """
    raw = (span or "").strip()
    if not raw:
        return None
    m = _NUMERIC_VALUE_RE.search(raw)
    if not m:
        return None
    num_tok = m.group(1)
    if "." in num_tok and "," in num_tok:
        norm_tok = num_tok.replace(".", "").replace(",", ".")
    elif "." in num_tok:
        parts = num_tok.lstrip("+-").split(".")
        if len(parts) > 1 and all(len(p) == 3 for p in parts[1:]):
            norm_tok = num_tok.replace(".", "")
        else:
            norm_tok = num_tok
    elif "," in num_tok:
        norm_tok = num_tok.replace(",", ".")
    else:
        norm_tok = num_tok
    try:
        val = float(norm_tok)
    except ValueError:
        return None
    lower = raw.lower()
    if "nghìn tỷ" in lower or "ngàn tỷ" in lower:
        val *= 1e12
    elif "tỷ" in lower:
        val *= 1e9
    elif "triệu" in lower:
        val *= 1e6
    elif "nghìn" in lower or "ngàn" in lower:
        val *= 1e3
    return round(val, 4)


def unwrap_sentiment(val: Any) -> str:
    """Chuẩn hóa giá trị sentiment từ chuỗi phẳng v2-lean hoặc từ điển v1.

    Args:
        val: Giá trị sentiment thô (chuỗi hoặc từ điển chứa khóa `polarity`/`overall`).

    Returns:
        Chuỗi sentiment đã loại khoảng trắng hai đầu, hoặc chuỗi rỗng nếu không hợp lệ.
    """
    if isinstance(val, dict):
        raw = val.get("polarity")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            raw = val.get("overall")
        val = raw
    if isinstance(val, str):
        return val.strip()
    return ""


def safe_catalyst_score(val: Any) -> float | None:
    """Kiểm tra và chuyển đổi điểm catalyst_score thành số thực hữu hạn, loại trừ bool.

    Args:
        val: Giá trị điểm xúc tác thô.

    Returns:
        Giá trị float hợp lệ, hoặc None nếu giá trị là bool, không phải số hoặc không hữu hạn.
    """
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    if not math.isfinite(fval):
        return None
    return fval


def compute_catalyst_score(
    record: dict,
    *,
    n_sources: int = 1,
    has_primary_entity: bool = True,
) -> float:
    """Tính điểm chất xúc tác định giá tất định (0 token) từ phân loại sự kiện và số liệu.

    Args:
        record: Bản ghi gọn hoặc bản ghi mở rộng chứa thông tin sự kiện.
        n_sources: Số nguồn báo độc lập cùng đưa tin về câu chuyện.
        has_primary_entity: Cờ xác nhận bài viết có thực thể đóng vai trò chính.

    Returns:
        Điểm chất xúc tác trong đoạn [0.0, 1.0]; tin PR_CSR luôn bị chặn trần <= 0.15.
    """
    ek = str(record.get("ek") or record.get("event_kind") or "OTHER").strip().upper()
    ts = str(record.get("ts") or record.get("time_sensitivity") or "week").strip().lower()
    qf = record.get("qf") if "qf" in record else record.get("quant_facts")
    has_qf = bool(qf)

    ek_w = EK_WEIGHTS.get(ek, 0.45)
    ts_w = TS_WEIGHTS.get(ts, 0.55)
    spread_bonus = 0.10 * min(1.0, math.log(max(1, int(n_sources))) / math.log(6))
    qf_bonus = 0.15 if has_qf else 0.0
    prim_bonus = 0.05 if has_primary_entity else 0.0

    if ek in PR_NOISE_EVENT_KINDS:
        pr_w = EK_WEIGHTS.get("PR_CSR", 0.05)
        return round(min(0.15, pr_w * ts_w + spread_bonus * 0.5), 3)

    raw_score = ek_w * ts_w + qf_bonus + spread_bonus + prim_bonus
    return round(max(0.0, min(1.0, raw_score)), 3)


def has_vietnamese_diacritics(text: str) -> bool:
    """Kiểm chuỗi có chứa ít nhất một ký tự tiếng Việt có dấu.

    Args:
        text: Chuỗi cần kiểm.

    Returns:
        True khi có ký tự có dấu.
    """
    return bool(_VIETNAMESE_DIACRITICS_RE.search(text or ""))


def unwrap_tool_envelope(text: str) -> str:
    """Bóc lớp vỏ kết quả công cụ của DSH để lấy đúng phần văn bản mô hình trả về.

    Args:
        text: Nội dung thô của tệp đầu ra.

    Returns:
        Phần văn bản mô hình trả về, hoặc nguyên chuỗi vào khi không có lớp vỏ.
    """
    stripped = (text or "").strip()
    if not stripped.startswith("{"):
        return text
    try:
        env = json.loads(stripped)
    except json.JSONDecodeError:
        return text
    if not isinstance(env, dict):
        return text
    out = env.get("output")
    if isinstance(out, list):
        parts = [str(o.get("text", "")) for o in out
                 if isinstance(o, dict) and o.get("type") == "text"]
        if parts:
            return "".join(parts)
    for key in ("text", "content"):
        if isinstance(env.get(key), str):
            return env[key]
    return text


def _strip_transport(text: str) -> str:
    """Bỏ vỏ truyền tải: envelope vendor, rào mã và lời dẫn trước mảng JSON.

    Args:
        text: Nội dung thô do mô hình trả về.

    Returns:
        Chuỗi bắt đầu tại dấu `[` đầu tiên khi có lời dẫn phía trước.
    """
    cleaned = unwrap_tool_envelope(text).strip()
    if cleaned.startswith("```"):
        lines = [ln for ln in cleaned.splitlines() if not ln.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("[")
    if start > 0:
        cleaned = cleaned[start:]
    return cleaned


def transport_flags(text: str) -> dict[str, int]:
    """Đếm các dạng vỏ truyền tải có trong đầu ra thô.

    Args:
        text: Nội dung thô do mô hình trả về.

    Returns:
        Bộ đếm `envelope`, `fence`, `prose_prefix`, mỗi khoá bằng 0 hoặc 1.
    """
    raw = (text or "").strip()
    unwrapped = unwrap_tool_envelope(text or "").strip()
    flags = {"envelope": int(unwrapped != raw), "fence": 0, "prose_prefix": 0}
    if unwrapped.startswith("```"):
        flags["fence"] = 1
        unwrapped = "\n".join(ln for ln in unwrapped.splitlines()
                              if not ln.strip().startswith("```")).strip()
    if unwrapped.find("[") > 0:
        flags["prose_prefix"] = 1
    return flags


def salvage_records(text: str) -> tuple[list[dict], int]:
    """Bóc các bản ghi khỏi đầu ra của mô hình, chịu được đầu ra hỏng.

    Args:
        text: Nội dung thô do mô hình trả về.

    Returns:
        Cặp gồm danh sách bản ghi lấy được và số phần tử hỏng không cứu được.
    """
    if not text:
        return [], 0
    cleaned = _strip_transport(text)

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return [r for r in parsed if isinstance(r, dict)], 0
        if isinstance(parsed, dict):
            return [parsed], 0
    except json.JSONDecodeError:
        pass

    records: list[dict] = []
    broken = 0
    depth = 0
    buf: list[str] = []
    in_str = False
    escape = False
    for ch in cleaned:
        if depth:
            buf.append(ch)
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            if depth == 0:
                buf = ["{"]
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads("".join(buf))
                    if isinstance(obj, dict):
                        records.append(obj)
                    else:
                        broken += 1
                except json.JSONDecodeError:
                    broken += 1
                buf = []
    if depth > 0:
        broken += 1
    return records, broken


@dataclass
class BatchResult:
    """Kết quả kiểm một lô đầu ra theo hợp đồng.

    Attributes:
        records: Bản ghi hợp lệ đã chuẩn hoá, khoá là chỉ số bài.
        errors: Mã lỗi của từng bài bị từ chối, khoá là chỉ số bài.
        counters: Bộ đếm vỏ truyền tải, phần tử hỏng, chuẩn hoá cơ học và cảnh báo.
    """

    records: dict[int, dict] = field(default_factory=dict)
    errors: dict[int, list[str]] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)


def _count_sentences(text: str) -> int:
    """Đếm số câu của một đoạn tóm tắt theo dấu kết câu đứng trước chữ hoa.

    Args:
        text: Chuỗi tóm tắt.

    Returns:
        Số câu ước lượng, tối thiểu 1 khi chuỗi không rỗng.
    """
    return len(_SENTENCE_BREAK.split(text.strip())) if text.strip() else 0


def _is_int(value: Any) -> bool:
    """Kiểm giá trị là số nguyên thật, loại trừ kiểu logic.

    Args:
        value: Giá trị cần kiểm.

    Returns:
        True khi là `int` và không phải `bool`.
    """
    return isinstance(value, int) and not isinstance(value, bool)


def resolve_qf_target(p_idx: Any, title: str, paragraphs: list[str]) -> str | None:
    """Phân giải chuỗi văn bản đích để đối chiếu căn cứ nguyên văn cho `quant_facts`.

    Args:
        p_idx: Chỉ số đoạn văn (`-1` cho tiêu đề, `0..n-1` cho đoạn thân bài).
        title: Tiêu đề bài viết.
        paragraphs: Danh sách đoạn văn thân bài của bài viết.

    Returns:
        Chuỗi văn bản đích hợp lệ để đối chiếu, hoặc None nếu chỉ số không hợp lệ
        hoặc tiêu đề rỗng khi `p_idx == -1`.
    """
    if not _is_int(p_idx):
        return None
    if p_idx == -1:
        return title if bool((title or "").strip()) else None
    paras = paragraphs or []
    if 0 <= p_idx < len(paras):
        return paras[p_idx] or ""
    return None


def eligible_citation_paragraphs(paragraphs: list[str] | None) -> list[str]:
    """Lọc các đoạn văn duy nhất đủ độ dài trích dẫn theo đúng thứ tự xuất hiện đầu tiên.

    Args:
        paragraphs: Danh sách đoạn văn của bài viết.

    Returns:
        Danh sách các đoạn văn không trùng lặp đạt ngưỡng `MIN_CITATION_CHARS`.
    """
    seen: set[str] = set()
    out: list[str] = []
    for p in paragraphs or []:
        if p and len(p) >= MIN_CITATION_CHARS and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def validate_record(rec: dict, paragraphs: list[str],
                    counters: dict[str, int] | None = None,
                    title: str = "") -> tuple[dict | None, list[str]]:
    """Kiểm một bản ghi gọn và chuẩn hoá về dạng chuẩn (hỗ trợ cả v2 2-tuple và v3 4-tuple/ek/hz/qf).

    Args:
        rec: Bản ghi do mô hình phát.
        paragraphs: Các đoạn `p` của bài trong packet.
        counters: Bộ đếm cộng dồn cho chuẩn hoá và cảnh báo.
        title: Tiêu đề bài, dùng kiểm bảo toàn dấu tiếng Việt và đối chiếu qf tiêu đề.

    Returns:
        Cặp (bản ghi chuẩn hoá hoặc None, danh sách mã lỗi). Danh sách rỗng khi hợp lệ.
    """
    cnt = counters if counters is not None else {}
    errs: list[str] = []

    for key in rec:
        if key not in ALLOWED_KEYS:
            errs.append(f"unknown_key:{key}")
    for key in REQUIRED_KEYS:
        if key not in rec:
            errs.append(f"missing:{key}")
    if errs:
        return None, errs

    entities: list[list[str]] = []
    seen: set[tuple[str, str]] = set()
    if not isinstance(rec["e"], list):
        errs.append("type:e")
    else:
        for pair in rec["e"]:
            if (not isinstance(pair, (list, tuple)) or len(pair) not in (2, 4)
                    or not all(isinstance(x, str) for x in pair) or not pair[0].strip()):
                errs.append("shape:e")
                break
            surface, group = pair[0].strip(), pair[1].strip().upper()
            if pair[1] != group or group not in GROUP_CODES:
                errs.append(f"enum:e.group:{pair[1]}")
                break
            if len(pair) == 4:
                role_raw = pair[2].strip().upper()
                if role_raw not in ROLE_CODES:
                    errs.append(f"enum:e.role:{pair[2]}")
                    break
                pol_raw = pair[3].strip().lower()
                if pol_raw not in POLARITY_NORMALIZE:
                    errs.append(f"enum:e.polarity:{pair[3]}")
                    break
                entry = [surface, group, role_raw, POLARITY_NORMALIZE[pol_raw]]
            else:
                entry = [surface, group]
            key = (surface.lower(), group)
            if key in seen:
                cnt["dedup_entity"] = cnt.get("dedup_entity", 0) + 1
                continue
            seen.add(key)
            entities.append(entry)
        entities.sort(key=lambda p: (GROUP_CODES.index(p[1]), p[0]))

    summary = rec["s"]
    if not isinstance(summary, str) or not summary.strip():
        errs.append("type:s")
    elif _count_sentences(summary) > MAX_SUMMARY_SENTENCES:
        cnt["warn_summary_sentences"] = cnt.get("warn_summary_sentences", 0) + 1

    points = rec["k"]
    if not isinstance(points, list) or not all(isinstance(x, str) and x.strip() for x in points):
        errs.append("type:k")
    elif not K_MIN <= len(points) <= K_MAX:
        errs.append(f"count:k:{len(points)}")

    implication = rec["im"]
    if not isinstance(implication, str):
        errs.append("type:im")
    elif len(implication.strip()) < IM_MIN_CHARS:
        errs.append("short:im")

    if rec["sn"] not in SENTIMENT_CODES:
        errs.append(f"enum:sn:{rec['sn']!r}")
    if rec["ts"] not in TIME_CODES:
        errs.append(f"enum:ts:{rec['ts']!r}")

    cited: list[int] = []
    raw_c = rec["c"]
    if not isinstance(raw_c, list) or not all(_is_int(x) for x in raw_c):
        errs.append("type:c")
    else:
        eligible = {n for n, p in enumerate(paragraphs) if len(p or "") >= MIN_CITATION_CHARS}
        unique_eligible = eligible_citation_paragraphs(paragraphs)
        for idx in raw_c:
            if idx not in eligible:
                errs.append(f"range:c:{idx}")
                break
        else:
            cited = sorted(set(raw_c))
            if len(cited) != len(raw_c):
                cnt["dedup_c"] = cnt.get("dedup_c", 0) + 1
            need = min(C_MIN, len(unique_eligible))
            unique_cited = {paragraphs[idx] for idx in cited}
            if len(unique_cited) < need:
                errs.append(f"count:c:{len(unique_cited)}")
            elif len(cited) > C_MAX:
                errs.append(f"count:c:{len(cited)}")

    ek_val: str | None = None
    if "ek" in rec and rec["ek"] is not None:
        if not isinstance(rec["ek"], str) or rec["ek"] not in EVENT_KIND_CODES:
            errs.append(f"enum:ek:{rec['ek']!r}")
        else:
            ek_val = rec["ek"]

    hz_val: str | None = None
    if "hz" in rec and rec["hz"] is not None:
        if not isinstance(rec["hz"], str) or rec["hz"] not in HORIZON_CODES:
            errs.append(f"enum:hz:{rec['hz']!r}")
        else:
            hz_val = rec["hz"]

    qf_clean: list[list[Any]] | None = None
    if "qf" in rec and rec["qf"] is not None:
        raw_qf = rec["qf"]
        if not isinstance(raw_qf, list):
            errs.append("type:qf")
        elif len(raw_qf) > QF_MAX:
            errs.append(f"count:qf:{len(raw_qf)}")
        else:
            qf_clean = []
            for item in raw_qf:
                if (not isinstance(item, (list, tuple)) or len(item) != 4
                        or not _is_int(item[0]) or not isinstance(item[1], str)
                        or not isinstance(item[2], str) or not item[2].strip()
                        or not isinstance(item[3], str)):
                    errs.append("shape:qf")
                    break
                p_idx, metric_raw, span_raw, delta_raw = item[0], item[1].strip().upper(), item[2].strip(), item[3].strip()
                if metric_raw not in QF_METRIC_CODES:
                    errs.append(f"enum:qf.metric:{item[1]}")
                    break
                target_text = resolve_qf_target(p_idx, title, paragraphs)
                if target_text is not None and span_raw in target_text:
                    qf_clean.append([p_idx, metric_raw, span_raw, delta_raw])
                else:
                    cnt["dropped_ungrounded_qf"] = cnt.get("dropped_ungrounded_qf", 0) + 1

    if not errs and (has_vietnamese_diacritics(title)
                     or any(has_vietnamese_diacritics(p) for p in paragraphs[:3])):
        if not has_vietnamese_diacritics(summary) and not has_vietnamese_diacritics(implication):
            errs.append("lost_diacritics")

    if errs:
        return None, errs
    out_rec: dict[str, Any] = {
        "i": rec["i"],
        "e": entities,
        "s": summary.strip(),
        "k": [x.strip() for x in points],
        "im": implication.strip(),
        "sn": rec["sn"],
        "ts": rec["ts"],
        "c": cited,
    }
    if ek_val is not None:
        out_rec["ek"] = ek_val
    if hz_val is not None:
        out_rec["hz"] = hz_val
    if qf_clean is not None:
        out_rec["qf"] = qf_clean
    return out_rec, []


def parse_and_validate(text: str, packet: dict) -> BatchResult:
    """Bóc và kiểm một lô đầu ra thô theo hợp đồng, dùng chung cho mọi provider.

    Args:
        text: Nội dung thô do provider trả về.
        packet: Packet đã gửi, có khoá `a` là danh sách bài `{"i", "t", "p"}`.

    Returns:
        Kết quả gồm bản ghi hợp lệ theo chỉ số bài, mã lỗi theo bài và bộ đếm.
    """
    result = BatchResult()
    cnt = result.counters
    cnt.update(transport_flags(text))
    raw_records, broken = salvage_records(text)
    cnt["broken"] = broken
    cnt["raw_records"] = len(raw_records)

    articles = {a["i"]: a for a in (packet.get("a") or []) if _is_int(a.get("i"))}
    seen_ids: set[int] = set()
    duplicated: set[int] = set()
    last_i = -1
    for rec in raw_records:
        rid = rec.get("i")
        if not _is_int(rid):
            cnt["no_i"] = cnt.get("no_i", 0) + 1
            continue
        if rid not in articles:
            cnt["unknown_i"] = cnt.get("unknown_i", 0) + 1
            continue
        if rid < last_i:
            cnt["unordered_i"] = cnt.get("unordered_i", 0) + 1
        last_i = max(last_i, rid)
        if rid in seen_ids:
            duplicated.add(rid)
            continue
        seen_ids.add(rid)
        clean, errs = validate_record(rec, articles[rid].get("p") or [], cnt,
                                      articles[rid].get("t") or "")
        if errs:
            result.errors[rid] = errs
        else:
            result.records[rid] = clean

    for rid in duplicated:
        result.records.pop(rid, None)
        result.errors[rid] = ["dup_i"]
    result.records = dict(sorted(result.records.items()))
    return result


def validate_response(text: str, packet_items: list[dict]) -> BatchResult:
    """Bóc và kiểm phản hồi thô của một lượt gọi, cho các runner có sẵn danh sách bài.

    Args:
        text: Nội dung thô do provider trả về.
        packet_items: Danh sách bài `{"i", "t", "p"}` đã gửi.

    Returns:
        Kết quả kiểm lô, xem :func:`parse_and_validate`.
    """
    return parse_and_validate(text, {"a": packet_items})


def result_meta(result: BatchResult) -> dict[str, Any]:
    """Dựng phần meta của hợp đồng để ghi vào tệp meta của lô.

    Args:
        result: Kết quả kiểm lô.

    Returns:
        Từ điển gồm phiên bản hợp đồng, bộ đếm vỏ và chuẩn hoá, danh sách bài bị từ chối.
    """
    return {
        "contract_version": CONTRACT_VERSION,
        "transport": result.counters,
        "domain_errors": [f"i={i}: {','.join(codes)}" for i, codes in sorted(result.errors.items())],
    }


def build_user_message(task_text: str) -> str:
    """Dựng tin nhắn người dùng gửi cho mọi provider từ nội dung tệp packet.

    Args:
        task_text: Nội dung nguyên văn của tệp `.task.json`.

    Returns:
        Chuỗi gửi làm tin nhắn người dùng.
    """
    return task_text


def request_meta(provider: str, model: str, *, sampling: dict[str, Any],
                 prefix_sha256: str = "") -> dict[str, Any]:
    """Dựng phần meta mô tả lượt gọi để ghi vào tệp meta của lô.

    Args:
        provider: Tên provider (`agy`, `openrouter`, `opencode-native`, `dsh`).
        model: Tên mô hình đã dùng.
        sampling: Tham số lấy mẫu thực tế đã gửi, hoặc giá trị `unsupported`.
        prefix_sha256: Băm SHA256 của prefix hệ thống đã gửi.

    Returns:
        Từ điển các khoá nhà cung cấp, mô hình, tham số và băm prefix.
    """
    return {
        "agent_provider": provider,
        "model_used": model,
        "sampling": sampling,
        "prefix_sha256": prefix_sha256,
    }
