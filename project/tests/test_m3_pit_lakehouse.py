"""Bộ kiểm thử cho Milestone 3: PIT Integrity, Signals/Calendar, SQLite pit_features và Lakehouse Parquet."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import _userkit as k
import duckdb
import pyarrow.parquet as pq
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.analytics import pit_features as pf  # noqa: E402
from src.analytics import signals as sg  # noqa: E402
from src.export import lakehouse_publisher as lp  # noqa: E402

VN = timezone(timedelta(hours=7))
PLUGIN_TOOLS = Path.home() / ".gemini" / "config" / "plugins" / "fpts-market-intel" / "tools"


def _seed_full_row(
    store,
    aid: str,
    *,
    pub: str,
    fetch: str | None = None,
    anal: str | None = None,
    domain: str = "cafef.vn",
    symbols: str = "HPG",
    categories: str = "chung-khoan",
    entities: list[dict] | None = None,
    ag_payload: dict | None = None,
    l1_source: str = "agent",
    cluster: tuple[str, str, int] | None = None,
) -> None:
    fetch_ts = fetch or pub
    anal_ts = anal or fetch_ts
    conn = store.connect()
    conn.execute(
        "INSERT OR REPLACE INTO articles "
        "(url, url_title_hash, title, source_domain, published_at, fetched_at, symbols, categories) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (f"https://{domain}/{aid}.html", aid, f"Tiêu đề {aid}", domain, pub, fetch_ts, symbols, categories),
    )
    if cluster is not None:
        cid, role, n_src = cluster
        conn.execute(
            "INSERT OR REPLACE INTO story_clusters "
            "(cluster_id, canonical_id, first_seen_at, last_seen_at, n_members, n_sources, built_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, aid, pub, pub, n_src, n_src, anal_ts),
        )
        conn.execute(
            "INSERT OR REPLACE INTO cluster_members "
            "(article_id, cluster_id, role, method, score, evidence, decided_by, decided_at) "
            "VALUES (?, ?, ?, 'shingle', 0.95, '{}', 'test', ?)",
            (aid, cid, role, anal_ts),
        )
    conn.commit()
    conn.close()

    ents = entities if entities is not None else [
        {
            "surface": "HPG",
            "entity_id": "TICKER:HPG",
            "type": "TICKER",
            "in_list": True,
            "role": "primary",
            "provenance": "BOTH",
            "ent_sentiment": "positive",
        }
    ]
    store.insert_l1_output({
        "article_id": aid,
        "output_json": json.dumps({"entities": ents}, ensure_ascii=False),
        "recognized": 1 if ents else 0,
        "agent_provider": "test",
        "model_used": "test-model",
        "confidence": 0.95,
        "dod_pass": 1,
        "dod_reasons": "[]",
        "created_at": anal_ts,
        "l1_source": l1_source,
    })

    ag = ag_payload if ag_payload is not None else {
        "summary": f"Tóm tắt chi tiết bài viết {aid} về kết quả kinh doanh.",
        "key_points": [f"Luận điểm chính một cho {aid}", f"Luận điểm chính hai cho {aid}"],
        "implication": f"Hàm ý thị trường tác động tích cực đến định giá cổ phiếu liên quan trong {aid}.",
        "sentiment": "positive",
        "time_sensitivity": "today",
        "citations": [f"Đoạn trích dẫn nguyên văn dài hơn hai mươi ký tự cho bài {aid}."],
        "event_kind": "EARN",
        "horizon": "act",
        "quant_facts": [{"metric": "NPAT", "value_span": "1.200 tỷ đồng", "delta": "+15%"}],
    }
    store.insert_agent_output({
        "article_id": aid,
        "raw_sha256": f"sha_{aid}",
        "work_item_id": None,
        "output_json": json.dumps(ag, ensure_ascii=False),
        "agent_provider": "test",
        "model_used": "test-model",
        "confidence": 0.92,
        "dod_pass": 1,
        "dod_reasons": "[]",
        "created_at": anal_ts,
    })


def test_trading_calendar_schema_and_missing_holidays(tmp_path):
    """Lịch HOSE đọc đúng schema `trading-calendar/1` (years) lẫn flat và đủ 2025-05-02, 2026-08-31."""
    cal = sg.load_trading_calendar()
    hols = sg.load_hose_holidays()
    assert cal["schema"] == "trading-calendar/1"
    assert {2024, 2025, 2026}.issubset(cal["years"])
    assert cal["unverified"] == set()
    assert date(2025, 5, 2) in hols
    assert date(2026, 8, 31) in hols

    # 2025-04-29 (Thứ Ba) sau 14:45 -> nghỉ 30/4, 1/5, 2/5 và cuối tuần 3-4/5 -> 2025-05-05 (Thứ Hai)
    assert sg.trade_date_of(datetime(2025, 4, 29, 15, 0, tzinfo=VN), hols) == date(2025, 5, 5)
    # 2026-08-31 (Thứ Hai) là ngày nghỉ Quốc khánh 2026 -> chuyển sang 2026-09-03 (Thứ Năm)
    assert sg.trade_date_of(datetime(2026, 8, 31, 10, 0, tzinfo=VN), hols) == date(2026, 9, 3)

    # Định dạng phẳng cũng được đọc
    flat_cal = tmp_path / "flat_cal.json"
    flat_cal.write_text(json.dumps({"holidays": ["2026-11-20"]}), encoding="utf-8")
    assert date(2026, 11, 20) in sg.load_hose_holidays(flat_cal)


def test_pit_three_timestamps_and_session_bucket_use_avail_dt():
    """ISS-B1: Phân phiên và session_bucket phải dựa trên avail_dt (max ingest, analyzed), không phải ingest_dt."""
    hols = sg.load_hose_holidays()
    # Thu thập 10:00 (MORNING_CONT ngày 24), nhưng phân tích xong 15:00 (sau 14:45 -> T+1 PRE_ATO)
    res = pf.pit_three_timestamps(
        "2026-09-24T09:50:00+07:00",
        "2026-09-24T10:00:00+07:00",
        "2026-09-24T15:00:00+07:00",
        hols,
    )
    assert res["pit_ingest_at"] == "2026-09-24T10:00:00+07:00"
    assert res["pit_available_at"] == "2026-09-24T15:00:00+07:00"
    assert res["ingest_trade_date"] == "2026-09-24"
    assert res["ingest_session_bucket"] == "MORNING_CONT"
    assert res["trade_date"] == "2026-09-25"
    assert res["session_bucket"] == "PRE_ATO"
    assert res["pit_status"] == "ok"


def test_pit_features_cutoff_strict_story_dedup_pr_exclusion_and_persistence(tmp_path):
    """Kiểm chứng cutoff avail_dt, strict_cutoff, khử trùng lặp story, PR_CSR/PR_BRANDING, và ghi SQLite."""
    store = k.make_store(tmp_path)
    # 1. Bài hợp lệ trước cutoff (cluster C1 có 2 bài trái chiều -> story chỉ lấy canonical)
    _seed_full_row(
        store,
        "art_canon",
        pub="2026-10-15T09:20:00+07:00",
        fetch="2026-10-15T09:21:00+07:00",
        anal="2026-10-15T09:25:00+07:00",
        cluster=("C1", "canonical", 2),
        ag_payload={
            "summary": "HPG lãi lớn quý 3.",
            "key_points": ["LNST tăng mạnh", "Sản lượng HRC phục hồi"],
            "implication": "Cải thiện biên lợi nhuận gộp và triển vọng dòng tiền quý 4 cho HPG.",
            "sentiment": "positive",
            "time_sensitivity": "today",
            "citations": ["Lợi nhuận sau thuế quý 3 của HPG tăng trưởng ấn tượng."],
            "event_kind": "EARN",
            "horizon": "act",
            "quant_facts": [{"metric": "NPAT", "value_span": "3.000 tỷ đồng", "delta": "+20%"}],
        },
    )
    _seed_full_row(
        store,
        "art_copy",
        pub="2026-10-15T09:30:00+07:00",
        fetch="2026-10-15T09:31:00+07:00",
        anal="2026-10-15T09:35:00+07:00",
        domain="vietstock.vn",
        cluster=("C1", "copy", 2),
        entities=[{
            "surface": "HPG",
            "entity_id": "TICKER:HPG",
            "type": "TICKER",
            "in_list": True,
            "role": "primary",
            "provenance": "BOTH",
            "ent_sentiment": "negative",
        }],
        ag_payload={
            "summary": "Tin đăng lại về HPG.",
            "key_points": ["Tổng hợp lại số liệu HPG", "Diễn biến giá thép"],
            "implication": "Bản tin tổng hợp lại số liệu đã công bố trước đó của HPG.",
            "sentiment": "negative",
            "time_sensitivity": "this_week",
            "citations": ["Diễn biến giá thép trong nước tiếp tục được theo dõi chặt."],
            "event_kind": "EARNINGS_FINANCE",
            "horizon": "gui",
        },
    )
    # 2. Bài rò rỉ analyzed_at > cutoff (ISS-03)
    _seed_full_row(
        store,
        "art_anal_leak",
        pub="2026-10-15T09:40:00+07:00",
        fetch="2026-10-15T09:41:00+07:00",
        anal="2026-10-15T10:30:00+07:00",
    )
    # 3. Bài PR_BRANDING cũ (phải bị loại khi exclude_pr_csr=True)
    _seed_full_row(
        store,
        "art_pr_legacy",
        pub="2026-10-15T09:10:00+07:00",
        entities=[{
            "surface": "VCB",
            "entity_id": "TICKER:VCB",
            "type": "TICKER",
            "in_list": True,
            "role": "primary",
            "provenance": "BOTH",
            "ent_sentiment": "positive",
        }],
        ag_payload={
            "summary": "VCB nhận giải thưởng thương hiệu.",
            "key_points": ["Giải thưởng uy tín năm 2026", "Hoạt động truyền thông"],
            "implication": "Tăng nhận diện thương hiệu nhưng không tạo thay đổi dòng tiền kinh doanh.",
            "sentiment": "positive",
            "time_sensitivity": "archive",
            "citations": ["Vietcombank vừa được vinh danh tại lễ trao giải thương hiệu."],
            "event_kind": "PR_BRANDING",
            "horizon": "rec",
        },
    )

    conn = store._connect()
    try:
        rows = pf.build_pit_feature_rows(
            conn,
            cutoff="2026-10-15T10:00:00+07:00",
            days=5,
            exclude_pr_csr=True,
        )
        assert [r["entity_id"] for r in rows] == ["TICKER:HPG"]
        hpg = rows[0]
        assert hpg["trade_date"] == "2026-10-15"
        assert hpg["session_bucket"] == "ALL"
        assert hpg["n_articles"] == 2
        assert hpg["n_stories"] == 1
        assert hpg["net_ent_sent"] == pytest.approx(0.0)       # (+1 + -1) / 2
        assert hpg["story_net_ent_sent"] == pytest.approx(1.0)  # Chỉ 1 phiếu từ bài canonical (+1)
        assert hpg["n_act"] == 1 and hpg["n_gui"] == 1 and hpg["n_rec"] == 0
        assert hpg["event_kinds"] == ["EARN"]

        # Kiểm tra strict_cutoff=True với ngày đơn "2026-10-15" -> 00:00:00+07:00 loại bỏ toàn bộ bài ngày 15
        assert pf.build_pit_feature_rows(
            conn, cutoff="2026-10-15", days=5, strict_cutoff=True
        ) == []

        # Kiểm tra 3 véc-tơ rò rỉ tự động của verify_zero_lookahead(conn, cutoff)
        assert pf.verify_zero_lookahead(conn, "2026-10-15T10:00:00+07:00") is True

        # Kiểm tra session rows và SQLite persistence idempotent
        all_rows = pf.build_pit_feature_rows(
            conn, cutoff="2026-10-15T10:00:00+07:00", days=5, include_sessions=True
        )
        sess_only = pf.build_pit_session_feature_rows(
            conn, cutoff="2026-10-15T10:00:00+07:00", days=5
        )
        assert len(sess_only) == 1
        assert sess_only[0]["session_bucket"] == "MORNING_CONT"

        pf.persist_pit_features(conn, all_rows, since_day="2026-10-15")
        pf.persist_pit_features(conn, all_rows, since_day="2026-10-15")
        db_cnt = conn.execute("SELECT COUNT(*) FROM pit_features").fetchone()[0]
        assert db_cnt == len(all_rows) == 2
    finally:
        conn.close()


def test_signals_utc_z_prefixes_pr_exclusion_and_build_all_persists_pit(tmp_path):
    """ISS-B2: load_data xử lý UTC Z, ENTITY_PREFIXES mới, build_signal_daily loại PR_CSR và build_all lưu pit_features."""
    store = k.make_store(tmp_path)
    # Bài đăng 2026-08-30T18:00:00Z = 2026-08-31T01:00:00+07:00 (ngày lễ 31/8 & 1-2/9) -> phiên 2026-09-03
    _seed_full_row(
        store,
        "art_utc_z",
        pub="2026-08-30T18:00:00Z",
        fetch="2026-08-30T18:05:00Z",
        anal="2026-08-30T18:10:00Z",
        entities=[
            {"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "ent_sentiment": "positive"},
            {"entity_id": "IND_GICS2:NGUYEN_LIEU", "in_list": True, "role": "mentioned", "ent_sentiment": "positive"},
            {"entity_id": "INSTITUTION:SBV", "in_list": True, "role": "mentioned", "ent_sentiment": "neutral"},
            {"entity_id": "EXCHANGE:HOSE", "in_list": True, "role": "mentioned", "ent_sentiment": "neutral"},
        ],
    )
    # Bài PR_CSR bị loại khỏi signal_daily khi exclude_pr_csr=True
    _seed_full_row(
        store,
        "art_pr_skip",
        pub="2026-09-03T09:30:00+07:00",
        entities=[{"entity_id": "TICKER:VCB", "in_list": True, "role": "primary", "ent_sentiment": "positive"}],
        ag_payload={
            "summary": "VCB tài trợ giáo dục.",
            "key_points": ["Trao học bổng", "Hoạt động cộng đồng"],
            "implication": "Nâng cao hình ảnh cộng đồng, không tác động tài chính ngắn hạn.",
            "sentiment": "positive",
            "time_sensitivity": "archive",
            "citations": ["VCB trao học bổng cho học sinh nghèo vượt khó tại địa phương."],
            "event_kind": "PR_CSR",
        },
    )

    conn = store._connect()
    try:
        arts, _totals = sg.load_data(conn, "2026-09-01")
        utc_art = next(a for a in arts if a.id == "art_utc_z")
        assert utc_art.trade_date == date(2026, 9, 3)
        assert "IND_GICS2:NGUYEN_LIEU" in utc_art.entities
        assert "INSTITUTION:SBV" in utc_art.entities
        assert "EXCHANGE:HOSE" not in utc_art.entities

        res = sg.build_all(conn, today=date(2026, 9, 3), days=5, write=True)
        eids = {r["entity_id"] for r in res["signal_daily"]}
        assert "TICKER:HPG" in eids
        assert "IND_GICS2:NGUYEN_LIEU" in eids
        assert "INSTITUTION:SBV" in eids
        assert "TICKER:VCB" not in eids  # PR_CSR excluded
        assert len(res["pit_features"]) >= 3
        pit_cnt = conn.execute("SELECT COUNT(*) FROM pit_features").fetchone()[0]
        assert pit_cnt == len(res["pit_features"])
    finally:
        conn.close()


def test_signal_build_cli_pit_only_and_dry_run(tmp_path):
    """CLI signal_build.py hỗ trợ --pit-only, --cutoff và --dry-run qua subprocess."""
    store = k.make_store(tmp_path)
    _seed_full_row(store, "cli_art_1", pub="2026-10-15T10:00:00+07:00")
    db_file = tmp_path / "t.db"

    env = {**os.environ, "MONOCLE_ALLOW_SYNCED_DB": "1"}
    proc_dry = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "signal_build.py"),
            "--db", str(db_file),
            "--pit-only",
            "--cutoff", "2026-10-15T12:00:00+07:00",
            "--days", "5",
            "--dry-run",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )
    assert proc_dry.returncode == 0, proc_dry.stderr
    assert "pit_features  : 1 dòng" in proc_dry.stdout

    proc_write = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "signal_build.py"),
            "--db", str(db_file),
            "--pit-only",
            "--cutoff", "2026-10-15T12:00:00+07:00",
            "--days", "5",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )
    assert proc_write.returncode == 0, proc_write.stderr
    conn = sqlite3.connect(db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM pit_features").fetchone()[0] == 1
    finally:
        conn.close()


def test_lakehouse_publisher_end_to_end_incremental_and_official_guard(tmp_path, monkeypatch):
    """Kiểm chứng Lakehouse Publisher: legacy/ADR-0024, incremental, self-heal, guard, DuckDB và NewsLakehouseClient."""
    data_dir = tmp_path / "data_root"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")

    db_path = data_dir / "monocle.db"
    store = k.make_store(data_dir)
    # Ghi đúng đường dẫn monocle.db
    store = lp_store = k.ArticleStore(db_path=str(db_path)) if hasattr(k, "ArticleStore") else None
    if lp_store is None:
        from src.db.store import ArticleStore
        store = ArticleStore(db_path=str(db_path))

    # (a) V1 dict-wrapped agent_outputs + legacy PR_BRANDING
    _seed_full_row(
        store,
        "art_v1",
        pub="2026-10-14T10:00:00+07:00",
        entities=[
            {"surface": "VCB", "entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"},
            {"surface": "HOSE", "entity_id": "EXCHANGE:HOSE", "type": "EXCHANGE", "in_list": True, "role": "mentioned", "provenance": "CODE_ONLY"},
        ],
        ag_payload={
            "summary": {"abstractive": "VCB tổ chức sự kiện thương hiệu thường niên."},
            "key_points": ["Hoạt động quảng bá thương hiệu VCB", "Sự kiện văn hóa doanh nghiệp"],
            "implication": {"text": "Hoạt động truyền thông không tác động đáng kể tới lợi nhuận."},
            "sentiment": {"polarity": "positive"},
            "citations": [{"text": "VCB tổ chức chương trình tri ân khách hàng toàn quốc."}],
            "event_kind": "PR_BRANDING",
        },
    )
    # (b) ADR-0024 bài hợp lệ ngày 15 trước cutoff
    _seed_full_row(
        store,
        "art_adr24",
        pub="2026-10-15T09:30:00+07:00",
        fetch="2026-10-15T09:32:00+07:00",
        anal="2026-10-15T09:35:00+07:00",
        cluster=("CL_HPG", "canonical", 2),
        entities=[
            {"surface": "HPG", "entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"},
            {"surface": "HSG", "entity_id": "TICKER:HSG", "type": "TICKER", "in_list": True, "role": "mentioned", "provenance": "LLM_ONLY", "ent_sentiment": "negative"},
            {"surface": "VNM", "entity_id": "TICKER:VNM", "type": "TICKER", "in_list": True, "role": "mentioned", "provenance": "CODE_ONLY"},
        ],
    )
    # (c) Bài có code_first L1 (bắt buộc bị loại khỏi Lakehouse!)
    _seed_full_row(
        store,
        "art_code_first",
        pub="2026-10-15T10:00:00+07:00",
        l1_source="code_first",
    )
    # (d) Bài tương lai sau cutoff (dùng để kiểm chứng NewsLakehouseClient cutoff)
    _seed_full_row(
        store,
        "art_future",
        pub="2026-10-15T14:30:00+07:00",
        fetch="2026-10-15T14:35:00+07:00",
        anal="2026-10-15T14:40:00+07:00",
    )

    # Dựng signal_daily & pit_features vào SQLite
    conn = store._connect()
    try:
        sg.build_all(conn, today=date(2026, 10, 15), days=10, write=True)
    finally:
        conn.close()

    # Kiểm tra guard chặn kho chính thức FRA - Data
    official_like = tmp_path / "OneDrive - fpts.com.vn" / "FRA - Data" / "news"
    with pytest.raises(PermissionError):
        lp.publish_lakehouse(db_path=db_path, target=official_like)

    publish_dir = tmp_path / "lakehouse_out"
    res1 = lp.publish_lakehouse(db_path=db_path, target=publish_dir)
    assert res1["status"] == "updated"
    assert res1["total_unique_articles"] == 3  # art_code_first bị loại
    assert res1["articles"]["written"] == ["2026-10-14", "2026-10-15"]
    assert lp.verify_manifest(publish_dir)["ok"] is True

    # Kiểm tra lược đồ Parquet, nén ZSTD, categories ek:<KIND> và tách intent_llm / intent_code
    pq_15 = publish_dir / "parquet" / "articles" / "year=2026" / "month=10" / "part-20261015.parquet"
    meta_15 = pq.read_metadata(pq_15)
    assert meta_15.row_group(0).column(0).compression == "ZSTD"
    tbl_15 = pq.read_table(pq_15).to_pylist()
    assert len(tbl_15) == 2
    row_adr = next(r for r in tbl_15 if r["article_id"] == "art_adr24")
    assert len(row_adr) == 37
    assert "ek:EARN" in row_adr["categories"]
    assert row_adr["event_kind"] == "EARN"
    assert row_adr["horizon"] == "act"
    assert row_adr["intent_llm"] == "TICKER:HPG; TICKER:HSG"
    assert row_adr["intent_code"] == "TICKER:HPG; TICKER:VNM"

    # Kiểm tra parquet/pit_features và parquet/signal_daily khớp DuckDB
    dcon = duckdb.connect(":memory:")
    try:
        pit_cnt = dcon.execute(
            "SELECT COUNT(*) FROM read_parquet(?)",
            [(publish_dir / "parquet" / "pit_features" / "*" / "*" / "*.parquet").as_posix()],
        ).fetchone()[0]
        sig_cnt = dcon.execute(
            "SELECT COUNT(*) FROM read_parquet(?)",
            [(publish_dir / "parquet" / "signal_daily" / "*" / "*" / "*.parquet").as_posix()],
        ).fetchone()[0]
        assert pit_cnt >= 1
        assert sig_cnt >= 1
    finally:
        dcon.close()

    # Incremental run lần 2: không đổi gì -> unchanged, written == []
    res2 = lp.publish_lakehouse(db_path=db_path, target=publish_dir)
    assert res2["status"] == "unchanged"
    assert res2["articles"]["written"] == []

    # Thay đổi story_clusters.n_sources ngày 15 -> chỉ ghi lại đúng ngày 2026-10-15
    conn = store._connect()
    conn.execute("UPDATE story_clusters SET n_sources = 4 WHERE cluster_id = 'CL_HPG'")
    conn.commit()
    conn.close()
    res3 = lp.publish_lakehouse(db_path=db_path, target=publish_dir)
    assert res3["status"] == "updated"
    assert res3["articles"]["written"] == ["2026-10-15"]
    assert res3["articles"]["unchanged"] == ["2026-10-14"]

    # Xóa 1 phân vùng trên đĩa -> tự phục hồi đúng phân vùng bị thiếu
    pq_14 = publish_dir / "parquet" / "articles" / "year=2026" / "month=10" / "part-20261014.parquet"
    pq_14.unlink()
    res4 = lp.publish_lakehouse(db_path=db_path, target=publish_dir)
    assert res4["articles"]["written"] == ["2026-10-14"]
    assert pq_14.is_file()
    assert lp.verify_manifest(publish_dir)["ok"] is True

    # Tích hợp thật với NewsLakehouseClient (fpts-market-intel)
    if (PLUGIN_TOOLS / "lakehouse_client.py").is_file():
        sys.path.insert(0, str(PLUGIN_TOOLS))
        from lakehouse_client import NewsLakehouseClient

        client = NewsLakehouseClient(
            root=publish_dir,
            master_db=None,
            cutoff="2026-10-15T14:00:00+07:00",
            cache=False,
        )
        st = client.status()
        assert st["status"] == "ok"
        assert st["warnings"] == []
        assert st["pit_coverage"]["first_seen_share"] == pytest.approx(1.0)
        hits = client.query_ticker("HPG")
        # Chỉ art_adr24 trước cutoff 14:00, art_future (14:30) bị chặn hoàn toàn
        assert [h["article_id"] for h in hits] == ["art_adr24"]
        assert client.query_urgent()

    # Kiểm chứng CLI lakehouse_publish.py --help & --json --verify qua subprocess
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "scripts" / "lakehouse_publish.py"),
            "--db", str(db_path),
            "--target", str(publish_dir),
            "--verify",
            "--json",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["verification"]["ok"] is True
