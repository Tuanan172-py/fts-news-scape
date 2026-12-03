"""v3 outputs become impact labels keyed by catalog id (scripts/impact_labels.py)."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import impact_labels  # noqa: E402

PARAS = ["Đoạn văn đủ dài để làm chứng cứ trích dẫn trong bài.", "Đoạn văn thứ hai cũng đủ dài để trích dẫn."]
PACKET = {"d": "2026-11-10", "n": 2, "a": [{"i": 0, "t": "Hòa Phát báo lãi", "p": PARAS},
                                         {"i": 1, "t": "Tiêu đề một", "p": PARAS}]}
MAP = {"index": {"0": "art-0", "1": "art-1"}}


@dataclass
class R:
    entity_id: str | None


class FakeResolver:
    table = {("hòa phát", "COM"): "TICKER:HPG", ("hpg", "TIC"): "TICKER:HPG", ("thép", "IND"): "IND_GICS3:THEP"}

    def resolve_one(self, surface, group, title=""):
        return R(self.table.get((surface.lower(), group)))


def rec(i, e, x, **over):
    base = {"i": i, "e": e, "s": "Hòa Phát báo lãi quý ba.", "k": ["Luận điểm một", "Luận điểm hai"],
            "im": "Hàm ý thị trường đủ dài để vượt qua ngưỡng bốn mươi ký tự.", "sn": "pos", "ts": "today",
            "c": [0, 1], "x": x}
    base.update(over)
    return base


def test_resolves_merges_collisions_and_counts():
    out = [rec(0, [["Hòa Phát", "COM"], ["HPG", "TIC"], ["Thép", "IND"], ["Lạ", "COM"]],
               [["Hòa Phát", "COM", "+", 1, "s", "earnings", "Lý do một."],
                ["HPG", "TIC", "+", 2, "l", "earnings", "Lý do hai."],
                ["Thép", "IND", "0", 0, "s", "other", "Chỉ nhắc qua."],
                ["Lạ", "COM", "-", 1, "s", "other", "Không có trong danh mục."]]),
           rec(1, [["HPG", "TIC"]], [["HPG", "TIC", "up", 1, "s", "earnings", "Sai hướng."]])]
    labels, st = impact_labels.to_labels([(PACKET, MAP, json.dumps(out, ensure_ascii=False))], FakeResolver())
    assert [lb["article_id"] for lb in labels] == ["art-0"]
    imps = {i["entity"]: (i["dir"], i["sev"], i["surface"]) for i in labels[0]["impacts"]}
    assert imps == {"TICKER:HPG": ("+", 2, "HPG"), "IND_GICS3:THEP": ("0", 0, "Thép")}
    assert (st["articles"], st["labelled"], st["rejected"], st["missing"]) == (2, 1, 1, 0)
    assert (st["x_items"], st["unresolved"], st["collisions"]) == (4, 1, 1)
    assert st["error_codes"] == {"enum:x.dir:'up'": 1}


def test_engine_row_carries_what_the_engine_ingest_reads():
    out = [rec(0, [["HPG", "TIC"]], [["HPG", "TIC", "+", 2, "l", "earnings", "Lý do."]], ts="urg")]
    labels, _ = impact_labels.to_labels([(PACKET, {"index": {"0": "art-0"}}, json.dumps(out, ensure_ascii=False))],
                                        FakeResolver())
    row = impact_labels.engine_row(labels[0], "seat", "gemini-3.8-flash")
    assert row == {"article_id": "art-0", "title": "Hòa Phát báo lãi", "published_at": "2026-11-10",
                   "summary": "Hòa Phát báo lãi quý ba.", "time_sensitivity": "urgent", "runner": "seat",
                   "model": "gemini-3.8-flash",
                   "impacts": [{"id": "TICKER:HPG", "surface": "HPG", "dir": "+", "sev": 2, "horizon": "long",
                                "channel": "earnings", "why": "Lý do."}]}


def test_missing_record_and_fenced_output():
    raw = "```json\n" + json.dumps([rec(0, [], [])], ensure_ascii=False) + "\n```"
    labels, st = impact_labels.to_labels([(PACKET, MAP, raw)], FakeResolver())
    assert [lb["impacts"] for lb in labels] == [[]]
    assert st["missing"] == 1 and st["labelled"] == 1


def test_cli_reports_an_empty_directory(tmp_path, capsys):
    assert impact_labels.main([str(tmp_path), "--out", str(tmp_path / "l.jsonl")]) == 2
    assert "0 batches found" in capsys.readouterr().out
