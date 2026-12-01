"""Bộ kiểm thử chứng minh ADR 0024: Sắc thái gắn thực thể 4-tuple, xúc tác định lượng và toàn vẹn PIT."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

import _userkit as k
import pytest

from scripts import article_expand, article_pack, falsification_audit
from src.agent import article_contract as ac
from src.agent.dod import check_dod
from src.agent.entities import load_registry
from src.agent.intent_resolve import IntentResolver
from src.agent.l1_router import check_l1_dod
from src.analytics import pit_features as pf
from src.analytics import signals as sg

VN = timezone(timedelta(hours=7))


@pytest.fixture(scope="module")
def registry():
    """Nạp danh mục thực thể chuẩn dùng chung cho các bài kiểm thử."""
    return load_registry()


@pytest.fixture(scope="module")
def resolver(registry):
    """Khởi tạo bộ phân giải thực thể từ danh mục chuẩn."""
    return IntentResolver(registry)


def test_entity_bound_4tuple_polarity_and_2tuple_compat(resolver, registry):
    """Kiểm chứng 4-tuple phân biệt sắc thái hai mã trái chiều và tương thích ngược với 2-tuple."""
    paragraphs = [
        "Trong quý 4, HPG mở rộng công suất lò cao Dung Quất và giành thêm 5% thị phần từ HSG.",
        "Sản lượng tiêu thụ thép xây dựng của HPG tăng 22% trong khi thị phần tôn mạ của HSG thu hẹp.",
    ]
    raw_rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "M", "-"], ["Thép", "IND"]],
        "s": "HPG mở rộng thị phần thép xây dựng trong quý 4 trước áp lực cạnh tranh lên HSG.",
        "k": ["Thị phần HPG tăng thêm 5 điểm phần trăm", "HSG chịu áp lực thu hẹp thị phần"],
        "im": "Lợi thế quy mô giúp HPG cải thiện biên lợi nhuận trong khi HSG chịu rủi ro giảm sản lượng.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
    }
    cnt: dict[str, int] = {}
    cleaned, errs = ac.validate_record(raw_rec, paragraphs, cnt)
    assert cleaned is not None and not errs
    # entities được sắp xếp theo GROUP_CODES ('TIC' trước 'IND') rồi theo surface ('HPG' trước 'HSG')
    assert cleaned["e"] == [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "M", "-"], ["Thép", "IND"]]

    # 3-tuple sai hình dạng bắt buộc bị từ chối với shape:e
    bad_rec, bad_errs = ac.validate_record({**raw_rec, "e": [["HPG", "TIC", "P"]]}, paragraphs, {})
    assert bad_rec is None and "shape:e" in bad_errs

    title = "HPG giành thị phần từ HSG trong quý 4"
    resolved = resolver.resolve_many(cleaned["e"], title=title, paragraphs=paragraphs)
    l1_out = article_expand.build_l1_output(
        "art_4tuple",
        title,
        resolved,
        {"TICKER:HPG": "BOTH", "TICKER:HSG": "BOTH"},
        agent_provider="test",
        model_used="test",
        paragraphs=paragraphs,
        article_sentiment="positive",
    )
    by_id = {e["entity_id"]: e for e in l1_out["entities"]}
    assert by_id["TICKER:HPG"]["ent_sentiment"] == "positive"
    assert by_id["TICKER:HPG"]["role"] == "primary"
    assert by_id["TICKER:HSG"]["ent_sentiment"] == "negative"
    assert by_id["TICKER:HSG"]["role"] == "mentioned"
    # Thực thể 2-tuple kế thừa sắc thái chung của bài viết
    ind_ents = [e for e in l1_out["entities"] if e["type"].startswith("INDUSTRY")]
    assert ind_ents and ind_ents[0]["ent_sentiment"] == "positive"

    ok, reasons = check_l1_dod(l1_out, title, registry=registry, body_text="\n".join(paragraphs))
    assert ok, reasons


def test_multi_scope_entity_retention(resolver, registry):
    """Kiểm chứng giữ lại thực thể có căn cứ ở thân bài và ngành suy luận từ ngữ cảnh."""
    title = "Ngành thép quý 4 khởi sắc nhờ giải ngân đầu tư công"
    paragraphs = [
        "Giải ngân vốn đầu tư công tăng tốc trong những tháng cuối năm hỗ trợ nhu cầu vật liệu xây dựng.",
        "Tại khu vực phía Bắc, HPG và HSG ghi nhận sản lượng tiêu thụ tăng mạnh so với quý trước.",
    ]
    resolved = resolver.resolve_many(
        [["HPG", "TIC"], ["HSG", "TIC"], ["Thép", "IND"]],
        title=title,
        paragraphs=paragraphs,
    )
    l1_out = article_expand.build_l1_output(
        "art_multiscope",
        title,
        resolved,
        {"TICKER:HPG": "LLM_ONLY", "TICKER:HSG": "LLM_ONLY"},
        agent_provider="test",
        model_used="test",
        paragraphs=paragraphs,
        article_sentiment="positive",
    )
    by_id = {e["entity_id"]: e for e in l1_out["entities"]}
    assert "TICKER:HPG" in by_id
    assert by_id["TICKER:HPG"]["source"] == "body"
    assert by_id["TICKER:HPG"]["role"] == "mentioned"
    assert "TICKER:HSG" in by_id
    assert by_id["TICKER:HSG"]["source"] == "body"
    assert by_id["TICKER:HSG"]["role"] == "mentioned"

    ind_ents = [e for e in l1_out["entities"] if e["type"].startswith("INDUSTRY")]
    assert ind_ents
    assert ind_ents[0]["role"] == "primary"
    assert ind_ents[0]["source"] in ("title", "inferred")

    ok, reasons = check_l1_dod(l1_out, title, registry=registry, body_text="\n".join(paragraphs))
    assert ok, reasons


def test_catalyst_taxonomy_and_pr_csr_cap():
    """Kiểm chứng phân loại xúc tác ek/hz/qf và khóa trần điểm xúc tác PR_CSR <= 0.15."""
    paragraphs = [
        "Ngân hàng VCB vừa trao tặng 500 triệu đồng xây dựng trường học vùng cao tại Hà Giang.",
        "Chương trình nằm trong chuỗi hoạt động an sinh xã hội thường niên của ngân hàng.",
    ]
    pr_rec = {
        "i": 0,
        "e": [["VCB", "TIC", "P", "+"]],
        "s": "VCB tài trợ 500 triệu đồng xây trường học vùng cao.",
        "k": ["Hoạt động tài trợ an sinh xã hội tại Hà Giang", "Chương trình thường niên của ngân hàng"],
        "im": "Hoạt động từ thiện củng cố hình ảnh thương hiệu nhưng không tác động đến lợi nhuận VCB.",
        "sn": "pos",
        "ts": "urg",
        "c": [0, 1],
        "ek": "PR_CSR",
        "hz": "act",
        "qf": [[0, "CAPEX_VAL", "500 triệu đồng", "0"]],
    }
    cleaned_pr, errs_pr = ac.validate_record(pr_rec, paragraphs, {})
    assert cleaned_pr is not None and not errs_pr
    gold_pr, reason_pr = article_expand.build_gold_output("art_pr", cleaned_pr, paragraphs)
    assert gold_pr is not None, reason_pr
    assert gold_pr["event_kind"] == "PR_CSR"
    assert gold_pr["horizon"] == "act"
    assert gold_pr["catalyst_score"] <= 0.15

    earn_paras = [
        "HPG công bố lợi nhuận sau thuế quý 4 đạt 3.450 tỷ đồng, tăng 32% so với cùng kỳ.",
        "Doanh thu thuần hợp nhất đạt 36.200 tỷ đồng nhờ sản lượng thép cuộn cán nóng tăng cao.",
    ]
    earn_rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P", "+"]],
        "s": "HPG báo lãi sau thuế quý 4 đạt 3.450 tỷ đồng, tăng 32%.",
        "k": ["Doanh thu hợp nhất đạt 36.200 tỷ đồng nhờ HRC", "Biên lợi nhuận ròng cải thiện mạnh"],
        "im": "Lợi nhuận tăng trưởng vượt kỳ vọng tạo động lực định giá lại cổ phiếu HPG trong ngắn hạn.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
        "ek": "EARN",
        "hz": "act",
        "qf": [
            [0, "NPAT", "3.450 tỷ đồng", "+32%"],
            [1, "REV", "36.200 tỷ đồng", "+18%"],
        ],
    }
    cleaned_earn, errs_earn = ac.validate_record(earn_rec, earn_paras, {})
    assert cleaned_earn is not None and not errs_earn
    gold_earn, reason_earn = article_expand.build_gold_output("art_earn", cleaned_earn, earn_paras)
    assert gold_earn is not None, reason_earn
    assert gold_earn["catalyst_score"] >= 0.70
    assert gold_earn["quant_facts"][0]["normalized_value"] == pytest.approx(3450e9)

    ok_dod, dod_reasons = check_dod(gold_earn, {"cleaned_text": "\n\n".join(earn_paras)})
    assert ok_dod, dod_reasons


def test_quant_fact_verbatim_grounding_and_graceful_strip():
    """Kiểm chứng tước bỏ an toàn phần tử qf không có chuỗi nguyên văn trong đoạn văn chỉ định."""
    paragraphs = [
        "FPT ghi nhận doanh thu mảng công nghệ thông tin nước ngoài đạt 1.250,5 tỷ đồng trong tháng.",
        "Lợi nhuận trước thuế tăng trưởng ổn định nhờ thị trường Nhật Bản và châu Âu.",
    ]
    rec = {
        "i": 0,
        "e": [["FPT", "TIC", "P", "+"]],
        "s": "FPT đạt doanh thu CNTT nước ngoài 1.250,5 tỷ đồng.",
        "k": ["Thị trường Nhật Bản dẫn dắt tăng trưởng", "Biên lợi nhuận khối ngoại duy trì ổn định"],
        "im": "Tăng trưởng doanh thu xuất khẩu phần mềm củng cố triển vọng lợi nhuận năm của FPT.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
        "ek": "EARN",
        "hz": "act",
        "qf": [
            [0, "REV", "1.250,5 tỷ đồng", "+25%"],
            [0, "NPAT", "9.999 tỷ đồng bịa đặt", "+99%"],
        ],
    }
    cnt: dict[str, int] = {}
    cleaned, errs = ac.validate_record(rec, paragraphs, cnt)
    assert cleaned is not None and not errs
    assert cnt.get("dropped_ungrounded_qf") == 1
    assert len(cleaned["qf"]) == 1
    assert cleaned["qf"][0][2] == "1.250,5 tỷ đồng"


def test_single_paragraph_flash_news_not_thin():
    """Kiểm chứng bài tin nhanh/công bố thông tin 1 đoạn từ 120 ký tự có số liệu không bị loại mỏng."""
    flash_disclosure = (
        "VNM: Hội đồng quản trị thông qua việc tạm ứng cổ tức đợt 2 năm 2025 bằng tiền mặt "
        "với tỷ lệ 20% mệnh giá (1 cổ phiếu nhận 2.000 đồng), ngày đăng ký cuối cùng là 15/10/2026."
    )
    assert len(flash_disclosure) >= 120
    assert not article_pack.is_thin([flash_disclosure])

    # Đoạn văn 1 đoạn có bảng PDF đính kèm cũng không bị coi là mỏng
    pdf_table_para = (
        "[BẢNG PDF: Báo cáo tài chính quý 3 ghi nhận doanh thu thuần đạt 12.400 tỷ đồng, "
        "lợi nhuận sau thuế của cổ đông công ty mẹ đạt 1.850 tỷ đồng.]"
    )
    assert len(pdf_table_para) >= 120
    assert not article_pack.is_thin([pdf_table_para])

    # Đoạn văn ngắn dưới 120 ký tự hoặc không có dữ kiện tài chính vẫn bị coi là mỏng
    assert article_pack.is_thin(["Tin ngắn một dòng không đủ độ dài."])
    assert article_pack.is_thin(["Đoạn văn dài nhưng hoàn toàn không chứa bất kỳ con số hay dữ kiện tài chính nào cả. " * 3])


def test_pit_date_only_and_hose_holiday_no_lookahead():
    """Kiểm chứng bài chỉ có ngày YYYY-MM-DD đẩy sang T+1 và lịch nghỉ lễ HOSE nhảy phiên chính xác."""
    holidays = sg.load_hose_holidays()
    # Ngày 2026-09-24 (thứ Năm) chỉ có date, không có giờ phút -> gán 23:59:59 -> chuyển sang thứ Sáu 2026-09-25
    pit_dt = sg.pit_ingest_ts("2026-09-24", None)
    assert pit_dt is not None
    assert (pit_dt.hour, pit_dt.minute, pit_dt.second) == (23, 59, 59)
    assert sg.trade_date_of(pit_dt, holidays) == date(2026, 9, 25)

    # Nếu có fetched_at chi tiết trong giờ giao dịch cùng ngày thì giữ nguyên giờ fetched_at
    pit_with_fetch = sg.pit_ingest_ts("2026-09-24", "2026-09-24T10:30:00+07:00")
    assert pit_with_fetch is not None
    assert (pit_with_fetch.hour, pit_with_fetch.minute) == (10, 30)
    assert sg.trade_date_of(pit_with_fetch, holidays) == date(2026, 9, 24)

    # Bài đăng sau 14:45 ngày thứ Tư 2026-04-29 trước kỳ nghỉ lễ 30/4 - 1/5 và cuối tuần 2/5 - 3/5
    # Phiên giao dịch kế tiếp bắt buộc là thứ Hai 2026-05-04
    pre_holiday_after_close = datetime(2026, 4, 29, 15, 0, tzinfo=VN)
    assert sg.trade_date_of(pre_holiday_after_close, holidays) == date(2026, 5, 4)


def test_causal_source_baseline_and_entity_sentiment_routing(tmp_path):
    """Kiểm chứng chuẩn hóa nguồn báo nhân quả không rò rỉ tương lai và định tuyến sắc thái theo thực thể."""
    store = k.make_store(tmp_path)
    day1 = date(2026, 9, 21)
    day2 = date(2026, 9, 22)

    def _insert_article(aid: str, d: date, hh: int, ents_payload: list[dict], art_sent: str):
        ts = datetime(d.year, d.month, d.day, hh, 0, tzinfo=VN).isoformat(timespec="seconds")
        conn = store.connect()
        conn.execute(
            "INSERT OR REPLACE INTO articles (url, url_title_hash, title, source_domain, "
            "published_at, fetched_at) VALUES (?, ?, ?, ?, ?, ?)",
            (f"http://x/{aid}", aid, "Tin", "cafef.vn", ts, ts),
        )
        conn.commit()
        conn.close()
        store.insert_l1_output({
            "article_id": aid,
            "output_json": json.dumps({"entities": ents_payload}),
            "recognized": 1,
            "agent_provider": "p",
            "model_used": "m",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": ts,
            "l1_source": "agent",
        })
        store.insert_agent_output({
            "article_id": aid,
            "raw_sha256": f"sha_{aid}",
            "work_item_id": None,
            "output_json": json.dumps({"sentiment": art_sent}),
            "agent_provider": "p",
            "model_used": "m",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": ts,
        })

    # Ngày 1: một bài có HPG (+) và HSG (-)
    _insert_article(
        "a_day1",
        day1,
        10,
        [
            {"entity_id": "TICKER:HPG", "in_list": True, "ent_sentiment": "positive", "role": "primary"},
            {"entity_id": "TICKER:HSG", "in_list": True, "ent_sentiment": "negative", "role": "mentioned"},
        ],
        "positive",
    )

    conn = store._connect()
    try:
        res_before = sg.build_all(conn, today=day1, days=10, write=False)
        hpg_day1_before = next(
            r for r in res_before["signal_daily"]
            if r["entity_id"] == "TICKER:HPG" and r["trade_date"] == day1.isoformat()
        )
        hsg_day1_before = next(
            r for r in res_before["signal_daily"]
            if r["entity_id"] == "TICKER:HSG" and r["trade_date"] == day1.isoformat()
        )
        assert hpg_day1_before["net_sent_volume"] == pytest.approx(1.0)
        assert hsg_day1_before["net_sent_volume"] == pytest.approx(-1.0)
        assert hpg_day1_before["net_sent_story"] == pytest.approx(1.0)
        assert hsg_day1_before["net_sent_story"] == pytest.approx(-1.0)
    finally:
        conn.close()

    # Chèn thêm 5 bài tiêu cực ở tương lai (day2 > day1) từ cùng nguồn cafef.vn
    for idx in range(5):
        _insert_article(
            f"a_day2_{idx}",
            day2,
            9 + idx,
            [{"entity_id": "TICKER:HPG", "in_list": True, "ent_sentiment": "negative"}],
            "negative",
        )

    conn = store._connect()
    try:
        res_after = sg.build_all(conn, today=day2, days=10, write=False)
        hpg_day1_after = next(
            r for r in res_after["signal_daily"]
            if r["entity_id"] == "TICKER:HPG" and r["trade_date"] == day1.isoformat()
        )
        # Nhờ chuẩn hóa nguồn nhân quả theo phiên d, net_sent_norm của day1 KHÔNG bị thay đổi bởi dữ liệu day2
        assert hpg_day1_after["net_sent_norm"] == pytest.approx(hpg_day1_before["net_sent_norm"])

        # Kiểm chứng thêm kho đặc trưng PIT verify_zero_lookahead tại mốc cắt cuối ngày day1
        cutoff_day1 = datetime(day1.year, day1.month, day1.day, 15, 0, tzinfo=VN)
        assert pf.verify_zero_lookahead(
            conn,
            cutoff=cutoff_day1,
            future_articles=[
                {
                    "article_id": "future_probe_1",
                    "published_at": datetime(day2.year, day2.month, day2.day, 10, 0, tzinfo=VN).isoformat(),
                    "entities": ["TICKER:HPG"],
                    "sentiment": "negative",
                }
            ],
        )
    finally:
        conn.close()


def test_falsification_audit_5_gates_50_questions():
    """Kiểm chứng bộ kiểm toán bác bỏ liên tục chạy đủ 5 cổng, 50 câu hỏi và bắt đúng lỗ hổng PIT pre-M3 tại Q47."""
    conn = sqlite3.connect(":memory:")
    try:
        report = falsification_audit.run_falsification_audit(conn, days=14)
    finally:
        conn.close()

    assert report["total_gates"] == 5
    assert report["total_questions"] == 50
    # Trạng thái pre-M3 trung thực: Q47 phát hiện rò rỉ analyzed_at > cutoff (ISS-03) trong pit_features.py;
    # sau khi M3 khắc phục ISS-03, passed_questions sẽ trở về 50 và all_passed là True.
    assert report["passed_questions"] == 49
    assert report["failed_questions"] == 1
    assert report["all_passed"] is False
    failed = [q for q in report["questions"] if not q["passed"]]
    assert [q["id"] for q in failed] == ["Q47"]
    assert "analyzed_at_lookahead_ok=False" in failed[0]["evidence"]
    assert len(report["gates"]) == 5
    gates_by_name = {g["gate"]: g for g in report["gates"]}
    assert all(
        gates_by_name[g]["status"] == "PASS" and gates_by_name[g]["passed"] == 10
        for g in gates_by_name
        if g != "GATE_5_PIT_QUANT_INTEGRITY"
    )
    assert gates_by_name["GATE_5_PIT_QUANT_INTEGRITY"]["passed"] == 9
    assert gates_by_name["GATE_5_PIT_QUANT_INTEGRITY"]["failed"] == 1
