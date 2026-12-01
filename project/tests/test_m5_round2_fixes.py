"""Bộ kiểm thử hồi quy cho các bản vá Round 2 (R2-01 đến R2-07)."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import _userkit as k
import duckdb
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import agent_ingest  # noqa: E402
import build_daily_brief  # noqa: E402
import l1_ingest  # noqa: E402
import write_user_output  # noqa: E402

from src.agent import article_contract as ac  # noqa: E402
from src.agent.archive import archive_completed_tasks  # noqa: E402
from src.analytics import pit_features as pf  # noqa: E402
from src.analytics import signals as sg  # noqa: E402
from src.core.models import Article  # noqa: E402
from src.db.store import ArticleStore  # noqa: E402
from src.export.daily_brief import (  # noqa: E402
    check_brief_dod,
    generate_briefs,
    pack_brief_context,
    render_deterministic_brief,
)
from src.export.lakehouse_publisher import (  # noqa: E402
    _normalize_article_row,
    publish_lakehouse,
)
from src.export.radar_sheet import radar_rows  # noqa: E402
from src.export.user_output import UserOutputWriter  # noqa: E402
from src.export.xlsx_delivery import add_catalyst_summary_sheet  # noqa: E402
from src.handoff.catalog import Catalog  # noqa: E402
from src.notifier.catalyst_alert import dispatch_catalyst_alerts  # noqa: E402
from src.notifier.file_notify import FileNotifier  # noqa: E402
from src.ops import lanes, present  # noqa: E402
from src.ops.config import load_config  # noqa: E402
from src.ops.store import OpsStore  # noqa: E402
from src.scrapers.cafef import CafeFScraper  # noqa: E402
from src.scrapers.fireant import FireAntScraper  # noqa: E402
from src.scrapers.hnx import HnxScraper  # noqa: E402
from src.users.compile import enabled_users_state, validate_active_users  # noqa: E402

VN = timezone(timedelta(hours=7))


def _seed_wp(tmp_path: Path, store: ArticleStore, article_id: str, cleaned: str) -> str:
    raw = b"<html><body>content</body></html>"
    raw_path = tmp_path / f"{article_id}.html"
    raw_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    wp = {
        "schema_version": "1.0",
        "article_id": article_id,
        "source_url": f"https://cafef.vn/{article_id}.chn",
        "domain": "cafef.vn",
        "raw_html_path": str(raw_path),
        "raw_sha256": sha,
        "cleaned_text": cleaned,
        "capture_status": "ok",
        "change_state": "NEW",
    }
    wp_path = tmp_path / f"{article_id}.pkg.json"
    wp_path.write_text(json.dumps(wp, ensure_ascii=False), encoding="utf-8")
    Catalog(store).enqueue(article_id, sha, "cafef.vn", str(wp_path), "NEW")
    return sha


def test_r2_01_ingest_without_task_dir_and_no_archive_flags(tmp_path: Path, monkeypatch):
    """Kiểm chứng l1_ingest và agent_ingest chạy không truyền --task-dir và --no-archive vẫn đạt rc=0."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")

    db_path = data_dir / "monocle.db"
    store = ArticleStore(db_path=str(db_path))
    cleaned = "Hòa Phát công bố doanh thu quý ba đạt 35.000 tỷ đồng.\n\nSản lượng thép cuộn tăng 20%."
    art_r201 = Article(
        title="HPG báo cáo doanh thu",
        url="https://cafef.vn/art_r201.chn",
        source_domain="cafef.vn",
        content_text=cleaned,
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:01:00+07:00",
    )
    store.insert(art_r201)
    aid = art_r201.url_title_hash
    sha = _seed_wp(tmp_path, store, aid, cleaned)

    l1_task_dir = data_dir / "agent_tasks" / "l1"
    ag_task_dir = data_dir / "agent_tasks"
    l1_task_dir.mkdir(parents=True, exist_ok=True)
    (l1_task_dir / f"{aid}.task.json").write_text(json.dumps({"article_id": aid}), encoding="utf-8")
    (ag_task_dir / f"{aid}.task.json").write_text(json.dumps({"article_id": aid}), encoding="utf-8")
    (ag_task_dir / f"{aid}_fallback.task.json").write_text(json.dumps({"article_id": f"{aid}_fallback"}), encoding="utf-8")

    # Kiểm tra fallback task_dir=None trong archive_completed_tasks
    assert archive_completed_tasks([f"{aid}_fallback"], task_dir=None) == 1

    l1_out = tmp_path / "l1_out.json"
    l1_out.write_text(
        json.dumps(
            {
                "l1_output_version": "1.0",
                "article_id": aid,
                "title": "HPG báo cáo doanh thu",
                "recognized": True,
                "entities": [
                    {
                        "entity_id": "TICKER:HPG",
                        "type": "TICKER",
                        "surface": "HPG",
                        "method": "exact_code",
                        "in_list": True,
                        "role": "primary",
                        "provenance": "BOTH",
                        "confidence": 0.9,
                    }
                ],
                "categories": {
                    "ticker_company": "done",
                    "etf_fund": "none",
                    "index": "none",
                    "exchange": "none",
                    "industry_sector": "none",
                },
                "citations": [{"source_span": "HPG báo cáo doanh thu"}],
                "confidence": 0.9,
                "processing_metadata": {
                    "agent_provider": "agy",
                    "model_used": "m1",
                    "timestamp": "2026-11-10T09:02:00+07:00",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ag_out = tmp_path / "ag_out.json"
    ag_out.write_text(
        json.dumps(
            {
                "output_schema_version": "2.0-lean",
                "article_id": aid,
                "summary": "HPG ghi nhận doanh thu quý ba đạt 35.000 tỷ đồng.",
                "key_points": [
                    "Doanh thu quý đạt 35.000 tỷ đồng trong bối cảnh nhu cầu hồi phục",
                    "Sản lượng thép cuộn tăng trưởng 20% so với cùng kỳ",
                ],
                "implication": "Doanh thu và sản lượng cải thiện hỗ trợ tích cực triển vọng lợi nhuận HPG.",
                "sentiment": "positive",
                "time_sensitivity": "today",
                "citations": [
                    "Hòa Phát công bố doanh thu quý ba đạt 35.000 tỷ đồng.",
                    "Sản lượng thép cuộn tăng 20%.",
                ],
                "processing_metadata": {
                    "agent_provider": "agy",
                    "model_used": "m1",
                    "timestamp": "2026-11-10T09:03:00+07:00",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(l1_ingest, "load_settings", lambda: {"database": {"path": str(db_path)}})
    monkeypatch.setattr(agent_ingest, "load_settings", lambda: {"database": {"path": str(db_path)}})

    assert l1_ingest.main([str(l1_out)]) == 0
    assert agent_ingest.main([str(ag_out)]) == 0
    assert store.get_l1_output(aid)["dod_pass"] == 1
    assert store.get_agent_output(aid, sha)["dod_pass"] == 1
    assert any((l1_task_dir / "archive").rglob(f"{aid}.task.json"))
    assert any((ag_task_dir / "archive").rglob(f"{aid}.task.json"))


def test_r2_02_manifest_validation_rejects_unknown_and_disabled_users(tmp_path: Path, monkeypatch):
    """Kiểm chứng enabled_users_state và validate_active_users chặn user sai hoặc bị tắt."""
    subs = tmp_path / "subs"
    subs.mkdir()
    missing_manifest = subs / "manifest.yaml"
    assert enabled_users_state(missing_manifest) == (False, set())

    missing_manifest.write_text("enabled: false\ndefault: false\nusers:\n  AnPT: true\n", encoding="utf-8")
    assert enabled_users_state(missing_manifest) == (True, set())

    missing_manifest.write_text(
        "enabled: true\ndefault: false\nusers:\n  AnPT: true\n  PhoHG: false\n",
        encoding="utf-8",
    )
    assert enabled_users_state(missing_manifest) == (True, {"AnPT"})

    reg = k.make_registry({"AnPT": {"TICKER:HPG"}, "PhoHG": {"TICKER:VCB"}})
    assert validate_active_users(None, reg=reg, manifest_path=missing_manifest) == {"AnPT"}
    assert validate_active_users({"AnPT"}, reg=reg, manifest_path=missing_manifest) == {"AnPT"}

    with pytest.raises(ValueError):
        validate_active_users({"NonExistentUser"}, reg=reg, manifest_path=missing_manifest)
    with pytest.raises(ValueError):
        validate_active_users({"PhoHG"}, reg=reg, manifest_path=missing_manifest)
    assert validate_active_users({"PhoHG"}, reg=reg, manifest_path=missing_manifest, allow_disabled=True) == {"PhoHG"}

    # Kiểm tra CLI build_daily_brief & write_user_output từ chối NonExistentUser với mã thoát 2
    store = k.make_store(tmp_path)
    out_dir = tmp_path / "out"
    monkeypatch.setattr(build_daily_brief, "default_store_and_registry", lambda: (store, reg))
    rc_brief = build_daily_brief.main(
        ["--date", "2026-11-10", "--users", "NonExistentUser", "--mode", "deterministic", "--output-root", str(out_dir)]
    )
    assert rc_brief == 2
    assert not (out_dir / "NonExistentUser").exists()

    with pytest.raises(ValueError):
        generate_briefs(store, reg, target_date="2026-11-10", users={"NonExistentUser"}, mode="deterministic", output_root=out_dir)
    assert not (out_dir / "NonExistentUser").exists()

    monkeypatch.setattr(write_user_output, "load_settings", lambda: {"database": {"path": str(tmp_path / "t.db")}})
    monkeypatch.setattr(write_user_output, "load_registry", lambda: reg)
    rc_out = write_user_output.main(["--date", "2026-11-10", "--users", "NonExistentUser", "--output-root", str(out_dir)])
    assert rc_out == 2
    assert not (out_dir / "NonExistentUser").exists()


def test_r2_03_radar_sheet_selects_all_session_bucket_without_overwrite(tmp_path: Path):
    """Kiểm chứng radar_rows chọn đúng session_bucket='ALL' thay vì bị ghi đè bởi PRE_ATO/MORNING_CONT."""
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})
    conn = store._connect()
    try:
        pf.ensure_pit_schema(conn)
        conn.execute(
            "INSERT INTO signal_daily (trade_date, entity_id, n_articles, n_sources, n_stories, share, ama_z, built_at) "
            "VALUES ('2026-11-10', 'TICKER:HPG', 5, 3, 3, 0.25, 2.5, '2026-11-10T15:00:00+07:00')"
        )
        for bucket, max_cs, n_cat, net_sent in (
            ("ALL", 0.95, 4, 1.0),
            ("MORNING_CONT", 0.20, 0, -1.0),
            ("PRE_ATO", 0.15, 0, -0.5),
        ):
            conn.execute(
                "INSERT INTO pit_features (entity_id, trade_date, session_bucket, n_articles, n_stories, "
                "n_primary, n_mentioned, n_catalysts, net_ent_sent, max_catalyst_score, mean_catalyst_score, "
                "story_max_catalyst, quant_facts_count, built_at) "
                "VALUES ('TICKER:HPG', '2026-11-10', ?, 5, 3, 4, 1, ?, ?, ?, 0.5, ?, 2, '2026-11-10T15:00:00+07:00')",
                (bucket, n_cat, net_sent, max_cs, max_cs),
            )
        conn.commit()
        rows = radar_rows(conn, {"TICKER:HPG"}, "2026-11-10", registry=reg)
        assert len(rows) == 1
        assert rows[0]["max_catalyst_score"] == pytest.approx(0.95)
        assert rows[0]["n_catalysts"] == 4
        assert rows[0]["net_ent_sent"] == pytest.approx(1.0)
    finally:
        conn.close()


def test_r2_04_cdc_blocks_code_first_and_unlisted_entities_from_catalyst_alerts(tmp_path: Path):
    """Kiểm chứng CDC loại l1_source=code_first và giữ in_list=False để chặn cảnh báo xúc tác giả."""
    db_path = tmp_path / "monocle.db"
    ops_db = tmp_path / "ops.db"
    store = ArticleStore(db_path=db_path)
    ops_store = OpsStore(ops_db)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    for idx, (l1_src, ents) in enumerate(
        (
            ("code_first", [{"entity_id": "TICKER:HPG", "role": "primary", "in_list": True}]),
            ("agent", [{"entity_id": "TICKER:HPG", "role": "primary", "in_list": False, "provenance": "LLM_ONLY"}]),
        ),
        start=1,
    ):
        art = Article(
            title=f"HPG bài kiểm chứng r2_04 #{idx}",
            url=f"https://cafef.vn/r204-{idx}.chn",
            source_domain="cafef.vn",
            content_text="Đoạn một.\n\nĐoạn hai.",
            published_at="2026-11-10T09:00:00+07:00",
            fetched_at="2026-11-10T09:01:00+07:00",
        )
        store.insert(art)
        aid = art.url_title_hash
        store.insert_l1_output(
            {
                "article_id": aid,
                "output_json": json.dumps({"entities": ents}, ensure_ascii=False),
                "recognized": 1,
                "agent_provider": "agy",
                "model_used": "m1",
                "confidence": 0.9,
                "dod_pass": 1,
                "dod_reasons": "[]",
                "created_at": "2026-11-10T09:02:00+07:00",
                "l1_source": l1_src,
            }
        )
        store.insert_agent_output(
            {
                "article_id": aid,
                "raw_sha256": f"sha_{idx}",
                "output_json": json.dumps(
                    {
                        "summary": "Tin thử nghiệm",
                        "implication": "Tác động thử nghiệm cho kiểm định CDC",
                        "sentiment": "positive",
                        "time_sensitivity": "urg",
                        "event_kind": "EARN",
                        "catalyst_score": 0.92,
                    },
                    ensure_ascii=False,
                ),
                "dod_pass": 1,
                "created_at": "2026-11-10T09:03:00+07:00",
            }
        )

    events = store.list_delivery_events(since_seq=0)
    assert len(events) == 2
    assert events[0]["payload"]["entities"] == []
    assert events[0]["entity_ids"] == []
    assert events[1]["payload"]["entities"][0]["in_list"] is False
    assert events[1]["entity_ids"] == []

    res = dispatch_catalyst_alerts(
        db_path,
        ops_store=ops_store,
        data_dir=tmp_path / "data",
        registry=reg,
        enabled={"AnPT"},
    )
    assert res["scanned"] == 2
    assert res["alerted"] == 0


def test_r2_05_cross_layer_pr_branding_bool_score_ent_sent_1445_and_daily_brief(tmp_path: Path):
    """Kiểm chứng đồng nhất PR_BRANDING, bool catalyst_score, ent_sentiment rỗng, max(ag,l1) và daily_brief."""
    assert ac.PR_NOISE_EVENT_KINDS == frozenset({"PR_CSR", "PR_BRANDING"})
    assert ac.safe_catalyst_score(True) is None
    assert ac.safe_catalyst_score(False) is None
    assert ac.safe_catalyst_score(0.82) == pytest.approx(0.82)
    assert ac.unwrap_sentiment({"polarity": "neg"}) == "neg"

    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    # Bài 1: PR_BRANDING khẩn -> bị loại đồng bộ ở M2/M3/M4
    k.seed_article(store, "art_prb", title="HPG nhận giải thưởng thương hiệu", published="2026-11-10T10:00:00+07:00")
    store.insert_l1_output(
        {
            "article_id": "art_prb",
            "output_json": json.dumps(
                {"entities": [{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH", "ent_sentiment": ""}]}
            ),
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-11-10T10:01:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": "art_prb",
            "raw_sha256": "sha_prb",
            "output_json": json.dumps(
                {
                    "summary": "Giải thưởng thương hiệu",
                    "implication": "Hoạt động PR thương hiệu không tác động dòng tiền doanh nghiệp.",
                    "sentiment": {"polarity": "positive"},
                    "time_sensitivity": "urg",
                    "event_kind": "PR_BRANDING",
                    "catalyst_score": True,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-11-10T10:02:00+07:00",
        }
    )

    # Bài 2: EARN sau 14:45 -> tín hiệu rơi sang phiên 2026-11-11, ent_sentiment="" kế thừa article sentiment (+1)
    k.seed_article(store, "art_1500", title="HPG công bố kết quả kinh doanh", published="2026-11-10T15:00:00+07:00")
    store.insert_l1_output(
        {
            "article_id": "art_1500",
            "output_json": json.dumps(
                {"entities": [{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH", "ent_sentiment": ""}]}
            ),
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-11-10T15:10:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": "art_1500",
            "raw_sha256": "sha_1500",
            "output_json": json.dumps(
                {
                    "summary": "HPG ghi nhận lợi nhuận quý tăng mạnh.",
                    "key_points": ["Biên lợi nhuận gộp tăng"],
                    "implication": "Triển vọng lợi nhuận hỗ trợ cổ phiếu HPG.",
                    "sentiment": {"polarity": "positive"},
                    "time_sensitivity": "today",
                    "event_kind": "EARN",
                    "catalyst_score": 0.855,
                    "citations": ["Đoạn văn trích dẫn nguyên văn dài hơn hai mươi ký tự."],
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-11-10T15:05:00+07:00",
        }
    )

    # M4: CDC list_delivery_events(exclude_pr_csr=True) loại PR_BRANDING
    cdc_clean = store.list_delivery_events(since_seq=0, exclude_pr_csr=True)
    assert [e["article_id"] for e in cdc_clean] == ["art_1500"]

    # M2: UserOutputWriter(exclude_pr_csr=True) và xlsx_delivery loại PR_BRANDING
    assert UserOutputWriter(store, reg, output_root=tmp_path / "out_pr", exclude_pr_csr=True).write(date="2026-11-10") == {"AnPT": 1}
    from openpyxl import Workbook
    wb = Workbook()
    add_catalyst_summary_sheet(wb, [{"event_kind": "PR_BRANDING", "catalyst_score": 0.9, "quant_facts": "100 tỷ"}])
    assert len(wb.sheetnames) == 1

    # M3: pit_features & signals.build_all (include_sessions=True) + lakehouse_publisher max(ag, l1) & bool guard
    conn = store._connect()
    try:
        res_all = sg.build_all(conn, today=date(2026, 11, 11), days=5, write=True)
        pit_rows = res_all["pit_features"]
        assert {r["session_bucket"] for r in pit_rows} == {"ALL", "PRE_ATO"}
        assert pit_rows[0]["net_ent_sent"] == pytest.approx(1.0)
        assert pit_rows[0]["max_catalyst_score"] == pytest.approx(0.855)

        # Kiểm tra daily_brief nhận được signal_context T+1 (2026-11-11) và cho phép số catalyst_score (0.855 -> "0855")
        ctx = pack_brief_context(conn, reg, "AnPT", "2026-11-10")
        assert ctx["pr_excluded_count"] == 1
        assert [it["article_id"] for it in ctx["items"]] == ["art_1500"]
        assert any(s["trade_date"] == "2026-11-11" for s in ctx["signal_context"])
        assert "0855" in ctx["allowed_numbers"]
        md = (
            "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
            "## Điểm nóng theo dõi\n"
            "- **HPG** [EARN]: Điểm xúc tác 0.855 hỗ trợ tích cực. (art_1500)\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **HPG** [today]: Tiếp tục theo dõi dòng tiền. (art_1500)\n"
        )
        ok, reasons = check_brief_dod(md, ctx)
        assert ok, reasons
    finally:
        conn.close()

    # Lakehouse _normalize_article_row dùng max(agent_created_at, l1_created_at) và bỏ bool catalyst_score
    conn = store._connect_ro()
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT a.url_title_hash AS article_id, a.url, a.title, a.source_domain, a.published_at, "
            "a.fetched_at, a.symbols, a.categories, l1.output_json AS l1_json, l1.created_at AS l1_created_at, "
            "l1.l1_source, ag.output_json AS agent_json, ag.created_at AS agent_created_at, "
            "ag.raw_sha256, ag.agent_provider, NULL AS story_id, NULL AS story_role, NULL AS story_n_sources "
            "FROM articles a JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash "
            "JOIN agent_outputs ag ON ag.article_id = a.url_title_hash WHERE a.url_title_hash = 'art_1500'"
        ).fetchone()
        _, rec = _normalize_article_row(row, sg.load_hose_holidays())
        assert rec["analyzed_at"] == "2026-11-10T15:10:00+07:00"
    finally:
        conn.close()


def test_r2_06_catalyst_manifest_false_dict_sent_file_notifier_hnx_and_cursors(tmp_path: Path, monkeypatch):
    """Kiểm chứng manifest enabled=false, dict sentiment, FileNotifier, HNX empty 200, cursor temp và ops config."""
    # 1. catalyst_alert tôn trọng manifest enabled: false và giải nén sentiment dạng dict
    db_path = tmp_path / "monocle.db"
    ops_db = tmp_path / "ops.db"
    store = ArticleStore(db_path=db_path)
    ops_store = OpsStore(ops_db)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    art = Article(
        title="HPG phát hành trái phiếu",
        url="https://cafef.vn/r206-dict.chn",
        source_domain="cafef.vn",
        content_text="Đoạn một.\n\nĐoạn hai.",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:01:00+07:00",
    )
    store.insert(art)
    aid = art.url_title_hash
    store.insert_l1_output(
        {
            "article_id": aid,
            "output_json": json.dumps({"entities": [{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}]}),
            "recognized": 1,
            "dod_pass": 1,
            "created_at": "2026-11-10T09:02:00+07:00",
        }
    )
    # Chèn thẳng bản ghi legacy có sentiment dict trong agent_outputs và payload trống sentiment
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO agent_outputs (article_id, raw_sha256, output_json, dod_pass, created_at) "
            "VALUES (?, 'sha_d', ?, 1, '2026-11-10T09:03:00+07:00')",
            (
                aid,
                json.dumps(
                    {
                        "summary": "Tin trái phiếu",
                        "implication": "Tăng chi phí lãi vay của HPG.",
                        "sentiment": {"polarity": "neg"},
                        "time_sensitivity": "urg",
                        "event_kind": "DEBT_CRED",
                        "catalyst_score": 0.85,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO delivery_events (article_id, raw_sha256, event_type, published_at, ingested_at, "
            "sentiment, time_sensitivity, entity_ids_json, payload_json) "
            "VALUES (?, 'sha_d', 'gold_ready', '2026-11-10T09:00:00+07:00', '2026-11-10T09:03:00+07:00', "
            "NULL, 'urg', '[\"TICKER:HPG\"]', '{}')",
            (aid,),
        )
        conn.commit()

    disabled_manifest = tmp_path / "disabled_manifest.yaml"
    disabled_manifest.write_text("enabled: false\nusers:\n  AnPT: true\n", encoding="utf-8")
    res_off = dispatch_catalyst_alerts(
        db_path,
        ops_store=ops_store,
        data_dir=tmp_path / "notif_off",
        registry=reg,
        manifest_path=disabled_manifest,
    )
    assert res_off["alerted"] == 0

    # Đặt lại con trỏ để kiểm chứng dict sentiment được giải nén thành chuỗi 'neg'
    ops_store.set_state("catalyst_alert_seq", "0")
    res_on = dispatch_catalyst_alerts(
        db_path,
        ops_store=ops_store,
        data_dir=tmp_path / "notif_on",
        registry=reg,
        enabled={"AnPT"},
    )
    assert res_on["alerted"] == 1
    jsonl_path = next((tmp_path / "notif_on" / "notifications").glob("catalyst_alerts-*.jsonl"))
    rec = json.loads(jsonl_path.read_text(encoding="utf-8").splitlines()[0])
    assert rec["sentiment"] == "neg"

    # 2. FileNotifier tôn trọng MONOCLE_DATA_DIR
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "sandbox_data"))
    assert FileNotifier().out_dir == (tmp_path / "sandbox_data").resolve() / "notifications"

    # 3. present, lanes, và ops.yaml có khóa priority_request / alerts / cdc_webhook_url
    assert present.TRIGGER["priority_request"] == "Yêu cầu ưu tiên"
    assert lanes.lane_of("priority_request") == lanes.AUTO
    cfg = load_config()
    assert cfg["alerts"]["push_catalyst_alerts"] is False
    assert cfg["alerts"]["catalyst_min_score"] == pytest.approx(0.70)
    assert cfg["alerts"]["catalyst_suppress_score"] == pytest.approx(0.15)
    assert "cdc_webhook_url" in cfg["control_room"]

    # 4. HnxScraper từ chối HTTP 200 rỗng / toàn khoảng trắng
    saved_caps: list[dict] = []

    class FakeRawStore:
        def save(self, domain, url, h, resp, *, fetched_at, missing=None, **_kw):
            status = "partial" if missing else "ok"
            if not getattr(resp, "content", b""):
                status = "failed"
            cap = {"capture_status": status, "missing": list(missing or [])}
            saved_caps.append(cap)
            return cap

    class EmptyHttp:
        def get(self, *_a, **_kw):
            return ""

        def get_response(self, *_a, **_kw):
            return SimpleNamespace(status_code=200, ok=True, text="   \n", content=b"   \n", encoding="utf-8")

    hnx = HnxScraper(
        {"name": "hnx", "method": "rss", "base_url": "https://hnx.vn", "max_details": 5},
        http=EmptyHttp(),
        dedup=None,
    )
    hnx.raw_store = FakeRawStore()
    art_hnx = Article(
        title="Thông báo HNX",
        url="https://hnx.vn/tin-1.html",
        source_domain="hnx.vn",
        summary="Tóm tắt ngắn",
        fetched_at="2026-11-10T09:00:00+07:00",
    )
    hnx.enrich(art_hnx)
    assert saved_caps and saved_caps[0]["capture_status"] != "ok"
    assert "empty_response" in saved_caps[0]["missing"]
    assert any("empty detail response" in e for e in hnx.errors)

    # 5. CafeF & FireAnt ghi cursor qua tệp tạm tách biệt theo domain & PID
    cursor_db = ArticleStore(db_path=tmp_path / "cur" / "monocle.db")
    dedup_stub = SimpleNamespace(store=cursor_db)
    cafef = CafeFScraper(
        {"name": "cafef", "method": "api", "watchlist": ["HPG", "VCB", "FPT"], "api": {"symbols_per_cycle": 1}},
        http=EmptyHttp(),
        dedup=dedup_stub,
    )
    fireant = FireAntScraper(
        {"name": "fireant", "method": "api", "watchlist": ["HPG", "VCB", "FPT"], "api": {"symbols_per_cycle": 1}},
        http=EmptyHttp(),
        dedup=dedup_stub,
    )
    assert cafef._next_symbol_batch() != []
    assert fireant._next_symbol_batch() != []
    saved_cursors = json.loads((tmp_path / "cur" / ".scraper_symbol_cursors.json").read_text(encoding="utf-8"))
    assert "cafef" in saved_cursors and "fireant" in saved_cursors
    assert not list((tmp_path / "cur").glob("*.tmp"))


def test_t5_01_pit_and_signals_skip_unlisted_and_normalize_sentiment(tmp_path: Path):
    """Kiểm chứng pit_features và signals bỏ qua thực thể in_list=False và chuẩn hóa đầy đủ sentiment."""
    assert sg.sentiment_score(json.dumps({"sentiment": {"overall": "positive"}})) == 1
    assert sg.sentiment_score(json.dumps({"sentiment": {"overall": "NEGATIVE"}})) == -1
    assert sg.sentiment_score(json.dumps({"sn": "pos"})) == 1
    assert sg.sentiment_score(json.dumps({"sn": "neg"})) == -1
    assert sg.sentiment_score(json.dumps({"sentiment": "POSITIVE"})) == 1
    assert sg.sentiment_score(json.dumps({"sentiment": {"polarity": "neu"}})) == 0
    assert sg.sentiment_score(json.dumps({"sentiment": "unknown"})) is None

    l1_payload = json.dumps(
        {
            "entities": [
                {"entity_id": "TICKER:VCB", "in_list": True, "role": "primary", "ent_sentiment": "pos"},
                {"entity_id": "TICKER:HPG", "in_list": False, "role": "primary", "ent_sentiment": "neg"},
            ]
        }
    )
    assert sg.entity_ids(l1_payload) == frozenset({"TICKER:VCB"})
    assert sg.entity_sentiment_map(l1_payload) == {"TICKER:VCB": 1}

    store = k.make_store(tmp_path)
    k.seed_article(store, "art_t501", title="VCB tăng trưởng tín dụng", published="2026-11-10T10:00:00+07:00")
    store.insert_l1_output(
        {
            "article_id": "art_t501",
            "output_json": l1_payload,
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-11-10T10:01:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": "art_t501",
            "raw_sha256": "sha_t501",
            "output_json": json.dumps(
                {
                    "summary": "VCB tăng trưởng lợi nhuận ổn định.",
                    "implication": "Tăng trưởng tín dụng củng cố biên lãi ròng VCB.",
                    "sentiment": {"overall": "positive"},
                    "time_sensitivity": "today",
                    "event_kind": "EARN",
                    "catalyst_score": 0.85,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-11-10T10:02:00+07:00",
        }
    )

    conn = store._connect()
    try:
        pit_rows = pf.build_pit_feature_rows(conn, cutoff="2026-11-10T23:59:59+07:00", days=5)
        assert {r["entity_id"] for r in pit_rows} == {"TICKER:VCB"}

        res_all = sg.build_all(conn, today=date(2026, 11, 10), days=5, write=True)
        assert {r["entity_id"] for r in res_all["signal_daily"]} == {"TICKER:VCB"}
        assert {r["entity_id"] for r in res_all["pit_features"]} == {"TICKER:VCB"}
    finally:
        conn.close()


def test_t5_02_daily_brief_grounding_allows_rounded_scores_and_rejects_fabricated_numbers(tmp_path: Path):
    """Kiểm chứng pack_brief_context hỗ trợ số làm tròn của catalyst/signal nhưng vẫn chặn số liệu bịa."""
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:VCB"}})
    k.seed_article(store, "art_t502", title="VCB công bố lợi nhuận", published="2026-11-10T10:00:00+07:00")
    store.insert_l1_output(
        {
            "article_id": "art_t502",
            "output_json": json.dumps(
                {"entities": [{"entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
            ),
            "recognized": 1,
            "dod_pass": 1,
            "created_at": "2026-11-10T10:01:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": "art_t502",
            "raw_sha256": "sha_t502",
            "output_json": json.dumps(
                {
                    "summary": "Lợi nhuận VCB cải thiện tích cực trong kỳ báo cáo.",
                    "key_points": ["Biên lãi thuần cải thiện rõ rệt"],
                    "implication": "Kết quả tích cực hỗ trợ định giá cổ phiếu VCB.",
                    "sn": "pos",
                    "ts": "urg",
                    "ek": "EARN",
                    "catalyst_score": 0.8,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-11-10T10:02:00+07:00",
        }
    )

    conn = store._connect()
    try:
        pf.ensure_pit_schema(conn)
        conn.execute(
            "INSERT INTO story_clusters (cluster_id, canonical_id, n_sources, first_seen_at, last_seen_at) "
            "VALUES ('clu_t502', 'art_t502', 3, '2026-11-10T10:00:00+07:00', '2026-11-10T10:00:00+07:00')"
        )
        conn.execute(
            "INSERT INTO cluster_members (cluster_id, article_id, role, method) "
            "VALUES ('clu_t502', 'art_t502', 'canonical', 'single')"
        )
        conn.execute(
            "INSERT INTO signal_daily (trade_date, entity_id, n_articles, n_sources, n_stories, share, ama_z, net_sent_story, built_at) "
            "VALUES ('2026-11-10', 'TICKER:VCB', 4, 3, 2, 0.5, 2.3456, 0.755, '2026-11-10T15:00:00+07:00')"
        )
        conn.commit()

        ctx = pack_brief_context(conn, reg, "AnPT", "2026-11-10")
        assert "080" in ctx["allowed_numbers"]
        assert "235" in ctx["allowed_numbers"]

        good_md = (
            "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
            "## Điểm nóng theo dõi\n"
            "- **VCB** [EARN]: Điểm xúc tác 0.80 với 3 nguồn, chú ý bất thường z=2.35. (art_t502)\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **VCB** [urgent]: Theo dõi phản ứng dòng tiền phiên tới. (art_t502)\n"
        )
        ok_good, reasons_good = check_brief_dod(good_md, ctx)
        assert ok_good, reasons_good

        bad_md = good_md.replace("z=2.35", "lợi nhuận 987 tỷ")
        ok_bad, reasons_bad = check_brief_dod(bad_md, ctx)
        assert not ok_bad
        assert any("ungrounded_number" in r and "987" in r for r in reasons_bad)
    finally:
        conn.close()


def test_t5_03_user_output_normalizes_compact_ts_and_sorts_urg_first(tmp_path: Path):
    """Kiểm chứng UserOutputWriter chuẩn hóa khóa gọn ts qua TIME_MAP ở cả _final_row và _agent_row."""
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})
    writer = UserOutputWriter(store, reg, output_root=tmp_path / "out")

    l1_json = json.dumps(
        {"entities": [{"entity_id": "TICKER:HPG", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
    )
    row_urg = {
        "article_id": "art_urg",
        "title": "HPG tin khẩn",
        "published_at": "2026-11-10T09:00:00+07:00",
        "l1_json": l1_json,
        "agent_json": json.dumps(
            {
                "summary": "Tóm tắt khẩn",
                "implication": "Hàm ý tác động trực tiếp đến dòng tiền cổ phiếu HPG.",
                "sn": "pos",
                "ts": "urg",
                "ek": "EARN",
                "catalyst_score": 0.70,
            }
        ),
    }
    row_today = {
        "article_id": "art_today",
        "title": "HPG tin trong ngày",
        "published_at": "2026-11-10T10:00:00+07:00",
        "l1_json": l1_json,
        "agent_json": json.dumps(
            {
                "summary": "Tóm tắt ngày",
                "implication": "Hàm ý tác động vừa phải đến kết quả quý của HPG.",
                "sentiment": "positive",
                "time_sensitivity": "today",
                "ek": "EARN",
                "catalyst_score": 0.70,
            }
        ),
    }

    final_urg = writer._final_row(row_urg, {"TICKER:HPG"})
    agent_urg = writer._agent_row(row_urg)
    assert final_urg["time_sensitivity"] == "urgent"
    assert agent_urg["time_sensitivity"] == "urgent"

    final_today = writer._final_row(row_today, {"TICKER:HPG"})
    assert writer._sort_key(row_urg, final_urg) < writer._sort_key(row_today, final_today)

    for compact, full in (("week", "this_week"), ("month", "this_month"), ("arch", "archive")):
        sample = {
            **row_urg,
            "agent_json": json.dumps({"summary": "S", "implication": "I" * 45, "ts": compact}),
        }
        assert writer._final_row(sample, {"TICKER:HPG"})["time_sensitivity"] == full
        assert writer._agent_row(sample)["time_sensitivity"] == full


def test_t5_04_write_user_output_where_validates_users_subprocess(tmp_path: Path):
    """Kiểm chứng write_user_output.py --where kiểm tra --users qua tiến trình thật."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    env = os.environ.copy()
    env["MONOCLE_DATA_DIR"] = str(data_dir)
    env["MONOCLE_ALLOW_SYNCED_DB"] = "1"
    env["PYTHONUTF8"] = "1"

    bad = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "write_user_output.py"), "--where", "--users", "NonExistentUser"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert bad.returncode == 2
    assert "ERROR" in bad.stderr

    good = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "write_user_output.py"), "--where", "--users", "AnPT"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
    )
    assert good.returncode == 0
    assert "AnPT" in good.stdout


def test_t5_05_daily_brief_normalizes_compact_ts_and_sentiment_null_parity(tmp_path: Path):
    """Kiểm chứng daily_brief chuẩn hóa ts gọn khi xếp hạng/hiển thị và đồng bộ fallback sentiment=None."""
    assert sg.sentiment_score(json.dumps({"sentiment": None, "sn": "pos"})) == 1

    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})
    l1_hpg = json.dumps(
        {"entities": [{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
    )
    l1_vcb = json.dumps(
        {"entities": [{"entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
    )

    k.seed_article(store, "art_today", title="HPG tin trong ngày", published="2026-11-10T09:00:00+07:00")
    k.seed_article(store, "art_urg", title="HPG tin khẩn cấp", published="2026-11-10T10:00:00+07:00")
    k.seed_article(store, "art_vcb_null", title="VCB fallback sentiment", published="2026-11-10T11:00:00+07:00")

    for aid, l1_payload in (("art_today", l1_hpg), ("art_urg", l1_hpg), ("art_vcb_null", l1_vcb)):
        store.insert_l1_output(
            {
                "article_id": aid,
                "output_json": l1_payload,
                "recognized": 1,
                "dod_pass": 1,
                "created_at": "2026-11-10T11:01:00+07:00",
            }
        )

    ag_today = {
        "summary": "HPG công bố thông tin hoạt động thường nhật.",
        "implication": "Tác động trung tính đến triển vọng ngắn hạn của HPG.",
        "sentiment": "positive",
        "time_sensitivity": "today",
        "ek": "EARN",
        "catalyst_score": 0.7,
    }
    ag_urg = {
        "summary": "HPG phát sinh sự kiện khẩn cấp ảnh hưởng dòng tiền.",
        "implication": "Sự kiện khẩn cấp tác động trực tiếp đến định giá cổ phiếu HPG.",
        "sentiment": None,
        "sn": "pos",
        "ts": "urg",
        "ek": "EARN",
        "catalyst_score": 0.7,
    }
    ag_vcb = {
        "summary": "VCB ghi nhận diễn biến tích cực trong hoạt động tín dụng.",
        "implication": "Củng cố tăng trưởng thu nhập lãi thuần của VCB.",
        "sentiment": None,
        "sn": "pos",
        "ts": "week",
        "ek": "EARN",
        "catalyst_score": 0.6,
    }
    for aid, payload in (("art_today", ag_today), ("art_urg", ag_urg), ("art_vcb_null", ag_vcb)):
        store.insert_agent_output(
            {
                "article_id": aid,
                "raw_sha256": f"sha_{aid}",
                "output_json": json.dumps(payload),
                "dod_pass": 1,
                "created_at": "2026-11-10T11:02:00+07:00",
            }
        )

    conn = store._connect()
    try:
        ctx = pack_brief_context(conn, reg, "AnPT", "2026-11-10")
        assert [it["article_id"] for it in ctx["items"]] == ["art_urg", "art_today"]
        assert ctx["items"][0]["time_sensitivity"] == "urgent"
        assert ctx["items"][0]["sentiment"] == "pos"

        md = render_deterministic_brief(ctx)
        assert "- **HPG** [urgent]:" in md
        assert "[urg]" not in md

        pit_rows = pf.build_pit_feature_rows(conn, cutoff="2026-11-10T23:59:59+07:00", days=5)
        vcb_row = next(r for r in pit_rows if r["entity_id"] == "TICKER:VCB")
        assert vcb_row["net_ent_sent"] == 1.0
    finally:
        conn.close()

    writer = UserOutputWriter(store, reg, output_root=tmp_path / "out")
    row_null_sent = {
        "article_id": "art_urg",
        "title": "HPG tin khẩn cấp",
        "published_at": "2026-11-10T10:00:00+07:00",
        "l1_json": l1_hpg,
        "agent_json": json.dumps(ag_urg),
    }
    final_row = writer._final_row(row_null_sent, {"TICKER:HPG"})
    agent_row = writer._agent_row(row_null_sent)
    assert final_row["sentiment"] == "pos"
    assert final_row["ent_sentiment"] == "+"
    assert final_row["time_sensitivity"] == "urgent"
    assert agent_row["sentiment"] == "pos"
    assert agent_row["time_sensitivity"] == "urgent"


def test_t5_06_lakehouse_and_siblings_fallback_when_long_keys_are_none(tmp_path: Path, monkeypatch):
    """Kiểm chứng publish_lakehouse và các module tiêu thụ rơi về khóa gọn khi khóa dài là None."""
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data"))
    db_dir = tmp_path / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    store = ArticleStore(db_path=db_dir / "t.db")
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    k.seed_article(store, "art_t506", title="HPG tăng trưởng lợi nhuận", published="2026-11-10T10:00:00+07:00")
    l1_payload = json.dumps(
        {
            "entities": [
                {
                    "entity_id": "TICKER:HPG",
                    "type": "TICKER",
                    "in_list": True,
                    "role": "primary",
                    "provenance": "BOTH",
                }
            ]
        }
    )
    store.insert_l1_output(
        {
            "article_id": "art_t506",
            "output_json": l1_payload,
            "recognized": 1,
            "dod_pass": 1,
            "created_at": "2026-11-10T10:01:00+07:00",
        }
    )
    ag_payload = {
        "summary": None,
        "s": "HPG công bố lợi nhuận quý 3 tăng mạnh.",
        "key_points": None,
        "k": ["Lợi nhuận tăng 35% so với cùng kỳ"],
        "implication": None,
        "im": "Cổ phiếu HPG đón dòng tiền tích cực nhờ tăng trưởng biên lợi nhuận.",
        "citations": None,
        "c": ["Doanh thu quý 3 của Hòa Phát đạt mức kỷ lục mới trong ngành thép."],
        "sentiment": None,
        "sn": "pos",
        "time_sensitivity": None,
        "ts": "urg",
        "ek": "EARN",
        "hz": "act",
        "quant_facts": None,
        "qf": [{"metric": "PROFIT", "value_span": "3.500 tỷ", "delta": "+35%"}],
    }
    store.insert_agent_output(
        {
            "article_id": "art_t506",
            "raw_sha256": "sha_t506",
            "output_json": json.dumps(ag_payload, ensure_ascii=False),
            "dod_pass": 1,
            "created_at": "2026-11-10T10:02:00+07:00",
        }
    )

    lh_dir = tmp_path / "lakehouse"
    pub = publish_lakehouse(
        db_path=db_dir / "t.db",
        target=lh_dir,
        skip_pit=True,
        skip_signals=True,
    )
    assert "2026-11-10" in pub["articles"]["written"]

    duck = duckdb.connect(database=":memory:")
    try:
        rows = duck.execute(
            "SELECT article_id, sentiment, time_sensitivity, summary, key_points, "
            "implication, citations, quant_facts_json FROM read_parquet(?)",
            [(lh_dir / "parquet" / "articles" / "*" / "*" / "*.parquet").as_posix()],
        ).fetchall()
    finally:
        duck.close()
    assert len(rows) == 1
    aid, sent, ts_val, summ, kps, impl, cits, qf_json = rows[0]
    assert aid == "art_t506"
    assert sent == "positive"
    assert ts_val == "urgent"
    assert summ == "HPG công bố lợi nhuận quý 3 tăng mạnh."
    assert list(kps) == ["Lợi nhuận tăng 35% so với cùng kỳ"]
    assert impl == "Cổ phiếu HPG đón dòng tiền tích cực nhờ tăng trưởng biên lợi nhuận."
    assert list(cits) == ["Doanh thu quý 3 của Hòa Phát đạt mức kỷ lục mới trong ngành thép."]
    assert json.loads(qf_json)[0]["metric"] == "PROFIT"

    conn = store._connect()
    try:
        ctx = pack_brief_context(conn, reg, "AnPT", "2026-11-10")
        assert ctx["items"][0]["quant_facts"][0]["metric"] == "PROFIT"
        pit_rows = pf.build_pit_feature_rows(conn, cutoff="2026-11-10T23:59:59+07:00", days=5)
        assert pit_rows[0]["quant_facts_count"] == 1
    finally:
        conn.close()

    writer = UserOutputWriter(store, reg, output_root=tmp_path / "out")
    frow = writer._final_row(
        {
            "article_id": "art_t506",
            "title": "HPG tăng trưởng lợi nhuận",
            "published_at": "2026-11-10T10:00:00+07:00",
            "l1_json": l1_payload,
            "agent_json": json.dumps(ag_payload, ensure_ascii=False),
        },
        {"TICKER:HPG"},
    )
    assert "3.500 tỷ (+35%)" in frow["quant_facts"]


def test_t5_07_cdc_and_catalyst_alert_fallback_when_long_keys_are_none(tmp_path: Path):
    """Kiểm chứng emit_delivery_event_on_conn và catalyst_alert giữ đúng sentiment và trường gọn khi khóa dài là None."""
    db_path = tmp_path / "monocle.db"
    store = ArticleStore(db_path=db_path)
    ops_store = OpsStore(tmp_path / "ops.db")
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    k.seed_article(store, "art_cdc_1", title="HPG lãi đột biến quý 3", published="2026-11-10T09:30:00+07:00")
    k.seed_article(store, "art_cdc_2", title="HPG ký hợp đồng xuất khẩu mới", published="2026-11-10T09:45:00+07:00")
    l1_hpg = json.dumps(
        {
            "entities": [
                {
                    "entity_id": "TICKER:HPG",
                    "type": "TICKER",
                    "in_list": True,
                    "role": "primary",
                    "provenance": "BOTH",
                }
            ]
        }
    )
    for aid in ("art_cdc_1", "art_cdc_2"):
        store.insert_l1_output(
            {
                "article_id": aid,
                "output_json": l1_hpg,
                "recognized": 1,
                "dod_pass": 1,
                "created_at": "2026-11-10T09:46:00+07:00",
            }
        )

    ag_compact_null = {
        "summary": None,
        "s": "HPG mở rộng công suất thép HRC.",
        "key_points": None,
        "k": ["Sản lượng HRC tăng mạnh"],
        "implication": None,
        "im": "Củng cố vị thế dẫn đầu thị phần thép của HPG.",
        "sentiment": None,
        "sn": "pos",
        "time_sensitivity": None,
        "ts": "urg",
        "ek": "EARN",
        "quant_facts": None,
        "qf": [{"metric": "PROFIT", "value_span": "4.000 tỷ", "delta": "+40%"}],
        "catalyst_score": 0.85,
    }
    store.insert_agent_output(
        {
            "article_id": "art_cdc_1",
            "raw_sha256": "sha_cdc_1",
            "output_json": json.dumps(ag_compact_null, ensure_ascii=False),
            "dod_pass": 1,
            "created_at": "2026-11-10T09:47:00+07:00",
        }
    )

    events = store.list_delivery_events(since_seq=0)
    assert len(events) == 1
    ev = events[0]
    assert ev["sentiment"] == "pos"
    assert ev["payload"]["sentiment"] == "pos"
    assert ev["payload"]["time_sensitivity"] == "urg"
    assert ev["payload"]["summary"] == "HPG mở rộng công suất thép HRC."
    assert ev["payload"]["key_points"] == ["Sản lượng HRC tăng mạnh"]
    assert ev["payload"]["implication"] == "Củng cố vị thế dẫn đầu thị phần thép của HPG."
    assert ev["payload"]["quant_facts"][0]["metric"] == "PROFIT"

    # Kiểm chứng nhánh SQL fallback _enrich_event trong catalyst_alert khi payload/delivery_events thiếu trường
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO agent_outputs (article_id, raw_sha256, output_json, dod_pass, created_at) "
            "VALUES ('art_cdc_2', 'sha_cdc_2', ?, 1, '2026-11-10T09:48:00+07:00')",
            (
                json.dumps(
                    {
                        "summary": None,
                        "s": "HPG ký hợp đồng mới.",
                        "implication": None,
                        "im": "Tăng trưởng doanh thu xuất khẩu cho HPG.",
                        "sentiment": None,
                        "sn": "pos",
                        "time_sensitivity": None,
                        "ts": "urg",
                        "ek": "OPS_PROJ",
                        "quant_facts": None,
                        "qf": [{"metric": "REV", "value_span": "10.000 tỷ", "delta": "+20%"}],
                        "catalyst_score": 0.88,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        conn.execute(
            "INSERT INTO delivery_events (article_id, raw_sha256, event_type, published_at, ingested_at, "
            "sentiment, time_sensitivity, entity_ids_json, payload_json) "
            "VALUES ('art_cdc_2', 'sha_cdc_2', 'gold_ready', '2026-11-10T09:45:00+07:00', "
            "'2026-11-10T09:48:00+07:00', NULL, NULL, '[\"TICKER:HPG\"]', '{}')"
        )
        conn.commit()

    res = dispatch_catalyst_alerts(
        db_path,
        ops_store=ops_store,
        data_dir=tmp_path / "notif_data",
        registry=reg,
        enabled={"AnPT"},
    )
    assert res["alerted"] == 2
    jsonl_path = next((tmp_path / "notif_data" / "notifications").glob("catalyst_alerts-*.jsonl"))
    records = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines()]
    assert [r["article_id"] for r in records] == ["art_cdc_1", "art_cdc_2"]
    for rec in records:
        assert rec["sentiment"] == "pos"
        assert rec["ent_sentiment"] == {"HPG": "pos"}
        assert rec["is_urgent"] is True
        assert len(rec["quant_facts"]) == 1


def test_t5_08_signals_build_all_caps_future_leakage_and_preserves_after_hours(tmp_path: Path):
    """Kiểm chứng signals.build_all chặn rò rỉ dữ liệu sau today 23:59:59 nhưng giữ bài sau giờ phiên today."""
    store = k.make_store(tmp_path)
    l1_hpg = json.dumps(
        {"entities": [{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
    )
    l1_vcb = json.dumps(
        {"entities": [{"entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}]}
    )

    k.seed_article(store, "art_d10_am", title="HPG phiên 10", published="2026-11-10T10:00:00+07:00")
    k.seed_article(store, "art_d11_fut", title="VCB tương lai 11", published="2026-11-11T10:00:00+07:00")

    for aid, ts_iso, l1_json in (
        ("art_d10_am", "2026-11-10T10:01:00+07:00", l1_hpg),
        ("art_d11_fut", "2026-11-11T10:01:00+07:00", l1_vcb),
    ):
        store.insert_l1_output(
            {
                "article_id": aid,
                "output_json": l1_json,
                "recognized": 1,
                "dod_pass": 1,
                "created_at": ts_iso,
            }
        )
        store.insert_agent_output(
            {
                "article_id": aid,
                "raw_sha256": f"sha_{aid}",
                "output_json": json.dumps({"sentiment": "positive", "time_sensitivity": "today", "ek": "EARN"}),
                "dod_pass": 1,
                "created_at": ts_iso,
            }
        )

    conn = store._connect()
    try:
        # Chạy trước với today=2026-11-11 để DB có sẵn dòng tương lai, rồi dựng lại ở mốc lịch sử 2026-11-10
        sg.build_all(conn, today=date(2026, 11, 11), days=5, write=True)
        res_hist = sg.build_all(conn, today=date(2026, 11, 10), days=5, write=True)
        assert {r["trade_date"] for r in res_hist["signal_daily"]} == {"2026-11-10"}
        assert {r["trade_date"] for r in res_hist["pit_features"]} == {"2026-11-10"}
        persisted_sig = conn.execute("SELECT entity_id, trade_date FROM signal_daily").fetchall()
        persisted_pit = conn.execute("SELECT DISTINCT entity_id, trade_date FROM pit_features").fetchall()
        assert [(r[0], r[1]) for r in persisted_sig] == [("TICKER:HPG", "2026-11-10")]
        assert [(r[0], r[1]) for r in persisted_pit] == [("TICKER:HPG", "2026-11-10")]

        # Bổ sung bài sau giờ giao dịch ngày 2026-11-10 (16:00 <= 23:59:59 -> phiên kế tiếp 2026-11-11)
        k.seed_article(store, "art_d10_ah", title="HPG sau giờ phiên 10", published="2026-11-10T16:00:00+07:00")
        store.insert_l1_output(
            {
                "article_id": "art_d10_ah",
                "output_json": l1_hpg,
                "recognized": 1,
                "dod_pass": 1,
                "created_at": "2026-11-10T16:05:00+07:00",
            }
        )
        store.insert_agent_output(
            {
                "article_id": "art_d10_ah",
                "raw_sha256": "sha_art_d10_ah",
                "output_json": json.dumps({"sentiment": "positive", "time_sensitivity": "today", "ek": "EARN"}),
                "dod_pass": 1,
                "created_at": "2026-11-10T16:06:00+07:00",
            }
        )

        res_ah = sg.build_all(conn, today=date(2026, 11, 10), days=5, write=True)
        sig_pairs = {(r["entity_id"], r["trade_date"]) for r in res_ah["signal_daily"]}
        pit_pairs = {(r["entity_id"], r["trade_date"]) for r in res_ah["pit_features"]}
        assert sig_pairs == {("TICKER:HPG", "2026-11-10"), ("TICKER:HPG", "2026-11-11")}
        assert pit_pairs == {("TICKER:HPG", "2026-11-10"), ("TICKER:HPG", "2026-11-11")}
        next_sig = next(r for r in res_ah["signal_daily"] if r["trade_date"] == "2026-11-11")
        assert next_sig["n_articles"] == 1
        assert next_sig["coverage_pct"] == pytest.approx(100.0)
    finally:
        conn.close()
