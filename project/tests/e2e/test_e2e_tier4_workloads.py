"""Tier 4 E2E realistic Research analyst and quantitative workloads (E2E-T4-01..07)."""
from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import openpyxl
import pytest

from tests.e2e.conftest import (
    insert_cluster,
    load_lakehouse_client_module,
    seed_article_with_silver,
    seed_gold_article,
)


def test_e2e_t4_01_morning_to_eod_analyst_delivery_workflow(e2e_env: dict[str, Any]) -> None:
    """Execute full Layer 1 day: pack -> expand -> ingest -> inherit -> signal -> Excel + EOD brief."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    articles_spec = []
    for idx in range(16):
        articles_spec.append(
            (
                f"t4_01_hpg_{idx:02d}",
                f"HPG công bố sản lượng và lợi nhuận đợt {idx + 1}",
                [
                    f"Tập đoàn Hòa Phát đạt lợi nhuận {3000 + idx * 50} tỷ đồng trong kỳ {idx + 1}.",
                    "Sản lượng thép cuộn cán nóng và thép xây dựng tăng trưởng ổn định.",
                ],
                "cafef.vn",
                "2026-11-10T09:00:00+07:00",
            )
        )
    articles_spec.extend(
        [
            (
                "t4_01_conflict",
                "HPG hưởng lợi giá thép, HSG chịu áp lực biên gộp",
                [
                    "Hòa Phát mở rộng biên lợi nhuận nhờ tự chủ chuỗi sản xuất thép.",
                    "Hoa Sen chịu áp lực chi phí HRC đầu vào tăng cao.",
                ],
                "vneconomy.vn",
                "2026-11-10T09:15:00+07:00",
            ),
            (
                "t4_01_pr",
                "HPG trao tặng học bổng an sinh xã hội",
                [
                    "Hòa Phát trao học bổng khuyến học cho học sinh vùng cao.",
                    "Hoạt động thiện nguyện thường niên của doanh nghiệp.",
                ],
                "baodautu.vn",
                "2026-11-10T14:00:00+07:00",
            ),
            (
                "t4_01_copy",
                "HPG công bố sản lượng và lợi nhuận đợt 1",
                [
                    "Tập đoàn Hòa Phát đạt lợi nhuận 3000 tỷ đồng trong kỳ 1.",
                    "Sản lượng thép cuộn cán nóng và thép xây dựng tăng trưởng ổn định.",
                ],
                "vietstock.vn",
                "2026-11-10T09:05:00+07:00",
            ),
            (
                "t4_01_vic_code",
                "VIC: Chương trình du lịch nghỉ dưỡng cuối năm",
                [
                    "Khu nghỉ dưỡng ra mắt gói ưu đãi mùa lễ hội cuối năm.",
                    "Lượng khách đặt phòng tăng nhẹ vào dịp cuối tuần.",
                ],
                "cafef.vn",
                "2026-11-10T10:00:00+07:00",
            ),
        ]
    )

    for aid, title, paras, dom, pub in articles_spec:
        seed_article_with_silver(e2e_env, aid, title=title, paragraphs=paras, domain=dom, published_at=pub)

    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T401", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    batch_id = json.loads(pack_res.stdout)["batches"][0]["batch_id"]
    mapping = json.loads((e2e_env["data_dir"] / "agent_tasks" / "article" / f"{batch_id}.map.json").read_text(encoding="utf-8"))

    records = []
    for idx_str, aid in mapping["index"].items():
        idx = int(idx_str)
        if aid == "t4_01_copy":
            continue
        if aid == "t4_01_conflict":
            records.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "P", "-"]],
                    "s": "HPG hưởng lợi chuỗi sản xuất trong khi HSG gặp áp lực chi phí HRC.",
                    "k": [
                        "Biên lợi nhuận hai doanh nghiệp diễn biến trái chiều.",
                        "Chi phí đầu vào HRC ảnh hưởng ngắn hạn tới HSG.",
                    ],
                    "im": "Dòng tiền ưu tiên cổ phiếu HPG hơn HSG trong ngắn hạn.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "EARN",
                    "hz": "act",
                }
            )
        elif aid == "t4_01_pr":
            records.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P", "0"]],
                    "s": "Hòa Phát tổ chức trao tặng học bổng an sinh xã hội tại địa phương.",
                    "k": [
                        "Hoạt động trách nhiệm xã hội được doanh nghiệp duy trì định kỳ.",
                        "Chương trình hỗ trợ học sinh vùng cao trong năm học mới.",
                    ],
                    "im": "Hoạt động truyền thông CSR không tác động trực tiếp tới lợi nhuận HPG.",
                    "sn": "neu",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "PR_CSR",
                    "hz": "act",
                }
            )
        elif aid == "t4_01_vic_code":
            records.append(
                {
                    "i": idx,
                    "e": [["VCB", "TIC", "M", "0"]],
                    "s": "Tin tổng hợp dịch vụ du lịch cuối năm không liên quan cổ phiếu.",
                    "k": [
                        "Nhu cầu du lịch nghỉ dưỡng cải thiện nhẹ dịp lễ.",
                        "Lượng khách đặt phòng tăng vào dịp cuối tuần.",
                    ],
                    "im": "Không có tác động trọng yếu tới định giá doanh nghiệp niêm yết.",
                    "sn": "neu",
                    "ts": "week",
                    "c": [0, 1],
                    "ek": "OTHER",
                    "hz": "rec",
                }
            )
        else:
            records.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P", "+"]],
                    "s": f"HPG công bố lợi nhuận và sản lượng tăng trưởng tích cực ({aid}).",
                    "k": [
                        "Sản lượng thép cuộn cán nóng và xây dựng giữ đà tăng ổn định.",
                        "Kết quả lợi nhuận duy trì tăng trưởng tích cực trong kỳ.",
                    ],
                    "im": "Kết quả kinh doanh tích cực củng cố kỳ vọng dòng tiền cổ phiếu HPG.",
                    "sn": "pos",
                    "ts": "urg" if aid.endswith("00") else "today",
                    "c": [0, 1],
                    "ek": "EARN",
                    "hz": "act",
                }
            )

    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{batch_id}.output.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T401", "--default-provider", "mock:m"]
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/l1_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/agent_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0

    from src.pipeline.inherit import apply_inheritance

    insert_cluster(e2e_env["article_store"], "CL_T401", "t4_01_hpg_00", ["t4_01_copy"])
    conn = e2e_env["article_store"].connect()
    try:
        apply_inheritance(conn)
    finally:
        conn.close()

    assert e2e_env["run_cli"]("project/scripts/signal_build.py", ["--days", "30", "--db", str(e2e_env["db_path"])]).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--mode", "deterministic", "--output-root", str(e2e_env["output_dir"])],
    ).returncode == 0

    wb = openpyxl.load_workbook(e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx", read_only=True, data_only=True)
    try:
        rows = [" ".join(str(c or "") for c in r) for r in wb.active.iter_rows(values_only=True)]
    finally:
        wb.close()
    joined = "\n".join(rows)
    assert "t4_01_vic_code" not in joined
    earn_pos = next(i for i, r in enumerate(rows) if "t4_01_hpg_00" in r)
    pr_pos = next((i for i, r in enumerate(rows) if "t4_01_pr" in r), len(rows))
    assert earn_pos < pr_pos
    assert (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").exists()


def test_e2e_t4_02_quant_pit_backtest_and_zero_leakage_replay(e2e_env: dict[str, Any]) -> None:
    """Execute multi-week Layer 2 PiT replay across HOSE holidays, 14:45 ATC cutoff, and Lakehouse queries."""
    from src.analytics.pit_features import build_pit_feature_rows, verify_zero_lookahead

    samples = [
        ("t4_02_pre", "2025-04-29T08:50:00+07:00", "2025-04-29T08:52:00+07:00", "2025-04-29T08:55:00+07:00"),
        ("t4_02_in", "2025-04-29T14:44:00+07:00", "2025-04-29T14:44:30+07:00", "2025-04-29T14:44:50+07:00"),
        ("t4_02_after", "2025-04-29T14:46:00+07:00", "2025-04-29T14:47:00+07:00", "2025-04-29T14:50:00+07:00"),
        ("t4_02_dateonly", "2025-05-02", "2025-05-02", "2025-05-03T10:00:00+07:00"),
        ("t4_02_late_anal", "2025-05-05T09:00:00+07:00", "2025-05-05T10:45:00+07:00", "2025-05-05T11:00:00+07:00"),
    ]
    for aid, pub, fetch, created in samples:
        seed_gold_article(
            e2e_env,
            aid,
            title=f"HPG PiT test {aid}",
            paragraphs=[f"Hòa Phát công bố dữ liệu {aid}.", "Sản lượng ổn định theo quý."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
            summary=f"Tóm tắt PiT {aid}.",
            key_points=["Sản lượng thép duy trì ổn định."],
            implication="Thông tin phục vụ kiểm định tính toàn vẹn Point-in-Time của HPG.",
            published_at=pub,
            fetched_at=fetch,
            created_at=created,
        )

    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0

    lh_mod = load_lakehouse_client_module()
    conn = e2e_env["article_store"].connect()
    try:
        for cutoff_str in ("2025-04-29T09:00:00+07:00", "2025-04-29T14:45:00+07:00", "2025-05-05T10:00:00+07:00"):
            assert verify_zero_lookahead(conn, cutoff_str) is True
            pit_rows = build_pit_feature_rows(conn, cutoff=cutoff_str, days=30)
            client = lh_mod.NewsLakehouseClient(root=lh_dir, cutoff=cutoff_str[:16], cache=False)
            lh_rows = client.query_ticker("HPG", limit=50)
            assert sum(r["n_articles"] for r in pit_rows) == len(lh_rows)

        post_holiday_rows = build_pit_feature_rows(conn, cutoff="2025-05-05T10:00:00+07:00", days=30)
    finally:
        conn.close()

    trade_dates = {r["trade_date"] for r in post_holiday_rows}
    assert "2025-04-30" not in trade_dates
    assert "2025-05-02" not in trade_dates
    assert "2025-05-05" in trade_dates


def test_e2e_t4_03_intraday_breaking_catalyst_alert_and_priority_refresh(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Execute Layer 3 loop: request-refresh -> OpsDaemon -> ControlRoom SSE -> catalyst_alert dispatch."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts
    from src.ops import dbos_flow
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom
    from src.ops.daemon import OpsDaemon

    lh_mod = load_lakehouse_client_module()
    req = lh_mod.request_priority_refresh("HPG", reason="intraday_surge", ops_db=e2e_env["ops_db"])
    paths = resolve_paths(data_dir=e2e_env["data_dir"])
    cfg = load_config()
    daemon = OpsDaemon(cfg, paths, {})
    captured_specs = []
    monkeypatch.setattr(dbos_flow, "start_wave", lambda spec: captured_specs.append(spec))
    daemon.open_wave(
        "2026-11-10",
        "priority_request",
        "L1",
        "agy",
        "hash_t403",
        "Intraday HPG surge",
        priority_req_ids=[int(req["request_id"])],
    )
    daemon.steps.finalize(captured_specs[0], "DONE", "completed", clean=True)

    cr = ControlRoom(e2e_env["ops_store"], cfg, paths, Breakers(e2e_env["ops_store"], cfg), port=0)
    assert cr.start()
    sse_lines: list[str] = []

    def sse_reader() -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events/stream?since_seq=0", timeout=5) as resp:
            for raw in resp:
                txt = raw.decode("utf-8", errors="replace").strip()
                if txt:
                    sse_lines.append(txt)
                if any("t4_03_earn" in ln for ln in sse_lines):
                    break

    t = threading.Thread(target=sse_reader, daemon=True)
    t.start()
    try:
        time.sleep(0.2)
        seed_gold_article(
            e2e_env,
            "t4_03_earn",
            title="HPG báo lãi quý tăng 42%",
            paragraphs=["Hòa Phát ghi nhận lợi nhuận tăng 42% so với cùng kỳ.", "Doanh thu lập kỷ lục."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
            summary="HPG lãi quý tăng mạnh 42%.",
            key_points=["Doanh thu đạt kỷ lục mới."],
            implication="Động lực tăng giá tích cực cho cổ phiếu HPG.",
            time_sensitivity="urgent",
            event_kind="EARN",
            catalyst_score=0.92,
        )
        seed_gold_article(
            e2e_env,
            "t4_03_pr",
            title="HPG tài trợ giải thể thao",
            paragraphs=["Hòa Phát tài trợ giải thể thao phong trào.", "Sự kiện cộng đồng."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
            summary="Hòa Phát tài trợ giải thể thao.",
            key_points=["Hoạt động cộng đồng thường niên."],
            implication="Truyền thông thương hiệu không tác động dòng tiền HPG.",
            time_sensitivity="urgent",
            event_kind="PR_CSR",
            catalyst_score=0.05,
        )
        t.join(timeout=4)
    finally:
        cr.stop()

    assert any("t4_03_earn" in ln for ln in sse_lines)
    alert_res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
    )
    assert alert_res["alerted"] == 1
    conn = sqlite3.connect(e2e_env["ops_db"])
    try:
        row = conn.execute("SELECT status, fulfilled_wave_id FROM ops_priority_requests WHERE id=?", (req["request_id"],)).fetchone()
    finally:
        conn.close()
    assert row[0] == "fulfilled" and row[1]


def test_e2e_t4_04_periodic_macro_xlsx_and_kg_propagation_to_lakehouse(e2e_env: dict[str, Any]) -> None:
    """Execute periodic .xlsx extraction + KG 1-hop propagation -> Lakehouse cooccur & themes."""
    from src.pipeline.periodic_reports import PeriodicReportSource

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Chỉ tiêu", "Tháng 11/2026", "YoY"])
    ws.append(["CPI (%)", "3.50", "+0.30%"])
    ws.append(["GDP (%)", "6.80", "+0.50%"])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    class MockResp:
        def __init__(self, content: bytes, ctype: str = "text/html") -> None:
            self.content = content
            self.status_code = 200
            self.ok = True
            self.encoding = "utf-8"
            self.headers = {"content-type": ctype}

    class MockHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            if "wp/v2/posts" in url:
                return MockResp(
                    json.dumps(
                        [
                            {
                                "id": 15,
                                "date": "2026-11-10T09:00:00",
                                "link": "https://www.nso.gov.vn/ktxh-11-2026/",
                                "title": {"rendered": "Báo cáo KTXH tháng 11 năm 2026"},
                            }
                        ]
                    ).encode("utf-8"),
                    ctype="application/json",
                )
            if url.endswith(".xlsx"):
                return MockResp(xlsx_bytes, ctype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            return MockResp(b'<html><body><p>Bao cao KTXH thang 11.</p><a href="/m11.xlsx">XLSX</a></body></html>')

    silver_reports = e2e_env["data_dir"] / "silver_reports"
    PeriodicReportSource(
        MockHTTP(),
        e2e_env["article_store"],
        raw_dir=str(e2e_env["data_dir"] / "raw_reports"),
        silver_dir=silver_reports,
        respect_robots=False,
    ).run()
    silver_doc = json.loads((silver_reports / "nso" / "monthly-2026-11-r1.json").read_text(encoding="utf-8"))
    tbl_line = next(ln for ln in silver_doc["cleaned_text"].splitlines() if "[BẢNG" in ln)

    seed_article_with_silver(
        e2e_env,
        "t4_04_macro",
        title="Báo cáo KTXH tháng 11 năm 2026: GDP tăng 6.8%",
        paragraphs=[tbl_line, "Ông Trần Đình Long đánh giá nhu cầu thép hưởng lợi từ đầu tư công."],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T404", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    batch_id = json.loads(pack_res.stdout)["batches"][0]["batch_id"]
    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{batch_id}.output.json").write_text(
        json.dumps(
            [
                {
                    "i": 0,
                    "e": [["Trần Đình Long", "PER", "P", "+"], ["lãi suất", "THM", "P", "0"]],
                    "s": "Số liệu tháng 11 ghi nhận GDP đạt 6.80% và CPI ở mức 3.50%.",
                    "k": [
                        "Chủ tịch Trần Đình Long kỳ vọng ngành thép hưởng lợi từ tăng trưởng kinh tế.",
                        "Chỉ số CPI tháng 11 đạt 3.50% duy trì ổn định vĩ mô.",
                    ],
                    "im": "Tăng trưởng GDP hỗ trợ nhu cầu vật liệu xây dựng và thép nội địa.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "MACRO_POL",
                    "hz": "act",
                    "qf": [[0, "MACRO_RATE", "3.50", "+0.30%"]],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T404", "--default-provider", "mock:m"]
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/l1_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/agent_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0

    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cache=False)
    co = client.cooccur("HPG", days=30, as_of="2026-11-10")
    assert "TICKER:HPG" in co["target"]["entities"]


def test_e2e_t4_05_partial_failure_wave_recovery_and_stale_release(e2e_env: dict[str, Any]) -> None:
    """Execute wave with 2 invalid records -> partial ingest -> repair wave -> 12/12 coverage & CDC."""
    aids = [f"t4_05_{i:02d}" for i in range(12)]
    for i, aid in enumerate(aids):
        seed_article_with_silver(
            e2e_env,
            aid,
            title=f"HPG cập nhật sản lượng lô {i}",
            paragraphs=[
                f"Hòa Phát đạt sản lượng thép {500 + i} nghìn tấn trong kỳ báo cáo số {i}.",
                "Tiêu thụ nội địa duy trì đà phục hồi ổn định tại các khu vực trọng điểm.",
            ],
            published_at="2026-11-10T09:00:00+07:00",
        )

    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T405", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    batch_id = json.loads(pack_res.stdout)["batches"][0]["batch_id"]
    mapping = json.loads((e2e_env["data_dir"] / "agent_tasks" / "article" / f"{batch_id}.map.json").read_text(encoding="utf-8"))

    first_recs = []
    for idx_str in sorted(mapping["index"], key=int):
        idx = int(idx_str)
        if idx == 0:
            first_recs.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P"]],
                    "s": "Bản ghi lỗi 3-tuple.",
                    "k": ["Lỗi cấu trúc thực thể 3 phần tử.", "Thiếu sắc thái thực thể."],
                    "im": "Hàm ý đủ dài hơn bốn mươi ký tự cho bản ghi kiểm thử phục hồi lô.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                }
            )
        elif idx == 1:
            first_recs.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P", "+"]],
                    "s": f"Hòa Phát đạt sản lượng {500 + idx} nghìn tấn trong kỳ.",
                    "k": [
                        "Tiêu thụ nội địa duy trì đà phục hồi.",
                        "Sản lượng đạt kế hoạch đề ra.",
                    ],
                    "im": "Ngắn.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                }
            )
        else:
            first_recs.append(
                {
                    "i": idx,
                    "e": [["HPG", "TIC", "P", "+"]],
                    "s": f"Hòa Phát đạt sản lượng {500 + idx} nghìn tấn trong kỳ báo cáo số {idx}.",
                    "k": [
                        "Tiêu thụ thép nội địa tiếp tục duy trì đà phục hồi.",
                        "Sản lượng đạt kế hoạch đề ra tại các khu vực trọng điểm.",
                    ],
                    "im": "Sản lượng ổn định giúp giữ vững biên lợi nhuận và dòng tiền HPG.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                }
            )

    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{batch_id}.output.json").write_text(json.dumps(first_recs, ensure_ascii=False), encoding="utf-8")

    exp1 = e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T405", "--default-provider", "mock:m", "--fail-threshold", "0.5", "--json"]
    )
    assert exp1.returncode == 0
    l1_out = e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"
    gold_out = e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"
    assert e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(l1_out), "--no-archive", "--allow-partial"]).returncode == 0
    assert e2e_env["run_cli"]("project/scripts/agent_ingest.py", [str(gold_out), "--no-archive", "--allow-partial"]).returncode == 0

    pack2 = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T405_R1", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack2.returncode == 0, pack2.stderr + pack2.stdout
    pack2_data = json.loads(pack2.stdout)
    batch2_id = pack2_data["batches"][0]["batch_id"]
    map2 = json.loads((e2e_env["data_dir"] / "agent_tasks" / "article" / f"{batch2_id}.map.json").read_text(encoding="utf-8"))
    assert len(map2["index"]) == 2
    repaired_recs = [
        {
            "i": int(idx_s),
            "e": [["HPG", "TIC", "P", "+"]],
            "s": f"Hòa Phát đạt sản lượng tăng ổn định cho bản ghi phục hồi {aid_r}.",
            "k": [
                "Tiêu thụ nội địa duy trì phục hồi ổn định tại các khu vực trọng điểm.",
                f"Sản lượng thép cho bản ghi {aid_r} giữ vững mức tích cực.",
            ],
            "im": "Kết quả sản lượng phục hồi giúp HPG ổn định doanh thu quý.",
            "sn": "pos",
            "ts": "today",
            "c": [0, 1],
        }
        for idx_s, aid_r in map2["index"].items()
    ]
    (out_dir / f"{batch2_id}.output.json").write_text(json.dumps(repaired_recs, ensure_ascii=False), encoding="utf-8")
    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T405_R1", "--default-provider", "mock:m"]
    ).returncode == 0
    l1_out2 = e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch2_id}.output.json"
    gold_out2 = e2e_env["data_dir"] / "agent_outputs" / f"{batch2_id}.output.json"
    assert e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(l1_out2), "--no-archive"]).returncode == 0
    assert e2e_env["run_cli"]("project/scripts/agent_ingest.py", [str(gold_out2), "--no-archive"]).returncode == 0

    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    assert len(events) == 12


def test_e2e_t4_06_file_lock_and_sharepoint_atomic_publishing_resilience(e2e_env: dict[str, Any]) -> None:
    """Execute Excel file lock fallback + recovery alongside atomic Parquet Lakehouse publishing."""
    from src.agent.entities import load_registry
    from src.export.user_output import UserOutputWriter

    seed_gold_article(
        e2e_env,
        "t4_06_art",
        title="HPG công bố sản lượng tháng 11",
        paragraphs=["Hòa Phát đạt 480.000 tấn thép.", "Thị trường ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 480.000 tấn thép.",
        key_points=["Thị phần nội địa tiếp tục ổn định."],
        implication="Doanh thu HPG giữ nhịp tăng trưởng đều đặn.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    reg = load_registry()
    writer = UserOutputWriter(e2e_env["article_store"], reg, output_root=e2e_env["output_dir"], enabled={"AnPT"})
    writer.write(date="2026-11-10")
    target = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    assert target.exists()

    with open(target, "r+b"):
        seed_gold_article(
            e2e_env,
            "t4_06_art_2",
            title="HPG mở rộng công suất thép HRC",
            paragraphs=["Hòa Phát tăng công suất dây chuyền sản xuất thép cuộn cán nóng.", "Đơn hàng xuất khẩu tăng."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
            summary="HPG mở rộng công suất thép HRC.",
            key_points=["Đơn hàng xuất khẩu tăng trưởng tích cực."],
            implication="Gia tăng sản lượng đóng góp vào doanh thu HPG.",
            published_at="2026-11-10T10:00:00+07:00",
        )
        writer.write(date="2026-11-10", force=True)
    assert len(writer.last_locked) == 1
    writer.write(date="2026-11-10", force=True)
    assert writer.last_locked == []

    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--verify", "--json"],
    ).returncode == 0
    assert list(lh_dir.rglob("*.partial")) == []
    lh_mod = load_lakehouse_client_module()
    assert lh_mod.NewsLakehouseClient(root=lh_dir, cache=False).status()["status"] == "ok"


def test_e2e_t4_07_full_system_falsification_and_zero_stub_audit(e2e_env: dict[str, Any]) -> None:
    """Execute integrated strict-db falsification audit (50/50), pipeline_radar (<5s), and harness_cli audit."""
    now_vn = datetime.now(timezone(timedelta(hours=7)))
    pub = (now_vn - timedelta(hours=1)).isoformat(timespec="seconds")
    seed_gold_article(
        e2e_env,
        "t4_07_art",
        title="HPG báo lãi tăng trưởng 30%",
        paragraphs=["Hòa Phát đạt lợi nhuận 3.500 tỷ đồng.", "Sản lượng thép tăng mạnh."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG lãi 3.500 tỷ đồng tăng trưởng 30%.",
        key_points=["Sản lượng tiêu thụ thép xây dựng cải thiện mạnh."],
        implication="KQKD tích cực hỗ trợ xu hướng giá cổ phiếu HPG.",
        published_at=pub,
        fetched_at=pub,
        created_at=pub,
    )

    audit = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(e2e_env["db_path"]), "--strict-db", "--days", "30", "--json"],
    )
    assert audit.returncode == 0, audit.stdout
    audit_doc = json.loads(audit.stdout)
    assert audit_doc["total_questions"] == 50
    assert audit_doc["passed_questions"] == 50

    t0 = time.monotonic()
    radar = e2e_env["run_cli"]("project/scripts/pipeline_radar.py", ["status", "--json"])
    elapsed = time.monotonic() - t0
    assert radar.returncode == 0
    assert elapsed < 5.0

    h_audit = e2e_env["run_cli"]("scripts/harness_cli.py", ["--json", "audit"])
    assert h_audit.returncode == 0
