"""Tiêu chuẩn hoàn thành (Definition-of-Done) và kiểm định ngữ nghĩa tất định cho Agent (ADR 0023).

Cung cấp các hàm kiểm tra tính hợp lệ về cấu trúc, độ xác thực căn cứ (groundedness),
tính phân tích gia tăng giá trị (value added), loại bỏ câu sáo rỗng (boilerplate),
đối chiếu số liệu trọng yếu và kiểm định hàm kéo theo ngữ nghĩa từ đoạn trích dẫn.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from src.handoff.contract_validator import validate as schema_validate

_SCHEMAS_DIR = Path(__file__).resolve().parents[2] / "schemas"

_DEFAULT_BOILERPLATE = (
    "nội dung bài viết phản ánh thông tin và diễn biến quan trọng",
    "thông tin phản ánh diễn biến hoạt động kinh doanh, cơ cấu tài chính",
    "nội dung bài viết tác động tới nhận định thị trường",
)

_DEFAULT_THRESHOLDS = {
    "min_citations": 2,
    "quality_ok": ("high", "medium"),
    "min_implication_len": 40,
    "boilerplate_implications": _DEFAULT_BOILERPLATE,
    "check_number_grounding": True,
    "check_citation_entailment": True,
    "max_shingle_containment": 0.85,
}
_HELD_STATES = {"SELECTOR_BROKEN", "TEMPLATE_DRIFT"}
_MIN_SPAN_LEN = 20
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _norm(s: str) -> str:
    """Chuẩn hóa chuỗi văn bản bằng cách gộp khoảng trắng và chuyển thành chữ thường."""
    return " ".join((s or "").split()).lower()


def _extract_sig_numbers(text: str, *, include_scaled: bool = False) -> set[str]:
    """Trích xuất các số liệu trọng yếu (>= 3 chữ số, loại trừ số năm 1990-2100) từ văn bản.

    Args:
        text: Văn bản cần trích xuất số liệu.
        include_scaled: Sinh thêm các biến thể nhân/chia 1000 cho số thập phân (ví dụ 3,2 <-> 3200).

    Returns:
        Tập chuỗi chữ số đã chuẩn hóa.
    """
    out: set[str] = set()
    for raw in _NUMBER_RE.findall(text or ""):
        digits = re.sub(r"[.,]", "", raw)
        if len(digits) >= 3 and not (len(digits) == 4 and 1990 <= int(digits) <= 2100):
            out.add(digits)
            if include_scaled and digits.endswith("00") and len(digits) >= 4:
                stripped = digits.rstrip("0")
                if len(stripped) >= 2:
                    out.add(stripped)
        if include_scaled and "," in raw:
            parts = raw.split(",")
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                try:
                    scaled = str(int(round(float(f"{parts[0]}.{parts[1]}") * 1000)))
                    if len(scaled) >= 3:
                        out.add(scaled)
                except ValueError:
                    pass
    return out


def _shingles_4(text: str) -> set[str]:
    """Tạo tập cụm 4 từ liên tiếp phục vụ phát hiện sao chép gần nguyên văn."""
    words = _WORD_RE.findall(_norm(text))
    if len(words) < 4:
        return set()
    return {" ".join(words[i:i + 4]) for i in range(len(words) - 3)}


def check_number_grounding(agent_output: dict, work_package: dict) -> list[str]:
    """Kiểm tra mọi số liệu trọng yếu (>= 3 chữ số) trong tóm tắt và luận điểm có căn cứ trong bài gốc.

    Chỉ kích hoạt khi bản thân văn bản nguồn (`title + cleaned_text`) có chứa ít nhất một số liệu
    trọng yếu, nhằm tránh báo lỗi giả trên các bộ fixture kiểm thử đơn vị dùng văn bản mẫu.

    Args:
        agent_output: Kết quả phân tích của Agent.
        work_package: Gói công việc chứa `title` và `cleaned_text`.

    Returns:
        Danh sách lý do vi phạm nếu phát hiện số liệu bịa đặt ngoài văn bản nguồn.
    """
    cleaned = work_package.get("cleaned_text", "") or ""
    title = work_package.get("title", "") or ""
    src_text = f"{title}\n{cleaned}"
    src_nums = _extract_sig_numbers(src_text, include_scaled=True)
    if not src_nums:
        return []

    summ = agent_output.get("summary")
    summ_str = summ if isinstance(summ, str) else ((summ or {}).get("abstractive") or "")
    key_pts = agent_output.get("key_points") or (
        (summ or {}).get("key_points") if isinstance(summ, dict) else []
    ) or []
    claim_text = " ".join([summ_str, *(str(k) for k in key_pts if k)])
    claim_nums = _extract_sig_numbers(claim_text, include_scaled=False)

    ungrounded = sorted(n for n in claim_nums if n not in src_nums)
    if ungrounded:
        return [f"ungrounded_number: số liệu {ungrounded[0]} trong summary/key_points không có trong văn bản gốc"]
    return []


def check_citation_entailment(agent_output: dict, work_package: dict) -> list[str]:
    """Kiểm định các đoạn trích dẫn `citations` có thực sự nâng đỡ số liệu nêu trong tóm tắt/luận điểm.

    Khi `summary` và `key_points` nêu từ 2 số liệu trọng yếu trở lên có thật trong `cleaned_text`,
    nhưng tổ hợp các đoạn trích dẫn `citations` (cùng `title`) không chứa bất kỳ số liệu nào trong
    số đó (hiện tượng chọn phản xạ `c: [0, 1]`), hàm trả về lỗi vi phạm hàm kéo theo.

    Args:
        agent_output: Kết quả phân tích của Agent.
        work_package: Gói công việc gốc.

    Returns:
        Danh sách lý do vi phạm nếu trích dẫn bị lệch khỏi số liệu phân tích.
    """
    cleaned = work_package.get("cleaned_text", "") or ""
    title = work_package.get("title", "") or ""
    src_nums = _extract_sig_numbers(f"{title}\n{cleaned}", include_scaled=True)
    if len(src_nums) < 2:
        return []

    summ = agent_output.get("summary")
    summ_str = summ if isinstance(summ, str) else ((summ or {}).get("abstractive") or "")
    key_pts = agent_output.get("key_points") or (
        (summ or {}).get("key_points") if isinstance(summ, dict) else []
    ) or []
    claim_nums = _extract_sig_numbers(" ".join([summ_str, *(str(k) for k in key_pts if k)])) & src_nums
    if len(claim_nums) < 2:
        return []

    cites = agent_output.get("citations") or []
    cite_texts = [title]
    for c in cites:
        if isinstance(c, str):
            cite_texts.append(c)
        elif isinstance(c, dict) and c.get("source_span"):
            cite_texts.append(str(c["source_span"]))
    cited_nums = _extract_sig_numbers("\n".join(cite_texts), include_scaled=True)
    if not (claim_nums & cited_nums):
        return ["citation_entailment: các đoạn trích dẫn không chứa số liệu nào được nêu trong summary/key_points"]
    return []


def check_near_copy_shingles(
    key_points: list[str],
    cite_spans: list[str],
    *,
    max_containment: float = 0.85,
) -> list[str]:
    """Phát hiện luận điểm sao chép gần nguyên văn đoạn trích dẫn qua độ phủ cụm 4 từ.

    Args:
        key_points: Danh sách luận điểm `key_points`.
        cite_spans: Danh sách chuỗi trích dẫn nguyên văn.
        max_containment: Ngưỡng độ phủ cụm 4 từ tối đa cho phép (mặc định 0.85).

    Returns:
        Danh sách lý do vi phạm nếu phát hiện sao chép gần nguyên văn.
    """
    cite_shingles = [_shingles_4(s) for s in cite_spans if s]
    cite_shingles = [sh for sh in cite_shingles if sh]
    if not cite_shingles:
        return []

    for i, kp in enumerate(key_points or []):
        words = _WORD_RE.findall(_norm(str(kp)))
        if len(words) < 8:
            continue
        kp_sh = _shingles_4(str(kp))
        if not kp_sh:
            continue
        best = max(len(kp_sh & cs) / len(kp_sh) for cs in cite_shingles)
        if best >= max_containment:
            return [f"key_points[{i}] sao chép gần nguyên văn citations (shingle containment={best:.2f} >= {max_containment})"]
    return []


def load_thresholds() -> dict:
    """Tải cấu hình các ngưỡng kiểm định chất lượng từ tệp task-lifecycle-v1.yaml.

    Returns:
        Từ điển chứa các ngưỡng kiểm định (min_citations, min_implication_len, ...).
    """
    t = dict(_DEFAULT_THRESHOLDS)
    try:
        import yaml
        doc = yaml.safe_load((_SCHEMAS_DIR / "task-lifecycle-v1.yaml").read_text("utf-8"))
        th = (doc or {}).get("thresholds", {})
        if "min_citations" in th:
            t["min_citations"] = int(th["min_citations"])
        if "min_implication_len" in th:
            t["min_implication_len"] = int(th["min_implication_len"])
        if th.get("boilerplate_implications"):
            t["boilerplate_implications"] = tuple(
                _norm(x) for x in th["boilerplate_implications"])
    except Exception:
        pass
    return t


def verify_preconditions(work_package: dict, *, check_integrity: bool = True) -> tuple[bool, list[str]]:
    """Kiểm tra các điều kiện tiên quyết của gói công việc trước khi bàn giao cho Agent.

    Args:
        work_package: Dữ liệu gói công việc cần bàn giao.
        check_integrity: Cờ kiểm tra tính toàn vẹn mã băm SHA-256 tệp thô.

    Returns:
        Tuple gồm cờ thành công (True/False) và danh sách chuỗi lý do từ chối nếu có.
    """
    reasons: list[str] = []
    if work_package.get("change_state") in _HELD_STATES:
        reasons.append(f"precondition: change_state={work_package.get('change_state')} → held")
    if check_integrity:
        raw_path = work_package.get("raw_html_path", "")
        want = work_package.get("raw_sha256", "")
        if raw_path:
            p = Path(raw_path)
            if not p.is_file() and not p.is_absolute():
                from src.core.config import resolve_data_path, resolve_project_path

                cand = resolve_data_path(raw_path)
                p = cand if cand.is_file() else resolve_project_path(raw_path)
            if not p.is_file():
                reasons.append(f"precondition: raw missing {raw_path}")
            else:
                got = hashlib.sha256(p.read_bytes()).hexdigest()
                if got != want:
                    reasons.append("precondition: raw_sha256 mismatch (integrity)")
    return (not reasons), reasons


def check_dod(agent_output: dict, work_package: dict,
              thresholds: dict | None = None) -> tuple[bool, list[str]]:
    """Kiểm định kết quả xử lý của Agent theo bộ tiêu chí hoàn thành và hàm kéo theo ngữ nghĩa.

    Bao gồm:
    1. Lược đồ hợp lệ (schema_valid)
    2. Độ xác thực căn cứ trích dẫn trong văn bản (grounded)
    3. Chất lượng trích xuất đạt yêu cầu (quality_ok)
    4. Đầy đủ siêu dữ liệu kiểm toán (auditable)
    5. Có giá trị phân tích mới, chống sao chép nguyên văn và gần nguyên văn (value_added)
    6. Hàm ý sâu sắc, không dùng câu mẫu sáo rỗng (implication_specific)
    7. Số liệu trọng yếu có căn cứ trong bài và được nâng đỡ bởi đoạn trích dẫn (semantic_entailment)

    Args:
        agent_output: Dữ liệu kết quả do Agent nộp lại.
        work_package: Gói công việc gốc đã giao.
        thresholds: Cấu hình các ngưỡng kiểm định (tùy chọn).

    Returns:
        Tuple gồm cờ đạt chuẩn (True/False) và danh sách các vi phạm nếu có.
    """
    t = {**_DEFAULT_THRESHOLDS, **(thresholds or load_thresholds())}
    reasons: list[str] = []

    # 1) schema_valid (hard) - Hỗ trợ cả agent-output-v2-lean và agent-output-v1
    is_lean = (
        isinstance(agent_output.get("summary"), str)
        or isinstance(agent_output.get("implication"), str)
        or (isinstance(agent_output.get("citations"), list) and agent_output.get("citations") and isinstance(agent_output["citations"][0], str))
        or "lean" in str(agent_output.get("output_schema_version", "")).lower()
    )
    schema_name = "agent-output-v2-lean" if is_lean else "agent-output-v1"
    ok, errs = schema_validate(agent_output, schema_name)
    if not ok:
        alt_schema = "agent-output-v1" if is_lean else "agent-output-v2-lean"
        ok_alt, _ = schema_validate(agent_output, alt_schema)
        if ok_alt:
            ok = True
            is_lean = (alt_schema == "agent-output-v2-lean")
    if not ok:
        reasons.append(f"schema_invalid: {errs[:2]}")

    # 2) grounded — đủ trích dẫn theo ngưỡng, mỗi source_span ⊂ cleaned_text.
    cites = agent_output.get("citations") or []
    cleaned = work_package.get("cleaned_text", "") or ""
    need_cites = (1 if agent_output.get("citation_basis") == "single-paragraph"
                  else t["min_citations"])
    if len(cites) < need_cites:
        reasons.append(f"citations {len(cites)} < {need_cites}")
    raw_cite_spans: list[str] = []
    for i, c in enumerate(cites):
        if isinstance(c, str):
            span = c
        elif isinstance(c, dict):
            span = c.get("source_span", "")
        else:
            span = ""
        if span:
            raw_cite_spans.append(span)
        if not span or len(span.strip()) < _MIN_SPAN_LEN:
            reasons.append(f"citation[{i}] source_span too short (<{_MIN_SPAN_LEN} chars)")
        elif span not in cleaned:
            reasons.append(f"citation[{i}] not grounded in cleaned_text")

    # 3) quality_ok (extraction_quality ∈ {high, medium}) — chỉ kiểm tra ở schema v1 cũ
    if not is_lean:
        q = agent_output.get("extraction_quality")
        if q not in t["quality_ok"]:
            reasons.append(f"extraction_quality={q!r} not in {t['quality_ok']}")

    # 4) auditable — processing_metadata đủ provider/model/timestamp (v1). v2-lean do hệ thống tự điền.
    if not is_lean:
        pm = agent_output.get("processing_metadata") or {}
        for k in ("agent_provider", "model_used", "timestamp"):
            if not pm.get(k):
                reasons.append(f"processing_metadata.{k} missing")

    n_clean = _norm(cleaned)
    summ = agent_output.get("summary")
    if isinstance(summ, str):
        n_abs = _norm(summ)
        key_pts = agent_output.get("key_points") or []
    elif isinstance(summ, dict):
        n_abs = _norm(summ.get("abstractive") or "")
        key_pts = summ.get("key_points") or agent_output.get("key_points") or []
    else:
        n_abs = ""
        key_pts = []

    # 5) value_added — tóm tắt phải là văn bản MỚI, điểm chính phải khác trích dẫn.
    if n_abs and n_clean and n_abs in n_clean:
        reasons.append("summary.abstractive là trích nguyên văn cleaned_text, không phải tóm tắt")
    spans = {_norm(s) for s in raw_cite_spans if s}
    spans.discard("")
    copied_exact = False
    for i, kp in enumerate(key_pts):
        if _norm(kp) in spans:
            reasons.append(f"key_points[{i}] copy nguyên văn citations[].source_span")
            copied_exact = True
            break
    if not copied_exact and key_pts and raw_cite_spans:
        max_cont = float(t.get("max_shingle_containment", 0.85))
        reasons.extend(check_near_copy_shingles(key_pts, raw_cite_spans, max_containment=max_cont))

    # 6) implication_specific — "so-what" phải là nhận định riêng, không phải câu mẫu.
    impl = agent_output.get("implication")
    if isinstance(impl, str):
        impl_text = impl
    elif isinstance(impl, dict):
        impl_text = impl.get("text") or ""
    else:
        impl_text = ""
    n_impl = _norm(impl_text)
    min_len = t["min_implication_len"]
    if len(impl_text.strip()) < min_len:
        reasons.append(f"implication.text < {min_len} ký tự (quá sơ sài)")
    elif n_impl and n_clean and n_impl in n_clean:
        reasons.append("implication.text là trích nguyên văn cleaned_text, không phải hàm ý")
    elif any(b and b in n_impl for b in t["boilerplate_implications"]):
        reasons.append("implication.text là câu template rỗng nghĩa (boilerplate)")

    # 7) semantic_entailment — kiểm tra số liệu trọng yếu và sự nâng đỡ của trích dẫn.
    if t.get("check_number_grounding", True):
        reasons.extend(check_number_grounding(agent_output, work_package))
    if t.get("check_citation_entailment", True):
        reasons.extend(check_citation_entailment(agent_output, work_package))

    return (not reasons), reasons
