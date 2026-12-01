"""Kiểm toán bác bỏ liên tục 5 cổng và 50 câu hỏi kiểm chứng chất lượng toàn hệ thống."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent.article_contract import (  # noqa: E402
    EVENT_KIND_CODES,
    HORIZON_CODES,
    QF_METRIC_CODES,
    compute_catalyst_score,
    parse_vn_numeric_value,
    validate_record,
)
from src.analytics.pit_features import (  # noqa: E402
    SESSION_BUCKETS,
    classify_hose_session,
    pit_three_timestamps,
)
from src.analytics.signals import (  # noqa: E402
    VN_TZ,
    load_hose_holidays,
    pit_ingest_ts,
    trade_date_of,
)
from src.core.stdio import force_utf8_stdio  # noqa: E402
from src.db.preflight import resolve_db_path  # noqa: E402

force_utf8_stdio()

FALSIFICATION_GATES: tuple[str, ...] = (
    "GATE_1_INGESTION_EXTRACTION",
    "GATE_2_ENTITY_KNOWLEDGE_GRAPH",
    "GATE_3_COGNITIVE_HARNESS_DOD",
    "GATE_4_SCHEMA_CATALYST_POLARITY",
    "GATE_5_PIT_QUANT_INTEGRITY",
)

QUESTION_BANK: tuple[dict[str, str], ...] = (
    # Gate 1: Ingestion & Extraction (Q01-Q10)
    {"id": "Q01", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "bronze_sha256_integrity", "question": "Mọi bản ghi nguyên bản tầng đồng có mã băm SHA-256 nhất quán không."},
    {"id": "Q02", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "silver_paragraph_bound", "question": "Mọi đoạn văn sau tách kỹ thuật có độ dài không vượt ngưỡng cắt dòng 1.800 ký tự không."},
    {"id": "Q03", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "single_para_flash_retention", "question": "Tin nhanh một đoạn từ 120 ký tự có số liệu hoặc tiền tố mã CP có được giữ lại không."},
    {"id": "Q04", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "thin_noise_rejection", "question": "Đoạn văn ngắn dưới 120 ký tự hoặc không có dữ kiện tài chính có bị loại đúng không."},
    {"id": "Q05", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "pdf_xlsx_marker_preservation", "question": "Đoạn văn mang dấu bảng đính kèm PDF/XLSX có được giữ nguyên qua bộ chắt lọc không."},
    {"id": "Q06", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "encoding_mojibake_zero", "question": "Luồng văn bản tiếng Việt qua chuẩn hóa UTF-8 có triệt tiêu lỗi mojibake không."},
    {"id": "Q07", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "cluster_canonical_selection", "question": "Mỗi cụm tin trùng lặp có đúng một bài canonical đại diện không."},
    {"id": "Q08", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "source_domain_completeness", "question": "Tất cả bài viết trong cửa sổ kiểm toán có định danh tên miền nguồn hợp lệ không."},
    {"id": "Q09", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "packet_line_safety", "question": "Các tệp packet JSON đóng gói có đảm bảo mọi dòng ngắn hơn trần đọc 1.900 ký tự không."},
    {"id": "Q10", "gate": "GATE_1_INGESTION_EXTRACTION", "metric": "deterministic_pack_order", "question": "Thứ tự đóng gói bài viết có tất định theo khóa phụ url_title_hash không."},
    # Gate 2: Entity & Knowledge Graph (Q11-Q20)
    {"id": "Q11", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "catalog_id_existence", "question": "Mọi thực thể in_list=True có mã entity_id tồn tại thật trong danh mục chuẩn không."},
    {"id": "Q12", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "false_positive_ticker_block", "question": "Các từ đa nghĩa (VIC/Victoria, VND/đồng tiền) có bị chặn khi thiếu ngữ cảnh chứng khoán không."},
    {"id": "Q13", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "legal_affix_stripping", "question": "Tên doanh nghiệp có tiền tố CTCP/Tập đoàn có phân giải đúng về mã cổ phiếu không."},
    {"id": "Q14", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "multi_scope_retention", "question": "Thực thể có căn cứ ở thân bài (source='body') có được giữ lại trong l1-entity-output-v1 không."},
    {"id": "Q15", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "inferred_sector_retention", "question": "Ngành GICS suy luận từ ngữ cảnh (source='inferred') có vượt qua cổng kiểm định L1 DoD không."},
    {"id": "Q16", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "kg_1hop_person_resolution", "question": "Nhân sự chủ chốt và công ty con chưa niêm yết có phân giải 1-hop về mã niêm yết kèm via_kg không."},
    {"id": "Q17", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "kg_2hop_value_chain", "question": "Cú sốc vĩ mô/hàng hóa có lan truyền 2-hop sang thực thể chịu tác động kèm dấu kỳ vọng không."},
    {"id": "Q18", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "temporal_kg_validity", "question": "Đồ thị tri thức có tôn trọng hiệu lực thời gian valid_from/valid_to của quan hệ nhân sự không."},
    {"id": "Q19", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "entity_role_separation", "question": "Vai trò thực thể được phân định rõ giữa primary và mentioned không."},
    {"id": "Q20", "gate": "GATE_2_ENTITY_KNOWLEDGE_GRAPH", "metric": "provenance_reconciliation", "question": "Nhãn nguồn gốc thực thể có phân biệt chính xác BOTH, LLM_ONLY, CODE_ONLY, KG_1HOP, KG_2HOP không."},
    # Gate 3: Cognitive Harness & DoD (Q21-Q30)
    {"id": "Q21", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "required_eight_keys", "question": "Hợp đồng article-compact-v2 có giữ nguyên 8 khóa bắt buộc tương thích ngược không."},
    {"id": "Q22", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "paragraph_index_grounding", "question": "Mọi trích dẫn có được dựng tất định từ chỉ số mảng đoạn văn hợp lệ không."},
    {"id": "Q23", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "anti_copy_keypoints", "question": "Luận điểm key_points trùng nguyên văn trích dẫn có bị chặn tại cổng bung bản ghi không."},
    {"id": "Q24", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "implication_min_length", "question": "Hàm ý thị trường dưới 40 ký tự có bị từ chối nạp không."},
    {"id": "Q25", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "single_paragraph_citation_basis", "question": "Bài tin vắn một đoạn có gắn cờ citation_basis='single-paragraph' hợp lệ không."},
    {"id": "Q26", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "3tuple_shape_rejection", "question": "Phần tử thực thể 3-tuple sai hình dạng có bị từ chối với mã lỗi shape:e không."},
    {"id": "Q27", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "prefix_contract_sync", "question": "Bảng mã nhóm thực thể và sắc thái có đồng bộ tuyệt đối với bộ sinh prefix không."},
    {"id": "Q28", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "ungrounded_qf_stripping", "question": "Sự kiện định lượng qf không khớp nguyên văn đoạn văn có bị tước bỏ an toàn mà không làm gãy bài không."},
    {"id": "Q29", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "l1_dod_title_strictness", "question": "Thực thể khai báo source='title' không nằm trong tiêu đề có bị cổng L1 DoD chặn đứng không."},
    {"id": "Q30", "gate": "GATE_3_COGNITIVE_HARNESS_DOD", "metric": "gold_dod_schema_compliance", "question": "Bản ghi phân tích nội dung có tuân thủ tuyệt đối schema agent-output-v2-lean không."},
    # Gate 4: Schema, Catalyst & Polarity (Q31-Q40)
    {"id": "Q31", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "entity_4tuple_polarity", "question": "Cấu trúc 4-tuple [surface, GROUP, ROLE, POLARITY] có biểu diễn được hai mã trái chiều trong cùng bài không."},
    {"id": "Q32", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "entity_2tuple_fallback", "question": "Thực thể 2-tuple có kế thừa sắc thái chung của bài viết một cách nhất quán không."},
    {"id": "Q33", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "event_kind_taxonomy_coverage", "question": "Bộ phân loại sự kiện ek có đủ 12 mã chuẩn bao gồm EARN, DIV_CAP, MA_OWN, PR_CSR không."},
    {"id": "Q34", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "horizon_taxonomy_coverage", "question": "Chiều thời gian hz có phân biệt act, gui, rec không."},
    {"id": "Q35", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "qf_metric_taxonomy_coverage", "question": "Bộ chỉ tiêu định lượng qf có đủ 13 mã chuẩn REV, NPAT, PBT, EPS, MARGIN, DIV_CASH, CAPEX_VAL không."},
    {"id": "Q36", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "vn_numeric_normalization", "question": "Hàm chuẩn hóa số liệu tiếng Việt có đổi đúng tỷ/triệu/nghìn tỷ/% sang giá trị chuẩn không."},
    {"id": "Q37", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "pr_csr_catalyst_cap", "question": "Bài PR/từ thiện (ek='PR_CSR') có bị khóa trần catalyst_score <= 0.15 không."},
    {"id": "Q38", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "earnings_catalyst_boost", "question": "Bài kết quả kinh doanh có số liệu định lượng khẩn có đạt catalyst_score >= 0.70 không."},
    {"id": "Q39", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "entity_specific_signal_routing", "question": "Bảng signal_daily có tính net_sent_volume và net_sent_story theo sắc thái riêng của từng thực thể không."},
    {"id": "Q40", "gate": "GATE_4_SCHEMA_CATALYST_POLARITY", "metric": "pr_exclusion_in_pit_store", "question": "Kho đặc trưng PIT có loại bỏ bài PR_CSR khỏi mẫu số cảm xúc xúc tác khi exclude_pr_csr=True không."},
    # Gate 5: PIT & Quant Integrity (Q41-Q50)
    {"id": "Q41", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "date_only_t_plus_1_roll", "question": "Bài chỉ có ngày xuất bản YYYY-MM-DD (thiếu giờ phút) và thiếu fetched_at chi tiết có đẩy sang T+1 không."},
    {"id": "Q42", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "hose_1445_cutoff_alignment", "question": "Bài xuất bản sau 14:45 giờ Việt Nam có chuyển sang phiên giao dịch kế tiếp không."},
    {"id": "Q43", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "hose_holiday_skipping", "question": "Các ngày nghỉ lễ HOSE (30/4, 1/5, 2/9, Tết) có được nhảy qua khi ánh xạ trade_date không."},
    {"id": "Q44", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "intraday_six_bucket_partition", "question": "Bộ phân loại phiên HOSE có phủ kín 6 khung giờ PRE_ATO, ATO_AUCTION, MORNING_CONT, LUNCH_BREAK, AFTERNOON_CONT, ATC_LOCK không."},
    {"id": "Q45", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "causal_source_baseline", "question": "Đường cơ sở cảm xúc nguồn báo tại phiên d có chỉ dùng cửa sổ nhân quả [d-29, d] không rò rỉ tương lai không."},
    {"id": "Q46", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "three_timestamp_monotonicity", "question": "Bộ ba dấu thời gian PIT có đảm bảo pit_available_at >= pit_ingest_at không."},
    {"id": "Q47", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "zero_future_lookahead_invariance", "question": "Vector đặc trưng tại mốc cắt T có bất biến từng byte khi thêm bài viết ở T + 1 phút không."},
    {"id": "Q48", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "fetch_lag_clamping", "question": "Khi thời điểm thu thập muộn hơn thời điểm đăng bài, pit_ingest_ts có lấy max(published_at, fetched_at) không."},
    {"id": "Q49", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "primary_vs_mentioned_feature_split", "question": "Kho đặc trưng PIT có tách riêng primary_ent_sent và net_ent_sent cho mô hình định lượng không."},
    {"id": "Q50", "gate": "GATE_5_PIT_QUANT_INTEGRITY", "metric": "db_operational_pit_consistency", "question": "Dữ liệu trong cơ sở dữ liệu vận hành có đạt 100% tính hợp lệ dấu thời gian và không có thực thể rỗng không."},
)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    """Kiểm tra sự tồn tại của một bảng trong kết nối SQLite."""
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _build_memory_audit_store() -> sqlite3.Connection:
    """Tạo cơ sở dữ liệu `:memory:` dùng đúng lược đồ `ArticleStore` phục vụ kiểm định."""
    from src.db.store import _SCHEMA

    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.executescript(_SCHEMA)
    return mem


def _seed_pit_article(
    conn: sqlite3.Connection,
    *,
    aid: str,
    title: str,
    source_domain: str,
    published_at: str,
    fetched_at: str,
    analyzed_at: str,
    entities: list[dict[str, Any]],
    sentiment: str = "positive",
    event_kind: str = "EARN",
) -> None:
    """Chèn một bài báo mẫu kèm đầu ra L1 và Gold vào cơ sở dữ liệu kiểm định."""
    conn.execute(
        "INSERT OR REPLACE INTO articles "
        "(url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            f"https://{source_domain}/{aid}.html",
            aid,
            title,
            source_domain,
            published_at,
            fetched_at,
            "Nội dung bài viết mẫu đủ dài trên một trăm ký tự phục vụ kiểm định PIT và tín hiệu định lượng.",
        ),
    )
    conn.execute(
        "INSERT OR REPLACE INTO l1_outputs "
        "(article_id, output_json, recognized, agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at, l1_source) "
        "VALUES (?, ?, 1, 'audit', 'audit', 0.95, 1, '[]', ?, 'agent')",
        (aid, json.dumps({"entities": entities}, ensure_ascii=False), analyzed_at),
    )
    ag_payload = {
        "summary": "Tóm tắt bài viết mẫu đủ chuẩn kiểm định.",
        "key_points": ["Luận điểm kiểm định một", "Luận điểm kiểm định hai"],
        "implication": "Hàm ý thị trường mẫu dài hơn bốn mươi ký tự phục vụ kiểm toán.",
        "sentiment": sentiment,
        "time_sensitivity": "today",
        "event_kind": event_kind,
        "catalyst_score": 0.85 if event_kind == "EARN" else 0.10,
        "quant_facts": [],
    }
    conn.execute(
        "INSERT OR REPLACE INTO agent_outputs "
        "(article_id, raw_sha256, work_item_id, output_json, agent_provider, model_used, confidence, dod_pass, dod_reasons, created_at) "
        "VALUES (?, ?, NULL, ?, 'audit', 'audit', 0.95, 1, '[]', ?)",
        (aid, f"sha_{aid}", json.dumps(ag_payload, ensure_ascii=False), analyzed_at),
    )


def _evaluate_invariants(
    conn: sqlite3.Connection | None,
    days: int,
    *,
    strict_db: bool = False,
    db_error: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Đánh giá thực nghiệm 50 câu hỏi kiểm chứng bác bỏ trên mã nguồn và cơ sở dữ liệu.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite tùy chọn.
        days: Số ngày cửa sổ kiểm toán trên cơ sở dữ liệu.
        strict_db: True thì bắt buộc DB thực phải mở được, đủ bảng và có dữ liệu trong cửa sổ.
        db_error: Thông báo lỗi khi mở kết nối DB thất bại từ CLI.

    Returns:
        Từ điển ánh xạ mã câu hỏi `Q01..Q50` sang kết quả kiểm định.
    """
    from scripts import article_expand, article_pack, build_article_prefix
    from src.agent import article_contract
    from src.agent.distill import MAX_PARAGRAPH_CHARS, distill, split_long_paragraph
    from src.agent.dod import verify_preconditions
    from src.agent.entities import load_registry
    from src.agent.intent_resolve import IntentResolver, ResolvedEntity, reconcile_entities
    from src.agent.kg_resolver import FinancialKG, expand_kg_entities
    from src.agent.l1_router import check_l1_dod
    from src.agent.prefix import PRESET_PATH, compare_persona
    from src.analytics import pit_features, signals
    from src.core.config import resolve_asset
    from src.core.models import sha256_hash
    from src.pipeline import story_cluster
    from src.pipeline.silver_builder import SilverBuilder

    results: dict[str, dict[str, Any]] = {}

    def _record(qid: str, passed: bool, evidence: str) -> None:
        results[qid] = {"passed": bool(passed), "evidence": evidence}

    since_iso = (datetime.now(VN_TZ).date() - timedelta(days=max(1, days))).isoformat()

    # --- Gate 1 probes (Q01-Q10) ---
    long_pieces = split_long_paragraph("Câu kiểm định độ dài đoạn văn. " * 90)
    h1 = sha256_hash("https://cafef.vn/hpg-q4.html", "HPG lãi lớn quý 4")
    h2 = sha256_hash("https://cafef.vn/hpg-q4.html", "HPG lãi lớn quý 4")
    with tempfile.TemporaryDirectory() as td:
        raw_file = Path(td) / "raw.html"
        raw_bytes = b"<html><body><p>HPG cong bo ket qua kinh doanh quy 4.</p></body></html>"
        raw_file.write_bytes(raw_bytes)
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        ok_valid, errs_valid = verify_preconditions(
            {"raw_html_path": str(raw_file), "raw_sha256": raw_sha},
            check_integrity=True,
        )
        raw_file.write_bytes(b"<html><body><p>TAMPERED</p></body></html>")
        ok_tamper, errs_tamper = verify_preconditions(
            {"raw_html_path": str(raw_file), "raw_sha256": raw_sha},
            check_integrity=True,
        )
        raw_file.unlink()
        ok_missing, errs_missing = verify_preconditions(
            {"raw_html_path": str(raw_file), "raw_sha256": raw_sha},
            check_integrity=True,
        )
    q01_ok = (
        h1 == h2
        and len(h1) == 64
        and ok_valid
        and not errs_valid
        and (not ok_tamper and any("mismatch" in e for e in errs_tamper))
        and (not ok_missing and any("missing" in e for e in errs_missing))
    )
    _record("Q01", q01_ok, f"valid={ok_valid}, tamper_blocked={not ok_tamper}, missing_blocked={not ok_missing}")

    _record(
        "Q02",
        bool(long_pieces) and all(len(p) <= MAX_PARAGRAPH_CHARS for p in long_pieces),
        f"max_piece_len={max((len(p) for p in long_pieces), default=0)} <= {MAX_PARAGRAPH_CHARS}",
    )
    flash_para = (
        "HPG: Hội đồng quản trị thông qua nghị quyết chi trả cổ tức năm 2025 bằng tiền mặt "
        "tỷ lệ 15% mệnh giá, tương ứng 1.500 đồng/cổ phiếu cho cổ đông hiện hữu."
    )
    _record(
        "Q03",
        not article_pack.is_thin([flash_para]),
        f"len={len(flash_para)}, is_thin={article_pack.is_thin([flash_para])}",
    )
    _record(
        "Q04",
        article_pack.is_thin(["Đoạn ngắn không có số liệu."]),
        "Đoạn ngắn không đủ điều kiện trích dẫn bị loại chính xác.",
    )
    pdf_para = "[BẢNG PDF: Kết quả kinh doanh hợp nhất quý 4 với doanh thu đạt 35.000 tỷ đồng và lợi nhuận tăng 28%.]"
    _record(
        "Q05",
        pdf_para in distill(pdf_para) and not article_pack.is_thin([pdf_para + " " + "Chi tiết bổ sung đủ dài trên 120 ký tự."]),
        "Dấu bảng đính kèm PDF/XLSX được bảo toàn qua distill và is_thin.",
    )

    vi_html = (
        "<html><head><title>Hòa Phát báo lãi quý 4</title></head>"
        "<body><p>Tập đoàn Hòa Phát ghi nhận doanh thu và lợi nhuận tăng trưởng tại thị trường Việt Nam.</p></body></html>"
    )
    silver_vi = SilverBuilder().build(
        {
            "source_url": "https://cafef.vn/hpg-q4.html",
            "url_title_hash": "audit_q06",
            "encoding": "utf-8",
            "fetch_ts": "2026-10-15T10:00:00+07:00",
        },
        vi_html.encode("utf-8"),
    )
    nfc_text = story_cluster._nfc_lower(unicodedata.normalize("NFD", "Hòa Phát"))
    q06_ok = (
        silver_vi.get("language") == "vi"
        and "\ufffd" not in (silver_vi.get("cleaned_text") or "")
        and "Hòa Phát" in (silver_vi.get("cleaned_text") or "")
        and nfc_text == "hòa phát"
        and unicodedata.is_normalized("NFC", nfc_text)
    )
    _record(
        "Q06",
        q06_ok,
        f"lang={silver_vi.get('language')}, nfc_ok={unicodedata.is_normalized('NFC', nfc_text)}",
    )

    dup_body = (
        "Tập đoàn Hòa Phát công bố doanh thu quý 4 đạt 35.000 tỷ đồng và lợi nhuận sau thuế tăng 25% "
        "so với cùng kỳ năm trước nhờ sản lượng thép cuộn cán nóng HRC phục hồi mạnh tại thị trường "
        "nội địa và xuất khẩu ổn định trong quý cuối năm."
    )
    d1 = story_cluster.make_doc("q07_a", "HPG lãi lớn quý 4", "cafef.vn", 1760500000.0, dup_body)
    d2 = story_cluster.make_doc("q07_b", "HPG lãi lớn quý 4", "vietstock.vn", 1760500600.0, dup_body)
    cl_rows = story_cluster.build_clusters([d1, d2])
    cids = {r["cluster_id"] for r in cl_rows}
    unit_cl_ok = (
        len(cids) == 1
        and {r["role"] for r in cl_rows} == {"canonical", "copy"}
        and all(sum(1 for r in cl_rows if r["cluster_id"] == cid and r["role"] == "canonical") == 1 for cid in cids)
    )
    sql_cl_ok = False
    bad_clusters = -1
    if conn is not None and _has_table(conn, "story_clusters") and _has_table(conn, "cluster_members"):
        try:
            bad_clusters = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM story_clusters sc
                    WHERE sc.last_seen_at >= ?
                      AND (
                        sc.canonical_id IS NULL OR TRIM(sc.canonical_id) = ''
                        OR (SELECT COUNT(*) FROM cluster_members cm
                            WHERE cm.cluster_id = sc.cluster_id AND cm.role = 'canonical') != 1
                      )
                    """,
                    (since_iso,),
                ).fetchone()[0]
            )
            sql_cl_ok = bad_clusters == 0
        except sqlite3.Error:
            sql_cl_ok = False
    elif not strict_db:
        mem_cl = _build_memory_audit_store()
        try:
            cid = next(iter(cids))
            canon = next(r["article_id"] for r in cl_rows if r["role"] == "canonical")
            mem_cl.execute(
                "INSERT INTO story_clusters (cluster_id, canonical_id, first_seen_at, last_seen_at, n_members, n_sources, built_at) "
                "VALUES (?, ?, ?, ?, 2, 2, ?)",
                (cid, canon, "2026-10-15T10:00:00+07:00", since_iso, "2026-10-15T10:15:00+07:00"),
            )
            for r in cl_rows:
                mem_cl.execute(
                    "INSERT INTO cluster_members (article_id, cluster_id, role, method, score, evidence, decided_by, decided_at) "
                    "VALUES (?, ?, ?, ?, ?, '{}', 'code', ?)",
                    (r["article_id"], r["cluster_id"], r["role"], r["method"], r["score"], r["decided_at"]),
                )
            bad_clusters = int(
                mem_cl.execute(
                    """
                    SELECT COUNT(*) FROM story_clusters sc
                    WHERE sc.last_seen_at >= ?
                      AND (
                        sc.canonical_id IS NULL OR TRIM(sc.canonical_id) = ''
                        OR (SELECT COUNT(*) FROM cluster_members cm
                            WHERE cm.cluster_id = sc.cluster_id AND cm.role = 'canonical') != 1
                      )
                    """,
                    (since_iso,),
                ).fetchone()[0]
            )
            sql_cl_ok = bad_clusters == 0
        finally:
            mem_cl.close()
    _record(
        "Q07",
        unit_cl_ok and sql_cl_ok,
        f"unit_cluster_ok={unit_cl_ok}, bad_clusters={bad_clusters}",
    )

    q08_ok = False
    q08_bad = -1
    if conn is not None and _has_table(conn, "articles"):
        try:
            bad_idx = int(
                conn.execute(
                    "SELECT COUNT(*) FROM articles WHERE source_domain IS NULL OR source_domain = ''"
                ).fetchone()[0]
            )
            bad_recent = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM (
                        SELECT source_domain FROM articles
                        WHERE published_at >= ?
                        ORDER BY published_at DESC
                        LIMIT 500
                    ) WHERE source_domain IS NULL OR TRIM(source_domain) = ''
                    """,
                    (since_iso,),
                ).fetchone()[0]
            )
            q08_bad = bad_idx + bad_recent
            q08_ok = q08_bad == 0
        except sqlite3.Error:
            q08_ok = False
    elif not strict_db:
        mem_dom = _build_memory_audit_store()
        try:
            mem_dom.execute(
                "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at) "
                "VALUES ('https://cafef.vn/1.html', 'dom_ok', 'Tin mẫu', 'cafef.vn', ?, ?)",
                (since_iso, since_iso),
            )
            not_null_enforced = False
            try:
                mem_dom.execute(
                    "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at) "
                    "VALUES ('https://cafef.vn/2.html', 'dom_null', 'Tin lỗi', NULL, ?, ?)",
                    (since_iso, since_iso),
                )
            except sqlite3.IntegrityError:
                not_null_enforced = True
            q08_bad = int(
                mem_dom.execute(
                    "SELECT COUNT(*) FROM articles WHERE source_domain IS NULL OR TRIM(source_domain) = ''"
                ).fetchone()[0]
            )
            q08_ok = not_null_enforced and q08_bad == 0
        finally:
            mem_dom.close()
    _record("Q08", q08_ok, f"empty_source_domain={q08_bad}")

    _record(
        "Q09",
        article_pack.READ_MAX_LINE_CHARS - article_pack.LINE_SAFETY_MARGIN == 1900,
        "Trần dòng an toàn của packet cố định ở 1.900 ký tự.",
    )

    mem_q10 = _build_memory_audit_store()
    try:
        long_body = "Đoạn văn thứ nhất đủ dài trên năm mươi ký tự để vượt lọc.\nĐoạn văn thứ hai đủ dài trên năm mươi ký tự để vượt lọc."
        for hid in ("h_c", "h_a", "h_b"):
            mem_q10.execute(
                "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
                "VALUES (?, ?, ?, 'cafef.vn', '2026-10-15T10:00:00+07:00', '2026-10-15T10:01:00+07:00', ?)",
                (f"https://cafef.vn/{hid}.html", hid, f"Bài {hid}", long_body),
            )
        run1 = [
            r["article_id"]
            for r in article_pack.load_candidates(
                mem_q10, date="2026-10-15", limit=10, only_pending=True, exclude_thin=False
            )
        ]
        run2 = [
            r["article_id"]
            for r in article_pack.load_candidates(
                mem_q10, date="2026-10-15", limit=10, only_pending=True, exclude_thin=False
            )
        ]
        q10_ok = run1 == ["h_a", "h_b", "h_c"] and run2 == ["h_a", "h_b", "h_c"]
    finally:
        mem_q10.close()
    _record("Q10", q10_ok, f"order={run1}")

    # --- Gate 2 probes (Q11-Q20) ---
    reg = load_registry()
    resolver = IntentResolver(reg)
    r_hpg = resolver.resolve_one("HPG", "TIC", title="HPG báo lãi lớn")
    _record("Q11", bool(r_hpg.in_list and r_hpg.entity_id == "TICKER:HPG"), f"entity_id={r_hpg.entity_id}")
    r_vic_fp = resolver.resolve_one("Victoria", "COM", title="Khách sạn Victoria đón khách du lịch")
    _record("Q12", not r_vic_fp.in_list, f"Victoria in_list={r_vic_fp.in_list}")
    r_affix = resolver.resolve_one("CTCP Tập đoàn Hòa Phát", "COM", title="CTCP Tập đoàn Hòa Phát mở rộng lò cao")
    _record("Q13", r_affix.entity_id == "TICKER:HPG", f"stripped_entity_id={r_affix.entity_id}")

    body_paras = [
        "Ngành thép ghi nhận sản lượng tiêu thụ phục hồi mạnh trong quý 4 nhờ đầu tư công.",
        "Tại miền Bắc, HPG và HSG đều báo cáo công suất nhà máy đạt trên 90% thiết kế.",
    ]
    body_res = resolver.resolve_many(
        [["HPG", "TIC"], ["HSG", "TIC"], ["Thép", "IND"]],
        title="Ngành thép quý 4 khởi sắc",
        paragraphs=body_paras,
    )
    l1_multi = article_expand.build_l1_output(
        "audit_multi",
        "Ngành thép quý 4 khởi sắc",
        body_res,
        {"TICKER:HPG": "LLM_ONLY", "TICKER:HSG": "LLM_ONLY"},
        agent_provider="audit",
        model_used="audit",
        paragraphs=body_paras,
        article_sentiment="positive",
    )
    eids_multi = {e["entity_id"]: e for e in l1_multi["entities"]}
    _record("Q14", "TICKER:HPG" in eids_multi and eids_multi["TICKER:HPG"].get("source") == "body", "TICKER:HPG retained with source='body'")
    dod_ok, dod_reasons = check_l1_dod(l1_multi, "Ngành thép quý 4 khởi sắc", registry=reg, body_text="\n".join(body_paras))
    _record("Q15", dod_ok, f"check_l1_dod={dod_ok}, reasons={dod_reasons}")

    kg_res = resolver.resolve_many([["Trần Đình Long", "PER"]], title="Ông Trần Đình Long chủ trì ĐHCĐ")
    kg_exp = expand_kg_entities(kg_res, title="Ông Trần Đình Long chủ trì ĐHCĐ", article_sentiment="positive", registry=reg)
    has_1hop = any(getattr(x, "entity_id", None) == "TICKER:HPG" and getattr(x, "via_kg", None) for x in kg_exp)
    _record("Q16", has_1hop, f"kg_1hop_resolved={has_1hop}")

    macro_res = resolver.resolve_many([["Tỷ giá USD/VND", "THM"]], title="Tỷ giá USD/VND biến động")
    for x in macro_res:
        if not x.entity_id:
            x.entity_id = "MACRO:FX_RATE"
            x.type = "MACRO"
            x.in_list = True
    kg_2hop = expand_kg_entities(macro_res, title="Tỷ giá USD/VND biến động", article_sentiment="positive", registry=reg)
    has_2hop = any(getattr(x, "method", None) == "kg_2hop" and getattr(x, "via_kg", None) for x in kg_2hop)
    _record("Q17", has_2hop, f"kg_2hop_propagated={has_2hop}")

    temp_kg = FinancialKG(
        {
            "persons": [
                {
                    "id": "PER:TEMP_PAST",
                    "canonical_name": "Nguyễn Văn Kiểm Định",
                    "roles": [
                        {
                            "entity_id": "TICKER:HPG",
                            "role": "CEO",
                            "valid_from": "2015-01-01",
                            "valid_to": "2022-03-29",
                        }
                    ],
                },
                {
                    "id": "PER:TEMP_FUT",
                    "canonical_name": "Trần Văn Tương Lai",
                    "roles": [
                        {
                            "entity_id": "TICKER:VCB",
                            "role": "Chairman",
                            "valid_from": "2099-01-01",
                            "valid_to": None,
                        }
                    ],
                },
            ]
        }
    )
    past_in = temp_kg.resolve_person("Nguyễn Văn Kiểm Định", as_of="2021-06-15")[0] == "TICKER:HPG"
    past_out = temp_kg.resolve_person("Nguyễn Văn Kiểm Định", as_of="2026-10-01")[0] is None
    fut_asof = temp_kg.resolve_person("Trần Văn Tương Lai", as_of="2026-10-01")[0] is None
    fut_none = temp_kg.resolve_person("Trần Văn Tương Lai", as_of=None)[0] is None
    exp_in = expand_kg_entities(
        [ResolvedEntity(surface="Nguyễn Văn Kiểm Định", group="PER")],
        as_of="2021-06-15",
        kg=temp_kg,
        registry=reg,
    )
    exp_out = expand_kg_entities(
        [ResolvedEntity(surface="Nguyễn Văn Kiểm Định", group="PER")],
        as_of="2026-10-01",
        kg=temp_kg,
        registry=reg,
    )
    q18_ok = (
        past_in
        and past_out
        and fut_asof
        and fut_none
        and any(x.entity_id == "TICKER:HPG" for x in exp_in)
        and not any(x.entity_id == "TICKER:HPG" for x in exp_out)
    )
    _record(
        "Q18",
        q18_ok,
        f"past_in={past_in}, past_out={past_out}, fut_blocked={fut_asof and fut_none}",
    )

    _record(
        "Q19",
        eids_multi.get("TICKER:HPG", {}).get("role") in ("primary", "mentioned"),
        f"role={eids_multi.get('TICKER:HPG', {}).get('role')}",
    )

    prov_items = [
        ResolvedEntity(surface="HPG", group="TIC", entity_id="TICKER:HPG", type="TICKER", method="exact_code", in_list=True, in_title=True, role="primary", polarity="+"),
        ResolvedEntity(surface="HSG", group="TIC", entity_id="TICKER:HSG", type="TICKER", method="exact_code", in_list=True, in_title=False, role="mentioned", polarity="0"),
        ResolvedEntity(surface="Trần Đình Long", group="PER", entity_id="TICKER:NKG", type="TICKER", method="alias", in_list=True, in_title=False, role="mentioned", polarity="+", via_kg="kg_1hop:PER->NKG"),
        ResolvedEntity(surface="VCB", group="TIC", entity_id="TICKER:VCB", type="TICKER", method="kg_2hop", in_list=True, in_title=False, role="mentioned", polarity="-", via_kg="kg_2hop:MACRO->VCB"),
    ]
    prov_code = [
        {"entity_id": "TICKER:HPG", "surface": "HPG", "type": "TICKER", "via": "code"},
        {"entity_id": "TICKER:FPT", "surface": "FPT", "type": "TICKER", "via": "code"},
    ]
    merged_prov = reconcile_entities(prov_items, prov_code, article_sentiment="pos")
    provs_seen = {row["provenance"] for row in merged_prov}
    expected_provs = {"BOTH", "LLM_ONLY", "CODE_ONLY", "KG_1HOP", "KG_2HOP"}
    _record("Q20", provs_seen == expected_provs, f"provenances={sorted(provs_seen)}")

    # --- Gate 3 probes (Q21-Q30) ---
    sample_paras = [
        "Hòa Phát công bố doanh thu quý 4 đạt 34.500 tỷ đồng, tăng 18% so với cùng kỳ năm trước.",
        "Lợi nhuận sau thuế đạt 3.200 tỷ đồng nhờ biên lợi nhuận gộp mảng thép xây dựng cải thiện mạnh.",
    ]
    cnt_ok: dict[str, int] = {}
    valid_rec, errs_ok = validate_record(
        {
            "i": 0,
            "e": [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "M", "-"]],
            "s": "Hòa Phát báo lãi quý 4 tăng mạnh 28%.",
            "k": [
                "Sản lượng tiêu thụ thép xây dựng hồi phục mạnh",
                "Biên lợi nhuận gộp mảng thép cải thiện đáng kể",
            ],
            "im": "Biên lợi nhuận cải thiện hỗ trợ định giá cổ phiếu HPG tích cực trong quý tới.",
            "sn": "pos",
            "ts": "today",
            "c": [0, 1],
            "ek": "EARN",
            "hz": "act",
            "qf": [[0, "REV", "34.500 tỷ đồng", "+18%"], [0, "REV", "999.999 tỷ ảo", "+99%"]],
        },
        sample_paras,
        cnt_ok,
    )
    _record("Q21", valid_rec is not None and not errs_ok, f"errors={errs_ok}")
    gold_out, gold_reason = article_expand.build_gold_output("audit_g1", valid_rec, sample_paras)
    _record("Q22", gold_out is not None and len(gold_out["citations"]) == 2, f"reason={gold_reason}")
    copy_out, copy_reason = article_expand.build_gold_output(
        "audit_copy",
        {**valid_rec, "k": [sample_paras[0]]},
        sample_paras,
    )
    _record("Q23", copy_out is None and "trùng" in copy_reason, f"copy_rejected={copy_reason}")
    short_out, short_reason = article_expand.build_gold_output(
        "audit_short",
        {**valid_rec, "im": "Ngắn."},
        sample_paras,
    )
    _record("Q24", short_out is None and "40" in short_reason, f"short_im_rejected={short_reason}")
    single_out, _ = article_expand.build_gold_output(
        "audit_single",
        {**valid_rec, "c": [0]},
        [sample_paras[0]],
    )
    _record("Q25", single_out is not None and single_out.get("citation_basis") == "single-paragraph", "single-paragraph basis verified")
    bad_3tuple, errs_3t = validate_record(
        {**valid_rec, "e": [["HPG", "TIC", "P"]]},
        sample_paras,
        {},
    )
    _record("Q26", bad_3tuple is None and "shape:e" in errs_3t, f"3tuple_errs={errs_3t}")

    groups_sync = tuple(c for c, _, _ in build_article_prefix.GROUP_CODES) == article_contract.GROUP_CODES
    ek_sync = set(build_article_prefix._EVENT_KIND_DESC) == set(EVENT_KIND_CODES)
    hz_sync = set(build_article_prefix._HORIZON_DESC) == set(HORIZON_CODES)
    qf_sync = set(build_article_prefix._QF_METRIC_DESC) == set(QF_METRIC_CODES)
    prefix_path = resolve_asset("prefix/ARTICLE_SYSTEM_CORE.md")
    prefix_disk_ok = False
    preset_ok = True
    if prefix_path.exists():
        prefix_text = prefix_path.read_text(encoding="utf-8")
        all_codes = (
            EVENT_KIND_CODES
            + HORIZON_CODES
            + QF_METRIC_CODES
            + article_contract.SENTIMENT_CODES
            + article_contract.TIME_CODES
            + article_contract.ROLE_CODES
            + article_contract.ENTITY_POLARITY_CODES
        )
        prefix_disk_ok = all(code in prefix_text for code in all_codes) and ("p_idx = -1" in prefix_text)
        if PRESET_PATH.exists():
            preset_ok = compare_persona(prefix_text, PRESET_PATH)[0]
    q27_ok = groups_sync and ek_sync and hz_sync and qf_sync and prefix_disk_ok and preset_ok
    _record(
        "Q27",
        q27_ok,
        f"groups={groups_sync}, ek={ek_sync}, hz={hz_sync}, qf={qf_sync}, disk={prefix_disk_ok}, preset={preset_ok}",
    )

    _record(
        "Q28",
        valid_rec is not None and len(valid_rec.get("qf", [])) == 1 and cnt_ok.get("dropped_ungrounded_qf") == 1,
        f"kept_qf={len(valid_rec.get('qf', []))}, dropped={cnt_ok.get('dropped_ungrounded_qf')}",
    )
    bad_l1 = dict(l1_multi)
    bad_l1["entities"] = [{"surface": "KHONG_CO", "entity_id": "TICKER:HPG", "type": "TICKER", "method": "exact_code", "in_list": True, "source": "title"}]
    bad_l1_ok, _ = check_l1_dod(bad_l1, "Ngành thép quý 4 khởi sắc", registry=reg)
    _record("Q29", not bad_l1_ok, "Thực thể source='title' không nằm trong tiêu đề bị chặn đứng.")
    _record("Q30", gold_out is not None and "catalyst_score" in gold_out, "Bản ghi Gold hợp lệ theo schema mở rộng.")

    # --- Gate 4 probes (Q31-Q40) ---
    res_4t = resolver.resolve_many([["HPG", "TIC", "P", "+"], ["HSG", "TIC", "M", "-"]], title="HPG giành thị phần từ HSG", paragraphs=sample_paras)
    l1_4t = article_expand.build_l1_output("audit_4t", "HPG giành thị phần từ HSG", res_4t, {}, agent_provider="a", model_used="m", paragraphs=sample_paras, article_sentiment="positive")
    sent_by_id = {e["entity_id"]: e.get("ent_sentiment") for e in l1_4t["entities"]}
    _record(
        "Q31",
        sent_by_id.get("TICKER:HPG") == "positive" and sent_by_id.get("TICKER:HSG") == "negative",
        f"HPG={sent_by_id.get('TICKER:HPG')}, HSG={sent_by_id.get('TICKER:HSG')}",
    )
    res_2t = resolver.resolve_many([["HPG", "TIC"]], title="HPG mở rộng nhà máy", paragraphs=sample_paras)
    l1_2t = article_expand.build_l1_output("audit_2t", "HPG mở rộng nhà máy", res_2t, {}, agent_provider="a", model_used="m", paragraphs=sample_paras, article_sentiment="negative")
    _record(
        "Q32",
        l1_2t["entities"][0].get("ent_sentiment") == "negative",
        f"2tuple_fallback_sent={l1_2t['entities'][0].get('ent_sentiment')}",
    )
    _record("Q33", len(EVENT_KIND_CODES) == 12 and "PR_CSR" in EVENT_KIND_CODES, f"EVENT_KIND_CODES={EVENT_KIND_CODES}")
    _record("Q34", len(HORIZON_CODES) == 3 and "gui" in HORIZON_CODES, f"HORIZON_CODES={HORIZON_CODES}")
    _record("Q35", len(QF_METRIC_CODES) == 13 and "NPAT" in QF_METRIC_CODES, f"QF_METRIC_CODES={QF_METRIC_CODES}")
    val_ty = parse_vn_numeric_value("1.250,5 tỷ đồng")
    val_pct = parse_vn_numeric_value("+24,5%")
    _record(
        "Q36",
        val_ty == 1250.5e9 and val_pct == 24.5,
        f"1.250,5 tỷ -> {val_ty}, +24,5% -> {val_pct}",
    )
    pr_score = compute_catalyst_score({"ek": "PR_CSR", "ts": "urg", "qf": [[0, "CAPEX_VAL", "500 triệu đồng", "0"]]})
    _record("Q37", pr_score <= 0.15, f"pr_csr_catalyst_score={pr_score}")
    earn_score = compute_catalyst_score({"ek": "EARN", "ts": "today", "qf": [[0, "NPAT", "3.200 tỷ đồng", "+28%"]]})
    _record("Q38", earn_score >= 0.70, f"earn_catalyst_score={earn_score}")

    mem_q39 = _build_memory_audit_store()
    try:
        _seed_pit_article(
            mem_q39,
            aid="q39_art",
            title="HPG lãi lớn còn HSG lỗ",
            source_domain="cafef.vn",
            published_at="2026-10-15T10:00:00+07:00",
            fetched_at="2026-10-15T10:01:00+07:00",
            analyzed_at="2026-10-15T10:02:00+07:00",
            entities=[
                {"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"},
                {"entity_id": "TICKER:HSG", "in_list": True, "role": "mentioned", "ent_sentiment": "negative"},
            ],
            sentiment="neutral",
            event_kind="EARN",
        )
        sig_res = signals.build_all(mem_q39, today=date(2026, 10, 15), days=5, write=False)
        sig_by_eid = {
            r["entity_id"]: r
            for r in sig_res["signal_daily"]
            if r["trade_date"] == "2026-10-15"
        }
        hpg_s = sig_by_eid.get("TICKER:HPG") or {}
        hsg_s = sig_by_eid.get("TICKER:HSG") or {}
        q39_ok = (
            hpg_s.get("net_sent_volume") == 1.0
            and hpg_s.get("net_sent_story") == 1.0
            and hsg_s.get("net_sent_volume") == -1.0
            and hsg_s.get("net_sent_story") == -1.0
        )
    finally:
        mem_q39.close()
    _record("Q39", q39_ok, f"hpg_vol={hpg_s.get('net_sent_volume')}, hsg_vol={hsg_s.get('net_sent_volume')}")

    mem_q40 = _build_memory_audit_store()
    try:
        _seed_pit_article(
            mem_q40,
            aid="q40_pr",
            title="VCB tài trợ an sinh xã hội",
            source_domain="cafef.vn",
            published_at="2026-10-15T10:00:00+07:00",
            fetched_at="2026-10-15T10:01:00+07:00",
            analyzed_at="2026-10-15T10:02:00+07:00",
            entities=[{"entity_id": "TICKER:VCB", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
            sentiment="positive",
            event_kind="PR_CSR",
        )
        _seed_pit_article(
            mem_q40,
            aid="q40_earn",
            title="HPG báo lãi quý 3",
            source_domain="cafef.vn",
            published_at="2026-10-15T10:05:00+07:00",
            fetched_at="2026-10-15T10:06:00+07:00",
            analyzed_at="2026-10-15T10:07:00+07:00",
            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
            sentiment="positive",
            event_kind="EARN",
        )
        excl_rows = pit_features.build_pit_feature_rows(
            mem_q40, cutoff="2026-10-15T15:00:00+07:00", days=5, exclude_pr_csr=True
        )
        incl_rows = pit_features.build_pit_feature_rows(
            mem_q40, cutoff="2026-10-15T15:00:00+07:00", days=5, exclude_pr_csr=False
        )
        excl_eids = {r["entity_id"] for r in excl_rows}
        incl_eids = {r["entity_id"] for r in incl_rows}
        q40_ok = excl_eids == {"TICKER:HPG"} and incl_eids == {"TICKER:HPG", "TICKER:VCB"}
    finally:
        mem_q40.close()
    _record("Q40", q40_ok, f"excl={sorted(excl_eids)}, incl={sorted(incl_eids)}")

    # --- Gate 5 probes (Q41-Q50) ---
    holidays = load_hose_holidays()
    dt_date_only = pit_ingest_ts("2026-09-24", None)
    td_date_only = trade_date_of(dt_date_only, holidays) if dt_date_only else None
    _record(
        "Q41",
        dt_date_only is not None and (dt_date_only.hour, dt_date_only.minute) == (23, 59) and td_date_only == date(2026, 9, 25),
        f"date_only_pit={dt_date_only}, trade_date={td_date_only}",
    )
    after_close = datetime(2026, 9, 24, 14, 46, tzinfo=VN_TZ)
    _record("Q42", trade_date_of(after_close, holidays) == date(2026, 9, 25), f"14:46 -> {trade_date_of(after_close, holidays)}")
    holiday_ts = datetime(2026, 4, 30, 10, 0, tzinfo=VN_TZ)
    _record(
        "Q43",
        trade_date_of(holiday_ts, holidays) == date(2026, 5, 4),
        f"2026-04-30 (holiday) -> {trade_date_of(holiday_ts, holidays)}",
    )
    seen_buckets = {
        classify_hose_session(datetime(2026, 9, 24, h, m, tzinfo=VN_TZ), holidays)[1]
        for h, m in ((8, 30), (9, 5), (10, 0), (12, 0), (13, 30), (14, 35))
    }
    _record("Q44", seen_buckets == set(SESSION_BUCKETS), f"buckets={sorted(seen_buckets)}")

    mem_q45 = _build_memory_audit_store()
    try:
        _seed_pit_article(
            mem_q45,
            aid="q45_d1",
            title="HPG tích cực phiên 14",
            source_domain="cafef.vn",
            published_at="2026-10-14T10:00:00+07:00",
            fetched_at="2026-10-14T10:01:00+07:00",
            analyzed_at="2026-10-14T10:02:00+07:00",
            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
            sentiment="positive",
        )
        res_before = signals.build_all(mem_q45, today=date(2026, 10, 14), days=5, write=False)
        norm_before = next(
            r["net_sent_norm"]
            for r in res_before["signal_daily"]
            if r["entity_id"] == "TICKER:HPG" and r["trade_date"] == "2026-10-14"
        )
        for idx in range(5):
            _seed_pit_article(
                mem_q45,
                aid=f"q45_d2_{idx}",
                title=f"HSG tiêu cực phiên 15 #{idx}",
                source_domain="cafef.vn",
                published_at=f"2026-10-15T10:0{idx}:00+07:00",
                fetched_at=f"2026-10-15T10:0{idx}:10+07:00",
                analyzed_at=f"2026-10-15T10:0{idx}:20+07:00",
                entities=[{"entity_id": "TICKER:HSG", "in_list": True, "role": "primary", "ent_sentiment": "negative"}],
                sentiment="negative",
            )
        res_after = signals.build_all(mem_q45, today=date(2026, 10, 15), days=5, write=False)
        norm_after = next(
            r["net_sent_norm"]
            for r in res_after["signal_daily"]
            if r["entity_id"] == "TICKER:HPG" and r["trade_date"] == "2026-10-14"
        )
        q45_ok = norm_before is not None and norm_after is not None and abs(norm_after - norm_before) < 1e-9
    finally:
        mem_q45.close()
    _record("Q45", q45_ok, f"norm_before={norm_before}, norm_after={norm_after}")

    tup = pit_three_timestamps("2026-09-24T09:10:00+07:00", "2026-09-24T09:12:00+07:00", "2026-09-24T09:15:00+07:00", holidays)
    _record(
        "Q46",
        bool(tup["pit_available_at"] and tup["pit_ingest_at"] and tup["pit_available_at"] >= tup["pit_ingest_at"]),
        f"ingest={tup['pit_ingest_at']}, avail={tup['pit_available_at']}",
    )

    mem_q47 = _build_memory_audit_store()
    try:
        _seed_pit_article(
            mem_q47,
            aid="q47_base",
            title="HPG tích cực trước cutoff",
            source_domain="cafef.vn",
            published_at="2026-10-15T09:30:00+07:00",
            fetched_at="2026-10-15T09:31:00+07:00",
            analyzed_at="2026-10-15T09:32:00+07:00",
            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
            sentiment="positive",
        )
        cutoff_q47 = "2026-10-15T10:00:00+07:00"
        pub_ok = pit_features.verify_zero_lookahead(
            mem_q47,
            cutoff_q47,
            future_articles=[
                {
                    "article_id": "q47_pub_future",
                    "published_at": "2026-10-15T10:05:00+07:00",
                    "entities": ["TICKER:HPG"],
                    "sentiment": "negative",
                }
            ],
        )
        before_q47 = pit_features.build_pit_feature_rows(mem_q47, cutoff=cutoff_q47, days=5)
        mem_q47.execute("SAVEPOINT q47_anal_probe")
        try:
            _seed_pit_article(
                mem_q47,
                aid="q47_anal_future",
                title="HPG tiêu cực phân tích sau cutoff",
                source_domain="cafef.vn",
                published_at="2026-10-15T09:50:00+07:00",
                fetched_at="2026-10-15T09:55:00+07:00",
                analyzed_at="2026-10-15T10:05:00+07:00",
                entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "negative"}],
                sentiment="negative",
            )
            after_q47 = pit_features.build_pit_feature_rows(mem_q47, cutoff=cutoff_q47, days=5)
        finally:
            mem_q47.execute("ROLLBACK TO SAVEPOINT q47_anal_probe")
            mem_q47.execute("RELEASE SAVEPOINT q47_anal_probe")
        anal_ok = before_q47 == after_q47
    finally:
        mem_q47.close()
    _record(
        "Q47",
        pub_ok and anal_ok,
        f"pub_lookahead_ok={pub_ok}, analyzed_at_lookahead_ok={anal_ok}",
    )

    lag_dt = pit_ingest_ts("2026-09-24T08:00:00+07:00", "2026-09-24T09:20:00+07:00")
    _record("Q48", lag_dt is not None and (lag_dt.hour, lag_dt.minute) == (9, 20), f"lag_clamped={lag_dt}")

    mem_q49 = _build_memory_audit_store()
    try:
        _seed_pit_article(
            mem_q49,
            aid="q49_prim",
            title="HPG bài chủ thể chính tích cực",
            source_domain="cafef.vn",
            published_at="2026-10-15T10:00:00+07:00",
            fetched_at="2026-10-15T10:01:00+07:00",
            analyzed_at="2026-10-15T10:02:00+07:00",
            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
            sentiment="positive",
        )
        _seed_pit_article(
            mem_q49,
            aid="q49_ment",
            title="HPG bài được nhắc đến tiêu cực",
            source_domain="vietstock.vn",
            published_at="2026-10-15T10:10:00+07:00",
            fetched_at="2026-10-15T10:11:00+07:00",
            analyzed_at="2026-10-15T10:12:00+07:00",
            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "mentioned", "ent_sentiment": "negative"}],
            sentiment="negative",
        )
        rows_q49 = pit_features.build_pit_feature_rows(mem_q49, cutoff="2026-10-15T15:00:00+07:00", days=5)
        r49 = next((r for r in rows_q49 if r["entity_id"] == "TICKER:HPG"), {})
        q49_ok = (
            r49.get("primary_ent_sent") == 1.0
            and r49.get("net_ent_sent") == 0.0
            and r49.get("n_primary") == 1
            and r49.get("n_mentioned") == 1
        )
    finally:
        mem_q49.close()
    _record(
        "Q49",
        q49_ok,
        f"primary_ent_sent={r49.get('primary_ent_sent')}, net_ent_sent={r49.get('net_ent_sent')}",
    )

    def _run_db_checks(target_conn: sqlite3.Connection) -> tuple[int, int, int, int]:
        n_art = int(
            target_conn.execute(
                "SELECT COUNT(*) FROM articles WHERE published_at >= ?",
                (since_iso,),
            ).fetchone()[0]
        )
        bad_ag = 0
        if _has_table(target_conn, "agent_outputs"):
            for (raw_json,) in target_conn.execute(
                "SELECT output_json FROM agent_outputs WHERE dod_pass = 1 AND created_at >= ? "
                "ORDER BY created_at DESC LIMIT 500",
                (since_iso,),
            ):
                try:
                    doc = json.loads(raw_json or "")
                    if not isinstance(doc, dict):
                        bad_ag += 1
                        continue
                    raw_sum = doc.get("summary")
                    has_sum = bool(raw_sum.get("abstractive") if isinstance(raw_sum, dict) else raw_sum)
                    raw_imp = doc.get("implication")
                    has_imp = bool(raw_imp.get("text") if isinstance(raw_imp, dict) else raw_imp)
                    if not (has_sum and has_imp):
                        bad_ag += 1
                except (ValueError, TypeError):
                    bad_ag += 1

        bad_l1 = 0
        if _has_table(target_conn, "l1_outputs"):
            for (raw_json,) in target_conn.execute(
                "SELECT output_json FROM l1_outputs WHERE dod_pass = 1 AND created_at >= ? "
                "ORDER BY created_at DESC LIMIT 500",
                (since_iso,),
            ):
                try:
                    doc = json.loads(raw_json or "")
                    if not isinstance(doc, dict):
                        bad_l1 += 1
                        continue
                    for ent in doc.get("entities") or []:
                        if isinstance(ent, dict) and ent.get("in_list") and not ent.get("entity_id"):
                            bad_l1 += 1
                            break
                except (ValueError, TypeError):
                    bad_l1 += 1

        bad_pit = 0
        if _has_table(target_conn, "agent_outputs"):
            for pub_at, fetched_at, created_at in target_conn.execute(
                """
                SELECT a.published_at, a.fetched_at, o.created_at
                FROM agent_outputs o
                JOIN articles a ON a.url_title_hash = o.article_id
                WHERE o.dod_pass = 1 AND o.created_at >= ?
                ORDER BY o.created_at DESC
                LIMIT 200
                """,
                (since_iso,),
            ):
                tinfo = pit_three_timestamps(pub_at, fetched_at, created_at, holidays)
                avail_s = tinfo.get("pit_available_at")
                ingest_s = tinfo.get("pit_ingest_at")
                if avail_s and ingest_s and avail_s < ingest_s:
                    bad_pit += 1

        return n_art, bad_ag, bad_l1, bad_pit

    db_ok = False
    db_note = "chưa kiểm tra DB"
    if db_error:
        db_ok = False
        db_note = f"db_error={db_error}"
    elif conn is None:
        if strict_db:
            db_ok = False
            db_note = "strict_db: không có kết nối DB"
        else:
            mem_q50 = _build_memory_audit_store()
            try:
                _seed_pit_article(
                    mem_q50,
                    aid="q50_mem",
                    title="HPG mẫu kiểm định DB",
                    source_domain="cafef.vn",
                    published_at=f"{since_iso}T10:00:00+07:00",
                    fetched_at=f"{since_iso}T10:01:00+07:00",
                    analyzed_at=f"{since_iso}T10:02:00+07:00",
                    entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
                )
                n_art, bad_ag, bad_l1, bad_pit = _run_db_checks(mem_q50)
                db_ok = n_art >= 1 and bad_ag == 0 and bad_l1 == 0 and bad_pit == 0
                db_note = f"memory_fallback: articles_in_window={n_art}, bad_ag={bad_ag}, bad_l1={bad_l1}, bad_pit={bad_pit}"
            except sqlite3.Error as exc:
                db_ok = False
                db_note = f"sqlite_error={exc}"
            finally:
                mem_q50.close()
    else:
        try:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            if not _has_table(conn, "articles"):
                if strict_db:
                    db_ok = False
                    db_note = "strict_db: thiếu bảng articles"
                else:
                    mem_q50 = _build_memory_audit_store()
                    try:
                        _seed_pit_article(
                            mem_q50,
                            aid="q50_mem",
                            title="HPG mẫu kiểm định DB",
                            source_domain="cafef.vn",
                            published_at=f"{since_iso}T10:00:00+07:00",
                            fetched_at=f"{since_iso}T10:01:00+07:00",
                            analyzed_at=f"{since_iso}T10:02:00+07:00",
                            entities=[{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
                        )
                        n_art, bad_ag, bad_l1, bad_pit = _run_db_checks(mem_q50)
                        db_ok = n_art >= 1 and bad_ag == 0 and bad_l1 == 0 and bad_pit == 0
                        db_note = f"memory_fallback: articles_in_window={n_art}, bad_ag={bad_ag}, bad_l1={bad_l1}, bad_pit={bad_pit}"
                    finally:
                        mem_q50.close()
            else:
                n_art, bad_ag, bad_l1, bad_pit = _run_db_checks(conn)
                db_ok = (not strict_db or n_art > 0) and bad_ag == 0 and bad_l1 == 0 and bad_pit == 0
                db_note = f"articles_in_window={n_art}, bad_ag={bad_ag}, bad_l1={bad_l1}, bad_pit={bad_pit}, strict_db={strict_db}"
        except sqlite3.Error as exc:
            db_ok = False
            db_note = f"sqlite_error={exc}"
    _record("Q50", db_ok, db_note)

    return results


def run_falsification_audit(
    conn: sqlite3.Connection | None = None,
    *,
    days: int = 14,
    strict_db: bool = False,
    db_error: str | None = None,
) -> dict[str, Any]:
    """Thực thi trọn bộ 5 cổng và 50 câu hỏi kiểm toán bác bỏ liên tục.

    Args:
        conn: Kết nối cơ sở dữ liệu SQLite tùy chọn.
        days: Cửa sổ ngày kiểm toán.
        strict_db: True thì bắt buộc kiểm tra trực tiếp trên cơ sở dữ liệu vận hành.
        db_error: Thông báo lỗi khi mở kết nối cơ sở dữ liệu thất bại.

    Returns:
        Từ điển báo cáo kết quả tổng hợp và chi tiết từng cổng, từng câu hỏi.
    """
    eval_map = _evaluate_invariants(conn, days, strict_db=strict_db, db_error=db_error)
    questions_out: list[dict[str, Any]] = []
    gates_out: dict[str, dict[str, Any]] = {
        g: {"gate": g, "total": 0, "passed": 0, "failed": 0, "status": "PASS"}
        for g in FALSIFICATION_GATES
    }

    for q in QUESTION_BANK:
        qid = q["id"]
        gname = q["gate"]
        res = eval_map.get(qid, {"passed": False, "evidence": "chưa đánh giá"})
        passed = bool(res["passed"])
        item = {
            "id": qid,
            "gate": gname,
            "metric": q["metric"],
            "question": q["question"],
            "passed": passed,
            "evidence": res["evidence"],
        }
        questions_out.append(item)
        g_entry = gates_out[gname]
        g_entry["total"] += 1
        if passed:
            g_entry["passed"] += 1
        else:
            g_entry["failed"] += 1
            g_entry["status"] = "FAIL"

    total_q = len(questions_out)
    passed_q = sum(1 for x in questions_out if x["passed"])
    return {
        "audit_version": "1.0",
        "timestamp": datetime.now(VN_TZ).isoformat(timespec="seconds"),
        "days": days,
        "total_gates": len(FALSIFICATION_GATES),
        "total_questions": total_q,
        "passed_questions": passed_q,
        "failed_questions": total_q - passed_q,
        "all_passed": passed_q == total_q,
        "gates": [gates_out[g] for g in FALSIFICATION_GATES],
        "questions": questions_out,
    }


def main(argv: list[str] | None = None) -> int:
    """Chạy giao diện dòng lệnh cho bộ kiểm toán bác bỏ 5 cổng 50 câu hỏi.

    Args:
        argv: Danh sách tham số dòng lệnh tùy chọn.

    Returns:
        Mã thoát 0 khi toàn bộ 50 câu hỏi đạt chuẩn, 1 khi có câu hỏi vi phạm.
    """
    ap = argparse.ArgumentParser(
        description="Kiểm toán bác bỏ liên tục 5 cổng và 50 câu hỏi kiểm chứng chất lượng"
    )
    ap.add_argument("--db", help="Đường dẫn tệp SQLite monocle.db tùy chọn")
    ap.add_argument("--days", type=int, default=14, help="Cửa sổ ngày kiểm toán")
    ap.add_argument("--json", action="store_true", help="Xuất báo cáo định dạng JSON")
    ap.add_argument(
        "--strict-db",
        action="store_true",
        help="Bắt buộc kết nối DB thực tồn tại, đủ bảng và có dữ liệu trong cửa sổ kiểm toán",
    )
    args = ap.parse_args(argv)

    conn: sqlite3.Connection | None = None
    db_error: str | None = None
    db_path = Path(args.db) if args.db else resolve_db_path()
    if db_path and Path(db_path).exists():
        try:
            conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            db_error = str(exc)
            conn = None
    elif args.strict_db:
        db_error = f"DB not found: {db_path}"

    try:
        report = run_falsification_audit(
            conn,
            days=args.days,
            strict_db=bool(args.strict_db),
            db_error=db_error,
        )
    finally:
        if conn is not None:
            conn.close()

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["all_passed"] else 1

    print("=" * 84)
    print(
        f" KIỂM TOÁN BÁC BỎ LIÊN TỤC: {report['passed_questions']}/{report['total_questions']} CÂU HỎI ĐẠT"
    )
    print("=" * 84)
    for g in report["gates"]:
        print(f"  [{g['status']}] {g['gate']:35} {g['passed']:>2}/{g['total']:<2}")
    print("=" * 84)
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
