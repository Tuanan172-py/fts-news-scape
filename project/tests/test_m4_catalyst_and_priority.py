"""Kiểm thử M4 cho Bộ phát cảnh báo chất xúc tác tức thì và tiêu thụ `ops_priority_requests`."""

from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
PLUGINS_TOOLS = Path(r"C:\Users\anpt\.gemini\config\plugins\fpts-market-intel\tools")
if PLUGINS_TOOLS.exists():
    sys.path.insert(0, str(PLUGINS_TOOLS))

from src.agent.entities import EntityRegistry
from src.core.models import Article
from src.db.store import ArticleStore
from src.notifier.catalyst_alert import dispatch_catalyst_alerts
from src.ops import notify
from src.ops.breakers import Breakers
from src.ops.config import load_config, resolve_paths
from src.ops.daemon import OpsDaemon
from src.ops.sensor import SensorReading, decide, read_pending
from src.ops.store import OpsStore
from src.ops.wave_flow import WaveSpec, WaveSteps

VN = timezone(timedelta(hours=7))


def _make_registry() -> EntityRegistry:
    reg = EntityRegistry(
        [
            {
                "entity_id": "TICKER:HPG",
                "type": "TICKER",
                "code": "HPG",
                "canonical_name": "CTCP Tập đoàn Hòa Phát",
                "aliases": ["Hòa Phát", "HPG"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "TICKER:VCB",
                "type": "TICKER",
                "code": "VCB",
                "canonical_name": "Ngân hàng Vietcombank",
                "aliases": ["Vietcombank", "VCB"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "MACRO_THEME:LAI_SUAT",
                "type": "MACRO_THEME",
                "code": "LAI_SUAT",
                "canonical_name": "Lãi suất",
                "aliases": ["lãi suất", "NHNN"],
                "attributes": {},
                "sources": [],
            },
        ]
    )
    reg.subscriptions = {
        "AnPT": {"TICKER:HPG", "MACRO_THEME:LAI_SUAT"},
        "PhoHG": {"TICKER:VCB"},
    }
    return reg


def _emit_article(
    store: ArticleStore,
    *,
    url: str,
    title: str,
    entities: list[dict],
    output_json: dict,
    published_at: str = "2026-10-05T09:30:00+07:00",
    cluster_id: str | None = None,
    n_sources: int = 1,
) -> str:
    art = Article(
        title=title,
        url=url,
        source_domain="vietstock.vn",
        content_text="Đoạn một đủ dài để phân tích tin tức.\n\nĐoạn hai bổ sung số liệu.",
        published_at=published_at,
        fetched_at=published_at,
    )
    store.insert(art)
    aid = art.url_title_hash
    store.insert_l1_output(
        {
            "article_id": aid,
            "output_json": json.dumps({"article_id": aid, "title": title, "entities": entities}, ensure_ascii=False),
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.95,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": published_at,
        }
    )
    if cluster_id:
        conn = store._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO story_clusters (cluster_id, canonical_id, n_members, n_sources, built_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (cluster_id, aid, n_sources, n_sources, published_at),
            )
            conn.execute(
                "INSERT OR REPLACE INTO cluster_members (article_id, cluster_id, role, method, score, evidence, decided_at) "
                "VALUES (?, ?, 'canonical', 'sha', 1.0, '{}', ?)",
                (aid, cluster_id, published_at),
            )
            conn.commit()
        finally:
            conn.close()
    store.insert_agent_output(
        {
            "article_id": aid,
            "raw_sha256": f"sha_{aid}",
            "output_json": json.dumps(output_json, ensure_ascii=False),
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.95,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": published_at,
        }
    )
    return aid


def test_catalyst_alert_triggers_suppresses_pr_and_dedups_stories(tmp_path: Path):
    """Kiểm tra ngưỡng catalyst, triệt tiêu PR_CSR khẩn, lọc provenance/role/macro và khử trùng story."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    store = ArticleStore(db_path=paths.data_dir / "monocle.db")
    reg = _make_registry()

    # 1. PR_CSR dù gắn 'urg' vẫn bị triệt tiêu
    _emit_article(
        store,
        url="https://vietstock.vn/hpg-pr.htm",
        title="HPG tổ chức giải chạy thiện nguyện",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
        output_json={
            "summary": "Giải chạy CSR",
            "implication": "Hoạt động PR thương hiệu không tác động dòng tiền.",
            "sentiment": "positive",
            "time_sensitivity": "urg",
            "event_kind": "PR_CSR",
            "catalyst_score": 0.05,
        },
    )

    # 2. CODE_ONLY và mentioned không kích hoạt cảnh báo
    _emit_article(
        store,
        url="https://vietstock.vn/hpg-code-only.htm",
        title="HPG trong rổ VN30",
        entities=[
            {"entity_id": "TICKER:HPG", "role": "primary", "provenance": "CODE_ONLY"},
            {"entity_id": "TICKER:VCB", "role": "mentioned", "provenance": "BOTH"},
        ],
        output_json={
            "summary": "Nhắc tên phụ",
            "implication": "Không phải tin trọng tâm cho HPG hoặc VCB.",
            "sentiment": "neutral",
            "time_sensitivity": "urgent",
            "event_kind": "EARN",
            "catalyst_score": 0.85,
        },
    )

    # 3. Broad macro không có alias trong tiêu đề -> bị chặn bởi macro title guard
    _emit_article(
        store,
        url="https://vietstock.vn/macro-no-title.htm",
        title="Bản tin thị trường chứng khoán cuối ngày",
        entities=[{"entity_id": "MACRO_THEME:LAI_SUAT", "role": "primary", "provenance": "LLM_ONLY"}],
        output_json={
            "summary": "Nhắc đến lãi suất trong thân bài",
            "implication": "Tác động gián tiếp thanh khoản.",
            "sentiment": "neutral",
            "time_sensitivity": "urgent",
            "event_kind": "MACRO_POL",
            "catalyst_score": 0.80,
        },
    )

    # 4. Hai bài cùng story_id đạt ngưỡng (copy báo khác) -> chỉ cảnh báo 1 lần
    _emit_article(
        store,
        url="https://vietstock.vn/hpg-earn-1.htm",
        title="HPG báo lãi quý 3 tăng 40%",
        entities=[
            {
                "entity_id": "TICKER:HPG",
                "role": "primary",
                "provenance": "BOTH",
                "ent_sentiment": "positive",
            }
        ],
        output_json={
            "summary": "Lợi nhuận HPG bứt phá.",
            "implication": "Cổ phiếu HPG đón dòng tiền tổ chức.",
            "sentiment": "positive",
            "time_sensitivity": "urgent",
            "event_kind": "EARN",
            "catalyst_score": 0.91,
            "quant_facts": [{"metric": "PROFIT", "value_span": "4.000 tỷ", "delta": "+40%"}],
        },
        cluster_id="STORY_HPG_EARN",
        n_sources=2,
    )
    _emit_article(
        store,
        url="https://cafef.vn/hpg-earn-copy.chn",
        title="HPG báo lãi quý 3 tăng mạnh 40%",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "LLM_ONLY"}],
        output_json={
            "summary": "Bản sao tin HPG",
            "implication": "Cổ phiếu HPG hưởng lợi.",
            "sentiment": "positive",
            "time_sensitivity": "urgent",
            "event_kind": "EARN",
            "catalyst_score": 0.91,
        },
        cluster_id="STORY_HPG_EARN",
        n_sources=2,
    )

    # 5. Bài non-urgent nhưng catalyst_score >= 0.70 cho PhoHG (enabled=["AnPT"] sẽ lọc PhoHG nếu enabled={AnPT})
    _emit_article(
        store,
        url="https://vietstock.vn/vcb-high.htm",
        title="VCB phát hành trái phiếu tăng vốn",
        entities=[{"entity_id": "TICKER:VCB", "role": "primary", "provenance": "BOTH"}],
        output_json={
            "summary": "VCB tăng vốn cấp 2",
            "implication": "Cải thiện hệ số CAR cho VCB.",
            "sentiment": "positive",
            "time_sensitivity": "today",
            "event_kind": "DIV_CAP",
            "catalyst_score": 0.72,
        },
    )

    cfg = load_config()
    cfg["alerts"]["push_catalyst_alerts"] = True
    res = dispatch_catalyst_alerts(
        paths.data_dir / "monocle.db",
        ops_store=ops_store,
        cfg=cfg,
        data_dir=paths.data_dir,
        registry=reg,
        enabled={"AnPT", "PhoHG"},
    )
    assert res["scanned"] == 6
    assert res["suppressed"] == 1
    assert res["deduped"] == 1
    assert res["alerted"] == 2
    assert len(res["alert_cards"]) == 2
    assert res["alert_cards"][0].startswith("[XÚC TÁC KHẨN]")
    assert "HPG" in res["alert_cards"][0]
    assert "4.000 tỷ (+40%)" in res["alert_cards"][0]
    assert res["alert_cards"][1].startswith("[XÚC TÁC CAO]")
    assert "PhoHG" in res["alert_cards"][1]

    # Kiểm tra tệp JSONL + .log được ghi trong vùng cô lập
    notif_dir = paths.data_dir / "notifications"
    jsonl_files = list(notif_dir.glob("catalyst_alerts-*.jsonl"))
    log_files = list(notif_dir.glob("catalyst_alerts-*.log"))
    assert len(jsonl_files) == 1 and len(log_files) == 1
    assert len(jsonl_files[0].read_text(encoding="utf-8").splitlines()) == 2

    # Kiểm tra push_catalyst_alerts vào ops_alerts và drain_alerts phân biệt silent=False cho KHẨN
    unsent = ops_store.unsent_alerts()
    assert len(unsent) == 2
    sent_calls: list[tuple[str, bool]] = []

    class FakeTg:
        def send(self, chat_id, text, *, buttons=None, silent=False):
            sent_calls.append((text, silent))
            return 1

    notify.drain_alerts(ops_store, FakeTg(), ["123"])
    assert len(sent_calls) == 2
    assert sent_calls[0][0].startswith("[XÚC TÁC KHẨN]") and sent_calls[0][1] is False
    assert sent_calls[1][0].startswith("[XÚC TÁC CAO]") and sent_calls[1][1] is True

    # Chạy lại sau restart -> cursor đã tiến, không lặp lại cảnh báo
    res2 = dispatch_catalyst_alerts(
        paths.data_dir / "monocle.db",
        ops_store=ops_store,
        cfg=cfg,
        data_dir=paths.data_dir,
        registry=reg,
        enabled={"AnPT", "PhoHG"},
    )
    assert res2["scanned"] == 0 and res2["alerted"] == 0


def test_catalyst_alert_thread_safety_and_push_gating(tmp_path: Path):
    """Kiểm tra chạy đồng thời đa luồng không phát trùng và mặc định tắt đẩy ops_alerts."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    store = ArticleStore(db_path=paths.data_dir / "monocle.db")
    reg = _make_registry()

    _emit_article(
        store,
        url="https://vietstock.vn/hpg-conc.htm",
        title="HPG nhận chấp thuận dự án mới",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
        output_json={
            "summary": "HPG mở rộng công suất",
            "implication": "Tăng trưởng doanh thu trung hạn cho HPG.",
            "sentiment": "positive",
            "time_sensitivity": "urgent",
            "event_kind": "OPS_PROJ",
            "catalyst_score": 0.85,
        },
    )

    cfg = load_config()  # push_catalyst_alerts mặc định chưa bật -> False
    results: list[dict] = []

    def worker():
        results.append(
            dispatch_catalyst_alerts(
                paths.data_dir / "monocle.db",
                ops_store=ops_store,
                cfg=cfg,
                data_dir=paths.data_dir,
                registry=reg,
                enabled={"AnPT"},
            )
        )

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(r["alerted"] for r in results) == 1
    assert ops_store.unsent_alerts() == []


def test_wave_deliver_and_daemon_tick_catalyst_integration(tmp_path: Path):
    """Kiểm tra `WaveSteps._deliver()` và `OpsDaemon.catalyst_alert_tick()` an toàn khi có và không có monocle.db."""
    from src.ops.procrun import StepResult

    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    cfg = load_config()

    steps = WaveSteps(
        ops_store,
        cfg,
        paths,
        executor=lambda *a, **kw: StepResult(
            outcome="ok", returncode=0, duration_s=0.1, tail="ok", log_path=kw.get("log_path")
        ),
    )
    spec = WaveSpec("W10050900", "2026-10-05", "T1", "L1")

    # Không có monocle.db -> không lỗi
    assert steps._deliver(spec) is True

    # Có monocle.db với sự kiện -> _deliver() và catalyst_alert_tick() đều xử lý an toàn
    store = ArticleStore(db_path=paths.data_dir / "monocle.db")
    _emit_article(
        store,
        url="https://vietstock.vn/hpg-wave.htm",
        title="HPG tăng vốn điều lệ",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
        output_json={
            "summary": "HPG tăng vốn",
            "implication": "HPG mở rộng quy mô tài sản.",
            "sentiment": "positive",
            "time_sensitivity": "urgent",
            "event_kind": "DIV_CAP",
            "catalyst_score": 0.90,
        },
    )
    assert steps._deliver(spec) is True
    assert int(ops_store.get_state("catalyst_alert_seq") or "0") >= 1
    daemon = OpsDaemon(cfg, paths, {})
    daemon.catalyst_alert_tick()
    assert int(ops_store.get_state("catalyst_alert_seq") or "0") >= 1


def test_priority_requests_sensor_snapshot_and_lifecycle(tmp_path: Path, monkeypatch):
    """Kiểm tra `ops_priority_requests` end-to-end qua sensor, snapshot, DONE, empty DONE và FAILED."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    store = ArticleStore(db_path=paths.data_dir / "monocle.db")

    # Ghi yêu cầu ưu tiên từ lakehouse_client nếu plugin có sẵn, hoặc trực tiếp vào ops_priority_requests
    if PLUGINS_TOOLS.exists():
        import lakehouse_client

        req1 = lakehouse_client.request_priority_refresh("HPG", reason="analyst_check", ops_db=paths.ops_db)
        req1_id = int(req1["request_id"])
    else:
        with ops_store.conn() as c:
            cur = c.execute(
                "INSERT INTO ops_priority_requests (target, reason, requested_at, status) "
                "VALUES ('HPG', 'analyst_check', '2026-10-05T09:00:00+07:00', 'pending')"
            )
            req1_id = int(cur.lastrowid)

    # Tạo 1 bài chờ ngày 2026-10-03 khớp HPG và 1 bài ngày 2026-10-05 không khớp HPG
    now = datetime(2026, 10, 5, 10, 0, 0, tzinfo=VN)
    for d, title, url in (
        ("2026-10-03", "HPG công bố đơn hàng thép tháng 10", "https://cafef.vn/hpg-1003.chn"),
        ("2026-10-05", "Thị trường đi ngang phiên sáng", "https://cafef.vn/tt-1005.chn"),
    ):
        a = Article(
            title=title,
            url=url,
            source_domain="cafef.vn",
            content_text="Nội dung đủ dài hai đoạn để vượt ngưỡng bài mỏng.\n\n" + "chi tiết " * 30,
            published_at=f"{d}T08:30:00+07:00",
            fetched_at=f"{d}T08:31:00+07:00",
        )
        store.insert(a)

    pending = ops_store.pending_priority_requests()
    assert len(pending) == 1 and pending[0]["target"] == "HPG"

    reading = read_pending(
        paths.data_dir / "monocle.db",
        lookback_days=3,
        now=now,
        priority_targets=[str(r["target"]) for r in pending],
    )
    assert reading.total == 2
    assert reading.target_date == "2026-10-03"

    # Dù total=2 << threshold=100, decide vẫn kích hoạt priority_request
    cfg = load_config()
    fire, rule, reason = decide(reading, cfg["sensor"], now=now, priority_requests=pending)
    assert fire is True and rule == "priority_request" and "HPG" in reason

    # Kiểm tra open_wave snapshot-bind priority_req_ids và finalize DONE
    from src.ops import dbos_flow

    monkeypatch.setattr(dbos_flow, "start_wave", lambda spec: None)
    daemon = OpsDaemon(cfg, paths, {})
    w1 = daemon.open_wave(
        reading.target_date,
        "priority_request",
        "L1",
        "agy",
        "h1",
        reason,
        priority_req_ids=[req1_id],
    )
    assert json.loads(ops_store.get_state(f"priority_req_ids:{w1}")) == [req1_id]

    # Yêu cầu thứ 2 đến SAU khi W1 đã mở -> không bị W1 nuốt khi W1 xong
    with ops_store.conn() as c:
        cur = c.execute(
            "INSERT INTO ops_priority_requests (target, reason, requested_at, status) "
            "VALUES ('VCB', 'late_request', '2026-10-05T10:05:00+07:00', 'pending')"
        )
        req2_id = int(cur.lastrowid)

    from src.ops.procrun import StepResult

    steps = WaveSteps(
        ops_store,
        cfg,
        paths,
        executor=lambda *a, **kw: StepResult(
            outcome="ok", returncode=0, duration_s=0.1, tail="ok", log_path=kw.get("log_path")
        ),
    )
    spec1 = WaveSpec(w1, "2026-10-03", "priority_request", "L1")
    steps.finalize(spec1, "DONE", "hoàn thành", clean=True)

    assert ops_store.get_state(f"priority_req_ids:{w1}") is None
    with ops_store.conn() as c:
        r1 = c.execute("SELECT status, fulfilled_wave_id FROM ops_priority_requests WHERE id=?", (req1_id,)).fetchone()
        r2 = c.execute("SELECT status, fulfilled_wave_id FROM ops_priority_requests WHERE id=?", (req2_id,)).fetchone()
    assert r1["status"] == "fulfilled" and r1["fulfilled_wave_id"] == w1
    assert r2["status"] == "pending" and r2["fulfilled_wave_id"] is None

    # Đợt priority_request FAILED -> xóa khóa state nhưng giữ yêu cầu ở trạng thái pending
    w2 = daemon.open_wave("2026-10-05", "priority_request", "L1", "agy", "h2", "VCB", priority_req_ids=[req2_id])
    steps.finalize(WaveSpec(w2, "2026-10-05", "priority_request", "L1"), "FAILED", "lỗi provider", counts_as_failure=False)
    assert ops_store.get_state(f"priority_req_ids:{w2}") is None
    assert len(ops_store.pending_priority_requests()) == 1

    # Đợt priority_request DONE với clean=False (0 bài đóng gói) -> vẫn fulfill để tránh lặp vô hạn
    w3 = daemon.open_wave("2026-10-05", "priority_request", "L1", "agy", "h3", "VCB", priority_req_ids=[req2_id])
    steps.finalize(WaveSpec(w3, "2026-10-05", "priority_request", "L1"), "DONE", "không còn bài", clean=False)
    assert ops_store.pending_priority_requests() == []
    with ops_store.conn() as c:
        r2_done = c.execute("SELECT status, fulfilled_wave_id FROM ops_priority_requests WHERE id=?", (req2_id,)).fetchone()
    assert r2_done["status"] == "fulfilled" and r2_done["fulfilled_wave_id"] == w3


def test_sensor_reading_target_date_priority_override():
    """Kiểm tra `SensorReading.target_date` ưu tiên ngày khớp priority_per_date trước tier1_per_date."""
    r = SensorReading(
        per_date=[("2026-10-03", 5), ("2026-10-04", 10), ("2026-10-05", 2)],
        tier1_per_date=[("2026-10-03", 0), ("2026-10-04", 2), ("2026-10-05", 1)],
        priority_per_date=[("2026-10-03", 1), ("2026-10-04", 0), ("2026-10-05", 0)],
    )
    assert r.target_date == "2026-10-03"
