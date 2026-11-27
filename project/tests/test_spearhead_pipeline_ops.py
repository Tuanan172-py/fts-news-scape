"""Bộ kiểm thử xác thực 7 cải tiến Spearhead Dimension 1 (Pipeline, Ops Daemon & Real-Time Delivery)."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import pytest

from scripts import agent_ingest, l1_ingest
from scripts.article_run import verify_wave
from src.agent.agy_runner import AgyRunner, _write_if_changed
from src.core.config import resolve_data_dir
from src.core.models import Article
from src.db.store import ArticleStore
from src.handoff.catalog import Catalog
from src.ops.breakers import Breakers
from src.ops.config import load_config, resolve_paths
from src.ops.control_room import ControlRoom
from src.ops.procrun import StepResult
from src.ops.sensor import SensorReading, decide
from src.ops.store import VN_TZ, OpsStore, iso
from src.ops.wave_flow import WaveSpec, WaveSteps


def test_sensor_t0_express_interrupt_and_anti_starvation():
    """Kiểm tra luật kích hoạt T0 Express trong giờ giao dịch và ưu tiên ngày hiện tại."""
    now = datetime(2026, 10, 2, 9, 15, tzinfo=VN_TZ)
    cfg = {
        "express_windows": ["08:30-11:30", "13:00-15:15"],
        "express_tier1_threshold": 1,
        "min_pending": 10,
        "min_age_minutes": 20,
        "quiet_flush_minutes": 90,
        "quiet_min_pending": 1,
        "eod_after": "18:30",
        "cooldown_minutes": 15,
    }
    reading = SensorReading(
        per_date=[("2026-10-01", 1), ("2026-10-02", 1)],
        oldest_fetched_at="2026-10-02T09:14:00+07:00",
        tier1_per_date=[("2026-10-01", 0), ("2026-10-02", 1)],
    )
    # T0 phải kích hoạt ngay dù total=2 < min_pending=10 và age=1.0 < min_age=20
    should_open, rule, _reason = decide(reading, cfg, now=now)
    assert should_open is True
    assert rule == "T0"
    assert reading.target_date == "2026-10-02"

    # Anti-starvation theo ngưỡng 25 bài khi chưa có Tier-1 nhưng ngày mới đã đủ mẻ
    reading_bulk = SensorReading(
        per_date=[("2026-10-01", 3), ("2026-10-02", 30)],
        oldest_fetched_at="2026-10-01T22:00:00+07:00",
    )
    assert reading_bulk.target_date == "2026-10-02"


def test_partial_ingest_allows_90pct_wave_to_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Kiểm tra cờ --allow-partial cho phép nạp 9/10 bài đạt chuẩn và vượt cổng verify_wave 90%."""
    from src.agent import entities
    from src.agent.entities import EntityRegistry

    fake_reg = EntityRegistry(
        [
            {
                "entity_id": "SBV",
                "type": "institution",
                "canonical_name": "Ngân hàng Nhà nước",
                "aliases": ["NHNN"],
            }
        ]
    )
    monkeypatch.setattr(entities, "load_registry", lambda: fake_reg)
    db_path = tmp_path / "monocle.db"
    store = ArticleStore(db_path=db_path)
    monkeypatch.setattr(l1_ingest, "load_settings", lambda: {"database": {"path": str(db_path)}})
    monkeypatch.setattr(agent_ingest, "load_settings", lambda: {"database": {"path": str(db_path)}})

    cleaned = "Alpha beta gamma đầu ngành ngân hàng. Delta epsilon zeta lao động giảm mạnh trong quý."

    aids: list[str] = []
    l1_items = []
    gold_items = []
    for idx in range(10):
        art = Article(
            title=f"Bản tin tài chính số {idx}",
            url=f"https://example.com/news/{idx}",
            source_domain="cafef.vn",
            published_at="2026-10-02T09:00:00+07:00",
        )
        store.insert(art)
        aid = art.url_title_hash
        aids.append(aid)

        raw = f"<html><body>raw bytes {idx}</body></html>".encode("utf-8")
        raw_path = tmp_path / f"{aid}.html"
        raw_path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        wp = {
            "schema_version": "1.0",
            "article_id": aid,
            "source_url": art.url,
            "domain": "cafef.vn",
            "raw_html_path": str(raw_path),
            "raw_sha256": sha,
            "cleaned_text": cleaned,
            "capture_status": "ok",
            "change_state": "NEW",
        }
        wp_path = tmp_path / f"{aid}.pkg.json"
        wp_path.write_text(json.dumps(wp, ensure_ascii=False), encoding="utf-8")
        Catalog(store).enqueue(aid, sha, "cafef.vn", str(wp_path), "NEW")

        store.upsert_l1_task(
            {
                "article_id": aid,
                "domain": "cafef.vn",
                "title": art.title,
                "code_first_json": "{}",
                "route": "escalate",
                "packet_path": "pkt.json",
                "enqueued_at": "2026-10-02T09:01:00+07:00",
            }
        )
        if idx < 9:
            from scripts.article_expand import build_l1_output

            l1_items.append(build_l1_output(aid, art.title, [], {}))
            gold_items.append(
                {
                    "output_schema_version": "1.0",
                    "article_id": aid,
                    "summary": {
                        "abstractive": "Ngân hàng Nhà nước hạ lãi suất điều hành nhằm hỗ trợ thanh khoản thị trường.",
                        "key_points": ["Mức giảm lãi suất điều hành có hiệu lực từ tuần tới"],
                    },
                    "implication": {
                        "text": "Chi phí đầu vào hạ nhiệt có thể nới biên lợi nhuận quý tới của nhóm doanh nghiệp liên quan, hỗ trợ định giá cổ phiếu.",
                        "impact_area": "market",
                    },
                    "materiality": {"score": 0.6, "time_sensitivity": "this_week"},
                    "citations": [
                        {
                            "claim": "c1",
                            "source_span": "Alpha beta gamma đầu ngành ngân hàng.",
                            "source_offset": 0,
                        },
                        {
                            "claim": "c2",
                            "source_span": "Delta epsilon zeta lao động giảm mạnh trong quý.",
                            "source_offset": 38,
                        },
                    ],
                    "processing_metadata": {
                        "agent_provider": "agy",
                        "model_used": "agy",
                        "timestamp": "2026-10-02T09:02:00+07:00",
                    },
                    "extraction_quality": "high",
                }
            )
        else:
            # Bài thứ 10 cố tình sai schema DoD
            l1_items.append({"article_id": aid, "recognized": True, "entities": "INVALID_SCHEMA"})
            gold_items.append(
                {
                    "output_schema_version": "1.0",
                    "article_id": aid,
                    "summary": {"abstractive": "Ngắn", "key_points": []},
                    "implication": {"text": "Ngắn", "impact_area": "market"},
                    "citations": [],
                }
            )

    l1_out = tmp_path / "l1.output.json"
    l1_out.write_text(
        json.dumps(l1_items, ensure_ascii=False),
        encoding="utf-8",
    )
    gold_out = tmp_path / "gold_01.output.json"
    gold_out.write_text(
        json.dumps(gold_items, ensure_ascii=False),
        encoding="utf-8",
    )

    # Không có --allow-partial thì trả mã lỗi 1 vì có 1 bản ghi trượt DoD
    rc_strict = l1_ingest.main([str(l1_out), "--no-archive"])
    assert rc_strict == 1

    # Có --allow-partial thì thoát 0 khi >= 1 bài đạt chuẩn và không có lỗi đọc tệp
    rc_l1 = l1_ingest.main(["--allow-partial", str(l1_out), "--no-archive"])
    assert rc_l1 == 0

    rc_gold = agent_ingest.main(
        ["--allow-partial", str(gold_out), "--task-dir", str(tmp_path / "tasks"), "--no-archive"]
    )
    assert rc_gold == 0

    from scripts import article_run

    map_file = tmp_path / "article_W90_01.map.json"
    map_file.write_text(
        json.dumps({"index": {str(i): aid for i, aid in enumerate(aids)}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(article_run, "TASK_DIR", tmp_path)
    monkeypatch.setattr(article_run, "resolve_db_path", lambda: db_path)
    rc_verify = verify_wave("W90", min_coverage=0.90)
    assert rc_verify == 0
    assert article_run.LAST_VERIFY["l1_ok"] == 9
    assert article_run.LAST_VERIFY["gold_ok"] == 9
    assert article_run.LAST_VERIFY["gold_coverage"] == pytest.approx(0.90)


def test_stale_wave_auto_release_prevents_reservation_leak(tmp_path: Path):
    """Kiểm tra cơ chế tự động chuyển các đợt FAILED/PARKED quá hạn sang CANCELLED để nhả bài."""
    ops_store = OpsStore(tmp_path / "ops.db")
    t_old = datetime(2026, 10, 2, 8, 0, tzinfo=VN_TZ)
    t_now = t_old + timedelta(minutes=65)

    # Wave 1: FAILED cách đây 65 phút -> phải được giải phóng
    ops_store.upsert_wave(
        "W_FAILED_OLD",
        status="FAILED",
        target_date="2026-10-02",
        reason="Lỗi runner",
        opened_at=iso(t_old),
        finished_at=iso(t_old),
        resume_on_breaker=0,
    )
    ops_store.record_wave_articles("W_FAILED_OLD", ["a1", "a2"])

    # Wave 2: PARKED nhưng resume_on_breaker=1 -> KHÔNG được giải phóng
    ops_store.upsert_wave(
        "W_PARKED_BREAKER",
        status="PARKED",
        target_date="2026-10-02",
        reason="Chờ breaker",
        opened_at=iso(t_old),
        finished_at=iso(t_old),
        resume_on_breaker=1,
    )
    ops_store.record_wave_articles("W_PARKED_BREAKER", ["a3"])

    assert ops_store.reserved_article_ids() == {"a1", "a2", "a3"}
    released = ops_store.release_stale_waves(max_age_minutes=60.0, now=t_now)
    assert released == ["W_FAILED_OLD"]
    assert ops_store.reserved_article_ids() == {"a3"}
    with ops_store.conn() as c:
        row = c.execute(
            "SELECT status FROM ops_waves WHERE wave_id = 'W_FAILED_OLD'"
        ).fetchone()
    assert row["status"] == "CANCELLED"


def test_agy_runner_profile_slot_reuse_and_write_if_changed(tmp_path: Path):
    """Kiểm tra ghi tệp chống đổi mtime và tái sử dụng bể thư mục worker_slot cố định."""
    target = tmp_path / "SKILL.md"
    _write_if_changed(target, "Noi dung skill v1")
    assert target.read_text(encoding="utf-8") == "Noi dung skill v1"
    mtime_1 = target.stat().st_mtime_ns
    time.sleep(0.02)
    _write_if_changed(target, "Noi dung skill v1")
    assert target.stat().st_mtime_ns == mtime_1

    runner = AgyRunner(
        max_profile_slots=2,
        work_root=tmp_path / "agy_work",
    )
    with runner._checkout_slot("b1") as s1, runner._checkout_slot("b2") as s2:
        assert {s1[0], s2[0]} == {"worker_slot_00", "worker_slot_01"}
    with runner._checkout_slot("b3") as s3:
        assert s3[0] in {"worker_slot_00", "worker_slot_01"}


def test_delivery_events_outbox_and_control_room_api(tmp_path: Path):
    """Kiểm tra bảng delivery_events tự động ghi nhận sự kiện Gold đạt DoD và phục vụ qua API."""
    paths = resolve_paths(tmp_path / "data")
    db_path = paths.data_dir / "monocle.db"
    store = ArticleStore(db_path=db_path)

    art = Article(
        title="Tin khẩn cấp lãi suất",
        url="https://example.com/urg-1",
        source_domain="vietstock.vn",
        published_at="2026-10-02T09:30:00+07:00",
    )
    store.insert(art)
    aid = art.url_title_hash

    store.insert_l1_output(
        {
            "article_id": aid,
            "output_json": json.dumps(
                {
                    "entities": [
                        {"entity_id": "VCB", "group": "TIC"},
                        {"entity_id": "SBV", "group": "INS"},
                    ]
                }
            ),
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "agy",
            "confidence": 0.95,
            "dod_pass": 1,
            "dod_reasons": "PASS",
            "created_at": "2026-10-02T09:31:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": aid,
            "raw_sha256": "sha_urg_01",
            "work_item_id": 1,
            "output_json": json.dumps(
                {
                    "summary": "NHNN công bố gói hỗ trợ thanh khoản khẩn cấp.",
                    "implication": "Cổ phiếu ngân hàng VCB hưởng lợi thanh khoản ngắn hạn.",
                    "sentiment": "pos",
                    "time_sensitivity": "urg",
                },
                ensure_ascii=False,
            ),
            "agent_provider": "agy",
            "model_used": "agy",
            "confidence": 0.95,
            "dod_pass": 1,
            "dod_reasons": "PASS",
            "created_at": "2026-10-02T09:31:05+07:00",
        }
    )

    events = store.list_delivery_events(since_seq=0, time_sensitivity="urg")
    assert len(events) == 1
    assert events[0]["article_id"] == aid
    assert events[0]["entity_ids"] == ["VCB", "SBV"]
    assert events[0]["sentiment"] == "pos"

    ops_store = OpsStore(paths.ops_db)
    cfg = load_config()
    breakers = Breakers(ops_store, cfg["breaker"])
    room = ControlRoom(ops_store, cfg, paths, breakers)
    code, body, kind = room.route_get(urlparse("/api/v1/events?since_seq=0&ts=urg"))
    assert code == 200
    assert kind == "json"
    assert body["count"] == 1
    assert body["next_seq"] == events[0]["seq_id"]
    assert body["events"][0]["article_id"] == aid


def test_deliver_step_emits_alert_on_excel_file_lock(tmp_path: Path):
    """Kiểm tra WaveSteps._deliver phát sự kiện và cảnh báo khi gặp khóa tệp Excel."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    cfg = load_config()
    breakers = Breakers(ops_store, cfg["breaker"])

    def fake_executor(cmd, *, cwd, log_path, deadline_s, stop_fn=None, extra_env=None):
        return StepResult(
            outcome="ok",
            returncode=0,
            duration_s=1.2,
            tail="done: 1 user, 5 dòng final.\n⚠️ [FILE_LOCK_WARNING] 1 tệp đang mở, đã ghi snapshot: 2026-10-02.xlsx->2026-10-02_093000.xlsx\n",
            log_path=log_path,
        )

    steps = WaveSteps(ops_store, cfg, paths, executor=fake_executor)
    spec = WaveSpec(
        wave_id="W_LOCK_01",
        target_date="2026-10-02",
        trigger="T0",
        level="auto",
        provider="agy",
    )
    ops_store.upsert_wave(spec.wave_id, status="FINISHING", target_date=spec.target_date)
    ok = steps._deliver(spec)
    assert ok is True

    events = [e for e in ops_store.events(limit=10) if e["kind"] == "wave.deliver_locked"]
    assert len(events) == 1
    alerts = ops_store.unsent_alerts()
    assert any("tệp Excel đang mở" in a["text"] for a in alerts)


def test_monocle_data_dir_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Kiểm tra biến môi trường MONOCLE_DATA_DIR tách biệt thư mục dữ liệu runtime."""
    custom_dir = tmp_path / "local_runtime_data"
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(custom_dir))
    resolved = resolve_data_dir()
    assert resolved == custom_dir.resolve()
