"""Unit tests for stratified sampling, repacking, and repair aggregation in v3_cost_sample."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "maintenance" / "v3_cost_sample.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("v3_cost_sample_mod", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_select_stratified_articles_balances_domains_and_deduplicates():
    mod = _load_module()
    pool = [
        {"article_id": f"c{i}", "source_domain": "cafef.vn", "item": {"i": i, "t": f"C{i}", "p": ["x" * 30]}}
        for i in range(10)
    ] + [
        {"article_id": f"v{i}", "source_domain": "vneconomy.vn", "item": {"i": i, "t": f"V{i}", "p": ["y" * 30]}}
        for i in range(4)
    ] + [
        {"article_id": "c0", "source_domain": "cafef.vn", "item": {"i": 99, "t": "DUP", "p": ["z" * 30]}}
    ]

    selected, spread = mod.select_stratified_articles(pool, 8)
    assert len(selected) == 8
    assert len({x["article_id"] for x in selected}) == 8
    assert spread == {"cafef.vn": 4, "vneconomy.vn": 4}


def test_build_repacked_batches_writes_compact_json_and_reindexes(tmp_path):
    mod = _load_module()
    articles = [
        {"article_id": f"id_{i}", "source_domain": "cafef.vn", "item": {"i": 50 + i, "t": f"T{i}", "p": ["a" * 25]}}
        for i in range(5)
    ]
    batches = mod.build_repacked_batches(
        articles,
        2,
        tag="TEST",
        packet_dir=tmp_path / "pkts",
        day="2026-12-03",
    )
    assert [b["n"] for b in batches] == [2, 2, 1]
    raw = Path(batches[0]["path"]).read_text(encoding="utf-8")
    assert "\n" not in raw
    parsed = json.loads(raw)
    assert parsed["d"] == "2026-12-03"
    assert [a["i"] for a in parsed["a"]] == [0, 1]


def test_summarize_arm_run_combines_pass1_and_repair_costs():
    mod = _load_module()
    p1 = [
        {
            "batch_id": "b1",
            "n": 25,
            "status": "PARTIAL",
            "meta": {
                "items_total": 25,
                "items_valid": 20,
                "usage": {"input_tokens": 1000, "output_tokens": 500, "thinking_tokens": 200, "total_tokens": 1500},
                "latency_seconds": 40.0,
                "transport": {"raw_records": 22},
                "domain_errors": ["i=1: missing:x", "i=2: missing:x"],
            },
        }
    ]
    rep = [
        {
            "batch_id": "b1_r1",
            "n": 5,
            "status": "OK",
            "meta": {
                "items_total": 5,
                "items_valid": 5,
                "usage": {"input_tokens": 400, "output_tokens": 200, "thinking_tokens": 50, "total_tokens": 600},
                "latency_seconds": 15.0,
                "transport": {"raw_records": 5},
                "domain_errors": [],
            },
        }
    ]
    summary = mod.summarize_arm_run(p1, rep, total_articles=25)
    assert summary["pass1"]["truncated_articles"] == 3
    assert summary["total"]["batches"] == 2
    assert summary["total"]["items_valid"] == 25
    assert summary["total"]["completion_rate"] == 1.0
    assert summary["total"]["pass1_truncation_rate"] == 0.12
    assert summary["total"]["missing_x_count"] == 2
    assert summary["total"]["total_tokens"] == 2100
    assert summary["total"]["latency_s"] == 55.0
