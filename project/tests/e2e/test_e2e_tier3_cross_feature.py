"""Tier 3 E2E cross-feature pairwise integration tests (E2E-T3-01..14)."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from typing import Any

import openpyxl
import pytest

from tests.e2e.conftest import (
    REPO_ROOT,
    insert_cluster,
    load_lakehouse_client_module,
    seed_article_with_silver,
    seed_gold_article,
    seed_intraday_master_db,
    start_mock_http_server,
)


def test_e2e_t3_01_f1_plus_f5_monocle_data_dir_isolates_write_user_output(e2e_env: dict[str, Any]) -> None:
    """Verify F1 + F5: write_user_output.py writes strictly inside isolated tmp_path."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout
    assert str(REPO_ROOT / "users") not in where_res.stdout

    seed_gold_article(
        e2e_env,
        "t3_01_art",
        title="HPG công bố sản lượng thép tháng 11",
        paragraphs=["Hòa Phát đạt 510.000 tấn thép.", "Thị trường nội địa tăng trưởng tốt."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 510.000 tấn thép trong tháng 11.",
        key_points=["Sản lượng thép xây dựng giữ đà tăng trưởng."],
        implication="Củng cố triển vọng doanh thu HPG trong quý IV.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert (e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx").exists()
    assert not (REPO_ROOT / "users" / "output" / "AnPT" / "2026-11-10.xlsx").exists()


def test_e2e_t3_02_f2_plus_f3_prefix_openrouter_expand_and_ingest(e2e_env: dict[str, Any]) -> None:
    """Verify F2 + F3: prefix generation + OpenRouterRunner + article_expand + agent_ingest round-trip."""
    from src.agent.openrouter_runner import OpenRouterRunner

    core_md = e2e_env["tmp_path"] / "CORE_T3.md"
    pref_res = e2e_env["run_cli"]("project/scripts/build_article_prefix.py", ["--out", str(core_md)])
    assert pref_res.returncode == 0

    aid = "t3_02_art"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="HPG báo lãi sau thuế 3.200 tỷ đồng quý III",
        paragraphs=[
            "Hòa Phát ghi nhận doanh thu 35.000 tỷ đồng và lợi nhuận sau thuế 3.200 tỷ đồng.",
            "Sản lượng thép cuộn cán nóng tăng 22% so với cùng kỳ năm ngoái.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T302", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    batch_id = json.loads(pack_res.stdout)["batches"][0]["batch_id"]
    task_path = e2e_env["data_dir"] / "agent_tasks" / "article" / f"{batch_id}.task.json"
    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)

    def handler_factory() -> type[BaseHTTPRequestHandler]:
        class MockOR(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                recs = [
                    {
                        "i": 0,
                        "e": [["HPG", "TIC", "P", "+"]],
                        "s": "Hòa Phát đạt doanh thu 35.000 tỷ đồng và lợi nhuận sau thuế 3.200 tỷ đồng.",
                        "k": [
                            "Sản lượng thép HRC tăng trưởng 22% so với cùng kỳ.",
                            "Doanh thu thuần quý III đạt 35.000 tỷ đồng.",
                        ],
                        "im": "Động lực lợi nhuận vượt kỳ vọng hỗ trợ định giá cổ phiếu HPG.",
                        "sn": "pos",
                        "ts": "today",
                        "c": [0, 1],
                        "ek": "EARN",
                        "hz": "act",
                        "qf": [[-1, "NPAT", "3.200 tỷ", "+22%"]],
                    }
                ]
                body = json.dumps(
                    {
                        "model": "stealth/space-bunny-alpha",
                        "choices": [{"message": {"content": json.dumps(recs, ensure_ascii=False)}}],
                        "usage": {"total_tokens": 250},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return MockOR

    with start_mock_http_server(handler_factory) as base_url:
        runner = OpenRouterRunner(api_key="test-key", base_url=base_url)
        runner.core_text = core_md.read_text(encoding="utf-8")
        res = runner.run_batch(batch_id, task_path, out_dir, force=True)
    assert res.ok is True, res.error_message

    exp_res = e2e_env["run_cli"]("project/scripts/article_expand.py", ["--wave", "W_T302", "--json"])
    assert exp_res.returncode == 0, exp_res.stderr + exp_res.stdout

    l1_out = e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"
    gold_out = e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"
    assert e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(l1_out), "--no-archive"]).returncode == 0
    assert e2e_env["run_cli"]("project/scripts/agent_ingest.py", [str(gold_out), "--no-archive"]).returncode == 0

    conn = e2e_env["article_store"].connect()
    try:
        row = conn.execute(
            "SELECT dod_pass, output_json FROM agent_outputs WHERE article_id=? ORDER BY id DESC LIMIT 1",
            (aid,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["dod_pass"] == 1
    stored = json.loads(row["output_json"])
    assert stored["event_kind"] == "EARN"
    assert stored["catalyst_score"] >= 0.70


def test_e2e_t3_03_f3_plus_f5_expanded_4tuple_and_qf_surface_in_excel(e2e_env: dict[str, Any]) -> None:
    """Verify F3 + F5: 4-tuple polarity and qf expand into monocle.db and surface in Excel deliverable."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    aid = "t3_03_art"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="HPG báo lãi 3.200 tỷ đồng, HSG giảm biên gộp",
        paragraphs=[
            "Hòa Phát đạt lợi nhuận sau thuế 3.200 tỷ đồng nhờ sản lượng thép tăng 20%.",
            "Trong khi đó Hoa Sen gặp áp lực chi phí nguyên liệu đầu vào.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T303", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "e": [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "P", "-"]],
                    "s": "HPG báo lãi 3.200 tỷ đồng tăng 20%, còn HSG thu hẹp biên gộp.",
                    "k": [
                        "LNST của HPG đạt 3.200 tỷ đồng nhờ sản lượng tăng.",
                        "Hoa Sen đối mặt áp lực chi phí nguyên liệu đầu vào.",
                    ],
                    "im": "Phân hóa lợi nhuận ủng hộ xu hướng tăng của HPG so với HSG.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "EARN",
                    "hz": "act",
                    "qf": [[-1, "NPAT", "3.200 tỷ", "+20%"]],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T303", "--default-provider", "mock:m"]
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/l1_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/agent_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0

    w_res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert w_res.returncode == 0, w_res.stderr + w_res.stdout
    wb = openpyxl.load_workbook(e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx", read_only=True, data_only=True)
    try:
        full_text = "\n".join(
            " ".join(str(c or "") for c in r)
            for ws in wb.worksheets
            for r in ws.iter_rows(values_only=True)
        )
    finally:
        wb.close()
    assert "EARN" in full_text
    assert "3.200" in full_text or "NPAT" in full_text


def test_e2e_t3_04_f5_plus_f6_excel_and_brief_aligned_for_enabled_users(e2e_env: dict[str, Any]) -> None:
    """Verify F5 + F6: Excel deliverable and deterministic EOD brief share exact enabled users and article_ids."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    seed_gold_article(
        e2e_env,
        "t3_04_art",
        title="VCB nâng dự báo tăng trưởng tín dụng",
        paragraphs=["Vietcombank đặt mục tiêu tín dụng tăng 15%.", "Chất lượng nợ duy trì tốt."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="VCB nâng mục tiêu tăng trưởng tín dụng lên 15%.",
        key_points=["Dư nợ tập trung nhóm khách hàng doanh nghiệp xuất khẩu."],
        implication="Thu nhập lãi thuần VCB duy trì đà tăng trưởng ổn định.",
        time_sensitivity="urgent",
        published_at="2026-11-10T09:00:00+07:00",
    )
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
        xlsx_text = "\n".join(" ".join(str(c or "") for c in r) for r in wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    md = (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").read_text(encoding="utf-8")
    assert "t3_04_art" in xlsx_text
    assert "t3_04_art" in md


def test_e2e_t3_05_f7_plus_f3_periodic_xlsx_table_flows_through_pack_and_expand(e2e_env: dict[str, Any]) -> None:
    """Verify F7 + F3: periodic .xlsx table flows into TableDistiller -> article_pack -> article_expand."""
    from src.pipeline.periodic_reports import PeriodicReportSource

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Chỉ tiêu vĩ mô", "Tháng 10/2026", "YoY"])
    ws.append(["Lạm phát CPI (%)", "3.45", "+0.35%"])
    ws.append(["Xuất khẩu (tỷ USD)", "36.2", "+12.5%"])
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
            self.text = content.decode("utf-8", errors="replace")

    class MockHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            if "wp/v2/posts" in url:
                return MockResp(
                    json.dumps(
                        [
                            {
                                "id": 9,
                                "date": "2026-11-10T08:00:00",
                                "link": "https://www.nso.gov.vn/bao-cao-thang-10/",
                                "title": {"rendered": "Báo cáo KTXH tháng 10 năm 2026"},
                            }
                        ]
                    ).encode("utf-8"),
                    ctype="application/json",
                )
            if url.endswith(".xlsx"):
                return MockResp(xlsx_bytes, ctype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            return MockResp(b'<html><body><p>Bao cao KTXH thang 10.</p><a href="/a.xlsx">Phu luc</a></body></html>')

    silver_reports = e2e_env["data_dir"] / "silver_reports"
    src = PeriodicReportSource(
        MockHTTP(),
        e2e_env["article_store"],
        raw_dir=str(e2e_env["data_dir"] / "raw_reports"),
        silver_dir=silver_reports,
        respect_robots=False,
    )
    src.run()
    silver_doc = json.loads((silver_reports / "nso" / "monthly-2026-10-r1.json").read_text(encoding="utf-8"))
    table_lines = [ln for ln in silver_doc["cleaned_text"].splitlines() if "[BẢNG" in ln]
    assert table_lines and len(table_lines[0]) <= 1600

    aid = "t3_05_macro_art"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="Báo cáo KTXH tháng 10 năm 2026: CPI đạt 3.45%",
        paragraphs=[table_lines[0], "Xuất khẩu tháng 10 đạt 36.2 tỷ USD tăng 12.5% so với cùng kỳ."],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T305", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "e": [["lãi suất", "THM", "P", "0"]],
                    "s": "Số liệu tháng 10 ghi nhận CPI ở mức 3.45% và xuất khẩu đạt 36.2 tỷ USD.",
                    "k": [
                        "Xuất khẩu duy trì đà tăng 12.5% trong khi lạm phát được kiểm soát.",
                        "Chỉ số CPI tháng 10 ở mức 3.45% phù hợp mục tiêu ổn định vĩ mô.",
                    ],
                    "im": "Lạm phát ổn định tạo dư địa điều hành chính sách tiền tệ linh hoạt.",
                    "sn": "neu",
                    "ts": "today",
                    "c": [0, 1],
                    "ek": "MACRO_POL",
                    "hz": "act",
                    "qf": [[0, "MACRO_RATE", "3.45", "+0.35%"]],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    exp_res = e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T305", "--default-provider", "mock:m", "--json"]
    )
    assert exp_res.returncode == 0
    gold_rec = json.loads((e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json").read_text(encoding="utf-8"))[0]
    assert len(gold_rec["quant_facts"]) == 1


def test_e2e_t3_06_f7_plus_f4_new_domain_silver_passes_strict_audit(e2e_env: dict[str, Any]) -> None:
    """Verify F7 + F4: article ingested from newly enabled domain passes SilverBuilder and falsification_audit."""
    from src.core.config import list_domains
    from src.pipeline.silver_builder import SilverBuilder

    assert "hose" in set(list_domains(enabled_only=True))
    now_vn = datetime.now(timezone(timedelta(hours=7)))
    pub = (now_vn - timedelta(hours=2)).isoformat(timespec="seconds")
    html = (
        "<html><head><title>HOSE: HPG chốt quyền cổ tức 10%</title></head><body><article>"
        "<p>Sở Giao dịch Chứng khoán TP.HCM công bố ngày chốt quyền cổ tức tiền mặt 10% của HPG.</p>"
        "<p>Tổng giá trị chi trả cổ tức ước tính đạt hơn 6.000 tỷ đồng trong tháng 11.</p>"
        "</article></body></html>"
    )
    silver = SilverBuilder().build(
        {
            "url_title_hash": "t3_06_hose",
            "source_url": "https://www.hsx.vn/news/t3_06_hose",
            "content_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
            "fetch_ts": pub,
            "html_path": "data/raw_html/hsx.vn/20261110/t3_06_hose.html",
        },
        html.encode("utf-8"),
    )
    paras = [p for p in silver["cleaned_text"].splitlines() if len(p) >= 20][:2]
    seed_gold_article(
        e2e_env,
        "t3_06_hose",
        title="HOSE: HPG chốt quyền cổ tức 10%",
        paragraphs=paras,
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HOSE công bố ngày chốt quyền cổ tức tiền mặt 10% của HPG.",
        key_points=["Tổng giá trị cổ tức tiền mặt dự kiến hơn 6.000 tỷ đồng."],
        implication="Cổ tức tiền mặt củng cố sức hấp dẫn cổ phiếu HPG.",
        domain="hsx.vn",
        published_at=pub,
        fetched_at=pub,
        created_at=pub,
    )
    audit = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(e2e_env["db_path"]), "--strict-db", "--days", "14", "--json"],
    )
    assert audit.returncode == 0, audit.stdout
    assert json.loads(audit.stdout)["passed_questions"] == 50


def test_e2e_t3_07_f3_plus_f8_kg_resolved_entity_feeds_pit_features_without_lookahead(e2e_env: dict[str, Any]) -> None:
    """Verify F3 + F8: KG 1-hop resolution flows into build_pit_feature_rows with zero lookahead."""
    from src.analytics.pit_features import build_pit_feature_rows, verify_zero_lookahead

    aid = "t3_07_kg_pit"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="Ông Trần Đình Long công bố kế hoạch đầu tư thép xanh",
        paragraphs=[
            "Chủ tịch Trần Đình Long chia sẻ chiến lược sản xuất thép phát thải thấp trong 5 năm tới.",
            "Dự án mới giúp giảm tiêu hao năng lượng trên mỗi tấn sản phẩm.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T307", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "e": [["Trần Đình Long", "PER", "P", "+"]],
                    "s": "Ông Trần Đình Long công bố chiến lược thép xanh tiết kiệm năng lượng.",
                    "k": [
                        "Công nghệ mới giúp giảm chi phí năng lượng trên mỗi tấn thép.",
                        "Lộ trình giảm phát thải kéo dài trong vòng năm năm tới.",
                    ],
                    "im": "Nâng cao khả năng đáp ứng tiêu chuẩn xuất khẩu sang châu Âu cho doanh nghiệp thép.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0, 1],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py", ["--wave", "W_T307", "--default-provider", "mock:m"]
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/l1_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/agent_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"), "--no-archive"],
    ).returncode == 0

    now_cutoff = (datetime.now(timezone(timedelta(hours=7))) + timedelta(minutes=1)).isoformat(timespec="seconds")
    conn = e2e_env["article_store"].connect()
    try:
        rows_pre = build_pit_feature_rows(conn, cutoff="2026-11-10T23:59:59+07:00", days=30)
        assert not any(r["entity_id"] == "TICKER:HPG" for r in rows_pre)
        rows = build_pit_feature_rows(conn, cutoff=now_cutoff, days=60)
        assert any(r["entity_id"] == "TICKER:HPG" for r in rows)
        assert verify_zero_lookahead(conn, now_cutoff) is True
    finally:
        conn.close()


def test_e2e_t3_08_f8_plus_f5_signal_build_feeds_radar_sheet_skipping_holidays(e2e_env: dict[str, Any]) -> None:
    """Verify F8 + F5: signal_build across 2025-04-29..2025-05-05 aligns Radar chú ý with HOSE trading days."""
    from datetime import date
    from src.analytics.signals import build_all
    from src.export.radar_sheet import add_radar_sheet, radar_rows

    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    for aid, pub in (
        ("t3_08_sig_1", "2025-04-29T10:00:00+07:00"),
        ("t3_08_sig_2", "2025-05-05T09:00:00+07:00"),
    ):
        seed_gold_article(
            e2e_env,
            aid,
            title=f"HPG công bố sản lượng kỷ lục {aid}",
            paragraphs=["Hòa Phát đạt sản lượng thép kỷ lục trong kỳ.", "Đơn hàng xuất khẩu tăng mạnh."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
            summary="HPG đạt sản lượng kỷ lục.",
            key_points=["Đơn hàng xuất khẩu tăng mạnh."],
            implication="Củng cố doanh thu quý II của HPG.",
            published_at=pub,
            fetched_at=pub,
            created_at=pub,
        )
    conn = e2e_env["article_store"].connect()
    try:
        build_all(conn, today=date(2025, 5, 5), days=10, write=True)
        r_rows = radar_rows(conn, {"TICKER:HPG"}, "2025-04-29")
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    add_radar_sheet(wb, r_rows)
    text = "\n".join(" ".join(str(c or "") for c in r) for r in wb["Radar chú ý"].iter_rows(values_only=True))
    wb.close()
    assert "2025-05-02" not in text
    assert "2025-05-05" in text


def test_e2e_t3_09_f8_plus_f9_pit_features_and_lakehouse_client_agree_at_cutoff(e2e_env: dict[str, Any]) -> None:
    """Verify F8 + F9: build_pit_feature_rows and NewsLakehouseClient(cutoff=...) exclude identical post-cutoff records."""
    from src.analytics.pit_features import build_pit_feature_rows

    seed_gold_article(
        e2e_env,
        "t3_09_in",
        title="HPG ký hợp đồng xuất khẩu mới",
        paragraphs=["Hòa Phát ký hợp đồng xuất khẩu 100.000 tấn.", "Giao hàng trong quý IV."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG ký hợp đồng xuất khẩu 100.000 tấn.",
        key_points=["Bổ sung doanh thu xuất khẩu quý IV."],
        implication="Cải thiện công suất vận hành nhà máy của HPG.",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
        created_at="2026-11-10T09:15:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "t3_09_post",
        title="HPG cập nhật kế hoạch chiều",
        paragraphs=["Hòa Phát công bố kế hoạch bảo trì.", "Thời gian dự kiến cuối năm."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG công bố kế hoạch bảo trì định kỳ.",
        key_points=["Bảo trì dây chuyền theo kế hoạch."],
        implication="Không ảnh hưởng lớn tới sản lượng cả năm.",
        published_at="2026-11-10T09:30:00+07:00",
        fetched_at="2026-11-10T10:25:00+07:00",
        created_at="2026-11-10T10:30:00+07:00",
    )

    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0

    conn = e2e_env["article_store"].connect()
    try:
        pit_rows = build_pit_feature_rows(conn, cutoff="2026-11-10T10:00:00+07:00", days=30)
    finally:
        conn.close()

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cutoff="2026-11-10T10:00", cache=False)
    lh_rows = client.query_ticker("HPG", limit=20)
    assert pit_rows[0]["n_articles"] == len(lh_rows) == 1
    assert lh_rows[0]["article_id"] == "t3_09_in"


def test_e2e_t3_10_f9_plus_f4_lakehouse_status_consistent_with_strict_audit(e2e_env: dict[str, Any]) -> None:
    """Verify F9 + F4: NewsLakehouseClient.status() and falsification_audit.py --strict-db agree on DB state."""
    now_vn = datetime.now(timezone(timedelta(hours=7)))
    pub = (now_vn - timedelta(hours=1)).isoformat(timespec="seconds")
    seed_gold_article(
        e2e_env,
        "t3_10_art",
        title="VCB tăng trưởng lợi nhuận quý III",
        paragraphs=["Vietcombank đạt lợi nhuận trước thuế tăng 16%.", "Tỷ lệ nợ xấu dưới 1%."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="VCB đạt tăng trưởng lợi nhuận 16%.",
        key_points=["Tỷ lệ nợ xấu kiểm soát dưới 1%."],
        implication="Củng cố chất lượng tài sản và định giá VCB.",
        published_at=pub,
        fetched_at=pub,
        created_at=pub,
    )
    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0
    audit = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(e2e_env["db_path"]), "--strict-db", "--days", "14", "--json"],
    )
    assert audit.returncode == 0, audit.stdout
    lh_mod = load_lakehouse_client_module()
    st = lh_mod.NewsLakehouseClient(root=lh_dir, cache=False).status()
    assert st["total_unique_articles"] == 1
    assert st["status"] == "ok"


def test_e2e_t3_11_f3_plus_f10_expand_ingest_and_inherit_stream_over_http(e2e_env: dict[str, Any]) -> None:
    """Verify F3 + F10: agent_ingest and inherit.apply_inheritance both surface enriched events on /api/v1/events."""
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom
    from src.pipeline.inherit import apply_inheritance

    seed_article_with_silver(
        e2e_env,
        "t3_11_canon",
        title="HPG báo lãi tăng 30%",
        paragraphs=[
            "Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý đạt 3.100 tỷ đồng nhờ tối ưu hóa chi phí sản xuất.",
            "Sản lượng tiêu thụ thép xây dựng và thép cuộn cán nóng tăng trưởng 18% so với cùng kỳ năm ngoái.",
        ],
        domain="cafef.vn",
        published_at="2026-11-10T09:00:00+07:00",
    )
    seed_article_with_silver(
        e2e_env,
        "t3_11_copy",
        title="HPG báo lãi tăng 30%",
        paragraphs=[
            "Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý đạt 3.100 tỷ đồng nhờ tối ưu hóa chi phí sản xuất.",
            "Sản lượng tiêu thụ thép xây dựng và thép cuộn cán nóng tăng trưởng 18% so với cùng kỳ năm ngoái.",
        ],
        domain="vietstock.vn",
        published_at="2026-11-10T09:05:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_T311", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    batch_id = json.loads(pack_res.stdout)["batches"][0]["batch_id"]
    mapping = json.loads((e2e_env["data_dir"] / "agent_tasks" / "article" / f"{batch_id}.map.json").read_text(encoding="utf-8"))
    canon_idx = next(int(k) for k, v in mapping["index"].items() if v == "t3_11_canon")

    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{batch_id}.output.json").write_text(
        json.dumps(
            [
                {
                    "i": canon_idx,
                    "e": [["HPG", "TIC", "P", "+"]],
                    "s": "HPG ghi nhận lợi nhuận 3.100 tỷ đồng nhờ sản lượng thép tăng 18%.",
                    "k": [
                        "Sản lượng tiêu thụ thép xây dựng cải thiện mạnh.",
                        "Lợi nhuận đạt mức 3.100 tỷ đồng trong kỳ.",
                    ],
                    "im": "Kết quả kinh doanh tích cực hỗ trợ định giá cổ phiếu HPG.",
                    "sn": "pos",
                    "ts": "urg",
                    "c": [0, 1],
                    "ek": "EARN",
                    "hz": "act",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert e2e_env["run_cli"](
        "project/scripts/article_expand.py",
        ["--wave", "W_T311", "--default-provider", "mock:m", "--fail-threshold", "0.6"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/l1_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"), "--no-archive", "--allow-partial"],
    ).returncode == 0
    assert e2e_env["run_cli"](
        "project/scripts/agent_ingest.py",
        [str(e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"), "--no-archive", "--allow-partial"],
    ).returncode == 0

    insert_cluster(e2e_env["article_store"], "CL_T311", "t3_11_canon", ["t3_11_copy"])
    conn = e2e_env["article_store"].connect()
    try:
        apply_inheritance(conn)
    finally:
        conn.close()

    cfg = load_config()
    cr = ControlRoom(
        e2e_env["ops_store"],
        cfg,
        resolve_paths(data_dir=e2e_env["data_dir"]),
        Breakers(e2e_env["ops_store"], cfg),
        port=0,
    )
    assert cr.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events?since_seq=0") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        aids = [ev["article_id"] for ev in data["events"]]
        assert "t3_11_canon" in aids
        assert "t3_11_copy" in aids
    finally:
        cr.stop()


def test_e2e_t3_12_f10_plus_f11_stream_filters_and_dedups_catalyst_alerts(e2e_env: dict[str, Any]) -> None:
    """Verify F10 + F11: enriched delivery_events stream emits 1 alert for canonical EARN and suppresses PR_CSR & copy."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    for aid, ek, cat in (
        ("t3_12_canon", "EARN", 0.90),
        ("t3_12_copy", "EARN", 0.90),
        ("t3_12_pr", "PR_CSR", 0.05),
    ):
        seed_gold_article(
            e2e_env,
            aid,
            title=f"HPG {ek}",
            paragraphs=["Hòa Phát công bố thông tin quan trọng.", "Chi tiết được cập nhật đầy đủ."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
            summary=f"HPG sự kiện {ek}.",
            key_points=["Thông tin được ghi nhận trong kỳ."],
            implication="Đánh giá tác động theo phân loại sự kiện đối với HPG.",
            time_sensitivity="urgent",
            event_kind=ek,
            catalyst_score=cat,
        )
    insert_cluster(e2e_env["article_store"], "CL_T312", "t3_12_canon", ["t3_12_copy"])

    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
    )
    assert res["alerted"] == 1


def test_e2e_t3_13_f9_plus_f11_request_refresh_fulfilled_and_visible_via_delta(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify F9 + F11: request-refresh -> OpsDaemon/WaveSteps fulfills -> new FPT row visible via intraday delta."""
    from src.ops import dbos_flow
    from src.ops.config import load_config, resolve_paths
    from src.ops.daemon import OpsDaemon

    seed_gold_article(
        e2e_env,
        "t3_13_base",
        title="HPG sản lượng tháng 10",
        paragraphs=["Hòa Phát đạt 400.000 tấn thép.", "Ổn định thị phần."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 400.000 tấn thép.",
        key_points=["Ổn định thị phần nội địa."],
        implication="Doanh thu HPG giữ ổn định trong quý IV.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0

    lh_mod = load_lakehouse_client_module()
    req = lh_mod.request_priority_refresh("FPT", reason="analyst_request", ops_db=e2e_env["ops_db"])
    daemon = OpsDaemon(load_config(), resolve_paths(data_dir=e2e_env["data_dir"]), {})
    captured_specs = []
    monkeypatch.setattr(dbos_flow, "start_wave", lambda spec: captured_specs.append(spec))
    daemon.open_wave(
        "2026-11-11",
        "priority_request",
        "L1",
        "agy",
        "hash_t313",
        "FPT refresh",
        priority_req_ids=[int(req["request_id"])],
    )
    daemon.steps.finalize(captured_specs[0], "DONE", "completed", clean=True)

    master_db_path = e2e_env["data_dir"] / "research_db" / "news_research_master.db"
    seed_intraday_master_db(
        master_db_path,
        "t3_13_fpt_fresh",
        title="FPT ký hợp đồng AI tại Mỹ",
        entities=[("TICKER:FPT", "TICKER", "primary", "BOTH")],
        summary="FPT ký hợp đồng AI lớn tại thị trường Mỹ.",
        key_points=["Mở rộng doanh thu phần mềm quốc tế."],
        implication="Thúc đẩy tăng trưởng lợi nhuận công nghệ của FPT.",
        published_at="2026-11-11T09:30:00+07:00",
        fetched_at="2026-11-11T09:31:00+07:00",
        analysis_at="2026-11-11T09:35:00+07:00",
    )
    monkeypatch.setenv("NEWS_LAKEHOUSE_DISABLE_DELTA", "0")
    client = lh_mod.NewsLakehouseClient(root=lh_dir, master_db=master_db_path, cache=False)
    ids = {r["article_id"] for r in client.query_ticker("FPT", limit=10)}
    assert "t3_13_fpt_fresh" in ids
    conn = sqlite3.connect(e2e_env["ops_db"])
    try:
        status = conn.execute("SELECT status FROM ops_priority_requests WHERE id=?", (req["request_id"],)).fetchone()[0]
    finally:
        conn.close()
    assert status == "fulfilled"


def test_e2e_t3_14_f1_plus_f10_plus_f9_hermetic_control_room_and_lakehouse(e2e_env: dict[str, Any]) -> None:
    """Verify F1 + F10 + F9: ControlRoom and lakehouse_publish both operate strictly on MONOCLE_DATA_DIR."""
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

    seed_gold_article(
        e2e_env,
        "t3_14_art",
        title="VCB mở rộng ngân hàng số",
        paragraphs=["Vietcombank đầu tư mạnh hạ tầng số.", "Lượng giao dịch trực tuyến tăng."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="VCB đẩy mạnh chuyển đổi số ngân hàng.",
        key_points=["Giao dịch số tăng trưởng nhanh."],
        implication="Tiết giảm chi phí vận hành và tăng tỷ lệ CASA cho VCB.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    assert e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    ).returncode == 0

    cfg = load_config()
    cr = ControlRoom(
        e2e_env["ops_store"],
        cfg,
        resolve_paths(data_dir=e2e_env["data_dir"]),
        Breakers(e2e_env["ops_store"], cfg),
        port=0,
    )
    assert cr.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events?since_seq=0") as resp:
            ev_data = json.loads(resp.read().decode("utf-8"))
        assert [e["article_id"] for e in ev_data["events"]] == ["t3_14_art"]
    finally:
        cr.stop()

    lh_mod = load_lakehouse_client_module()
    assert lh_mod.NewsLakehouseClient(root=lh_dir, cache=False).status()["total_unique_articles"] == 1
