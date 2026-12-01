"""Kiểm thử hồi quy cho sub-milestone M1c: expander, KG theo mốc thời gian, chắt lọc đoạn và DoD thân bài."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import article_expand, article_pack
from src.agent import article_contract, distill, kg_resolver, l1_runner
from src.agent.dod import check_dod
from src.agent.entities import load_registry
from src.agent.intent_resolve import IntentResolver, ResolveReport
from src.db.store import ArticleStore


def _base_compact_record(**overrides) -> dict:
    """Tạo bản ghi gọn mẫu hợp lệ theo hợp đồng article-compact-v2."""
    rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P", "+"]],
        "s": "Hòa Phát công bố kết quả kinh doanh quý tăng trưởng tích cực.",
        "k": [
            "Doanh thu mảng thép xây dựng phục hồi mạnh trong quý báo cáo",
            "Biên lợi nhuận gộp cải thiện nhờ giá nguyên liệu đầu vào ổn định",
        ],
        "im": "Kết quả kinh doanh tăng trưởng hỗ trợ dòng tiền và định giá cổ phiếu HPG.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
    }
    rec.update(overrides)
    return rec


# ---------------------------------------------------------------------------
# ISS-08 & ISS-A4: title-grounded quant_facts, empty-title guard, catalyst_score
# ---------------------------------------------------------------------------
def test_exported_contract_constants_preserved():
    """Bảo toàn đầy đủ các hằng số xuất khẩu của article_contract."""
    for name in (
        "EVENT_KIND_CODES",
        "HORIZON_CODES",
        "QF_METRIC_CODES",
        "ROLE_CODES",
        "ENTITY_POLARITY_CODES",
        "MIN_CITATION_CHARS",
    ):
        assert hasattr(article_contract, name)
        assert getattr(article_contract, name)


@pytest.mark.parametrize(
    ("p_idx", "title", "paragraphs", "expected"),
    [
        (-1, "HPG báo lãi tăng 25% quý 4", ["Đoạn 0"], "HPG báo lãi tăng 25% quý 4"),
        (-1, "", ["Đoạn 0"], None),
        (-1, "   ", ["Đoạn 0"], None),
        (0, "Tiêu đề", ["Đoạn 0 đủ dài"], "Đoạn 0 đủ dài"),
        (1, "Tiêu đề", ["Đoạn 0"], None),
        (-2, "Tiêu đề", ["Đoạn 0"], None),
        (True, "Tiêu đề", ["Đoạn 0"], None),
    ],
)
def test_resolve_qf_target_handles_title_and_bounds(p_idx, title, paragraphs, expected):
    """Kiểm tra resolve_qf_target phân giải đúng chỉ số tiêu đề, đoạn văn và loại trừ rỗng/bool."""
    assert article_contract.resolve_qf_target(p_idx, title, paragraphs) == expected


def test_validate_record_rejects_title_qf_when_title_empty():
    """Chặn lỗ hổng ISS-A4: p_idx == -1 với tiêu đề rỗng hoặc khoảng trắng bị loại bỏ."""
    paras = [
        "Hòa Phát công bố doanh thu quý 4 phục hồi tích cực nhờ tiêu thụ nội địa.",
        "Công ty tiếp tục tối ưu chi phí vận hành tại khu liên hợp sản xuất.",
    ]
    rec = _base_compact_record(ek="EARN", hz="act", qf=[[-1, "NPAT", "999 tỷ ảo", "+99%"]])

    for empty_title in ("", "   "):
        cnt: dict[str, int] = {}
        clean, errs = article_contract.validate_record(rec, paras, cnt, title=empty_title)
        assert not errs
        assert clean is not None
        assert clean["qf"] == []
        assert cnt.get("dropped_ungrounded_qf") == 1


def test_title_grounded_qf_survives_validate_expand_and_dod():
    """Số liệu định lượng neo ở tiêu đề (p_idx == -1) đi thông suốt qua validate, expand và check_dod."""
    title = "Hòa Phát báo lãi sau thuế quý 4 đạt 3.200 tỷ đồng, tăng 25%"
    paras = [
        "Sản lượng thép xây dựng của tập đoàn trong kỳ ghi nhận tín hiệu phục hồi rõ rệt.",
        "Ban lãnh đạo đặt mục tiêu mở rộng thị phần xuất khẩu sang thị trường khu vực.",
    ]
    rec = _base_compact_record(
        ek="EARN",
        hz="act",
        qf=[[-1, "NPAT", "3.200 tỷ đồng", "+25%"]],
    )
    cnt: dict[str, int] = {}
    clean, errs = article_contract.validate_record(rec, paras, cnt, title=title)
    assert not errs
    assert clean is not None
    assert clean["qf"] == [[-1, "NPAT", "3.200 tỷ đồng", "+25%"]]

    gold, reason = article_expand.build_gold_output("art_qf_title", clean, paras, title=title)
    assert gold is not None and reason == ""
    assert len(gold["quant_facts"]) == 1
    assert gold["quant_facts"][0]["paragraph_index"] == -1
    assert gold["quant_facts"][0]["value_span"] == "3.200 tỷ đồng"
    assert gold["quant_facts"][0]["normalized_value"] == 3_200_000_000_000.0

    wp = {"title": title, "cleaned_text": "\n".join(paras)}
    ok, dod_reasons = check_dod(gold, wp)
    assert ok, dod_reasons


def test_build_gold_output_drops_ungrounded_qf_and_excludes_qf_bonus():
    """Loại qf thiếu căn cứ trong build_gold_output và không cộng qf_bonus vào catalyst_score."""
    paras = [
        "Doanh nghiệp công bố kế hoạch đầu tư mở rộng nhà máy tại miền Trung.",
        "Nguồn vốn triển khai dự án được thu xếp từ dòng tiền hoạt động kinh doanh.",
    ]
    rec_ungrounded = _base_compact_record(
        ek="EARN",
        hz="act",
        qf=[[-1, "NPAT", "500 tỷ đồng", "+10%"]],
    )
    gold_empty_title, reason = article_expand.build_gold_output(
        "art_ungrounded", rec_ungrounded, paras, title=""
    )
    assert gold_empty_title is not None and reason == ""
    assert gold_empty_title["quant_facts"] == []

    rec_no_qf = _base_compact_record(ek="EARN", hz="act")
    gold_no_qf, _ = article_expand.build_gold_output("art_no_qf", rec_no_qf, paras, title="")
    assert gold_no_qf is not None
    assert gold_empty_title["catalyst_score"] == gold_no_qf["catalyst_score"]

    gold_grounded, _ = article_expand.build_gold_output(
        "art_grounded", rec_ungrounded, paras, title="Doanh nghiệp lãi 500 tỷ đồng năm nay"
    )
    assert gold_grounded is not None
    assert len(gold_grounded["quant_facts"]) == 1
    assert gold_grounded["catalyst_score"] > gold_empty_title["catalyst_score"]


def test_process_batch_passes_title_for_title_grounded_qf(tmp_path, monkeypatch):
    """Đảm bảo process_batch truyền title sang build_gold_output để giữ qf neo tiêu đề."""
    monkeypatch.setattr(article_expand, "L1_OUT_DIR", tmp_path / "l1")
    monkeypatch.setattr(article_expand, "GOLD_OUT_DIR", tmp_path / "gold")
    monkeypatch.setattr(article_expand, "MENTIONS_DIR", tmp_path / "mentions")
    monkeypatch.setattr(article_expand, "IN_DIR", tmp_path / "in")

    title = "HPG ghi nhận doanh thu tăng 18% trong quý 4"
    paras = [
        "Sản lượng tiêu thụ thép cuộn cán nóng đạt mức khả quan trong tháng cuối năm.",
        "Thị trường xây dựng dân dụng bắt đầu cải thiện nhu cầu đặt hàng trở lại.",
    ]
    rec = _base_compact_record(ek="EARN", hz="act", qf=[[-1, "REV", "18%", "+18%"]])
    packet = {"d": "2026-10-16", "n": 1, "a": [{"i": 0, "t": title, "p": paras}]}
    mapping = {
        "batch_id": "article_W_01",
        "wave": "W",
        "index": {"0": "art_title_qf"},
        "published_at": {"0": "2026-10-16T08:00:00+07:00"},
    }
    reg = load_registry()
    resolver = IntentResolver(reg)
    res = article_expand.process_batch(
        "article_W_01",
        json.dumps([rec], ensure_ascii=False),
        packet,
        mapping,
        resolver,
        reg,
        ResolveReport(),
        default_provenance=("dsh", "deepseek-flash"),
    )
    assert res["gold"] == 1
    gold_rows = json.loads((tmp_path / "gold" / "article_W_01.output.json").read_text(encoding="utf-8"))
    assert gold_rows[0]["quant_facts"][0]["paragraph_index"] == -1
    assert gold_rows[0]["quant_facts"][0]["value_span"] == "18%"


# ---------------------------------------------------------------------------
# ISS-09: KG Temporal as_of, .map.json published_at, DB fallback
# ---------------------------------------------------------------------------
def test_kg_temporal_bounds_and_enterprise_filtering():
    """Kiểm tra _date_in_range, resolve_person và resolve_enterprise theo mốc thời gian as_of."""
    assert kg_resolver._date_in_range(None, "2099-01-01", None) is False
    assert kg_resolver._date_in_range("2026-12-01", "2099-01-01", None) is False
    assert kg_resolver._date_in_range("not-a-date-123", "2099-01-01", None) is False
    assert kg_resolver._date_in_range(None, "2007-01-01", None) is True
    assert kg_resolver._date_in_range(None, "2011-01-01", "2022-03-29") is False

    kg = kg_resolver.FinancialKG(
        {
            "persons": [
                {
                    "id": "PER:FUTURE",
                    "canonical_name": "Nguyễn Tương Lai",
                    "aliases": ["Nguyễn Tương Lai"],
                    "roles": [{"entity_id": "TICKER:HPG", "role": "Chairman", "valid_from": "2099-01-01", "valid_to": None}],
                },
                {
                    "id": "PER:PAST",
                    "canonical_name": "Trịnh Văn Quyết",
                    "aliases": ["Trịnh Văn Quyết"],
                    "roles": [{"entity_id": "TICKER:FLC", "role": "Chairman", "valid_from": "2011-01-01", "valid_to": "2022-03-29"}],
                },
            ],
            "subsidiaries": [
                {
                    "id": "SUB:TEMP",
                    "canonical_name": "Công ty Con Thời Hạn",
                    "aliases": ["Công ty Con Thời Hạn"],
                    "parent_entity_id": "TICKER:VIC",
                    "valid_from": "2020-01-01",
                    "valid_to": "2023-12-31",
                }
            ],
            "projects": [
                {
                    "id": "PRJ:FUTURE",
                    "canonical_name": "Dự án Tương Lai",
                    "aliases": ["Dự án Tương Lai"],
                    "valid_from": "2099-06-01",
                    "stakeholders": [{"entity_id": "TICKER:VHM", "role": "investor"}],
                }
            ],
        }
    )

    assert kg.resolve_person("Nguyễn Tương Lai", as_of=None) == (None, None)
    assert kg.resolve_person("Nguyễn Tương Lai", as_of="2026-12-01") == (None, None)
    assert kg.resolve_person("Trịnh Văn Quyết", as_of="2021-06-15")[0] == "TICKER:FLC"
    assert kg.resolve_person("Trịnh Văn Quyết", as_of="2026-10-01") == (None, None)
    assert kg.resolve_person("Trịnh Văn Quyết", as_of=None) == (None, None)

    assert kg.resolve_enterprise("Công ty Con Thời Hạn", as_of="2022-06-01")[0] == "TICKER:VIC"
    assert kg.resolve_enterprise("Công ty Con Thời Hạn", as_of="2025-01-01") == (None, None)
    assert kg.resolve_enterprise("Công ty Con Thời Hạn", as_of=None) == (None, None)
    assert kg.resolve_enterprise("Dự án Tương Lai", as_of=None) == (None, None)
    assert kg.resolve_enterprise("Dự án Tương Lai", as_of="2099-07-01")[0] == "TICKER:VHM"


def test_article_pack_writes_published_at_in_map_without_altering_task_sha(tmp_path, monkeypatch):
    """article_pack ghi published_at vào .map.json và giữ nguyên hoàn toàn nội dung/sha256 của .task.json."""
    db_path = tmp_path / "monocle.db"
    monkeypatch.setenv("MONOCLE_DB_PATH", str(db_path))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    store = ArticleStore(db_path)
    p1 = (
        "Đoạn văn thứ nhất đủ dài để vượt ngưỡng trích dẫn nguyên văn hai mươi ký tự.",
        "Đoạn văn thứ hai cũng đủ dài để bảo đảm bài không bị lọc mỏng khi đóng gói.",
    )
    conn = store.connect()
    try:
        conn.execute(
            """
            INSERT INTO articles (url, url_title_hash, title, content_text, published_at, source_domain, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.com/1",
                "art_pack_1",
                "HPG công bố kế hoạch sản xuất quý mới",
                "\n".join(p1),
                "2021-06-15T09:30:00+07:00",
                "cafef.vn",
                "2021-06-15T09:35:00+07:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    out_dir = tmp_path / "tasks"
    rc = article_pack.main(["--wave", "W_TEST", "--out-dir", str(out_dir), "--no-cluster"])
    assert rc == 0

    task_text = (out_dir / "article_W_TEST_01.task.json").read_text(encoding="utf-8")
    task_json = json.loads(task_text)
    map_json = json.loads((out_dir / "article_W_TEST_01.map.json").read_text(encoding="utf-8"))
    wave_json = json.loads((out_dir / "wave_W_TEST.json").read_text(encoding="utf-8"))

    assert map_json["published_at"] == {"0": "2021-06-15T09:30:00+07:00"}
    assert list(task_json["a"][0].keys()) == ["i", "t", "p"]
    expected_task = {
        "d": task_json["d"],
        "n": 1,
        "a": [{"i": 0, "t": "HPG công bố kế hoạch sản xuất quý mới", "p": list(p1)}],
    }
    expected_text = json.dumps(expected_task, ensure_ascii=False, indent=1)
    assert task_text == expected_text
    assert wave_json["batches"][0]["sha256"] == hashlib.sha256(expected_text.encode("utf-8")).hexdigest()[:16]


def test_article_expand_temporal_kg_via_map_and_db_fallback(tmp_path, monkeypatch):
    """article_expand truyền published_at từ .map.json hoặc tra DB dự phòng sang KG resolver."""
    monkeypatch.setattr(article_expand, "L1_OUT_DIR", tmp_path / "l1")
    monkeypatch.setattr(article_expand, "GOLD_OUT_DIR", tmp_path / "gold")
    monkeypatch.setattr(article_expand, "MENTIONS_DIR", tmp_path / "mentions")
    monkeypatch.setattr(article_expand, "IN_DIR", tmp_path / "in")

    paras = [
        "Doanh nghiệp công bố thông tin liên quan đến nhân sự điều hành và kế hoạch tái cấu trúc.",
        "Hội đồng quản trị dự kiến trình phương án hoạt động mới tại đại hội sắp tới.",
    ]
    rec = _base_compact_record(e=[["Trịnh Văn Quyết", "PER", "P", "0"]])
    packet = {"d": "2026-10-16", "n": 1, "a": [{"i": 0, "t": "Ông Trịnh Văn Quyết phát biểu", "p": paras}]}
    reg = load_registry()
    resolver = IntentResolver(reg)

    # 1. Mốc 2021-06-15 trong .map.json -> khớp FLC
    res_2021 = article_expand.process_batch(
        "article_W_2021",
        json.dumps([rec], ensure_ascii=False),
        packet,
        {"batch_id": "article_W_2021", "index": {"0": "art_flc_2021"}, "published_at": {"0": "2021-06-15T10:00:00+07:00"}},
        resolver,
        reg,
        ResolveReport(),
        default_provenance=("dsh", "deepseek-flash"),
    )
    assert res_2021["l1"] == 1
    l1_2021 = json.loads((tmp_path / "l1" / "article_W_2021.output.json").read_text(encoding="utf-8"))
    assert any(e["entity_id"] == "TICKER:FLC" for e in l1_2021[0]["entities"])

    # 2. Mốc 2026-10-01 trong .map.json -> hết hạn, không khớp FLC
    res_2026 = article_expand.process_batch(
        "article_W_2026",
        json.dumps([rec], ensure_ascii=False),
        packet,
        {"batch_id": "article_W_2026", "index": {"0": "art_flc_2026"}, "published_at": {"0": "2026-10-01T10:00:00+07:00"}},
        resolver,
        reg,
        ResolveReport(),
        default_provenance=("dsh", "deepseek-flash"),
    )
    assert res_2026["l1"] == 1
    l1_2026 = json.loads((tmp_path / "l1" / "article_W_2026.output.json").read_text(encoding="utf-8"))
    assert not any(e["entity_id"] == "TICKER:FLC" for e in l1_2026[0]["entities"])

    # 3. .map.json cũ thiếu published_at -> tra DB dự phòng chỉ đọc trong main()
    db_path = tmp_path / "fallback.db"
    monkeypatch.setenv("MONOCLE_DB_PATH", str(db_path))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    store = ArticleStore(db_path)
    conn = store.connect()
    try:
        conn.execute(
            """
            INSERT INTO articles (url, url_title_hash, title, content_text, published_at, source_domain, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.com/flc",
                "art_flc_legacy",
                "Ông Trịnh Văn Quyết phát biểu",
                "\n".join(paras),
                "2021-06-15T10:00:00+07:00",
                "cafef.vn",
                "2021-06-15T10:05:00+07:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    task_dir = tmp_path / "legacy_tasks"
    out_dir = tmp_path / "legacy_out"
    task_dir.mkdir()
    out_dir.mkdir()
    (task_dir / "article_WLEG_01.task.json").write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    (task_dir / "article_WLEG_01.map.json").write_text(
        json.dumps({"batch_id": "article_WLEG_01", "wave": "WLEG", "index": {"0": "art_flc_legacy"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    (out_dir / "article_WLEG_01.output.json").write_text(json.dumps([rec], ensure_ascii=False), encoding="utf-8")

    rc = article_expand.main(
        [
            str(out_dir),
            "--wave",
            "WLEG",
            "--task-dir",
            str(task_dir),
            "--default-provider",
            "dsh",
            "--default-model",
            "deepseek-flash",
        ]
    )
    assert rc == 0
    l1_leg = json.loads((tmp_path / "l1" / "article_WLEG_01.output.json").read_text(encoding="utf-8"))
    assert any(e["entity_id"] == "TICKER:FLC" for e in l1_leg[0]["entities"])

    # 4. DB không tồn tại -> fail-open {}
    monkeypatch.setenv("MONOCLE_DB_PATH", str(tmp_path / "missing.db"))
    assert article_expand._lookup_published_at({"art_flc_legacy"}) == {}


# ---------------------------------------------------------------------------
# ISS-11: Distill dedup, eligible_citation_paragraphs & L1Runner body_text
# ---------------------------------------------------------------------------
def test_split_paragraphs_deduplicates_while_preserving_order_and_substring():
    """split_paragraphs khử trùng lặp cả đoạn thường và mảnh cắt đoạn dài nhưng giữ nguyên bất biến."""
    p_a = "Đoạn A đủ dài để vượt ngưỡng bốn mươi ký tự của bộ tách đoạn."
    p_b = "Đoạn B khác biệt hoàn toàn và cũng vượt ngưỡng bốn mươi ký tự."
    text = f"{p_a}\n\n{p_b}\n\n{p_a}"
    res = distill.split_paragraphs(text)
    assert res == [p_a, p_b]
    assert all(p in text for p in res)

    repeated_sentence = "Câu có độ dài vừa phải để ghép lại thành đoạn rất dài. " * 60
    raw_chunks = distill.split_long_paragraph(repeated_sentence)
    assert len(raw_chunks) == 3 and raw_chunks[0] == raw_chunks[1]
    dedup_chunks = distill.split_paragraphs(repeated_sentence)
    assert len(dedup_chunks) == 2
    assert all(p in repeated_sentence for p in dedup_chunks)


def test_unique_eligible_consistency_across_is_thin_validate_and_expand():
    """Đồng nhất đếm đoạn duy nhất hợp lệ qua is_thin, validate_record và build_gold_output."""
    p96 = "Báo Tài chính - Đầu tư Online điểm các tin nóng đầu tư, kinh doanh, kinh tế - xã hội trong ngày."
    p_other = "Công ty công bố doanh thu quý tăng 15% nhờ sản lượng tiêu thụ phục hồi tốt."
    flash120 = (
        "HPG: Công bố doanh thu quý 4 đạt 34.500 tỷ đồng, lợi nhuận sau thuế tăng trưởng 25% "
        "so với cùng kỳ năm trước tại thị trường nội địa."
    )

    assert article_contract.eligible_citation_paragraphs([p96, p96, p_other]) == [p96, p_other]
    assert article_pack.is_thin([p96, p96]) is True
    assert article_pack.is_thin([flash120, flash120]) is False
    assert article_pack.is_thin([p96, p_other]) is False

    # [p0, p0, p1] với c=[0, 1] chỉ có 1 trích dẫn duy nhất -> validate_record phải từ chối
    rec_dup_cite = _base_compact_record(c=[0, 1])
    bad_rec, errs = article_contract.validate_record(rec_dup_cite, [p96, p96, p_other])
    assert bad_rec is None and "count:c:1" in errs

    ok_rec, ok_errs = article_contract.validate_record(_base_compact_record(c=[0, 2]), [p96, p96, p_other])
    assert ok_rec is not None and not ok_errs

    # [p96, p96] chỉ có 1 đoạn duy nhất -> c=[0] và c=[0, 1] đều hợp lệ và sinh single-paragraph Gold
    for c_vals in ([0], [0, 1]):
        valid_single, single_errs = article_contract.validate_record(
            _base_compact_record(c=c_vals), [p96, p96]
        )
        assert valid_single is not None and not single_errs
        gold, reason = article_expand.build_gold_output("art_single_dup", valid_single, [p96, p96])
        assert gold is not None and reason == ""
        assert gold["citation_basis"] == "single-paragraph"
        assert gold["citations"] == [p96]
        wp = {"title": "Tin vắn đầu tư", "cleaned_text": f"{p96}\n\n{p96}"}
        dod_ok, dod_reasons = check_dod(gold, wp)
        assert dod_ok, dod_reasons


def test_l1_runner_ingest_output_verifies_body_entities(tmp_path, monkeypatch):
    """L1Runner.ingest_output phân giải body_text khi có thực thể source='body' để kiểm DoD."""
    db_path = tmp_path / "l1_body.db"
    monkeypatch.setenv("MONOCLE_DB_PATH", str(db_path))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    store = ArticleStore(db_path)

    body_text = "Công ty Cổ phần Tập đoàn Hòa Phát ghi nhận sản lượng thép xây dựng tăng mạnh trong quý 4."
    conn = store.connect()
    try:
        conn.execute(
            """
            INSERT INTO articles (url, url_title_hash, title, content_text, published_at, source_domain, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.com/steel",
                "aid_body_real",
                "Thị trường thép quý 4 khởi sắc",
                body_text,
                "2026-10-16T08:00:00+07:00",
                "cafef.vn",
                "2026-10-16T08:05:00+07:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO articles (url, url_title_hash, title, content_text, published_at, source_domain, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "https://example.com/steel2",
                "aid_body_fake",
                "Thị trường thép quý 4 khởi sắc",
                body_text,
                "2026-10-16T08:00:00+07:00",
                "cafef.vn",
                "2026-10-16T08:05:00+07:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    reg = load_registry()
    runner = l1_runner.L1Runner(store, registry=reg)

    base_out = {
        "l1_output_version": "1.0",
        "title": "Thị trường thép quý 4 khởi sắc",
        "recognized": True,
        "categories": {
            "ticker_company": "done",
            "etf_fund": "none",
            "index": "none",
            "exchange": "none",
            "industry_sector": "none",
            "macro_geo": "none",
            "asset_class": "none",
            "institution": "none",
        },
        "unlisted_candidates": [],
        "citations": [{"source_span": "Thị trường thép quý 4 khởi sắc"}],
        "processing_metadata": {
            "agent_provider": "dsh",
            "model_used": "deepseek-flash",
            "timestamp": "2026-10-16T08:10:00+07:00",
        },
    }

    ok_res = runner.ingest_output(
        {
            **base_out,
            "article_id": "aid_body_real",
            "entities": [
                {
                    "surface": "Hòa Phát",
                    "entity_id": "TICKER:HPG",
                    "type": "TICKER",
                    "method": "alias",
                    "in_list": True,
                    "source": "body",
                }
            ],
        }
    )
    assert ok_res["dod_pass"] is True

    fake_res = runner.ingest_output(
        {
            **base_out,
            "article_id": "aid_body_fake",
            "entities": [
                {
                    "surface": "Vinamilk",
                    "entity_id": "TICKER:VNM",
                    "type": "TICKER",
                    "method": "alias",
                    "in_list": True,
                    "source": "body",
                }
            ],
        }
    )
    assert fake_res["dod_pass"] is False
    assert any("không phải chuỗi con của thân bài hoặc title" in r for r in fake_res["reasons"])
