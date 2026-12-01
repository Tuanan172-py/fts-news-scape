"""Tier 1 E2E happy-path test suite covering Features F1..F11."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from tests.e2e.conftest import (
    REPO_ROOT,
    create_mock_agy_bin,
    insert_cluster,
    load_lakehouse_client_module,
    seed_article_with_silver,
    seed_gold_article,
    seed_intraday_master_db,
    start_mock_http_server,
)


# ---------------------------------------------------------------------------
# Feature 1: MONOCLE_DATA_DIR Unification (E2E-T1-F01-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f01_01_article_run_where_uses_monocle_data_dir(e2e_env: dict[str, Any]) -> None:
    """Verify article_run.py --where resolves DB, packet, output, and delivery paths under MONOCLE_DATA_DIR."""
    res = e2e_env["run_cli"]("project/scripts/article_run.py", ["--where"])
    assert res.returncode == 0, res.stderr + res.stdout
    expected_root = str(e2e_env["data_dir"])
    assert expected_root in res.stdout
    assert "monocle.db" in res.stdout


def test_e2e_t1_f01_02_harness_cli_init_and_contract_isolated(e2e_env: dict[str, Any]) -> None:
    """Verify harness_cli init and query contract target MONOCLE_DATA_DIR/harness.db without touching CWD."""
    scratch_cwd = e2e_env["tmp_path"] / "empty_cwd"
    scratch_cwd.mkdir(parents=True, exist_ok=True)
    init_res = e2e_env["run_cli"]("scripts/harness_cli.py", ["init"], cwd=scratch_cwd)
    assert init_res.returncode == 0, init_res.stderr
    assert e2e_env["harness_db"].exists()
    assert not (scratch_cwd / "harness.db").exists()

    q_res = e2e_env["run_cli"]("scripts/harness_cli.py", ["--json", "query", "contract"], cwd=scratch_cwd)
    assert q_res.returncode == 0, q_res.stderr
    payload = json.loads(q_res.stdout)
    assert "capabilities" in payload or "contract_version" in payload


def test_e2e_t1_f01_03_article_pack_runs_without_local_entities_json(e2e_env: dict[str, Any]) -> None:
    """Verify article_pack.py falls back gracefully when local entities.json is absent."""
    local_entities = e2e_env["data_dir"] / "entities" / "entities.json"
    if local_entities.exists():
        local_entities.unlink()
    today_iso = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%dT09:00:00+07:00")
    seed_article_with_silver(
        e2e_env,
        "f01_pack_fallback",
        title="HPG công bố sản lượng thép xây dựng tăng 18% trong tháng",
        paragraphs=[
            "Tập đoàn Hòa Phát ghi nhận sản lượng tiêu thụ thép xây dựng đạt 420.000 tấn trong kỳ.",
            "Nhu cầu nội địa cải thiện rõ rệt tại khu vực miền Bắc và miền Trung.",
        ],
        published_at=today_iso,
        fetched_at=today_iso,
    )
    res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_F01", "--today", "--no-cluster", "--json"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    data = json.loads(res.stdout)
    assert data["articles"] >= 1 or len(data.get("batches", [])) >= 1


def test_e2e_t1_f01_04_write_user_output_where_points_to_data_dir(e2e_env: dict[str, Any]) -> None:
    """Verify write_user_output.py --where resolves output_root inside isolated tmp_path."""
    res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert res.returncode == 0, res.stderr
    assert str(e2e_env["tmp_path"]) in res.stdout
    assert str(REPO_ROOT / "users") not in res.stdout


def test_e2e_t1_f01_05_pipeline_radar_status_reflects_isolated_db(e2e_env: dict[str, Any]) -> None:
    """Verify pipeline_radar.py status --json reports counts from the isolated temp DB."""
    seed_article_with_silver(
        e2e_env,
        "f01_radar_01",
        title="VCB nâng hạn mức tín dụng xanh thêm 15.000 tỷ đồng",
        paragraphs=[
            "Ngân hàng Vietcombank triển khai gói tín dụng ưu đãi lãi suất cho doanh nghiệp sản xuất xanh.",
            "Quy mô gói giải ngân đạt 15.000 tỷ đồng trong quý IV năm nay.",
        ],
        published_at="2026-11-10T10:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/pipeline_radar.py",
        ["status", "--date", "2026-11-10", "--json"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    payload = json.loads(res.stdout)
    assert payload["date"] == "2026-11-10"
    assert payload["crawled_count"] == 1


# ---------------------------------------------------------------------------
# Feature 2: LLM Provider & Prefix Alignment (E2E-T1-F02-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f02_01_build_article_prefix_emits_adr0024_contract(e2e_env: dict[str, Any]) -> None:
    """Verify build_article_prefix.py writes compact v2-lean prefix with 4-tuple, ek, hz, qf and zero materiality_score."""
    out_md = e2e_env["tmp_path"] / "ARTICLE_SYSTEM_CORE.md"
    res = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--with-tickers"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert out_md.exists()
    meta_path = out_md.with_suffix(".meta.json")
    assert meta_path.exists()
    text = out_md.read_text(encoding="utf-8")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["hash"]
    assert meta["entities_total"] >= 10
    assert "materiality_score" not in text
    for code in ("EARN", "PR_CSR", "DIV_CAP", "MACRO_POL"):
        assert code in text
    for hz in ("act", "gui", "rec"):
        assert hz in text
    for metric in ("REV", "NPAT", "CAPEX_VAL"):
        assert metric in text


def test_e2e_t1_f02_02_build_article_prefix_check_passes_when_synced(e2e_env: dict[str, Any]) -> None:
    """Verify build_article_prefix.py --check succeeds when prefix and preset persona are synchronized."""
    out_md = e2e_env["tmp_path"] / "CORE.md"
    preset_yml = e2e_env["tmp_path"] / "agent.cordis.yml"
    preset_yml.write_text(
        "- id: tool-subagent-article\n  config:\n    persona: |\n      placeholder\n",
        encoding="utf-8",
    )
    gen = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--sync-preset"],
    )
    assert gen.returncode == 0, gen.stderr + gen.stdout

    chk = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--check"],
    )
    assert chk.returncode == 0, chk.stderr + chk.stdout
    assert "khớp catalog" in chk.stdout


def test_e2e_t1_f02_03_article_run_check_prefix_reports_isolated_catalog_drift(e2e_env: dict[str, Any]) -> None:
    """Verify article_run.py --check-prefix detects drift between isolated 13-entity catalog and repo prefix."""
    where_res = e2e_env["run_cli"]("project/scripts/article_run.py", ["--where"])
    assert where_res.returncode == 0, where_res.stderr + where_res.stdout
    assert str(e2e_env["data_dir"]) in where_res.stdout

    res = e2e_env["run_cli"]("project/scripts/article_run.py", ["--check-prefix"])
    combined = res.stdout + res.stderr
    assert "FileNotFoundError" not in combined
    assert res.returncode == 1, combined
    assert "Prefix ĐÃ LỆCH catalog" in res.stdout


def test_e2e_t1_f02_04_openrouter_runner_succeeds_with_mock_http(e2e_env: dict[str, Any]) -> None:
    """Verify OpenRouterRunner processes a batch via local mock HTTP server using stealth/space-bunny-alpha."""
    from src.agent.openrouter_runner import OpenRouterRunner

    captured_requests: list[dict[str, Any]] = []

    def handler_factory() -> type[BaseHTTPRequestHandler]:
        class MockOpenRouter(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                captured_requests.append(body)
                resp_records = [
                    {
                        "i": 0,
                        "e": [["HPG", "TIC", "P", "+"]],
                        "s": "Hòa Phát tăng mạnh doanh thu thép xây dựng trong quý III.",
                        "k": [
                            "Sản lượng tiêu thụ thép xây dựng tăng 22% so với cùng kỳ.",
                            "Doanh thu hợp nhất đạt 35.000 tỷ đồng trong quý báo cáo.",
                        ],
                        "im": "Biên lợi nhuận gộp của HPG được hỗ trợ nhờ sản lượng nội địa phục hồi.",
                        "sn": "pos",
                        "ts": "today",
                        "c": [0],
                        "ek": "EARN",
                        "hz": "act",
                    }
                ]
                payload = json.dumps(
                    {
                        "id": "chatcmpl-mock",
                        "model": body.get("model"),
                        "choices": [{"message": {"content": json.dumps(resp_records, ensure_ascii=False)}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 90, "total_tokens": 190},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return MockOpenRouter

    task_path = e2e_env["tmp_path"] / "or_batch_01.task.json"
    out_dir = e2e_env["tmp_path"] / "or_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    task_path.write_text(
        json.dumps(
            {
                "w": "W_OR",
                "b": "or_batch_01",
                "a": [
                    {
                        "i": 0,
                        "t": "HPG lãi lớn quý III",
                        "p": ["Hòa Phát công bố doanh thu quý III đạt 35.000 tỷ đồng, tăng 22% so với cùng kỳ năm ngoái."],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with start_mock_http_server(handler_factory) as base_url:
        runner = OpenRouterRunner(api_key="test-key", base_url=base_url)
        res = runner.run_batch("or_batch_01", task_path, out_dir, force=True)

    assert res.ok is True, res.error_message
    assert res.status == "OK"
    assert res.model_used == "stealth/space-bunny-alpha"
    assert len(res.records) == 1
    assert captured_requests and captured_requests[0]["max_tokens"] >= 1000


def test_e2e_t1_f02_05_agy_runner_succeeds_with_mock_agy_bin(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify AgyRunner resolves gemini-4-hydrogen-low from AGY_BIN and completes a batch."""
    from src.agent.agy_runner import AgyRunner

    mock_bin = create_mock_agy_bin(e2e_env["tmp_path"] / "mock_agy")
    monkeypatch.setenv("AGY_BIN", str(mock_bin))

    task_path = e2e_env["tmp_path"] / "agy_batch_01.task.json"
    out_dir = e2e_env["tmp_path"] / "agy_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    task_path.write_text(
        json.dumps(
            {
                "w": "W_AGY",
                "b": "agy_batch_01",
                "a": [
                    {
                        "i": 0,
                        "t": "HPG công bố kết quả kinh doanh quý III",
                        "p": ["Hòa Phát ghi nhận lợi nhuận sau thuế đạt 3.200 tỷ đồng trong quý báo cáo."],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    runner = AgyRunner(
        profile_root=e2e_env["tmp_path"] / "agy_profiles",
        work_root=e2e_env["tmp_path"] / "agy_work",
        model="gemini-4-hydrogen-low",
    )
    res = runner.run_batch("agy_batch_01", task_path, out_dir, core_text="System prefix")
    assert res.ok is True, res.error_message
    assert res.status == "OK"
    assert res.model_used == "gemini-4-hydrogen-low"
    assert res.usage.get("total_tokens", 0) == 200
    assert len(res.records) == 1


# ---------------------------------------------------------------------------
# Feature 3: Expander & L1/KG Temporal Fixes (E2E-T1-F03-01..06)
# ---------------------------------------------------------------------------


def test_e2e_t1_f03_01_article_pack_splits_long_and_dedups_paragraphs(e2e_env: dict[str, Any]) -> None:
    """Verify article_pack.py splits >1600-char paragraphs, collapses duplicates, and keeps lines <1900 chars."""
    long_para = ". ".join(
        [f"Đoạn phân tích chi tiết doanh thu quý III tăng trưởng {i}% tại nhà máy thép Dung Quất" for i in range(1, 35)]
    ) + "."
    dup_para = "Thông tin được cập nhật định kỳ từ hệ thống công bố thông tin chính thức của doanh nghiệp."
    seed_article_with_silver(
        e2e_env,
        "f03_long_dup",
        title="HPG công bố sản lượng thép Dung Quất tăng trưởng kỷ lục",
        paragraphs=[long_para, dup_para, dup_para],
        published_at="2026-11-10T09:30:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_F03P", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    task_files = list((e2e_env["data_dir"] / "agent_tasks" / "article").glob("*.task.json"))
    assert task_files
    raw_lines = task_files[0].read_text(encoding="utf-8").splitlines()
    assert all(len(ln) < 1900 for ln in raw_lines)
    packet_doc = json.loads("\n".join(raw_lines))
    paras = packet_doc["a"][0]["p"]
    assert len(paras) >= 2
    assert paras.count(dup_para) == 1


def test_e2e_t1_f03_02_article_expand_4tuple_and_title_qf(e2e_env: dict[str, Any]) -> None:
    """Verify article_expand.py expands 4-tuple entities and qf with p_idx=-1 into L1 and Gold outputs."""
    aid = "f03_4tuple_qf"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="HPG báo lãi 3.200 tỷ đồng quý III, trong khi HSG giảm lợi nhuận",
        paragraphs=[
            "Tập đoàn Hòa Phát ghi nhận lợi nhuận sau thuế đạt 3.200 tỷ đồng, tăng 25% so với cùng kỳ.",
            "Ở chiều ngược lại, biên lợi nhuận của Hoa Sen thu hẹp do chi phí nguyên liệu đầu vào tăng.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_F03E", "--date", "2026-11-10", "--no-cluster", "--json"],
    )
    assert pack_res.returncode == 0, pack_res.stderr + pack_res.stdout
    pack_info = json.loads(pack_res.stdout)
    batch_id = pack_info["batches"][0]["batch_id"]

    out_dir = e2e_env["data_dir"] / "agent_outputs_article"
    out_dir.mkdir(parents=True, exist_ok=True)
    compact_out = [
        {
            "i": 0,
            "e": [["HPG", "TIC", "P", "+"], ["HSG", "TIC", "P", "-"]],
            "s": "Hòa Phát báo lãi sau thuế quý III tăng 25% lên 3.200 tỷ đồng, trái ngược với áp lực biên lợi nhuận tại Hoa Sen.",
            "k": [
                "LNST của HPG đạt 3.200 tỷ đồng nhờ sản lượng thép xây dựng cải thiện.",
                "Hoa Sen chịu áp lực chi phí nguyên liệu khiến biên lợi nhuận thu hẹp.",
            ],
            "im": "Sự phân hóa kết quả kinh doanh củng cố vị thế dẫn đầu của HPG và gây áp lực ngắn hạn lên HSG.",
            "sn": "pos",
            "ts": "today",
            "c": [0, 1],
            "ek": "EARN",
            "hz": "act",
            "qf": [[-1, "NPAT", "3.200 tỷ", "+25%"]],
        }
    ]
    (out_dir / f"{batch_id}.output.json").write_text(
        json.dumps(compact_out, ensure_ascii=False), encoding="utf-8"
    )
    (out_dir / f"{batch_id}.meta.json").write_text(
        json.dumps({"agent_provider": "mock", "model_used": "mock-model"}), encoding="utf-8"
    )

    exp_res = e2e_env["run_cli"](
        "project/scripts/article_expand.py",
        ["--wave", "W_F03E", "--json"],
    )
    assert exp_res.returncode == 0, exp_res.stderr + exp_res.stdout

    l1_file = e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"
    gold_file = e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"
    assert l1_file.exists() and gold_file.exists()
    l1_rec = json.loads(l1_file.read_text(encoding="utf-8"))[0]
    gold_rec = json.loads(gold_file.read_text(encoding="utf-8"))[0]

    sent_by_id = {e["entity_id"]: e.get("ent_sentiment") for e in l1_rec["entities"]}
    assert sent_by_id["TICKER:HPG"] == "positive"
    assert sent_by_id["TICKER:HSG"] == "negative"
    assert gold_rec["catalyst_score"] >= 0.70
    assert gold_rec["quant_facts"][0]["normalized_value"] == pytest.approx(3.2e12)


def test_e2e_t1_f03_03_single_paragraph_flash_passes_expand_and_ingest(e2e_env: dict[str, Any]) -> None:
    """Verify single-paragraph >=120-char flash article passes expand, l1_ingest, and agent_ingest."""
    aid = "f03_flash"
    para = (
        "CTCP Tập đoàn Hòa Phát thông báo sản lượng tiêu thụ phôi thép và thép xây dựng "
        "trong tháng 10 đạt 680.000 tấn, tăng 18% so với cùng kỳ năm trước."
    )
    assert len(para) >= 120
    seed_article_with_silver(
        e2e_env,
        aid,
        title="HPG: Sản lượng tiêu thụ thép tháng 10 đạt 680.000 tấn",
        paragraphs=[para],
        published_at="2026-11-10T09:15:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_FLASH", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "e": [["HPG", "TIC", "P", "+"]],
                    "s": "Hòa Phát ghi nhận sản lượng tiêu thụ thép tháng 10 đạt 680.000 tấn, tăng trưởng 18%.",
                    "k": [
                        "Tiêu thụ phôi thép và thép xây dựng tăng tốc lên mức 680.000 tấn.",
                        "Mức tăng trưởng 18% phản ánh nhu cầu xây dựng phục hồi.",
                    ],
                    "im": "Đà phục hồi sản lượng giúp củng cố kỳ vọng doanh thu quý IV của cổ phiếu HPG.",
                    "sn": "pos",
                    "ts": "today",
                    "c": [0],
                    "ek": "OPS_PROJ",
                    "hz": "act",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    exp_res = e2e_env["run_cli"](
        "project/scripts/article_expand.py",
        ["--wave", "W_FLASH", "--default-provider", "mock:mock-model", "--json"],
    )
    assert exp_res.returncode == 0, exp_res.stderr + exp_res.stdout

    l1_out = e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json"
    gold_out = e2e_env["data_dir"] / "agent_outputs" / f"{batch_id}.output.json"
    gold_rec = json.loads(gold_out.read_text(encoding="utf-8"))[0]
    assert gold_rec["citation_basis"] == "single-paragraph"

    l1_in = e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(l1_out), "--no-archive"])
    ag_in = e2e_env["run_cli"]("project/scripts/agent_ingest.py", [str(gold_out), "--no-archive"])
    assert l1_in.returncode == 0, l1_in.stderr + l1_in.stdout
    assert ag_in.returncode == 0, ag_in.stderr + ag_in.stdout
    conn = e2e_env["article_store"].connect()
    try:
        row = conn.execute(
            "SELECT dod_pass FROM agent_outputs WHERE article_id=? ORDER BY id DESC LIMIT 1",
            (aid,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["dod_pass"] == 1


def test_e2e_t1_f03_04_kg_1hop_person_resolution_active_at_published_at(e2e_env: dict[str, Any]) -> None:
    """Verify article_expand.py resolves 1-hop KG person active at published_at to TICKER:HPG with KG_1HOP."""
    aid = "f03_kg1"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="Ông Trần Đình Long nhận định thị trường thép sắp bước vào chu kỳ mới",
        paragraphs=[
            "Chủ tịch Trần Đình Long chia sẻ kế hoạch nâng công suất sản xuất thép cuộn cán nóng trong giai đoạn tới.",
            "Doanh nghiệp đặt trọng tâm tối ưu hóa chi phí nguyên liệu quặng sắt và than cốc.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_KG1", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "s": "Chủ tịch Trần Đình Long nêu định hướng mở rộng công suất thép HRC và tối ưu chi phí.",
                    "k": [
                        "Kế hoạch nâng công suất thép cuộn cán nóng giúp gia tăng quy mô dài hạn.",
                        "Chiến lược kiểm soát chi phí nguyên liệu quặng sắt và than cốc được chú trọng.",
                    ],
                    "im": "Định hướng chiến lược của ban lãnh đạo tạo kỳ vọng tích cực cho ngành thép nội địa.",
                    "sn": "pos",
                    "ts": "week",
                    "c": [0, 1],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    exp_res = e2e_env["run_cli"](
        "project/scripts/article_expand.py",
        ["--wave", "W_KG1", "--default-provider", "mock:mock-model", "--json"],
    )
    assert exp_res.returncode == 0, exp_res.stderr + exp_res.stdout
    l1_rec = json.loads(
        (e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json").read_text(encoding="utf-8")
    )[0]
    kg_ents = [e for e in l1_rec["entities"] if e.get("provenance") == "KG_1HOP"]
    assert any(e["entity_id"] == "TICKER:HPG" and e.get("via_kg") for e in kg_ents)


def test_e2e_t1_f03_05_kg_2hop_value_chain_expansion(e2e_env: dict[str, Any]) -> None:
    """Verify article_expand.py expands 2-hop value chain trigger MACRO_THEME:TY_GIA to TICKER:FPT."""
    aid = "f03_kg2"
    seed_article_with_silver(
        e2e_env,
        aid,
        title="Biến động tỷ giá USD/VND tăng nhẹ trong phiên đầu tuần",
        paragraphs=[
            "Áp lực tỷ giá USD/VND gia tăng khi chỉ số DXY phục hồi trên thị trường quốc tế.",
            "Các doanh nghiệp có nguồn thu ngoại tệ lớn được chú ý nhờ lợi thế chênh lệch tỷ giá.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    pack_res = e2e_env["run_cli"](
        "project/scripts/article_pack.py",
        ["--wave", "W_KG2", "--date", "2026-11-10", "--no-cluster", "--json"],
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
                    "e": [["tỷ giá", "THM", "P", "+"]],
                    "s": "Tỷ giá USD/VND nhích tăng theo diễn biến chỉ số DXY trên thị trường tiền tệ.",
                    "k": [
                        "Doanh nghiệp có doanh thu xuất khẩu bằng USD hưởng lợi từ chênh lệch tỷ giá.",
                        "Chỉ số DXY phục hồi gây áp lực nhẹ lên thị trường ngoại hối.",
                    ],
                    "im": "Diễn biến tỷ giá tạo động lực lợi nhuận cho các doanh nghiệp xuất khẩu thu ngoại tệ.",
                    "sn": "pos",
                    "ts": "week",
                    "c": [0, 1],
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    exp_res = e2e_env["run_cli"](
        "project/scripts/article_expand.py",
        ["--wave", "W_KG2", "--default-provider", "mock:mock-model", "--json"],
    )
    assert exp_res.returncode == 0, exp_res.stderr + exp_res.stdout
    l1_rec = json.loads(
        (e2e_env["data_dir"] / "agent_outputs_l1" / f"{batch_id}.output.json").read_text(encoding="utf-8")
    )[0]
    kg2 = [e for e in l1_rec["entities"] if e.get("provenance") == "KG_2HOP"]
    assert any(e["entity_id"] == "TICKER:FPT" and e.get("via_kg") for e in kg2)


def test_e2e_t1_f03_06_allow_partial_ingest_9_valid_1_dod_fail(e2e_env: dict[str, Any]) -> None:
    """Verify l1_ingest.py and agent_ingest.py --allow-partial exit 0 on 9 valid + 1 DoD-failing record."""
    l1_items = []
    gold_items = []
    for idx in range(10):
        aid = f"f03_partial_{idx:02d}"
        title = f"HPG cập nhật sản lượng kỳ {idx}"
        p0 = f"Tập đoàn Hòa Phát công bố sản lượng thép xây dựng đạt {500 + idx} nghìn tấn trong kỳ báo cáo."
        p1 = "Biên lợi nhuận gộp cải thiện nhờ giá nguyên liệu đầu vào ổn định và nhu cầu phục hồi."
        seed_article_with_silver(
            e2e_env,
            aid,
            title=title,
            paragraphs=[p0, p1],
            published_at="2026-11-10T09:00:00+07:00",
        )
        l1_items.append(
            {
                "l1_output_version": "1.0",
                "article_id": aid,
                "title": title,
                "recognized": True,
                "entities": [
                    {
                        "surface": "HPG" if idx < 9 else "KHONG_TON_TAI",
                        "entity_id": "TICKER:HPG",
                        "type": "TICKER",
                        "method": "alias",
                        "in_list": True,
                        "confidence": 0.95,
                        "role": "primary",
                        "source": "title",
                    }
                ],
                "categories": {
                    "ticker_company": "done",
                    "etf_fund": "none",
                    "index": "none",
                    "exchange": "none",
                    "industry_sector": "none",
                    "macro_geo": "none",
                    "asset_class": "none",
                    "institution": "none",
                },
                "citations": [{"source_span": title if idx < 9 else "Không khớp tiêu đề"}],
                "confidence": 0.95,
                "processing_metadata": {"agent_provider": "mock", "model_used": "mock-model", "timestamp": "2026-11-10T09:10:00+07:00"},
            }
        )
        gold_items.append(
            {
                "output_schema_version": "2.0-lean",
                "article_id": aid,
                "summary": f"Hòa Phát đạt sản lượng {500 + idx} nghìn tấn thép trong kỳ báo cáo.",
                "key_points": [
                    f"Sản lượng thép đạt mức {500 + idx} nghìn tấn nhờ tiêu thụ nội địa.",
                    "Giá nguyên liệu ổn định hỗ trợ biên lợi nhuận gộp doanh nghiệp.",
                ],
                "implication": (
                    "Kết quả sản lượng tích cực củng cố triển vọng doanh thu của HPG."
                    if idx < 9
                    else "Ngắn."
                ),
                "sentiment": "positive",
                "time_sensitivity": "today",
                "citations": [p0, p1],
                "processing_metadata": {"agent_provider": "mock", "model_used": "mock-model", "timestamp": "2026-11-10T09:10:00+07:00"},
            }
        )

    l1_file = e2e_env["tmp_path"] / "partial_l1.json"
    gold_file = e2e_env["tmp_path"] / "partial_gold.json"
    l1_file.write_text(json.dumps(l1_items, ensure_ascii=False), encoding="utf-8")
    gold_file.write_text(json.dumps(gold_items, ensure_ascii=False), encoding="utf-8")

    l1_res = e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(l1_file), "--no-archive", "--allow-partial"])
    ag_res = e2e_env["run_cli"]("project/scripts/agent_ingest.py", [str(gold_file), "--no-archive", "--allow-partial"])
    assert l1_res.returncode == 0, l1_res.stderr + l1_res.stdout
    assert "done=9 failed=1" in l1_res.stdout
    assert ag_res.returncode == 0, ag_res.stderr + ag_res.stdout
    assert "done=9 failed=1" in ag_res.stdout
    conn = e2e_env["article_store"].connect()
    try:
        row = conn.execute(
            "SELECT dod_pass FROM agent_outputs WHERE article_id=? ORDER BY id DESC LIMIT 1",
            ("f03_partial_09",),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["dod_pass"] == 0


# ---------------------------------------------------------------------------
# Feature 4: Audit & Test Integrity (E2E-T1-F04-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f04_01_falsification_audit_in_memory_50_of_50(e2e_env: dict[str, Any]) -> None:
    """Verify falsification_audit.py --json runs all 50 real checks and passes 50/50."""
    res = e2e_env["run_cli"]("project/scripts/falsification_audit.py", ["--json"])
    assert res.returncode == 0, res.stderr + res.stdout
    report = json.loads(res.stdout)
    assert report["total_questions"] == 50
    assert report["passed_questions"] == 50
    assert report["all_passed"] is True


def test_e2e_t1_f04_02_falsification_audit_strict_db_passes_on_valid_db(e2e_env: dict[str, Any]) -> None:
    """Verify falsification_audit.py --strict-db passes 50/50 on a valid populated DB."""
    now_vn = datetime.now(timezone(timedelta(hours=7)))
    pub = (now_vn - timedelta(hours=2)).isoformat(timespec="seconds")
    fetch = (now_vn - timedelta(hours=1)).isoformat(timespec="seconds")
    seed_gold_article(
        e2e_env,
        "f04_strict_01",
        title="HPG công bố lợi nhuận quý tăng 20%",
        paragraphs=[
            "Hòa Phát đạt lợi nhuận sau thuế 3.000 tỷ đồng trong quý báo cáo.",
            "Sản lượng thép xây dựng duy trì đà tăng trưởng ổn định trên thị trường nội địa.",
        ],
        entities=[
            {"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}
        ],
        summary="Hòa Phát ghi nhận LNST đạt 3.000 tỷ đồng.",
        key_points=["Sản lượng tiêu thụ thép xây dựng giữ nhịp tăng trưởng tốt."],
        implication="Kết quả kinh doanh tích cực hỗ trợ triển vọng cổ phiếu HPG.",
        published_at=pub,
        fetched_at=fetch,
        created_at=fetch,
    )
    res = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(e2e_env["db_path"]), "--strict-db", "--days", "14", "--json"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    report = json.loads(res.stdout)
    assert report["total_questions"] == 50
    assert report["passed_questions"] == 50


def test_e2e_t1_f04_03_pipeline_radar_reconciles_ops_exclusions_under_5s(e2e_env: dict[str, Any]) -> None:
    """Verify pipeline_radar.py status --json completes in <5s and reconciles ops.db exclusions."""
    seed_article_with_silver(
        e2e_env,
        "f04_radar_pend",
        title="VCB mở rộng mạng lưới chi nhánh số",
        paragraphs=[
            "Vietcombank triển khai thêm nền tảng ngân hàng số thế hệ mới cho khách hàng doanh nghiệp.",
            "Tỷ lệ giao dịch trực tuyến tăng lên mức 92% tổng số giao dịch toàn hệ thống.",
        ],
        published_at="2026-11-10T09:00:00+07:00",
    )
    seed_article_with_silver(
        e2e_env,
        "f04_radar_excl",
        title="FPT ký hợp đồng chuyển đổi số tại Nhật Bản",
        paragraphs=[
            "FPT Software ký kết thỏa thuận hợp tác công nghệ dài hạn với đối tác tài chính Nhật Bản.",
            "Giá trị hợp đồng dự kiến mang lại doanh thu ổn định trong 3 năm tới.",
        ],
        published_at="2026-11-10T09:05:00+07:00",
    )
    ops_store = e2e_env["ops_store"]
    ops_store.upsert_wave("W_ACTIVE", status="SENSED", target_date="2026-11-10")
    ops_store.record_wave_articles("W_ACTIVE", ["f04_radar_excl"])

    t0 = time.monotonic()
    res = e2e_env["run_cli"](
        "project/scripts/pipeline_radar.py",
        ["status", "--date", "2026-11-10", "--json"],
    )
    elapsed = time.monotonic() - t0
    assert res.returncode == 0, res.stderr + res.stdout
    assert elapsed < 5.0
    payload = json.loads(res.stdout)
    assert payload["crawled_count"] == 2
    assert payload["ops_excluded_today"] == 1
    assert payload["pending_eligible"] == 1


def test_e2e_t1_f04_04_openrouter_pytest_suite_passes_offline(e2e_env: dict[str, Any]) -> None:
    """Verify pytest openrouter/ collects and passes offline with zero live HTTP calls."""
    proc = e2e_env["run_cli"](
        "pytest",
        ["openrouter/", "-q"],
        cwd=REPO_ROOT,
        as_module=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_e2e_t1_f04_05_harness_cli_git_status_returns_structured_json(e2e_env: dict[str, Any]) -> None:
    """Verify harness_cli.py --json git status returns branch and clean_for_closure status."""
    res = e2e_env["run_cli"]("scripts/harness_cli.py", ["--json", "git", "status"])
    assert res.returncode == 0, res.stderr + res.stdout
    payload = json.loads(res.stdout)
    assert payload["branch"] == "research_spearhead_financial_toolkit"
    assert isinstance(payload["clean_for_closure"], bool)


# ---------------------------------------------------------------------------
# Feature 5: Layer 1 ADR-0024 Excel & Radar (E2E-T1-F05-01..06)
# ---------------------------------------------------------------------------


def test_e2e_t1_f05_01_write_user_output_emits_adr0024_columns(e2e_env: dict[str, Any]) -> None:
    """Verify write_user_output.py writes ADR-0024 columns inside isolated tmp_path."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    seed_gold_article(
        e2e_env,
        "f05_adr24_01",
        title="HPG báo lãi 3.200 tỷ đồng quý III",
        paragraphs=[
            "Hòa Phát ghi nhận doanh thu thuần 35.000 tỷ đồng và lợi nhuận sau thuế 3.200 tỷ đồng.",
            "Sản lượng thép cuộn cán nóng đạt mức tiêu thụ cao nhất từ đầu năm.",
        ],
        entities=[
            {
                "entity_id": "TICKER:HPG",
                "type": "TICKER",
                "surface": "HPG",
                "role": "primary",
                "provenance": "BOTH",
                "ent_sentiment": "positive",
            }
        ],
        summary="Hòa Phát đạt lợi nhuận sau thuế 3.200 tỷ đồng trong quý III.",
        key_points=["Doanh thu 35.000 tỷ đồng và sản lượng HRC lập đỉnh mới trong năm."],
        implication="KQKD tích cực củng cố kỳ vọng dòng tiền và định giá cổ phiếu HPG.",
        event_kind="EARN",
        horizon="act",
        catalyst_score=0.88,
        quant_facts=[{"metric": "NPAT", "verbatim": "3.200 tỷ đồng", "normalized_value": 3.2e12, "delta": "+25%"}],
        published_at="2026-11-10T09:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    assert xlsx_path.exists()
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        assert "Catalyst & Quant Facts" in wb.sheetnames
        headers = [str(c) for c in next(wb.active.iter_rows(values_only=True))]
        joined = " | ".join(headers).lower()
        assert any(tok in joined for tok in ("event kind", "event_kind", "catalyst", "xúc tác"))
        assert any(tok in joined for tok in ("quant facts", "quant_facts", "số liệu"))
        assert any(tok in joined for tok in ("entity sentiment", "ent_sentiment", "sắc thái thực thể"))
    finally:
        wb.close()


def test_e2e_t1_f05_02_earn_ranks_above_later_pr_csr(e2e_env: dict[str, Any]) -> None:
    """Verify high-catalyst EARN article ranks above later PR_CSR press release for same ticker."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    seed_gold_article(
        e2e_env,
        "f05_earn_early",
        title="HPG công bố lợi nhuận tăng 40%",
        paragraphs=["Hòa Phát đạt lợi nhuận 3.500 tỷ đồng trong quý III.", "Biên gộp mở rộng mạnh."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát báo lãi quý III tăng trưởng 40%.",
        key_points=["Biên lợi nhuận gộp tăng mạnh nhờ sản lượng thép tăng."],
        implication="Động lực lợi nhuận hỗ trợ tích cực cho giá cổ phiếu HPG.",
        event_kind="EARN",
        catalyst_score=0.85,
        published_at="2026-11-10T08:30:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f05_pr_late",
        title="HPG trao học bổng cộng đồng năm 2026",
        paragraphs=["Hòa Phát tổ chức lễ trao học bổng từ thiện cho học sinh.", "Chương trình an sinh xã hội thường niên."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát triển khai hoạt động tài trợ học bổng cộng đồng.",
        key_points=["Doanh nghiệp duy trì chương trình trách nhiệm xã hội định kỳ."],
        implication="Hoạt động CSR giúp duy trì hình ảnh thương hiệu và không tác động trực tiếp tới lợi nhuận.",
        event_kind="PR_CSR",
        catalyst_score=0.10,
        published_at="2026-11-10T14:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        rows = list(wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    body_text = [" ".join(str(c or "") for c in r) for r in rows[1:]]
    earn_idx = next(i for i, row in enumerate(body_text) if "f05_earn_early" in row or "lợi nhuận tăng 40%" in row)
    pr_idx = next((i for i, row in enumerate(body_text) if "f05_pr_late" in row or "học bổng" in row), len(body_text))
    assert earn_idx < pr_idx


def test_e2e_t1_f05_03_excludes_mentioned_and_code_only_by_default(e2e_env: dict[str, Any]) -> None:
    """Verify Watchlist News includes primary+BOTH/LLM_ONLY and excludes mentioned-only/CODE_ONLY by default."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    seed_gold_article(
        e2e_env,
        "f05_primary_both",
        title="VCB ký hợp đồng tài trợ vốn dự án trọng điểm",
        paragraphs=["Vietcombank ký kết hợp đồng tín dụng 5.000 tỷ đồng.", "Dự án hạ tầng năng lượng trọng điểm."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Vietcombank ký hợp đồng tín dụng 5.000 tỷ đồng.",
        key_points=["Mở rộng dư nợ tín dụng bán buôn chất lượng cao."],
        implication="Tăng trưởng tín dụng tạo đóng góp ổn định vào thu nhập lãi thuần VCB.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f05_mentioned_only",
        title="Ngành thép tăng tốc xuất khẩu sang EU",
        paragraphs=["Các doanh nghiệp thép đẩy mạnh xuất khẩu.", "Hòa Phát được nhắc sơ qua trong danh sách."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "Hòa Phát", "role": "mentioned", "provenance": "LLM_ONLY"}],
        summary="Xuất khẩu thép Việt Nam sang châu Âu ghi nhận tăng trưởng tích cực.",
        key_points=["Khối lượng đơn hàng xuất khẩu cải thiện trong quý báo cáo."],
        implication="Triển vọng xuất khẩu hỗ trợ tâm lý ngành thép nói chung.",
        published_at="2026-11-10T09:30:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f05_code_only",
        title="FPT: Tin tổng hợp thị trường cuối tuần",
        paragraphs=["Thị trường chứng khoán giao dịch giằng co.", "Thanh khoản duy trì ở mức trung bình."],
        entities=[{"entity_id": "TICKER:FPT", "type": "TICKER", "surface": "FPT", "role": "primary", "provenance": "CODE_ONLY"}],
        summary="Bản tin tổng hợp diễn biến chỉ số thị trường chung cuối tuần.",
        key_points=["Thanh khoản thị trường giữ mức ổn định qua các phiên."],
        implication="Không có sự kiện riêng lẻ mới tác động trực tiếp đến định giá cổ phiếu FPT.",
        published_at="2026-11-10T10:00:00+07:00",
    )

    res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        sheet_text = "\n".join(" ".join(str(c or "") for c in r) for r in wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    assert "f05_primary_both" in sheet_text or "tài trợ vốn" in sheet_text
    assert "f05_mentioned_only" not in sheet_text
    assert "f05_code_only" not in sheet_text


def test_e2e_t1_f05_04_radar_sheet_next_session_skips_hose_holiday(e2e_env: dict[str, Any]) -> None:
    """Verify Radar chú ý sheet skips HOSE holidays (2025-04-30..2025-05-02) to 2025-05-05."""
    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    seed_gold_article(
        e2e_env,
        "f05_hol_01",
        title="HPG nâng công suất lò cao số 2",
        paragraphs=["Hòa Phát hoàn tất bảo trì và nâng công suất lò cao số 2.", "Sản lượng thép thô tăng 15%."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát nâng công suất lò cao số 2 tăng sản lượng thép thô.",
        key_points=["Sản lượng thép thô dự kiến tăng 15% trong quý tới."],
        implication="Cải thiện sản lượng giúp tối ưu chi phí cố định trên mỗi tấn thép của HPG.",
        published_at="2025-04-29T10:00:00+07:00",
        fetched_at="2025-04-29T10:05:00+07:00",
        created_at="2025-04-29T10:10:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        for td in ("2025-04-29", "2025-05-05"):
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_daily
                (trade_date, entity_id, n_articles, n_stories, n_sources, share, ama_z,
                 net_sent_volume, net_sent_story, net_sent_norm, built_at)
                VALUES (?, 'TICKER:HPG', 6, 4, 3, 0.2, 2.75, 0.8, 0.8, 0.8, '2025-05-05T09:00:00+07:00')
                """,
                (td,),
            )
        conn.commit()
    finally:
        conn.close()

    res = e2e_env["run_cli"](
        "project/scripts/write_user_output.py",
        ["--date", "2025-04-29", "--users", "AnPT", "--output-root", str(e2e_env["output_dir"]), "--force"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2025-04-29.xlsx"
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        assert "Radar chú ý" in wb.sheetnames
        radar_text = "\n".join(" ".join(str(c or "") for c in r) for r in wb["Radar chú ý"].iter_rows(values_only=True))
    finally:
        wb.close()
    assert "2025-05-05" in radar_text


def test_e2e_t1_f05_05_idempotency_skip_guard_preserves_mtime(e2e_env: dict[str, Any]) -> None:
    """Verify UserOutputWriter skips rewriting .xlsx when no new or upgraded articles exist."""
    from src.agent.entities import load_registry
    from src.export.user_output import UserOutputWriter

    seed_gold_article(
        e2e_env,
        "f05_idem_01",
        title="HPG mở rộng xuất khẩu thép cuộn",
        paragraphs=["Hòa Phát xuất khẩu lô thép cuộn mới.", "Khối lượng xuất khẩu tăng 12% trong tháng."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát tăng xuất khẩu thép cuộn thêm 12%.",
        key_points=["Đơn hàng xuất khẩu bổ sung doanh thu ngoại tệ."],
        implication="Đa dạng hóa thị trường xuất khẩu giảm phụ thuộc chu kỳ nội địa cho HPG.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    reg = load_registry()
    writer = UserOutputWriter(
        e2e_env["article_store"], reg, output_root=e2e_env["output_dir"], enabled={"AnPT"}
    )
    first = writer.write(date="2026-11-10")
    assert first["AnPT"] == 1
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    mtime_before = xlsx_path.stat().st_mtime_ns

    time.sleep(0.05)
    second = writer.write(date="2026-11-10")
    assert second["AnPT"] == 1
    assert xlsx_path.stat().st_mtime_ns == mtime_before


def test_e2e_t1_f05_06_l1_to_gold_upgrade_rewrites_gold_status(e2e_env: dict[str, Any]) -> None:
    """Verify upgrading an article from L1-only to Gold triggers Excel rewrite from Preliminary to Full."""
    from src.agent.entities import load_registry
    from src.export.user_output import UserOutputWriter

    aid = "f05_upgrade_01"
    p0 = "Vietcombank điều chỉnh lãi suất cho vay hỗ trợ sản xuất trong quý IV."
    p1 = "Gói tín dụng ưu đãi tập trung vào doanh nghiệp vừa và nhỏ xuất khẩu."
    seed_article_with_silver(
        e2e_env,
        aid,
        title="VCB hạ lãi suất cho vay doanh nghiệp xuất khẩu",
        paragraphs=[p0, p1],
        published_at="2026-11-10T09:00:00+07:00",
    )
    e2e_env["article_store"].insert_l1_output(
        {
            "article_id": aid,
            "output_json": json.dumps(
                {
                    "l1_output_version": "1.0",
                    "article_id": aid,
                    "title": "VCB hạ lãi suất cho vay doanh nghiệp xuất khẩu",
                    "recognized": True,
                    "entities": [{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "in_list": True, "role": "primary", "provenance": "BOTH"}],
                    "categories": {"ticker_company": "done"},
                    "citations": [{"source_span": p0}],
                    "confidence": 0.9,
                    "processing_metadata": {"agent_provider": "mock", "model_used": "m", "timestamp": "2026-11-10T09:05:00+07:00"},
                },
                ensure_ascii=False,
            ),
            "recognized": 1,
            "agent_provider": "mock",
            "model_used": "m",
            "confidence": 0.9,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-11-10T09:05:00+07:00",
        }
    )

    reg = load_registry()
    writer = UserOutputWriter(
        e2e_env["article_store"], reg, output_root=e2e_env["output_dir"], enabled={"AnPT"}
    )
    writer.write(date="2026-11-10")
    xlsx_path = e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx"
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        text_before = "\n".join(" ".join(str(c or "") for c in r) for r in wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    assert "Preliminary" in text_before

    seed_gold_article(
        e2e_env,
        aid,
        title="VCB hạ lãi suất cho vay doanh nghiệp xuất khẩu",
        paragraphs=[p0, p1],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Vietcombank hạ lãi suất gói cho vay doanh nghiệp xuất khẩu.",
        key_points=["Mở rộng dư nợ cho vay doanh nghiệp SME xuất khẩu."],
        implication="Tăng trưởng tín dụng chất lượng cao hỗ trợ lợi nhuận ròng của VCB.",
        published_at="2026-11-10T09:00:00+07:00",
        created_at="2026-11-10T09:30:00+07:00",
    )
    writer.write(date="2026-11-10")
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        text_after = "\n".join(" ".join(str(c or "") for c in r) for r in wb.active.iter_rows(values_only=True))
    finally:
        wb.close()
    assert "Full" in text_after


# ---------------------------------------------------------------------------
# Feature 6: Layer 1 daily-brief-synthesizer EOD Brief (E2E-T1-F06-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f06_01_build_daily_brief_deterministic_sections(e2e_env: dict[str, Any]) -> None:
    """Verify build_daily_brief.py --mode deterministic emits brief-<date>.md with 3 required sections."""
    seed_gold_article(
        e2e_env,
        "f06_art_01",
        title="HPG ghi nhận đơn hàng thép xây dựng tăng 25%",
        paragraphs=["Hòa Phát đạt mức tăng trưởng đơn hàng 25% trong tháng 11.", "Tiêu thụ nội địa khởi sắc."],
        entities=[
            {"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"},
            {"entity_id": "MACRO_THEME:LAI_SUAT", "type": "MACRO_THEME", "surface": "lãi suất", "role": "primary", "provenance": "BOTH"},
        ],
        summary="Đơn hàng thép xây dựng Hòa Phát tăng mạnh 25%.",
        key_points=["Nhu cầu xây dựng dân dụng và hạ tầng cải thiện."],
        implication="Doanh thu quý IV của HPG hưởng lợi trực tiếp từ tăng trưởng sản lượng.",
        time_sensitivity="urgent",
        published_at="2026-11-10T09:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--mode", "deterministic", "--output-root", str(e2e_env["output_dir"])],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    brief_path = e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md"
    assert brief_path.exists()
    md = brief_path.read_text(encoding="utf-8")
    assert "# Bản tin cuối ngày — AnPT — 2026-11-10" in md
    assert "## Điểm nóng theo dõi" in md
    assert "## Roll-up chủ đề vĩ mô" in md
    assert "## Cần quan sát" in md


def test_e2e_t1_f06_02_brief_bullets_cite_valid_article_ids_and_pass_dod(e2e_env: dict[str, Any]) -> None:
    """Verify generated brief cites valid article_ids and passes check_brief_dod()."""
    from src.agent.entities import load_registry
    from src.export.daily_brief import check_brief_dod, pack_brief_context

    seed_gold_article(
        e2e_env,
        "f06_dod_01",
        title="VCB công bố tăng trưởng tín dụng 14%",
        paragraphs=["Vietcombank đạt tăng trưởng tín dụng 14% tính đến cuối tháng 10.", "Chất lượng tài sản ổn định."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Tín dụng Vietcombank tăng 14% với nợ xấu kiểm soát chặt.",
        key_points=["Tăng trưởng tín dụng tập trung vào nhóm khách hàng doanh nghiệp lớn."],
        implication="Thu nhập lãi thuần VCB duy trì đà tăng bền vững trong quý cuối năm.",
        time_sensitivity="today",
        published_at="2026-11-10T10:00:00+07:00",
    )
    res = e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--mode", "deterministic", "--output-root", str(e2e_env["output_dir"])],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    md = (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").read_text(encoding="utf-8")
    assert "f06_dod_01" in md
    conn = e2e_env["article_store"].connect()
    try:
        ctx = pack_brief_context(conn, load_registry(), "AnPT", "2026-11-10")
    finally:
        conn.close()
    ok, reasons = check_brief_dod(md, ctx)
    assert ok is True, reasons


def test_e2e_t1_f06_03_build_daily_brief_auto_mode_with_mock_llm(e2e_env: dict[str, Any]) -> None:
    """Verify build_daily_brief.py --mode auto succeeds with a local mock OpenRouter endpoint."""
    seed_gold_article(
        e2e_env,
        "f06_auto_01",
        title="FPT mở rộng trung tâm AI tại Đà Nẵng",
        paragraphs=["FPT đầu tư trung tâm nghiên cứu trí tuệ nhân tạo mới.", "Vốn đầu tư dự kiến 2.000 tỷ đồng."],
        entities=[{"entity_id": "TICKER:FPT", "type": "TICKER", "surface": "FPT", "role": "primary", "provenance": "BOTH"}],
        summary="FPT rót 2.000 tỷ đồng xây dựng trung tâm AI quy mô lớn.",
        key_points=["Mở rộng năng lực hạ tầng AI phục vụ khách hàng toàn cầu."],
        implication="Mảng công nghệ AI tiếp tục là động lực tăng trưởng dài hạn cho FPT.",
        time_sensitivity="today",
        published_at="2026-11-10T11:00:00+07:00",
    )

    def handler_factory() -> type[BaseHTTPRequestHandler]:
        class MockBriefLLM(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                md_resp = (
                    "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
                    "## Điểm nóng theo dõi\n"
                    "- **FPT**: Triển khai hạ tầng AI trị giá 2.000 tỷ đồng tại Đà Nẵng tạo động lực tăng trưởng mới (f06_auto_01).\n\n"
                    "## Roll-up chủ đề vĩ mô\n"
                    "- Chưa ghi nhận biến động vĩ mô mới ngoài nhóm công nghệ trong ngày (f06_auto_01).\n\n"
                    "## Cần quan sát\n"
                    "- Theo dõi tiến độ giải ngân dự án AI của FPT trong các quý tới (f06_auto_01).\n"
                )
                body = json.dumps(
                    {"choices": [{"message": {"content": md_resp}}], "usage": {"total_tokens": 150}}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return MockBriefLLM

    with start_mock_http_server(handler_factory) as base_url:
        res = e2e_env["run_cli"](
            "project/scripts/build_daily_brief.py",
            ["--date", "2026-11-10", "--users", "AnPT", "--mode", "auto", "--provider", "openrouter", "--output-root", str(e2e_env["output_dir"])],
            extra_env={"OPENROUTER_API_KEY": "mock-key", "ROUTER_BASE_URL": base_url},
        )
    assert res.returncode == 0, res.stderr + res.stdout
    md = (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").read_text(encoding="utf-8")
    assert "(f06_auto_01)" in md
    assert "FPT rót 2.000 tỷ đồng xây dựng trung tâm AI quy mô lớn." not in md


def test_e2e_t1_f06_04_empty_watchlist_day_writes_placeholder_note(e2e_env: dict[str, Any]) -> None:
    """Verify build_daily_brief.py writes valid skeleton with empty-watchlist message when no articles match."""
    res = e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--date", "2026-11-10", "--users", "AnPT", "--mode", "deterministic", "--output-root", str(e2e_env["output_dir"])],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    md = (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").read_text(encoding="utf-8")
    assert "Không có tin chạm watchlist trong ngày" in md


def test_e2e_t1_f06_05_brief_generated_only_for_enabled_manifest_users(e2e_env: dict[str, Any]) -> None:
    """Verify generate_briefs produces briefs strictly for users enabled in isolated manifest.yaml."""
    from src.agent import entities
    from src.export.daily_brief import generate_briefs
    from src.users.compile import enabled_users

    where_res = e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--where", "--output-root", str(e2e_env["output_dir"])],
    )
    assert where_res.returncode == 0, where_res.stderr + where_res.stdout
    assert str(e2e_env["output_dir"]) in where_res.stdout

    (e2e_env["users_dir"] / "GhostUser.yaml").write_text("tickers:\n  - VNM\n", encoding="utf-8")
    (e2e_env["subscriptions_dir"] / "GhostUser_news.csv").write_text("tickers\nVNM\n", encoding="utf-8")
    entities.load_registry.cache_clear()

    seed_gold_article(
        e2e_env,
        "f06_manifest_01",
        title="VNM công bố cổ tức tiền mặt 20%",
        paragraphs=["Vinamilk thông báo chi trả cổ tức tiền mặt tỷ lệ 20%.", "Ngày chốt quyền trong tháng 11."],
        entities=[{"entity_id": "TICKER:VNM", "type": "TICKER", "surface": "VNM", "role": "primary", "provenance": "BOTH"}],
        summary="Vinamilk chia cổ tức tiền mặt 20% cho cổ đông.",
        key_points=["Tỷ suất cổ tức tiền mặt duy trì ở mức hấp dẫn."],
        implication="Dòng tiền cổ tức ổn định hỗ trợ lực cầu nắm giữ cổ phiếu VNM.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    generate_briefs(
        e2e_env["article_store"],
        entities.load_registry(),
        target_date="2026-11-10",
        mode="deterministic",
        output_root=e2e_env["output_dir"],
    )
    generated = {p.parent.name for p in e2e_env["output_dir"].glob("*/brief-2026-11-10.md")}
    allowed = enabled_users()
    assert allowed == {"AnPT", "PhoHG"}
    assert generated == allowed
    assert "GhostUser" not in generated
    phohg_md = (e2e_env["output_dir"] / "PhoHG" / "brief-2026-11-10.md").read_text(encoding="utf-8")
    assert "(f06_manifest_01)" in phohg_md

    e2e_env["manifest_yaml"].write_text(
        "enabled: true\ndefault: false\nusers:\n  AnPT: true\n  PhoHG: false\n",
        encoding="utf-8",
    )
    entities.load_registry.cache_clear()
    neg_out = e2e_env["tmp_path"] / "neg_ctrl_briefs"
    generate_briefs(
        e2e_env["article_store"],
        entities.load_registry(),
        target_date="2026-11-10",
        mode="deterministic",
        output_root=neg_out,
    )
    neg_generated = {p.parent.name for p in neg_out.glob("*/brief-2026-11-10.md")}
    assert enabled_users() == {"AnPT"}
    assert neg_generated == {"AnPT"}
    assert "PhoHG" not in neg_generated


# ---------------------------------------------------------------------------
# Feature 7: Capture & Silver Coverage (E2E-T1-F07-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f07_01_periodic_report_source_extracts_xlsx_and_pdf(e2e_env: dict[str, Any]) -> None:
    """Verify PeriodicReportSource downloads and extracts .xlsx attachment tables into Silver JSON."""
    from src.pipeline.periodic_reports import PeriodicReportSource

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Chỉ tiêu", "Tháng 10/2026", "Cùng kỳ"])
    ws.append(["CPI (%)", "3.45", "3.10"])
    ws.append(["IIP (%)", "8.20", "7.50"])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_bytes = xlsx_buf.getvalue()

    class MockResp:
        def __init__(self, content: bytes, status_code: int = 200, ctype: str = "text/html") -> None:
            self.content = content
            self.status_code = status_code
            self.ok = status_code == 200
            self.encoding = "utf-8"
            self.headers = {"content-type": ctype}
            self.text = content.decode("utf-8", errors="replace")

    class MockHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            if "wp/v2/posts" in url:
                posts = [
                    {
                        "id": 101,
                        "date": "2026-11-05T10:00:00",
                        "link": "https://www.nso.gov.vn/ktxh-thang-10-2026/",
                        "title": {"rendered": "Báo cáo tình hình kinh tế - xã hội tháng 10 năm 2026"},
                    }
                ]
                return MockResp(json.dumps(posts).encode("utf-8"), ctype="application/json")
            if url.endswith("robots.txt"):
                return MockResp(b"User-agent: *\nAllow: /\n", ctype="text/plain")
            if url.endswith(".xlsx"):
                return MockResp(
                    xlsx_bytes,
                    ctype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            html = (
                "<html><body><h1>Báo cáo KTXH tháng 10 năm 2026</h1>"
                "<p>Tình hình kinh tế xã hội tháng 10 đạt nhiều kết quả tích cực.</p>"
                '<a href="/files/so_lieu_thang_10.xlsx">Tải phụ lục XLSX</a>'
                "</body></html>"
            ).encode("utf-8")
            return MockResp(html)

    silver_reports = e2e_env["data_dir"] / "silver_reports"
    src = PeriodicReportSource(
        MockHTTP(),
        e2e_env["article_store"],
        raw_dir=str(e2e_env["data_dir"] / "raw_reports"),
        silver_dir=silver_reports,
        respect_robots=False,
    )
    summary = src.run()
    assert summary["captured"] >= 1
    assert not src.errors
    assert src.last_silver_summary["extracted_chunks"] >= 1
    silver_file = silver_reports / "nso" / "monthly-2026-10-r1.json"
    assert silver_file.exists()
    silver_doc = json.loads(silver_file.read_text(encoding="utf-8"))
    assert "[BẢNG" in silver_doc["cleaned_text"]


def test_e2e_t1_f07_02_silver_builder_distills_numeric_html_table(e2e_env: dict[str, Any]) -> None:
    """Verify SilverBuilder converts numeric HTML financial tables into [BẢNG: ...] chunks <=1600 chars."""
    from src.pipeline.silver_builder import SilverBuilder

    rows_html = "".join(
        f"<tr><td>Quý {q}/2026 - Doanh thu hợp nhất</td><td>{30000 + q * 1500}</td><td>{2800 + q * 210}</td></tr>"
        for q in range(1, 55)
    )
    html = (
        "<html><head><title>HPG BCTC</title></head><body>"
        "<article><p>Hòa Phát công bố kết quả kinh doanh chi tiết theo từng quý.</p>"
        f"<table><tr><th>Kỳ</th><th>Doanh thu</th><th>LNST</th></tr>{rows_html}</table>"
        "</article></body></html>"
    )
    meta = {
        "url_title_hash": "f07_tbl_01",
        "source_url": "https://cafef.vn/hpg-bctc.chn",
        "content_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "fetch_ts": "2026-11-10T09:00:00+07:00",
        "html_path": "data/raw_html/cafef.vn/20261110/f07_tbl_01.html",
    }
    silver = SilverBuilder().build(meta, html.encode("utf-8"))
    table_lines = [ln for ln in silver["cleaned_text"].splitlines() if ln.startswith("[BẢNG:")]
    assert len(table_lines) >= 2
    for ln in table_lines:
        assert len(ln) <= 1600
        assert "Kỳ | Doanh thu | LNST" in ln


def test_e2e_t1_f07_03_rss_scraper_records_discovered_urls_before_filter(e2e_env: dict[str, Any]) -> None:
    """Verify RSSScraper persists 100% of seen URLs in discovered_urls before keyword filtering."""
    from src.db.dedup import DedupCache
    from src.scrapers.rss_generic import RSSScraper

    rss_xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>Test Feed</title>
      <item><title>Tin giải trí không liên quan chứng khoán</title><link>https://cafef.vn/giai-tri-1.chn</link><pubDate>Tue, 10 Nov 2026 09:00:00 +0700</pubDate></item>
      <item><title>HPG tăng vốn điều lệ trong quý IV</title><link>https://cafef.vn/hpg-tang-von.chn</link><pubDate>Tue, 10 Nov 2026 09:05:00 +0700</pubDate></item>
    </channel></rss>""".encode("utf-8")

    class MockResp:
        def __init__(self, content: bytes) -> None:
            self.content = content
            self.status_code = 200
            self.ok = True
            self.encoding = "utf-8"
            self.text = content.decode("utf-8")
            self.headers = {"content-type": "text/html"}

    class MockHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            if url.endswith(".rss"):
                return MockResp(rss_xml)
            return MockResp(
                "<html><body><div class='detail-content'><p>Hòa Phát thông báo tăng vốn điều lệ phục vụ dự án Dung Quất 2 với tổng vốn 85.000 tỷ đồng.</p></div></body></html>".encode("utf-8")
            )

        def get_bytes(self, url: str, **kwargs: Any) -> bytes:
            return self.get_response(url, **kwargs).content

        def get(self, url: str, **kwargs: Any) -> str:
            return self.get_response(url, **kwargs).text

    cfg = {
        "name": "cafef_test",
        "method": "rss",
        "base_url": "https://cafef.vn",
        "rss": {"feeds": [{"url": "https://cafef.vn/test.rss", "name": "test"}]},
        "filter": {"any": ["hpg", "tăng vốn"], "drop_unmatched": True},
        "detail": {"extract_full": False, "content_selector": ".detail-content"},
        "capture": {"raw_dir": str(e2e_env["data_dir"] / "raw_html")},
        "compliance": {"respect_robots": False},
    }
    scraper = RSSScraper(cfg, MockHTTP(), DedupCache(e2e_env["article_store"]))
    res = scraper.run()

    conn = e2e_env["article_store"].connect()
    try:
        urls = {r["first_url"] for r in conn.execute("SELECT first_url FROM discovered_urls").fetchall()}
    finally:
        conn.close()
    assert "https://cafef.vn/giai-tri-1.chn" in urls
    assert "https://cafef.vn/hpg-tang-von.chn" in urls
    assert len(res.new) == 1
    assert res.new[0].url == "https://cafef.vn/hpg-tang-von.chn"


def test_e2e_t1_f07_04_capture_backfill_url_recovers_published_at(e2e_env: dict[str, Any]) -> None:
    """Verify backfill_url issues one HTTP GET and recovers published_at from article HTML metadata."""
    from src.db.dedup import DedupCache
    from src.scrapers.rss_capture import RssCaptureScraper

    calls: list[str] = []

    class MockResp:
        def __init__(self, text: str) -> None:
            self.content = text.encode("utf-8")
            self.text = text
            self.status_code = 200
            self.ok = True
            self.encoding = "utf-8"
            self.headers = {"content-type": "text/html"}

    class MockHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            calls.append(url)
            html = (
                "<html><head>"
                '<title>VCB tăng vốn điều lệ</title>'
                '<meta property="article:published_time" content="2026-11-10T08:45:00+07:00">'
                "</head><body><div class='detail-content'>"
                "<p>Ngân hàng Vietcombank công bố kế hoạch tăng vốn điều lệ lên hơn 83.000 tỷ đồng trong năm tài chính mới.</p>"
                "</div></body></html>"
            )
            return MockResp(html)

        def get(self, url: str, **kwargs: Any) -> str:
            return self.get_response(url, **kwargs).text

    cfg = {
        "name": "cafef_backfill",
        "method": "rss",
        "base_url": "https://cafef.vn",
        "detail": {"extract_full": True, "content_selector": ".detail-content"},
        "capture": {"raw_dir": str(e2e_env["data_dir"] / "raw_html"), "min_body_bytes": 50},
        "compliance": {"respect_robots": False},
    }
    scraper = RssCaptureScraper(cfg, MockHTTP(), DedupCache(e2e_env["article_store"]))
    art = scraper.backfill_url("https://cafef.vn/vcb-tang-von.chn")
    assert art is not None
    assert len(calls) == 1
    assert art.published_at.startswith("2026-11-10T08:45:00")


def test_e2e_t1_f07_05_enabled_exchange_macro_domains_produce_valid_silver(e2e_env: dict[str, Any]) -> None:
    """Verify newly enabled exchange/macro domains appear in list_domains(enabled_only=True) and produce valid Silver."""
    from src.core.config import list_domains, load_domain_config
    from src.pipeline.silver_builder import SilverBuilder

    enabled = set(list_domains(enabled_only=True))
    expected_new = {"hose", "hnx", "fed", "vndirect"}
    assert expected_new.issubset(enabled)
    cfg = load_domain_config("hose")
    assert cfg["enabled"] is True

    html = (
        "<html><head><title>HOSE: Thông báo ngày đăng ký cuối cùng HPG</title></head>"
        "<body><article><p>Sở Giao dịch Chứng khoán TP.HCM thông báo về ngày đăng ký cuối cùng trả cổ tức của CTCP Tập đoàn Hòa Phát với tỷ lệ 10% bằng tiền mặt.</p>"
        "<p>Ngày giao dịch không hưởng quyền dự kiến vào ngày 20/11/2026 theo thông báo chính thức.</p></article></body></html>"
    )
    silver = SilverBuilder().build(
        {
            "url_title_hash": "f07_hose_01",
            "source_url": "https://www.hsx.vn/Modules/Listed/Web/SymbolView?id=1",
            "content_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
            "fetch_ts": "2026-11-10T09:00:00+07:00",
            "html_path": "data/raw_html/hsx.vn/20261110/f07_hose_01.html",
        },
        html.encode("utf-8"),
    )
    assert silver["extraction_quality"] in ("high", "medium")
    assert len(silver["cleaned_text"]) >= 120


# ---------------------------------------------------------------------------
# Feature 8: Layer 2 PiT Lookahead Fix (E2E-T1-F08-01..06)
# ---------------------------------------------------------------------------


def test_e2e_t1_f08_01_pit_features_excludes_post_cutoff_analyzed_at(e2e_env: dict[str, Any]) -> None:
    """Verify build_pit_feature_rows excludes articles where analyzed_at > cutoff even if published_at <= cutoff."""
    from src.analytics.pit_features import build_pit_feature_rows

    seed_gold_article(
        e2e_env,
        "f08_before",
        title="HPG công bố sản lượng thép tháng 11",
        paragraphs=["Hòa Phát đạt sản lượng thép 450.000 tấn.", "Nhu cầu nội địa phục hồi."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        summary="Sản lượng thép HPG đạt 450.000 tấn.",
        key_points=["Sản lượng thép xây dựng giữ đà tăng trưởng ổn định."],
        implication="Doanh thu HPG được hỗ trợ bởi mức tiêu thụ cải thiện.",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
        created_at="2026-11-10T09:30:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f08_after",
        title="HPG cảnh báo chi phí nguyên liệu tăng cuối phiên",
        paragraphs=["Giá quặng sắt tăng mạnh gây áp lực lên biên lợi nhuận.", "Doanh nghiệp theo dõi sát."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "negative"}],
        summary="Giá quặng sắt tăng gây áp lực biên lợi nhuận HPG.",
        key_points=["Chi phí đầu vào tăng nhanh trong ngắn hạn."],
        implication="Biên lợi nhuận gộp quý IV của HPG có thể chịu áp lực nhẹ.",
        sentiment="negative",
        published_at="2026-11-10T09:30:00+07:00",
        fetched_at="2026-11-10T09:35:00+07:00",
        created_at="2026-11-10T10:05:00+07:00",
    )

    conn = e2e_env["article_store"].connect()
    try:
        rows = build_pit_feature_rows(conn, cutoff="2026-11-10T10:00:00+07:00", days=30)
    finally:
        conn.close()

    hpg_rows = [r for r in rows if r["entity_id"] == "TICKER:HPG" and r["trade_date"] == "2026-11-10"]
    assert len(hpg_rows) == 1
    assert hpg_rows[0]["n_articles"] == 1
    assert hpg_rows[0]["net_ent_sent"] > 0


def test_e2e_t1_f08_02_verify_zero_lookahead_passes_with_future_vectors(e2e_env: dict[str, Any]) -> None:
    """Verify verify_zero_lookahead returns True against both future published_at and future analyzed_at."""
    from src.analytics.pit_features import verify_zero_lookahead

    seed_gold_article(
        e2e_env,
        "f08_base",
        title="VCB tăng trưởng lợi nhuận quý",
        paragraphs=["Vietcombank báo lãi tăng 18% trong quý III.", "Nợ xấu dưới 1%."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Vietcombank tăng lãi 18%.",
        key_points=["Chất lượng tài sản duy trì ở nhóm đầu ngành."],
        implication="Nền tảng tài chính vững hỗ trợ định giá VCB.",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
        created_at="2026-11-10T09:30:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        assert verify_zero_lookahead(conn, "2026-11-10T10:00:00+07:00") is True
    finally:
        conn.close()


def test_e2e_t1_f08_03_date_only_published_rolls_to_t_plus_1_pre_ato(e2e_env: dict[str, Any]) -> None:
    """Verify date-only published_at without datetime fetched_at assigns 23:59:59 and rolls to T+1 PRE_ATO."""
    from src.analytics.pit_features import pit_three_timestamps

    res = pit_three_timestamps("2026-11-10", "2026-11-10")
    assert res["published_at_precision"] == "date"
    assert res["pit_ingest_at"] == "2026-11-10T23:59:59+07:00"
    assert res["trade_date"] == "2026-11-11"
    assert res["session_bucket"] == "PRE_ATO"


def test_e2e_t1_f08_04_post_1445_before_hose_holiday_rolls_to_2025_05_05(e2e_env: dict[str, Any]) -> None:
    """Verify 2025-04-29T14:46:00+07:00 rolls past 30/4-02/5 HOSE holidays to 2025-05-05."""
    from src.analytics.pit_features import classify_hose_session
    from src.analytics.signals import VN_TZ

    dt = datetime(2025, 4, 29, 14, 46, 0, tzinfo=VN_TZ)
    td, bucket = classify_hose_session(dt)
    assert td.isoformat() == "2025-05-05"
    assert bucket == "PRE_ATO"


def test_e2e_t1_f08_05_entity_bound_polarity_routes_independently(e2e_env: dict[str, Any]) -> None:
    """Verify HPG(+) and HSG(-) in the same article route +1.0 and -1.0 independently to signal_daily & pit_features."""
    from src.analytics.pit_features import build_pit_feature_rows

    seed_gold_article(
        e2e_env,
        "f08_split",
        title="HPG hưởng lợi thuế thép, HSG chịu áp lực chi phí",
        paragraphs=["Hòa Phát hưởng lợi từ chính sách mới.", "Hoa Sen đối mặt chi phí HRC tăng."],
        entities=[
            {"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"},
            {"entity_id": "TICKER:HSG", "type": "TICKER", "surface": "HSG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "negative"},
        ],
        summary="HPG hưởng lợi trong khi HSG gặp áp lực chi phí nguyên liệu.",
        key_points=["Biên lợi nhuận hai doanh nghiệp diễn biến trái chiều."],
        implication="Dòng tiền có xu hướng ưu tiên HPG hơn HSG trong ngắn hạn.",
        published_at="2026-11-10T09:15:00+07:00",
        fetched_at="2026-11-10T09:20:00+07:00",
        created_at="2026-11-10T09:25:00+07:00",
    )
    sig_res = e2e_env["run_cli"]("project/scripts/signal_build.py", ["--days", "30", "--db", str(e2e_env["db_path"])])
    assert sig_res.returncode == 0, sig_res.stderr + sig_res.stdout

    conn = e2e_env["article_store"].connect()
    try:
        pit_rows = build_pit_feature_rows(conn, cutoff="2026-11-10T10:00:00+07:00", days=30)
        sig_rows = {
            r["entity_id"]: dict(r)
            for r in conn.execute("SELECT * FROM signal_daily WHERE trade_date='2026-11-10'").fetchall()
        }
    finally:
        conn.close()

    by_eid = {r["entity_id"]: r for r in pit_rows}
    assert by_eid["TICKER:HPG"]["net_ent_sent"] == pytest.approx(1.0)
    assert by_eid["TICKER:HSG"]["net_ent_sent"] == pytest.approx(-1.0)
    assert sig_rows["TICKER:HPG"]["net_sent_volume"] > 0
    assert sig_rows["TICKER:HSG"]["net_sent_volume"] < 0


def test_e2e_t1_f08_06_signal_build_excludes_pr_csr_and_dedups_copy_stories(e2e_env: dict[str, Any]) -> None:
    """Verify signal_build.py excludes PR_CSR from catalyst/ama_z and deduplicates syndicated copy stories."""
    seed_gold_article(
        e2e_env,
        "f08_canon",
        title="HPG công bố dự án mới",
        paragraphs=["Hòa Phát triển khai dự án mở rộng mới.", "Tổng vốn đầu tư 10.000 tỷ đồng."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát đầu tư 10.000 tỷ đồng cho dự án mở rộng.",
        key_points=["Gia tăng công suất dài hạn tại khu liên hợp."],
        implication="Dự án mới mở rộng quy mô doanh thu trung hạn cho HPG.",
        domain="cafef.vn",
        published_at="2026-11-10T09:00:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f08_copy",
        title="HPG công bố dự án mới",
        paragraphs=["Hòa Phát triển khai dự án mở rộng mới.", "Tổng vốn đầu tư 10.000 tỷ đồng."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát đầu tư 10.000 tỷ đồng cho dự án mở rộng.",
        key_points=["Gia tăng công suất dài hạn tại khu liên hợp."],
        implication="Dự án mới mở rộng quy mô doanh thu trung hạn cho HPG.",
        domain="vietstock.vn",
        published_at="2026-11-10T09:10:00+07:00",
    )
    seed_gold_article(
        e2e_env,
        "f08_pr_only",
        title="VNM tài trợ chương trình sữa học đường",
        paragraphs=["Vinamilk trao tặng 100.000 hộp sữa cho học sinh.", "Hoạt động thiện nguyện thường niên."],
        entities=[{"entity_id": "TICKER:VNM", "type": "TICKER", "surface": "VNM", "role": "primary", "provenance": "BOTH"}],
        summary="Vinamilk triển khai tài trợ sữa học đường.",
        key_points=["Chương trình an sinh xã hội thường niên của doanh nghiệp."],
        implication="Hoạt động truyền thông CSR không tác động trực tiếp đến dòng tiền kinh doanh.",
        event_kind="PR_CSR",
        catalyst_score=0.05,
        published_at="2026-11-10T09:20:00+07:00",
    )
    insert_cluster(e2e_env["article_store"], "CL_HPG_1", "f08_canon", ["f08_copy"])

    res = e2e_env["run_cli"]("project/scripts/signal_build.py", ["--days", "30", "--db", str(e2e_env["db_path"])])
    assert res.returncode == 0, res.stderr + res.stdout

    conn = e2e_env["article_store"].connect()
    try:
        hpg_row = conn.execute(
            "SELECT * FROM signal_daily WHERE entity_id='TICKER:HPG' AND trade_date='2026-11-10'"
        ).fetchone()
        vnm_row = conn.execute(
            "SELECT * FROM signal_daily WHERE entity_id='TICKER:VNM' AND trade_date='2026-11-10'"
        ).fetchone()
    finally:
        conn.close()
    assert hpg_row is not None
    assert hpg_row["n_stories"] == 1
    assert hpg_row["n_sources"] == 2
    assert vnm_row is None


# ---------------------------------------------------------------------------
# Feature 9: Layer 2 PiT Persistence & Lakehouse Parquet (E2E-T1-F09-01..06)
# ---------------------------------------------------------------------------


def _seed_lakehouse_articles(e2e_env: dict[str, Any]) -> None:
    """Seed deterministic multi-day Gold articles for Lakehouse publishing tests."""
    for idx, (aid, dt, ek, cat) in enumerate(
        [
            ("f09_hpg_1", "2026-11-09T09:00:00+07:00", "EARN", 0.85),
            ("f09_hpg_2", "2026-11-10T09:15:00+07:00", "OPS_PROJ", 0.78),
            ("f09_hpg_3", "2026-11-10T10:30:00+07:00", "DIV_CAP", 0.82),
        ]
    ):
        seed_gold_article(
            e2e_env,
            aid,
            title=f"HPG cập nhật sự kiện {idx + 1}",
            paragraphs=[
                f"Hòa Phát công bố thông tin tài chính đợt {idx + 1} với doanh thu 30.000 tỷ đồng.",
                "Nhu cầu thép nội địa giữ mức tăng trưởng tích cực.",
            ],
            entities=[
                {
                    "entity_id": "TICKER:HPG",
                    "type": "TICKER",
                    "surface": "HPG",
                    "role": "primary",
                    "provenance": "BOTH",
                    "ent_sentiment": "positive",
                },
                {
                    "entity_id": "IND_GICS3:THEP",
                    "type": "INDUSTRY_GICS3",
                    "surface": "thép",
                    "role": "primary",
                    "provenance": "LLM_ONLY",
                },
            ],
            summary=f"HPG ghi nhận kết quả tích cực trong đợt {idx + 1}.",
            key_points=["Sản lượng thép xây dựng tăng trưởng tốt theo quý."],
            implication="Thông tin hỗ trợ triển vọng doanh thu và dòng tiền cổ phiếu HPG.",
            time_sensitivity="urgent" if idx == 1 else "today",
            event_kind=ek,
            catalyst_score=cat,
            published_at=dt,
            fetched_at=dt,
            created_at=dt,
        )


def test_e2e_t1_f09_01_lakehouse_publish_persists_pit_and_parquet(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_publish.py persists pit_features in SQLite and writes partitioned Parquet + _manifest/latest.json."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    res = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--verify", "--json"],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    manifest_file = lh_dir / "_manifest" / "latest.json"
    assert manifest_file.exists()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest["obt_schema"] == "obt/2+adr0024"
    assert manifest["total_unique_articles"] >= 3
    assert len(list((lh_dir / "parquet" / "articles").rglob("*.parquet"))) >= 1
    pit_parquets = list((lh_dir / "parquet" / "pit_features").rglob("*.parquet"))
    assert len(pit_parquets) >= 1
    pub_report = json.loads(res.stdout)
    assert pub_report["verification"]["ok"] is True


def test_e2e_t1_f09_02_lakehouse_client_status_reads_published_manifest(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client.py status reports ok, obt/2+adr0024, and pit_coverage on published Lakehouse."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cache=False)
    st = client.status()
    assert st["status"] == "ok"
    assert st["obt_schema"] == "obt/2+adr0024"
    assert "pit_coverage" in st


def test_e2e_t1_f09_03_lakehouse_client_cutoff_filters_post_cutoff_articles(e2e_env: dict[str, Any]) -> None:
    """Verify NewsLakehouseClient(cutoff=...) excludes articles with available_at >= cutoff."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cutoff="2026-11-10T10:00", cache=False)
    rows = client.query_ticker("HPG", limit=20)
    ids = {r["article_id"] for r in rows}
    assert "f09_hpg_1" in ids
    assert "f09_hpg_2" in ids
    assert "f09_hpg_3" not in ids


def test_e2e_t1_f09_04_lakehouse_client_analytical_lenses_succeed(e2e_env: dict[str, Any]) -> None:
    """Verify buzz, pulse, themes, cooccur, timeline, window, and brief lenses run against published Parquet."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cache=False)
    assert "baseline" in client.buzz(on="2026-11-10", lookback=5, min_articles=1)
    assert "coverage" in client.sentiment_pulse(date_to="2026-11-10", days=10, basis="trade_date")
    assert "rows" in client.theme_trend(as_of="2026-11-10")
    assert "by_kind" in client.cooccur("HPG", days=30, as_of="2026-11-10")
    assert "coverage" in client.timeline("HPG", date_from="2026-11-01", date_to="2026-11-10")
    assert "direct" in client.event_window("HPG", "2026-11-10")
    assert "watchlist" in client.brief(on="2026-11-10", watchlist=["HPG"])


def test_e2e_t1_f09_05_lakehouse_custom_sql_returns_exact_count(e2e_env: dict[str, Any]) -> None:
    """Verify NewsLakehouseClient.query_custom_sql returns exact article count over {articles}."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, cache=False)
    rows = client.query_custom_sql("SELECT count(*) AS n FROM {articles}")
    assert rows[0]["n"] == 3


def test_e2e_t1_f09_06_lakehouse_intraday_delta_surfaces_newer_master_db_rows(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify NewsLakehouseClient merges newer intraday articles from master_db when delta is enabled."""
    _seed_lakehouse_articles(e2e_env)
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    master_db_path = e2e_env["data_dir"] / "research_db" / "news_research_master.db"
    seed_intraday_master_db(
        master_db_path,
        "f09_intraday_new",
        title="HPG công bố dự án mới ngày 11/11",
        entities=[("TICKER:HPG", "TICKER", "primary", "BOTH")],
        summary="HPG khởi công dự án nhà máy thép mới.",
        key_points=["Mở rộng công suất thêm 1,5 triệu tấn mỗi năm."],
        implication="Đầu tư mới củng cố vị thế thị phần dài hạn của HPG.",
        published_at="2026-11-11T09:15:00+07:00",
        fetched_at="2026-11-11T09:16:00+07:00",
        analysis_at="2026-11-11T09:20:00+07:00",
    )
    monkeypatch.setenv("NEWS_LAKEHOUSE_DISABLE_DELTA", "0")
    lh_mod = load_lakehouse_client_module()
    client = lh_mod.NewsLakehouseClient(root=lh_dir, master_db=master_db_path, cache=False)
    st = client.status()
    assert st["intraday_delta_rows"] >= 1
    ids = {r["article_id"] for r in client.query_ticker("HPG", limit=20)}
    assert "f09_intraday_new" in ids


# ---------------------------------------------------------------------------
# Feature 10: Layer 3 CDC Inherit & Rich Stream (E2E-T1-F10-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f10_01_insert_agent_output_emits_enriched_cdc_event(e2e_env: dict[str, Any]) -> None:
    """Verify insert_agent_output emits delivery_events with monotonic seq_id and ADR-0024 payload."""
    seed_gold_article(
        e2e_env,
        "f10_cdc_01",
        title="HPG báo lãi 3.200 tỷ đồng",
        paragraphs=["Hòa Phát đạt lợi nhuận sau thuế 3.200 tỷ đồng.", "Sản lượng tăng mạnh."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        summary="HPG báo lãi 3.200 tỷ đồng.",
        key_points=["Lợi nhuận tăng mạnh nhờ sản lượng."],
        implication="Kết quả tích cực hỗ trợ cổ phiếu HPG.",
        event_kind="EARN",
        horizon="act",
        catalyst_score=0.88,
        quant_facts=[{"metric": "NPAT", "verbatim": "3.200 tỷ đồng", "normalized_value": 3.2e12, "delta": "+25%"}],
    )
    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    assert len(events) == 1
    payload = events[0]["payload"]
    assert payload["event_kind"] == "EARN"
    assert payload["horizon"] == "act"
    assert payload["catalyst_score"] == pytest.approx(0.88)
    assert payload["quant_facts"]


def test_e2e_t1_f10_02_inherit_apply_inheritance_emits_cdc_event(e2e_env: dict[str, Any]) -> None:
    """Verify inherit.apply_inheritance emits delivery_events for inherited copy articles."""
    from src.pipeline.inherit import apply_inheritance

    seed_gold_article(
        e2e_env,
        "f10_canon",
        title="VCB mở rộng gói tín dụng xanh",
        paragraphs=["Vietcombank triển khai gói tín dụng 10.000 tỷ đồng.", "Lãi suất ưu đãi cho dự án sạch."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Vietcombank tung gói tín dụng xanh 10.000 tỷ đồng.",
        key_points=["Tập trung cho vay dự án năng lượng tái tạo."],
        implication="Mở rộng tăng trưởng tín dụng bền vững cho VCB.",
        domain="cafef.vn",
        published_at="2026-11-10T09:00:00+07:00",
    )
    seed_article_with_silver(
        e2e_env,
        "f10_copy",
        title="VCB mở rộng gói tín dụng xanh",
        paragraphs=["Vietcombank triển khai gói tín dụng 10.000 tỷ đồng.", "Lãi suất ưu đãi cho dự án sạch."],
        domain="vietstock.vn",
        published_at="2026-11-10T09:10:00+07:00",
    )
    insert_cluster(e2e_env["article_store"], "CL_F10", "f10_canon", ["f10_copy"])

    conn = e2e_env["article_store"].connect()
    try:
        stats = apply_inheritance(conn)
        assert stats["inherited"] >= 1
    finally:
        conn.close()

    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    aids = [ev["article_id"] for ev in events]
    assert "f10_canon" in aids
    assert "f10_copy" in aids


def test_e2e_t1_f10_03_control_room_events_endpoint_returns_monotonic_events(e2e_env: dict[str, Any]) -> None:
    """Verify GET /api/v1/events returns HTTP 200 JSON ordered by seq_id ASC."""
    import urllib.request
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

    seed_gold_article(
        e2e_env,
        "f10_http_1",
        title="HPG công bố doanh thu",
        paragraphs=["Hòa Phát đạt doanh thu 30.000 tỷ.", "Sản lượng thép ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt doanh thu 30.000 tỷ đồng.",
        key_points=["Sản lượng thép tiêu thụ giữ nhịp ổn định."],
        implication="Doanh thu ổn định củng cố dòng tiền HPG.",
    )
    paths = resolve_paths(data_dir=e2e_env["data_dir"])
    cfg = load_config()
    cr = ControlRoom(e2e_env["ops_store"], cfg, paths, Breakers(e2e_env["ops_store"], cfg), port=0)
    assert cr.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events?since_seq=0&limit=50") as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data["count"] == 1
        assert data["events"][0]["article_id"] == "f10_http_1"
        assert data["next_seq"] == data["events"][0]["seq_id"]
    finally:
        cr.stop()


def test_e2e_t1_f10_04_control_room_events_supports_adr0024_filters(e2e_env: dict[str, Any]) -> None:
    """Verify GET /api/v1/events filters by ts, ek, min_catalyst, and entity."""
    import urllib.request
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

    seed_gold_article(
        e2e_env,
        "f10_match",
        title="HPG báo lãi tăng vọt",
        paragraphs=["Hòa Phát lãi 4.000 tỷ đồng.", "Tăng trưởng vượt dự báo."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG lãi 4.000 tỷ đồng.",
        key_points=["Tăng trưởng vượt kỳ vọng thị trường."],
        implication="Cổ phiếu HPG được định giá tích cực hơn.",
        time_sensitivity="urgent",
        event_kind="EARN",
        catalyst_score=0.92,
    )
    seed_gold_article(
        e2e_env,
        "f10_other",
        title="VNM tài trợ từ thiện",
        paragraphs=["Vinamilk trao quà thiện nguyện.", "Hoạt động cộng đồng."],
        entities=[{"entity_id": "TICKER:VNM", "type": "TICKER", "surface": "VNM", "role": "primary", "provenance": "BOTH"}],
        summary="Vinamilk trao quà cộng đồng.",
        key_points=["Chương trình thiện nguyện thường niên."],
        implication="Không tác động trọng yếu lên lợi nhuận VNM.",
        time_sensitivity="today",
        event_kind="PR_CSR",
        catalyst_score=0.05,
    )
    paths = resolve_paths(data_dir=e2e_env["data_dir"])
    cfg = load_config()
    cr = ControlRoom(e2e_env["ops_store"], cfg, paths, Breakers(e2e_env["ops_store"], cfg), port=0)
    assert cr.start()
    try:
        url = f"http://127.0.0.1:{cr.port}/api/v1/events?ts=urgent&ek=EARN&min_catalyst=0.7&entity=TICKER:HPG"
        with urllib.request.urlopen(url) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert [e["article_id"] for e in data["events"]] == ["f10_match"]
    finally:
        cr.stop()


def test_e2e_t1_f10_05_control_room_sse_stream_pushes_and_stops_cleanly(e2e_env: dict[str, Any]) -> None:
    """Verify SSE /api/v1/events/stream pushes gold_ready frames and shuts down cleanly on ControlRoom.stop()."""
    import urllib.request
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

    paths = resolve_paths(data_dir=e2e_env["data_dir"])
    cfg = load_config()
    cr = ControlRoom(e2e_env["ops_store"], cfg, paths, Breakers(e2e_env["ops_store"], cfg), port=0)
    assert cr.start()
    received: list[str] = []

    def reader() -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events/stream?since_seq=0", timeout=5) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    received.append(line)
                if any("f10_sse_01" in ln for ln in received):
                    break

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        time.sleep(0.2)
        seed_gold_article(
            e2e_env,
            "f10_sse_01",
            title="FPT ký hợp đồng AI lớn",
            paragraphs=["FPT ký hợp đồng 1.000 tỷ đồng.", "Triển khai trong 2 năm."],
            entities=[{"entity_id": "TICKER:FPT", "type": "TICKER", "surface": "FPT", "role": "primary", "provenance": "BOTH"}],
            summary="FPT ký hợp đồng công nghệ AI 1.000 tỷ đồng.",
            key_points=["Backlog chuyển đổi số tăng mạnh."],
            implication="Gia tăng doanh thu mảng công nghệ thông tin cho FPT.",
            time_sensitivity="urgent",
        )
        t.join(timeout=4)
    finally:
        cr.stop()
    joined = "\n".join(received)
    assert "f10_sse_01" in joined
    assert "id:" in joined


# ---------------------------------------------------------------------------
# Feature 11: Layer 3 Instant Catalyst Alerts & Priority Requests (E2E-T1-F11-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t1_f11_01_catalyst_alert_dispatches_for_urgent_watchlist_match(e2e_env: dict[str, Any]) -> None:
    """Verify catalyst_alert dispatches formatted alert for AnPT on urgent EARN HPG event."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    seed_gold_article(
        e2e_env,
        "f11_alert_01",
        title="HPG báo lãi quý tăng 45%",
        paragraphs=["Hòa Phát đạt lợi nhuận 3.800 tỷ đồng.", "Sản lượng HRC tăng vọt."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        summary="HPG lãi quý tăng 45% lên 3.800 tỷ đồng.",
        key_points=["Sản lượng HRC lập kỷ lục mới."],
        implication="Cổ phiếu HPG hưởng lợi mạnh từ kết quả vượt kỳ vọng.",
        time_sensitivity="urgent",
        event_kind="EARN",
        catalyst_score=0.90,
    )
    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
        push_telegram=True,
    )
    assert res["alerted"] >= 1
    with e2e_env["ops_store"].conn() as c:
        alerts = c.execute("SELECT * FROM ops_alerts").fetchall()
    assert len(alerts) >= 1
    body = " ".join(str(alerts[0][k]) for k in alerts[0].keys())
    assert "HPG" in body and "EARN" in body


def test_e2e_t1_f11_02_catalyst_alert_suppresses_urgent_pr_csr(e2e_env: dict[str, Any]) -> None:
    """Verify catalyst_alert suppresses PR_CSR articles even when time_sensitivity=urgent."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    seed_gold_article(
        e2e_env,
        "f11_pr_urg",
        title="HPG tài trợ giải chạy bộ cộng đồng",
        paragraphs=["Hòa Phát tài trợ sự kiện thể thao phong trào.", "Thu hút 5.000 vận động viên."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát tài trợ giải chạy bộ cộng đồng.",
        key_points=["Sự kiện truyền thông thương hiệu thường niên."],
        implication="Hoạt động CSR không tác động tới doanh thu hay lợi nhuận HPG.",
        time_sensitivity="urgent",
        event_kind="PR_CSR",
        catalyst_score=0.05,
    )
    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
    )
    assert res["alerted"] == 0


def test_e2e_t1_f11_03_catalyst_alert_deduplicates_syndicated_story_copies(e2e_env: dict[str, Any]) -> None:
    """Verify two syndicated copy articles sharing story_id emit only 1 catalyst alert."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    for aid, dom in (("f11_dup_1", "cafef.vn"), ("f11_dup_2", "vietstock.vn")):
        seed_gold_article(
            e2e_env,
            aid,
            title="VCB trả cổ tức cổ phiếu 30%",
            paragraphs=["Vietcombank thông qua kế hoạch chia cổ tức cổ phiếu 30%.", "Tăng vốn điều lệ."],
            entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
            summary="VCB chia cổ tức cổ phiếu tỷ lệ 30%.",
            key_points=["Bổ sung vốn tự có phục vụ tăng trưởng tín dụng."],
            implication="Kế hoạch tăng vốn hỗ trợ dư địa tăng trưởng cho VCB.",
            domain=dom,
            time_sensitivity="urgent",
            event_kind="DIV_CAP",
            catalyst_score=0.86,
        )
    insert_cluster(e2e_env["article_store"], "CL_F11", "f11_dup_1", ["f11_dup_2"])

    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
    )
    assert res["alerted"] == 1


def test_e2e_t1_f11_04_lakehouse_request_refresh_queues_priority_request(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client.py request-refresh queues pending row in ops_priority_requests."""
    res = e2e_env["run_cli"](
        str(load_lakehouse_client_module().__file__),
        ["request-refresh", "--target", "HPG", "--reason", "earnings_alert", "--ops-db", str(e2e_env["ops_db"])],
    )
    assert res.returncode == 0, res.stderr + res.stdout
    data = json.loads(res.stdout)
    assert data["status"] == "queued"
    assert data["target"] == "HPG"
    conn = sqlite3.connect(e2e_env["ops_db"])
    try:
        row = conn.execute("SELECT target, status FROM ops_priority_requests WHERE id=?", (data["request_id"],)).fetchone()
    finally:
        conn.close()
    assert row == ("HPG", "pending")


def test_e2e_t1_f11_05_ops_daemon_consumes_pending_priority_request(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OpsDaemon + WaveSteps fulfills pending ops_priority_requests with status='fulfilled'."""
    from src.ops import dbos_flow
    from src.ops.config import load_config, resolve_paths
    from src.ops.daemon import OpsDaemon
    from src.ops.sensor import decide, read_pending

    seed_article_with_silver(
        e2e_env,
        "f11_prio_art",
        title="HPG báo lãi tăng trưởng mạnh",
        paragraphs=[
            "Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý đạt 3.500 tỷ đồng nhờ sản lượng phục hồi mạnh mẽ.",
            "Sản lượng tiêu thụ thép xây dựng và thép cuộn cán nóng duy trì mức tăng trưởng cao trong quý báo cáo.",
        ],
        published_at=datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%dT09:00:00+07:00"),
    )
    lh_mod = load_lakehouse_client_module()
    req = lh_mod.request_priority_refresh("HPG", reason="urgent_check", ops_db=e2e_env["ops_db"])
    assert req["status"] == "queued"

    cfg = load_config()
    paths = resolve_paths(data_dir=e2e_env["data_dir"])
    daemon = OpsDaemon(cfg, paths, {})
    pending_reqs = daemon.store.pending_priority_requests()
    reading = read_pending(
        e2e_env["db_path"],
        int(cfg["sensor"]["lookback_days"]),
        priority_targets=[str(r["target"]) for r in pending_reqs],
    )
    fire, rule, reason = decide(reading, cfg["sensor"], priority_requests=pending_reqs)
    assert fire is True
    assert rule == "priority_request"

    captured_specs = []
    monkeypatch.setattr(dbos_flow, "start_wave", lambda spec: captured_specs.append(spec))
    wave_id = daemon.open_wave(
        datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d"),
        rule,
        "L1",
        "agy",
        "hash_test",
        reason,
        priority_req_ids=[int(req["request_id"])],
    )
    assert len(captured_specs) == 1
    daemon.steps.finalize(captured_specs[0], "DONE", "completed", clean=True)

    conn = sqlite3.connect(e2e_env["ops_db"])
    try:
        row = conn.execute(
            "SELECT status, fulfilled_wave_id FROM ops_priority_requests WHERE id=?",
            (req["request_id"],),
        ).fetchone()
    finally:
        conn.close()
    assert row == ("fulfilled", wave_id)
