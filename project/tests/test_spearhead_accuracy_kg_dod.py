"""Bộ kiểm thử nghiệm thu Wave C (ADR 0023): Entity Precision/Recall, Financial KG, Story Chain & Semantic DoD."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from scripts import curate_entities_pack  # noqa: E402
from src.agent.dod import check_dod  # noqa: E402
from src.agent.entities import EntityRegistry, strip_legal_affixes  # noqa: E402
from src.agent.intent_resolve import IntentResolver, ResolveReport, reconcile_entities  # noqa: E402
from src.agent.kg_resolver import FinancialKG, expand_kg_entities, load_kg  # noqa: E402
from src.pipeline import story_cluster as sc  # noqa: E402

SAMPLE_ENTITIES = [
    {"entity_id": "TICKER:HPG", "type": "TICKER", "code": "HPG",
     "canonical_name": "CTCP Tập đoàn Hòa Phát",
     "aliases": ["CTCP Tập đoàn Hòa Phát", "Hòa Phát"],
     "attributes": {"gics1": "Nguyên vật liệu"}, "sources": []},
    {"entity_id": "TICKER:HSG", "type": "TICKER", "code": "HSG",
     "canonical_name": "CTCP Tập đoàn Hoa Sen",
     "aliases": ["CTCP Tập đoàn Hoa Sen", "Hoa Sen"],
     "attributes": {"gics1": "Nguyên vật liệu"}, "sources": []},
    {"entity_id": "TICKER:NKG", "type": "TICKER", "code": "NKG",
     "canonical_name": "CTCP Thép Nam Kim",
     "aliases": ["CTCP Thép Nam Kim", "Thép Nam Kim"],
     "attributes": {"gics1": "Nguyên vật liệu"}, "sources": []},
    {"entity_id": "TICKER:VIC", "type": "TICKER", "code": "VIC",
     "canonical_name": "Tập đoàn Vingroup",
     "aliases": ["Tập đoàn Vingroup", "Vingroup"],
     "attributes": {"gics1": "Bất động sản"}, "sources": []},
    {"entity_id": "TICKER:FLC", "type": "TICKER", "code": "FLC",
     "canonical_name": "CTCP Tập đoàn FLC",
     "aliases": ["CTCP Tập đoàn FLC", "Tập đoàn FLC"],
     "attributes": {"gics1": "Bất động sản"}, "sources": []},
    {"entity_id": "TICKER:PGD", "type": "TICKER", "code": "PGD",
     "canonical_name": "CTCP Phân phối Khí thấp áp Dầu khí Việt Nam",
     "aliases": ["Khí thấp áp"], "attributes": {}, "sources": []},
    {"entity_id": "MACRO_GEO:MY", "type": "MACRO_GEO", "code": "MY",
     "canonical_name": "Mỹ", "aliases": ["Mỹ", "Hoa Kỳ", "US"],
     "attributes": {}, "sources": []},
    {"entity_id": "MACRO_GEO:NGA", "type": "MACRO_GEO", "code": "NGA",
     "canonical_name": "Nga", "aliases": ["Nga", "Russia"],
     "attributes": {}, "sources": []},
    {"entity_id": "IND_GICS3:NUOC", "type": "INDUSTRY_GICS3", "code": "NUOC",
     "canonical_name": "Nước", "aliases": ["Nước", "ngành nước", "cấp nước"],
     "attributes": {}, "sources": []},
    {"entity_id": "MACRO_THEME:THUE_THUONG_MAI", "type": "MACRO_THEME", "code": "THUE_THUONG_MAI",
     "canonical_name": "Thuế thương mại",
     "aliases": ["Thuế thương mại", "thuế chống bán phá giá", "thuế tự vệ"],
     "attributes": {}, "sources": []},
]


@pytest.fixture
def reg():
    return EntityRegistry(SAMPLE_ENTITIES)


def test_intent_resolver_enforces_morphology_context_and_multi_occurrence_guards(reg):
    """IntentResolver phải chặn false-positive hình thái/ngữ cảnh nhưng giữ lại nếu có lần xuất hiện đúng."""
    resolver = IntentResolver(reg)

    # 1. Địa danh Mỹ Đình bị chặn
    r_fp_my = resolver.resolve_one("Mỹ", "GEO", title="Khu đô thị Mỹ Đình mở bán dự án mới")
    assert not r_fp_my.in_list and r_fp_my.entity_id is None

    # 2. Tên người Bà Trần Kim Nga bị chặn
    r_fp_nga = resolver.resolve_one("Nga", "GEO", title="Bà Trần Kim Nga đăng ký mua 1 triệu cổ phiếu")
    assert not r_fp_nga.in_list and r_fp_nga.entity_id is None

    # 3. Từ đơn "Nước" trong "giá vàng trong nước" bị chặn bởi drop_bare / context guard
    r_fp_nuoc = resolver.resolve_one("Nước", "IND", title="Giá vàng trong nước tăng mạnh")
    assert not r_fp_nuoc.in_list and r_fp_nuoc.entity_id is None

    # 4. PGD trong ngữ cảnh ngân hàng bị chặn kể cả khi mô hình phát ["PGD", "TIC"]
    r_fp_pgd = resolver.resolve_one("PGD", "TIC", title="MBB: Quyết định thành lập PGD Chợ Tân Bình")
    assert not r_fp_pgd.in_list and r_fp_pgd.entity_id is None

    # 5. Đa xuất hiện: "Mỹ Đình" (bị chặn) + "Chính phủ Mỹ" (hợp lệ) trong cùng câu -> phải giữ MACRO_GEO:MY
    r_multi_my = resolver.resolve_one(
        "Mỹ", "GEO", title="Hội nghị tại Mỹ Đình bàn về chính sách thuế của Chính phủ Mỹ"
    )
    assert r_multi_my.in_list and r_multi_my.entity_id == "MACRO_GEO:MY"


def test_intent_resolver_strips_legal_affixes_for_com_and_tic(reg):
    """Các biến thể tiền tố/hậu tố pháp lý chưa khai báo sẵn vẫn phân giải đúng về mã niêm yết."""
    assert strip_legal_affixes("Tổng Công ty Cổ phần Tập đoàn Hòa Phát - CTCP") == "Hòa Phát"
    resolver = IntentResolver(reg)
    r = resolver.resolve_one("Tổng Công ty Cổ phần Hòa Phát", "COM", title="Tổng Công ty Cổ phần Hòa Phát công bố BCTC")
    assert r.in_list and r.entity_id == "TICKER:HPG" and r.method == "alias"


def test_kg_person_temporal_resolution_and_1hop_project_subsidiary(reg):
    """Đồ thị tri thức phân giải 1-hop lãnh đạo (có kiểm tra hiệu lực thời gian), công ty con và dự án."""
    kg = load_kg()
    resolver = IntentResolver(reg, kg=kg)

    # 1. Ông Trần Đình Long -> TICKER:HPG
    r_long = resolver.resolve_one("ông Trần Đình Long", "PER", title="Ông Trần Đình Long nói về thép HRC", published_at="2026-10-01")
    assert r_long.in_list and r_long.entity_id == "TICKER:HPG"
    assert r_long.via_kg and "PER:TRAN_DINH_LONG" in r_long.via_kg

    # 2. Kiểm tra hiệu lực thời gian (valid_to = 2022-03-29 cho Trịnh Văn Quyết tại FLC)
    r_quyet_2021 = resolver.resolve_one("ông Trịnh Văn Quyết", "PER", title="Ông Trịnh Văn Quyết họp ĐHCĐ", published_at="2021-06-15")
    assert r_quyet_2021.in_list and r_quyet_2021.entity_id == "TICKER:FLC"
    r_quyet_2026 = resolver.resolve_one("ông Trịnh Văn Quyết", "PER", title="Tin năm 2026", published_at="2026-10-01")
    assert not r_quyet_2026.in_list and r_quyet_2026.entity_id is None

    # 3. Dự án trọng điểm: Dự án Dung Quất 2 -> TICKER:HPG
    r_prj = resolver.resolve_one("Dự án Dung Quất 2", "COM", title="Tiến độ Dự án Dung Quất 2 đạt 80%")
    assert r_prj.in_list and r_prj.entity_id == "TICKER:HPG"
    assert r_prj.via_kg and "PRJ:DUNG_QUAT_2" in r_prj.via_kg


def test_kg_2hop_value_chain_propagation_polarity(reg):
    """Lan truyền chuỗi giá trị 2-hop gán đúng chiều sắc thái cho mã hưởng lợi (+1) và chịu thiệt (-1)."""
    kg = load_kg()
    resolver = IntentResolver(reg, kg=kg)
    base = resolver.resolve_many([["thuế chống bán phá giá", "THM"]], title="Áp thuế chống bán phá giá thép HRC")
    expanded = expand_kg_entities(base, article_sentiment="pos", kg=kg, registry=reg)
    by_eid = {e.entity_id: e for e in expanded if e.entity_id}

    assert "MACRO_THEME:THUE_THUONG_MAI" in by_eid
    assert "TICKER:HPG" in by_eid
    assert by_eid["TICKER:HPG"].method == "kg_2hop"
    assert by_eid["TICKER:HPG"].polarity == "pos"
    assert by_eid["TICKER:HPG"].role == "mentioned"
    assert "TICKER:HSG" in by_eid and by_eid["TICKER:HSG"].polarity == "neg"
    assert "TICKER:NKG" in by_eid and by_eid["TICKER:NKG"].polarity == "neg"


def test_resolve_many_supports_both_2tuple_and_4tuple_with_role_and_polarity(reg):
    """resolve_many và reconcile_entities tương thích ngược với 2-tuple và hỗ trợ đầy đủ 4-tuple."""
    resolver = IntentResolver(reg)
    report = ResolveReport()
    pairs = [
        ["HPG", "TIC", "P", "+"],
        ["Hoa Sen", "COM", "M", "-"],
        ["Hòa Phát", "COM"],
    ]
    title = "HPG hưởng lợi lớn trong khi Hoa Sen chịu áp lực chi phí"
    resolved = resolver.resolve_many(pairs, title=title, report=report)
    by_surf = {e.surface: e for e in resolved}
    assert by_surf["HPG"].role == "primary" and by_surf["HPG"].polarity == "pos"
    assert by_surf["Hoa Sen"].role == "mentioned" and by_surf["Hoa Sen"].polarity == "neg"

    code_dets = reg.detect(title)
    merged = reconcile_entities(resolved, code_dets, article_sentiment="pos")
    merged_by_id = {m["entity_id"]: m for m in merged}
    assert merged_by_id["TICKER:HPG"]["provenance"] == "BOTH"
    assert merged_by_id["TICKER:HPG"]["ent_sentiment"] == "positive"
    assert merged_by_id["TICKER:HSG"]["role"] == "mentioned"
    assert merged_by_id["TICKER:HSG"]["ent_sentiment"] == "negative"


def test_story_cluster_fact_tuple_novelty_and_60d_event_chain():
    """story_cluster phân biệt bản viết lại không có số mới (novelty=none), bản cập nhật số mới (new_facts) và nối chuỗi 60 ngày."""
    base_words = " ".join(f"w{i}" for i in range(200))
    rewrite_words = " ".join(f"w{i}" for i in range(170)) + " " + " ".join(f"x{i}" for i in range(30))
    update_words = " ".join(f"w{i}" for i in range(130)) + " " + " ".join(f"y{i}" for i in range(70))

    t0 = 1_759_200_000.0
    d1 = sc.make_doc("a1", "HPG ước lãi 3200 tỷ đồng quý 3", "cafef.vn", t0, "HPG 3200 " + base_words, frozenset({"HPG"}))
    d2 = sc.make_doc("a2", "HPG ước lãi 3200 tỷ đồng trong quý 3", "vietstock.vn", t0 + 3600, "HPG 3200 " + rewrite_words, frozenset({"HPG"}))
    d3 = sc.make_doc("a3", "HPG chính thức chốt lãi 3450 tỷ đồng quý 3", "vneconomy.vn", t0 + 7200, "HPG 3450 " + update_words, frozenset({"HPG"}))
    # Sự kiện tiếp theo cách 15 ngày (> 48h nên khác cluster_id cấp 1, nhưng < 60 ngày nên chung event_chain_id)
    d4 = sc.make_doc(
        "a4",
        "HPG giải trình kết quả lãi 3450 tỷ đồng quý 3 lên HOSE",
        "cafef.vn",
        t0 + 15 * 86400,
        "HPG 3450 " + " ".join(f"z{i}" for i in range(180)),
        frozenset({"HPG"}),
    )

    rows_rewrite = {r["article_id"]: r for r in sc.build_clusters([d1, d2])}
    assert rows_rewrite["a2"]["role"] == "candidate"
    assert rows_rewrite["a2"]["evidence"]["novelty"] == "none"

    rows_update = {r["article_id"]: r for r in sc.build_clusters([d1, d3, d4])}
    assert rows_update["a3"]["role"] == "candidate"
    assert rows_update["a3"]["evidence"]["novelty"] == "new_facts"
    assert "3450" in rows_update["a3"]["evidence"]["new_numbers"]

    # d1 và d4 khác cluster_id cấp 1 nhưng cùng event_chain_id với chain_seq 0 -> 1
    assert rows_update["a1"]["cluster_id"] != rows_update["a4"]["cluster_id"]
    assert rows_update["a1"]["evidence"]["event_chain_id"] == rows_update["a4"]["evidence"]["event_chain_id"]
    assert rows_update["a1"]["evidence"]["chain_seq"] == 0
    assert rows_update["a4"]["evidence"]["chain_seq"] == 1


def test_dod_semantic_entailment_catches_hallucinated_numbers_decoupled_citations_and_near_copy():
    """Cổng DoD bắt được số liệu bịa đặt, trích dẫn lệch đoạn [0, 1] và luận điểm sao chép gần nguyên văn."""
    p0 = "Đoạn mở đầu giới thiệu bối cảnh chung của ngành thép thế giới trong nửa đầu năm nay."
    p1 = "Các doanh nghiệp trong ngành đang tập trung tái cơ cấu danh mục sản phẩm và thị trường xuất khẩu."
    p2 = "Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý 3 đạt 3.200 tỷ đồng, sản lượng HRC đạt 850 nghìn tấn."
    wp = {
        "article_id": "art_dod_1",
        "title": "Hòa Phát công bố kết quả kinh doanh quý 3",
        "cleaned_text": f"{p0}\n\n{p1}\n\n{p2}",
    }

    # 1. Bản ghi chuẩn (trích dẫn p2 chứa số 3.200 và 850) -> PASS
    valid_out = {
        "article_id": "art_dod_1",
        "summary": "Hòa Phát ghi nhận lợi nhuận sau thuế quý 3 đạt 3.200 tỷ đồng nhờ tiêu thụ HRC khả quan.",
        "key_points": [
            "Lợi nhuận ròng quý 3 đạt mốc 3.200 tỷ đồng trong bối cảnh ngành phục hồi",
            "Sản lượng thép cuộn cán nóng HRC đóng góp 850 nghìn tấn vào tổng sản lượng",
        ],
        "implication": "Tốc độ tăng trưởng sản lượng HRC giúp HPG củng cố dòng tiền và biên lợi nhuận quý 4.",
        "sentiment": "positive",
        "time_sensitivity": "today",
        "citations": [p0, p2],
    }
    ok, reasons = check_dod(valid_out, wp)
    assert ok, reasons

    # 2. Số liệu bịa đặt (9.999 tỷ không có trong bài) -> FAIL ungrounded_number
    hallucinated = {**valid_out, "summary": "Hòa Phát báo lãi đột biến 9.999 tỷ đồng trong quý 3."}
    ok_h, reasons_h = check_dod(hallucinated, wp)
    assert not ok_h and any("ungrounded_number" in r for r in reasons_h)

    # 3. Trích dẫn lệch đoạn (c=[0, 1] không chứa bất kỳ số liệu 3.200 hay 850 nào được nêu ở summary/key_points) -> FAIL citation_entailment
    decoupled = {**valid_out, "citations": [p0, p1]}
    ok_d, reasons_d = check_dod(decoupled, wp)
    assert not ok_d and any("citation_entailment" in r for r in reasons_d)

    # 4. Sao chép gần nguyên văn (chỉ thay 1 từ cuối của p2 trong key_points) -> FAIL shingle containment
    near_copy_kp = "Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý 3 đạt 3.200 tỷ đồng, sản lượng HRC đạt 850 ngàn tấn."
    near_copy_out = {**valid_out, "key_points": [near_copy_kp, valid_out["key_points"][1]]}
    ok_c, reasons_c = check_dod(near_copy_out, wp)
    assert not ok_c and any("shingle containment" in r for r in reasons_c)


def test_curate_entities_pack_aggregates_and_filters_noise(tmp_path, reg):
    """curate_entities_pack gom đúng ứng viên tần suất cao và loại bỏ nhiễu địa danh/tên người."""
    mentions_dir = tmp_path / "mentions"
    mentions_dir.mkdir(parents=True)
    batch_mentions = [
        {
            "article_id": f"aid_{i}",
            "title": f"Tập đoàn Sun Group khởi công tổ hợp du lịch mới tại Mỹ Đình đợt {i}",
            "mentions": [
                {"surface": "Sun Group", "group": "COM", "entity_id": None, "type": None, "in_list": False},
                {"surface": "Mỹ", "group": "GEO", "entity_id": None, "type": None, "in_list": False},
                {"surface": "Bà Trần Kim Nga", "group": "COM", "entity_id": None, "type": None, "in_list": False},
            ],
        }
        for i in range(4)
    ]
    (mentions_dir / "b01.mentions.json").write_text(
        json.dumps(batch_mentions, ensure_ascii=False), encoding="utf-8"
    )

    cands = curate_entities_pack.collect_unlisted_candidates(
        None, mentions_dir, reg, min_freq=3
    )
    surfaces = [c["surface"] for c in cands]
    assert "Sun Group" in surfaces
    assert "Mỹ" not in surfaces
    assert "Bà Trần Kim Nga" not in surfaces
    sun = next(c for c in cands if c["surface"] == "Sun Group")
    assert sun["proposed_entity_id"] == "TICKER:SUN_GROUP"
    assert sun["frequency"] == 4
    assert sun["human_decision"] == "pending"


def test_curate_entities_pack_cli_runs_clean_through_pipe(tmp_path):
    """Thực thi thật CLI curate_entities_pack.py qua pipe subprocess (Rule 06 §4)."""
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "curate_entities_pack.py"),
            "--mentions-dir",
            str(tmp_path),
            "--db",
            str(tmp_path / "empty.db"),
            "--dry-run",
            "--json",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.strip())
    assert payload["count"] == 0
