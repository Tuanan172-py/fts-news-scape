"""Opt-in article-compact-v3 impacts (draft ADR-0028): accepted grammar and the attack table."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.agent import article_contract as ac
from src.agent import impact_contract as ic

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_article_prefix  # noqa: E402

PARAS = ["Đoạn văn đủ dài để làm chứng cứ trích dẫn trong bài.", "Đoạn văn thứ hai cũng đủ dài để trích dẫn."]
GOOD_X = [["HPG", "TIC", "+", 2, "s", "earnings", "Giá thép tăng nâng biên lợi nhuận quý tới."]]


def rec(**over):
    base = {"i": 0, "e": [["Hòa Phát", "COM"], ["HPG", "TIC"]], "s": "Tóm tắt một câu.",
            "k": ["Luận điểm một", "Luận điểm hai"],
            "im": "Hàm ý thị trường đủ dài để vượt qua ngưỡng bốn mươi ký tự.",
            "sn": "pos", "ts": "today", "c": [0, 1], "x": GOOD_X}
    base.update(over)
    return base


def v3(**over):
    return ac.validate_record(rec(**over), PARAS, impacts=True)


def test_v2_is_unchanged_and_rejects_x():
    out, errs = ac.validate_record(rec(), PARAS)
    assert out is None and errs == ["unknown_key:x"]
    base = rec()
    del base["x"]
    out, errs = ac.validate_record(base, PARAS)
    assert errs == [] and "x" not in out


def test_v3_accepts_and_expands():
    out, errs = v3()
    assert errs == []
    assert out["x"] == [{"surface": "HPG", "group": "TIC", "dir": "+", "sev": 2, "horizon": "short",
                         "channel": "earnings", "why": "Giá thép tăng nâng biên lợi nhuận quý tới."}]


def test_v3_requires_x_and_accepts_empty():
    base = rec()
    del base["x"]
    assert ac.validate_record(base, PARAS, impacts=True) == (None, ["missing:x"])
    out, errs = v3(x=[])
    assert errs == [] and out["x"] == []


def test_surface_match_is_case_insensitive():
    out, errs = v3(x=[["hpg", "TIC", "0", 0, "l", "other", "Không ảnh hưởng trực tiếp."]])
    assert errs == [] and out["x"][0]["surface"] == "hpg"


@pytest.mark.parametrize("item, code", [
    (["MLS", "TIC", "+", 2, "s", "earnings", "Mã không có trong e."], "unlisted:x:MLS"),
    (["HPG", "COM", "+", 2, "s", "earnings", "Sai nhóm so với e."], "unlisted:x:HPG"),
    (["HPG", "tic", "+", 2, "s", "earnings", "Nhóm viết thường."], "unlisted:x:HPG"),
    (["HPG", "TIC", "up", 2, "s", "earnings", "Hướng ngoài enum."], "enum:x.dir:'up'"),
    (["HPG", "TIC", "+", 4, "s", "earnings", "Mức vượt thang."], "enum:x.sev:4"),
    (["HPG", "TIC", "+", "2", "s", "earnings", "Mức là chuỗi."], "enum:x.sev:'2'"),
    (["HPG", "TIC", "+", True, "s", "earnings", "Mức là bool."], "enum:x.sev:True"),
    (["HPG", "TIC", "+", 2.0, "s", "earnings", "Mức là số thực."], "enum:x.sev:2.0"),
    (["HPG", "TIC", "+", 0, "s", "earnings", "Mức 0 mà có hướng."], "rule:x.sev0_dir"),
    (["HPG", "TIC", "+", 2, "short", "earnings", "Kỳ hạn viết dài."], "enum:x.horizon:'short'"),
    (["HPG", "TIC", "+", 2, "s", "price", "Kênh ngoài enum."], "enum:x.channel:'price'"),
    (["HPG", "TIC", "+", 2, "s", "earnings", "   "], "text:x.why"),
    (["HPG", "TIC", "+", 2, "s", "earnings", "x" * 241], "text:x.why"),
    (["HPG", "TIC", "+", 2, "s", "earnings"], "shape:x"),
    ({"surface": "HPG"}, "shape:x"),
    ([1, "TIC", "+", 2, "s", "earnings", "Bề mặt không phải chuỗi."], "shape:x"),
])
def test_attack_table_is_rejected(item, code):
    assert v3(x=[item]) == (None, [code])


def test_x_must_be_a_list_and_unique_per_entity():
    assert v3(x={"HPG": 1}) == (None, ["type:x"])
    assert v3(x=GOOD_X + [["hpg", "TIC", "-", 1, "l", "other", "Lặp thực thể."]]) == (None, ["duplicate:x:hpg"])


def test_bad_entities_do_not_reach_impact_validation():
    out, errs = v3(e=[["HPG", "XYZ"]])
    assert out is None and errs == ["enum:e.group:XYZ"]


def test_enums_match_news_watch_rubric():
    assert ic.CHANNELS == ("earnings", "dividend", "capital", "legal", "policy", "flows", "operations", "other")
    assert ic.WHY_MAX == 240 and ic.DIRS == ("+", "-", "0")


def test_stamps_are_complete_and_stable():
    now = datetime(2026, 11, 16, 3, 0, tzinfo=timezone.utc)
    s = ic.stamps(prompt_text="prompt", runner="agy", model="gemini-3.8-flash-low", now=now)
    assert s == {"contract_version": "article-compact-v3", "rubric_version": "r3",
                 "prompt_hash": ic.prompt_hash("prompt"), "runner": "agy",
                 "model": "gemini-3.8-flash-low", "processed_at": "2026-11-16T03:00:00+00:00"}
    assert len(s["prompt_hash"]) == 16 and ic.prompt_hash("prompt") != ic.prompt_hash("prompt ")


def _example_output(text: str) -> list[dict]:
    start = text.index("```json", text.index("Kết quả ra:")) + len("```json")
    return json.loads(text[start:text.index("```", start)])


EXAMPLE_PARAS = {
    0: ["Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý 3 đạt 3.200 tỷ đồng, tăng 25% so với cùng kỳ.",
        "Sản lượng thép cuộn cán nóng HRC tăng 32%, biên lợi nhuận gộp mở rộng lên 14,1%.",
        "Ông Trần Đình Long cho biết thuế chống bán phá giá tạo dư địa tăng giá bán nội địa."],
    1: ["VNDirect công bố báo cáo quản trị định kỳ, không ghi nhận thay đổi nhân sự cấp cao."],
}


def test_v3_prefix_example_passes_the_v3_validator():
    text = build_article_prefix.build([], impacts=True)
    records = _example_output(text)
    assert len(records) == 2
    for r in records:
        out, errs = ac.validate_record(r, EXAMPLE_PARAS[r["i"]], impacts=True)
        assert errs == [], (r["i"], errs)
        assert len(out["x"]) == len(out["e"])
    assert "## Đánh giá tác động `x` (rubric r3)" in text


def test_v3_market_wrap_example_is_valid_and_all_sev_0():
    text = build_article_prefix.build([], impacts=True)
    line = next(ln for ln in text.splitlines() if ln.startswith('`[["VN-Index"'))
    items = json.loads(line.strip("`"))
    entities = [[s, g] for s, g, *_ in items]
    out, errs = ic.validate_impacts(items, entities)
    assert errs == [] and len(out) == 5
    assert all(i[2] == "0" and i[3] == 0 for i in items)


def test_v3_example_does_not_rate_the_sector_on_one_company_result():
    text = build_article_prefix.build([], impacts=True)
    sector = next(i for i in _example_output(text)[0]["x"] if i[1] == "IND")
    assert sector[3] <= 1 and sector[5] == "policy"


def test_v2_prefix_is_unchanged_by_the_variant():
    text = build_article_prefix.build([])
    assert "rubric r" not in text and '"x":' not in text and "Example, a market wrap" not in text
    for r in _example_output(text):
        assert "x" not in r
        assert ac.validate_record(r, EXAMPLE_PARAS[r["i"]])[1] == []
