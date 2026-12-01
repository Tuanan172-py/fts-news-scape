"""Kiểm thử M4 cho CDC Outbox (`delivery_events`), `inherit.py` và ControlRoom SSE/API."""

from __future__ import annotations

import http.client
import json
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.models import Article
from src.db.store import ArticleStore
from src.ops.breakers import Breakers
from src.ops.config import load_config, resolve_paths
from src.ops.control_room import ControlRoom, post_cdc_webhook
from src.ops.store import OpsStore
from src.pipeline.inherit import apply_inheritance

VN = timezone(timedelta(hours=7))


def _seed_article_with_l1(
    store: ArticleStore,
    *,
    url: str,
    title: str,
    entities: list[dict],
    intent_source: dict[str, str] | None = None,
    published_at: str = "2026-10-05T09:15:00+07:00",
    fetched_at: str = "2026-10-05T09:16:00+07:00",
    cluster_id: str | None = None,
    n_sources: int = 1,
    cluster_role: str = "canonical",
    inherit_from: str | None = None,
) -> str:
    art = Article(
        title=title,
        url=url,
        source_domain="cafef.vn",
        content_text="Nội dung phân tích tài chính doanh nghiệp dài hơn hai đoạn.\n\nĐoạn thứ hai có số liệu cụ thể.",
        published_at=published_at,
        fetched_at=fetched_at,
    )
    store.insert(art)
    aid = art.url_title_hash
    l1_doc: dict = {
        "article_id": aid,
        "title": title,
        "entities": entities,
        "processing_metadata": {"intent_source": intent_source or {}},
    }
    store.insert_l1_output(
        {
            "article_id": aid,
            "output_json": json.dumps(l1_doc, ensure_ascii=False),
            "recognized": 1,
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.95,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": fetched_at,
        }
    )
    if cluster_id:
        conn = store._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO story_clusters (cluster_id, canonical_id, n_members, n_sources, built_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (cluster_id, inherit_from or aid, n_sources, n_sources, fetched_at),
            )
            evidence = {"inherit_from": inherit_from} if inherit_from else {}
            conn.execute(
                "INSERT OR REPLACE INTO cluster_members (article_id, cluster_id, role, method, score, evidence, decided_at) "
                "VALUES (?, ?, ?, 'sha', 1.0, ?, ?)",
                (aid, cluster_id, cluster_role, json.dumps(evidence), fetched_at),
            )
            conn.commit()
        finally:
            conn.close()
    return aid


def test_cdc_outbox_enrichment_idempotency_and_tuple_row_factory(tmp_path: Path):
    """Kiểm tra làm giàu payload CDC, tính catalyst_score, idempotency và hỗ trợ tuple row_factory."""
    db_path = tmp_path / "monocle.db"
    store = ArticleStore(db_path=db_path)
    aid = _seed_article_with_l1(
        store,
        url="https://cafef.vn/hpg-lai-lon-1.chn",
        title="Hòa Phát báo lãi tăng 32% quý 3",
        entities=[
            {
                "entity_id": "TICKER:HPG",
                "surface": "HPG",
                "type": "TICKER",
                "role": "primary",
                "provenance": "BOTH",
                "source": "title",
                "ent_sentiment": "positive",
            }
        ],
        cluster_id="CL_HPG_1",
        n_sources=3,
    )

    ag_payload = {
        "article_id": aid,
        "summary": "HPG ghi nhận lợi nhuận quý 3 tăng trưởng mạnh nhờ sản lượng HRC.",
        "key_points": ["Sản lượng thép tăng 32% so với cùng kỳ"],
        "implication": "Dòng tiền hướng về cổ phiếu thép đầu ngành HPG trong ngắn hạn.",
        "sentiment": "positive",
        "time_sensitivity": "urgent",
        "event_kind": "EARN",
        "horizon": "short_term",
        "quant_facts": [
            {
                "paragraph_index": 0,
                "metric": "PROFIT",
                "value_span": "3.200 tỷ",
                "delta": "+32%",
                "normalized_value": 3.2e12,
            }
        ],
    }

    row = {
        "article_id": aid,
        "raw_sha256": "sha_hpg_1",
        "work_item_id": 1,
        "output_json": json.dumps(ag_payload, ensure_ascii=False),
        "agent_provider": "agy",
        "model_used": "m1",
        "confidence": 0.94,
        "dod_pass": 1,
        "dod_reasons": "[]",
        "created_at": "2026-10-05T09:18:00+07:00",
    }
    store.insert_agent_output(row)

    # Phát lại cùng payload nhưng khác timestamp created_at -> idempotent, không chèn thêm dòng
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = None
    try:
        dup_seq = ArticleStore.emit_delivery_event_on_conn(
            conn,
            {**row, "created_at": "2026-10-05T09:19:30+07:00"},
        )
        conn.commit()
        assert dup_seq is None
    finally:
        conn.close()

    events = store.list_delivery_events(since_seq=0)
    assert len(events) == 1
    ev = events[0]
    p = ev["payload"]
    assert ev["event_type"] == "gold_ready"
    assert p["title"] == "Hòa Phát báo lãi tăng 32% quý 3"
    assert p["url"] == "https://cafef.vn/hpg-lai-lon-1.chn"
    assert p["source_domain"] == "cafef.vn"
    assert p["pit_available_at"] == "2026-10-05T09:18:00+07:00"
    assert p["event_kind"] == "EARN"
    assert p["horizon"] == "short_term"
    assert p["catalyst_score"] > 0.85
    assert p["story_id"] == "CL_HPG_1"
    assert p["story_n_sources"] == 3
    assert p["key_points"] == ["Sản lượng thép tăng 32% so với cùng kỳ"]
    assert p["entities"][0]["provenance"] == "BOTH"
    assert p["entities"][0]["ent_sentiment"] == "positive"

    # Khi nội dung thay đổi thực sự -> phát sự kiện mới
    changed_payload = {**ag_payload, "implication": "HPG hưởng lợi biên gộp mở rộng quý 4."}
    store.insert_agent_output({**row, "output_json": json.dumps(changed_payload, ensure_ascii=False)})
    events_after = store.list_delivery_events(since_seq=0)
    assert len(events_after) == 2
    assert events_after[1]["payload"]["implication"] == "HPG hưởng lợi biên gộp mở rộng quý 4."


def test_apply_inheritance_emits_atomic_gold_inherited_cdc_event(tmp_path: Path):
    """Kiểm tra `apply_inheritance` phát sự kiện `gold_inherited` trong cùng transaction với row_factory=None."""
    db_path = tmp_path / "inherit_cdc.db"
    store = ArticleStore(db_path=db_path)
    src_id = _seed_article_with_l1(
        store,
        url="https://cafef.vn/src-vcb.chn",
        title="VCB công bố chia cổ tức tỷ lệ cao",
        entities=[{"entity_id": "TICKER:VCB", "surface": "VCB", "type": "TICKER", "in_list": True}],
        cluster_id="CL_VCB",
        n_sources=2,
        cluster_role="canonical",
    )
    store.insert_agent_output(
        {
            "article_id": src_id,
            "raw_sha256": "sha_src",
            "work_item_id": None,
            "output_json": json.dumps(
                {
                    "article_id": src_id,
                    "summary": "VCB trình phương án chia cổ tức.",
                    "key_points": ["Chia cổ tức tỷ lệ 49,5%"],
                    "implication": "Tăng vốn điều lệ củng cố CAR cho VCB.",
                    "sentiment": "positive",
                    "time_sensitivity": "today",
                    "event_kind": "DIV_CAP",
                },
                ensure_ascii=False,
            ),
            "agent_provider": "agy",
            "model_used": "m1",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-10-05T10:00:00+07:00",
        }
    )

    copy_art = Article(
        title="VCB chia cổ tức gần 50%",
        url="https://vietstock.vn/copy-vcb.htm",
        source_domain="vietstock.vn",
        content_text="Nội dung chép lại.\n\nĐoạn hai.",
        published_at="2026-10-05T10:15:00+07:00",
        fetched_at="2026-10-05T10:16:00+07:00",
    )
    store.insert(copy_art)
    cpy_id = copy_art.url_title_hash
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = None
    try:
        now = datetime(2026, 10, 5, 10, 20, 0, tzinfo=VN)
        conn.execute(
            "INSERT INTO cluster_members (article_id, cluster_id, role, method, score, evidence, decided_at) "
            "VALUES (?, 'CL_VCB', 'copy', 'sha', 1.0, ?, ?)",
            (cpy_id, json.dumps({"inherit_from": src_id}), now.isoformat(timespec="seconds")),
        )
        conn.commit()
        stats = apply_inheritance(conn, now)
        assert stats["inherited"] == 1
    finally:
        conn.close()

    inherited_events = store.list_delivery_events(since_seq=0, event_type="gold_inherited")
    assert len(inherited_events) == 1
    ev = inherited_events[0]
    assert ev["article_id"] == cpy_id
    assert ev["payload"]["inherited_from"] == src_id
    assert ev["payload"]["story_id"] == "CL_VCB"
    assert ev["payload"]["story_n_sources"] == 2
    assert ev["payload"]["event_kind"] == "DIV_CAP"


def test_list_delivery_events_filters_and_control_room_isolation(tmp_path: Path):
    """Kiểm tra lọc SQL `list_delivery_events`, `/api/v1/events` và cô lập data_dir."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    cfg = load_config()
    room = ControlRoom(ops_store, cfg, paths, Breakers(ops_store, cfg["breaker"]), port=0)

    # Khi monocle.db chưa tồn tại trong thư mục cô lập -> không được rò sang DB sản xuất
    assert room._monocle_db_file() is None
    code, empty_body, _ = room.route_get(urlparse("/api/v1/events?since_seq=0"))
    assert code == 200 and empty_body["count"] == 0

    store = ArticleStore(db_path=paths.data_dir / "monocle.db")
    hpg_id = _seed_article_with_l1(
        store,
        url="https://cafef.vn/hpg-filter.chn",
        title="HPG công bố lợi nhuận kỷ lục",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
    )
    hpg1_id = _seed_article_with_l1(
        store,
        url="https://cafef.vn/hpg1-filter.chn",
        title="HPG1 hoạt động phụ",
        entities=[{"entity_id": "TICKER:HPG1", "role": "primary", "provenance": "BOTH"}],
    )
    pr_id = _seed_article_with_l1(
        store,
        url="https://cafef.vn/vcb-pr.chn",
        title="VCB tài trợ giải chạy từ thiện",
        entities=[{"entity_id": "INSTITUTION:SBV", "role": "primary", "provenance": "LLM_ONLY"}],
    )

    store.insert_agent_output(
        {
            "article_id": hpg_id,
            "raw_sha256": "s1",
            "output_json": json.dumps(
                {
                    "summary": "Lãi kỷ lục",
                    "implication": "Tích cực cho HPG",
                    "sentiment": "positive",
                    "time_sensitivity": "urgent",
                    "event_kind": "EARN",
                    "catalyst_score": 0.92,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-10-05T09:00:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": hpg1_id,
            "raw_sha256": "s2",
            "output_json": json.dumps(
                {
                    "summary": "Tin phụ",
                    "implication": "Ít tác động HPG1",
                    "sentiment": "neutral",
                    "time_sensitivity": "week",
                    "event_kind": "OTHER",
                    "catalyst_score": 0.30,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-10-05T09:01:00+07:00",
        }
    )
    store.insert_agent_output(
        {
            "article_id": pr_id,
            "raw_sha256": "s3",
            "output_json": json.dumps(
                {
                    "summary": "Giải chạy CSR",
                    "implication": "Thương hiệu PR",
                    "sentiment": "positive",
                    "time_sensitivity": "urg",
                    "event_kind": "PR_CSR",
                    "catalyst_score": 0.05,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-10-05T09:02:00+07:00",
        }
    )

    # Khớp HPG nhưng không khớp HPG1
    code, b_ticker, _ = room.route_get(urlparse("/api/v1/events?ticker=HPG"))
    assert code == 200 and [e["article_id"] for e in b_ticker["events"]] == [hpg_id]

    # Chuẩn hóa ts=urg khớp cả 'urgent' và 'urg', và exclude_pr_csr=1 loại PR_CSR
    code, b_urg, _ = room.route_get(urlparse("/api/v1/events?ts=urg&exclude_pr_csr=1"))
    assert [e["article_id"] for e in b_urg["events"]] == [hpg_id]

    # Lọc event_kind + min_catalyst + entity_id
    code, b_ek, _ = room.route_get(urlparse("/api/v1/events?event_kind=EARN,PR_CSR&min_catalyst=0.7"))
    assert [e["article_id"] for e in b_ek["events"]] == [hpg_id]

    code, b_ent, _ = room.route_get(urlparse("/api/v1/events?entity_id=INSTITUTION:SBV"))
    assert [e["article_id"] for e in b_ent["events"]] == [pr_id]


def test_control_room_sse_stream_last_event_id_and_fast_shutdown(tmp_path: Path):
    """Kiểm tra SSE `/api/v1/events/stream`, Last-Event-ID, Host guard và stop() < 250ms."""
    paths = resolve_paths(tmp_path / "data")
    ops_store = OpsStore(paths.ops_db)
    cfg = load_config()
    store = ArticleStore(db_path=paths.data_dir / "monocle.db")
    hpg_id = _seed_article_with_l1(
        store,
        url="https://cafef.vn/hpg-sse-1.chn",
        title="HPG ký hợp đồng xuất khẩu lớn",
        entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
    )
    store.insert_agent_output(
        {
            "article_id": hpg_id,
            "raw_sha256": "sse1",
            "output_json": json.dumps(
                {
                    "summary": "Hợp đồng mới",
                    "implication": "Tăng doanh thu xuất khẩu HPG",
                    "sentiment": "positive",
                    "time_sensitivity": "urgent",
                    "event_kind": "OPS_PROJ",
                    "catalyst_score": 0.88,
                }
            ),
            "dod_pass": 1,
            "created_at": "2026-10-05T11:00:00+07:00",
        }
    )

    cr = ControlRoom(ops_store, cfg, paths, Breakers(ops_store, cfg["breaker"]), port=0)
    assert cr.start()
    conn = None
    try:
        # DNS rebinding check trên SSE route
        bad_conn = http.client.HTTPConnection("127.0.0.1", cr.port, timeout=5)
        bad_conn.request("GET", "/api/v1/events/stream", headers={"Host": "evil.example.com"})
        bad_resp = bad_conn.getresponse()
        assert bad_resp.status == 403
        bad_conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", cr.port, timeout=5)
        conn.request("GET", "/api/v1/events/stream?since_seq=0&ticker=HPG")
        resp = conn.getresponse()
        assert resp.status == 200
        assert "text/event-stream" in resp.getheader("Content-Type", "")

        # Dòng comment kết nối tức thì
        first_line = resp.fp.readline().decode("utf-8").strip()
        assert first_line == ": connected"
        _ = resp.fp.readline()  # blank line

        # Đọc frame SSE đầu tiên
        frame_lines = []
        while True:
            ln = resp.fp.readline().decode("utf-8")
            if ln in ("", "\n", "\r\n"):
                break
            frame_lines.append(ln.strip())
        assert frame_lines[0] == "id: 1"
        assert frame_lines[1] == "event: gold_ready"
        ev_data = json.loads(frame_lines[2].removeprefix("data: "))
        assert ev_data["article_id"] == hpg_id

        # Chèn sự kiện thứ 2 khi stream đang mở và xác minh nhận được trực tiếp
        hpg2_id = _seed_article_with_l1(
            store,
            url="https://cafef.vn/hpg-sse-2.chn",
            title="HPG mở rộng nhà máy Dung Quất 2",
            entities=[{"entity_id": "TICKER:HPG", "role": "primary", "provenance": "BOTH"}],
        )
        store.insert_agent_output(
            {
                "article_id": hpg2_id,
                "raw_sha256": "sse2",
                "output_json": json.dumps(
                    {
                        "summary": "Dung Quất 2 đúng tiến độ",
                        "implication": "Tăng công suất dài hạn cho HPG",
                        "sentiment": "positive",
                        "time_sensitivity": "today",
                        "event_kind": "OPS_PROJ",
                        "catalyst_score": 0.75,
                    }
                ),
                "dod_pass": 1,
                "created_at": "2026-10-05T11:02:00+07:00",
            }
        )

        frame2_lines = []
        while True:
            ln = resp.fp.readline().decode("utf-8")
            if ln in ("", "\n", "\r\n"):
                break
            frame2_lines.append(ln.strip())
        assert frame2_lines[0] == "id: 2"

        # Last-Event-ID ưu tiên hơn ?since_seq=0
        conn2 = http.client.HTTPConnection("127.0.0.1", cr.port, timeout=5)
        conn2.request("GET", "/api/v1/events/stream?since_seq=0", headers={"Last-Event-ID": "1"})
        resp2 = conn2.getresponse()
        assert resp2.fp.readline().decode("utf-8").strip() == ": connected"
        _ = resp2.fp.readline()
        reconn_lines = []
        while True:
            ln = resp2.fp.readline().decode("utf-8")
            if ln in ("", "\n", "\r\n"):
                break
            reconn_lines.append(ln.strip())
        assert reconn_lines[0] == "id: 2"

        # Đo tốc độ dừng khi đang có 2 SSE clients mở kết nối
        t0 = time.monotonic()
        cr.stop()
        elapsed = time.monotonic() - t0
        assert elapsed < 0.25, f"ControlRoom.stop() took {elapsed:.3f}s with open SSE clients"
        conn2.close()
    finally:
        if conn is not None:
            conn.close()
        if cr._server is not None:
            cr.stop()


def test_control_room_cdc_webhook_best_effort(tmp_path: Path, monkeypatch):
    """Kiểm tra đẩy sự kiện CDC qua `OPS_CDC_WEBHOOK_URL` và nuốt lỗi khi đích không phản hồi."""
    received: list[dict] = []
    done_ev = threading.Event()

    class HookHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length)
            received.append(json.loads(raw.decode("utf-8")))
            self.send_response(200)
            self.end_headers()
            done_ev.set()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), HookHandler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    try:
        # Đường dẫn lỗi -> trả False, không ném ngoại lệ
        assert post_cdc_webhook("http://127.0.0.1:9/unreachable", [{"seq_id": 1}], timeout=0.3) is False

        paths = resolve_paths(tmp_path / "data")
        ops_store = OpsStore(paths.ops_db)
        cfg = load_config()
        store = ArticleStore(db_path=paths.data_dir / "monocle.db")
        aid = _seed_article_with_l1(
            store,
            url="https://cafef.vn/vcb-hook.chn",
            title="VCB báo lãi tăng",
            entities=[{"entity_id": "TICKER:VCB", "role": "primary", "provenance": "BOTH"}],
        )
        store.insert_agent_output(
            {
                "article_id": aid,
                "raw_sha256": "hk1",
                "output_json": json.dumps({"summary": "Tốt", "implication": "Tốt", "sentiment": "pos", "time_sensitivity": "today"}),
                "dod_pass": 1,
                "created_at": "2026-10-05T12:00:00+07:00",
            }
        )

        monkeypatch.setenv("OPS_CDC_WEBHOOK_URL", f"http://127.0.0.1:{srv.server_address[1]}/cdc")
        cr = ControlRoom(ops_store, cfg, paths, Breakers(ops_store, cfg["breaker"]), port=0)
        assert cr.start()
        try:
            assert done_ev.wait(timeout=3.0)
            assert received[0]["count"] == 1
            assert received[0]["events"][0]["article_id"] == aid
            deadline = time.monotonic() + 2.0
            while ops_store.get_state("cdc_webhook_seq") != "1" and time.monotonic() < deadline:
                time.sleep(0.02)
            assert ops_store.get_state("cdc_webhook_seq") == "1"
        finally:
            cr.stop()
    finally:
        srv.shutdown()
        srv.server_close()
