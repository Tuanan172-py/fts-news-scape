"""Tier 2 E2E boundary and negative test suite covering Features F1..F11."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from typing import Any

import openpyxl
import pytest

from tests.e2e.conftest import (
    PROJECT_ROOT,
    REPO_ROOT,
    create_mock_agy_bin,
    insert_cluster,
    load_lakehouse_client_module,
    seed_article_with_silver,
    seed_gold_article,
    start_mock_http_server,
)


# ---------------------------------------------------------------------------
# Feature 1 Boundaries: MONOCLE_DATA_DIR & Harness DB (E2E-T2-F01-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f01_01_resolve_db_path_blocks_onedrive_without_opt_in(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify resolve_db_path raises UnsafeDatabasePathError for OneDrive paths without opt-in."""
    from src.core.config import UnsafeDatabasePathError, resolve_db_path

    onedrive_db = e2e_env["tmp_path"] / "OneDrive - Test" / "monocle.db"
    monkeypatch.setenv("MONOCLE_DB_PATH", str(onedrive_db))
    monkeypatch.delenv("MONOCLE_ALLOW_SYNCED_DB", raising=False)
    with pytest.raises(UnsafeDatabasePathError):
        resolve_db_path({"database": {"path": str(onedrive_db)}})


def test_e2e_t2_f01_02_resolve_db_path_blocks_repo_tree_without_opt_in(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify resolve_db_path raises UnsafeDatabasePathError for repo-internal DB paths."""
    from src.core.config import UnsafeDatabasePathError, resolve_db_path

    repo_db = REPO_ROOT / "project" / "data" / "monocle.db"
    monkeypatch.delenv("MONOCLE_ALLOW_SYNCED_DB", raising=False)
    with pytest.raises(UnsafeDatabasePathError):
        resolve_db_path({"database": {"path": str(repo_db)}})


def test_e2e_t2_f01_03_harness_cli_missing_db_fails_without_creating_files(e2e_env: dict[str, Any]) -> None:
    """Verify harness_cli query matrix fails cleanly on missing DB without creating CWD artifacts."""
    scratch_cwd = e2e_env["tmp_path"] / "ro_cwd"
    scratch_cwd.mkdir(parents=True, exist_ok=True)
    missing_db = e2e_env["tmp_path"] / "nonexistent.db"

    res = e2e_env["run_cli"](
        "scripts/harness_cli.py",
        ["--db", str(missing_db), "query", "matrix"],
        cwd=scratch_cwd,
    )
    assert res.returncode != 0
    assert not missing_db.exists()
    assert not (scratch_cwd / "harness.db").exists()


def test_e2e_t2_f01_04_blank_monocle_data_dir_falls_back_to_project_data(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify whitespace MONOCLE_DATA_DIR falls back to PROJECT_ROOT/data instead of CWD."""
    from src.core.config import resolve_data_dir

    monkeypatch.setenv("MONOCLE_DATA_DIR", "   ")
    resolved = resolve_data_dir()
    assert resolved == PROJECT_ROOT / "data"


def test_e2e_t2_f01_05_article_run_where_rejects_unsafe_db_cleanly(e2e_env: dict[str, Any]) -> None:
    """Verify article_run.py --where rejects OneDrive DB path with non-zero exit and UnsafeDatabasePathError."""
    onedrive_db = e2e_env["tmp_path"] / "OneDrive - Blocked" / "monocle.db"
    res = e2e_env["run_cli"](
        "project/scripts/article_run.py",
        ["--where"],
        extra_env={"MONOCLE_DB_PATH": str(onedrive_db), "MONOCLE_DATA_DIR": ""},
    )
    assert res.returncode != 0
    assert "UnsafeDatabasePathError" in res.stderr or "MONOCLE_DB_PATH" in res.stderr


# ---------------------------------------------------------------------------
# Feature 2 Boundaries: Prefix Drift & Provider Failures (E2E-T2-F02-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f02_01_check_preset_detects_single_character_drift(e2e_env: dict[str, Any]) -> None:
    """Verify build_article_prefix.py --check-preset exits 1 when preset persona differs by 1 char."""
    out_md = e2e_env["tmp_path"] / "CORE.md"
    preset_yml = e2e_env["tmp_path"] / "agent.cordis.yml"
    preset_yml.write_text(
        "- id: tool-subagent-article\n  config:\n    persona: |\n      init\n",
        encoding="utf-8",
    )

    gen = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--sync-preset"],
    )
    assert gen.returncode == 0, gen.stderr + gen.stdout

    txt = preset_yml.read_text(encoding="utf-8")
    preset_yml.write_text(txt + "X", encoding="utf-8")

    chk = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--check-preset"],
    )
    assert chk.returncode == 1


def test_e2e_t2_f02_02_check_detects_entity_catalog_drift(e2e_env: dict[str, Any]) -> None:
    """Verify build_article_prefix.py --check exits 1 when catalog changes after prefix generation."""
    out_md = e2e_env["tmp_path"] / "CORE.md"
    preset_yml = e2e_env["tmp_path"] / "agent.cordis.yml"
    preset_yml.write_text(
        "- id: tool-subagent-article\n  config:\n    persona: |\n      init\n",
        encoding="utf-8",
    )

    gen = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--sync-preset", "--with-tickers"],
    )
    assert gen.returncode == 0, gen.stderr + gen.stdout

    ent_file = e2e_env["data_dir"] / "entities" / "entities.json"
    doc = json.loads(ent_file.read_text(encoding="utf-8"))
    doc["entities"].append(
        {
            "entity_id": "TICKER:MWG",
            "type": "TICKER",
            "code": "MWG",
            "canonical_name": "Thế Giới Di Động",
            "aliases": ["MWG"],
            "attributes": {},
            "sources": [],
        }
    )
    ent_file.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    chk = e2e_env["run_cli"](
        "project/scripts/build_article_prefix.py",
        ["--out", str(out_md), "--preset", str(preset_yml), "--check"],
    )
    assert chk.returncode == 1


def test_e2e_t2_f02_03_agy_invalid_model_trips_breaker_on_first_failure(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify retired/invalid model returns FATAL/MODEL_INVALID and trips circuit breaker on 1st failure."""
    from src.agent.agy_runner import AgyRunner
    from src.ops.breakers import Breakers, MODEL_INVALID, classify_batch
    from src.ops.config import load_config

    mock_bin = create_mock_agy_bin(
        e2e_env["tmp_path"] / "mock_agy_bad",
        models_stdout="gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n",
        exit_code=1,
        stderr_text="Error: invalid model selection 'gemini-3.8-flash-low'",
    )
    monkeypatch.setenv("AGY_BIN", str(mock_bin))

    task_path = e2e_env["tmp_path"] / "bad_model.task.json"
    out_dir = e2e_env["tmp_path"] / "bad_model_out"
    task_path.write_text(
        json.dumps({"w": "W_BAD", "b": "bad_01", "a": [{"i": 0, "t": "HPG", "p": ["Nội dung đủ dài để kiểm tra lỗi mô hình."]}]}),
        encoding="utf-8",
    )

    runner = AgyRunner(
        profile_root=e2e_env["tmp_path"] / "agy_prof_bad",
        work_root=e2e_env["tmp_path"] / "agy_work_bad",
        model="gemini-3.8-flash-low",
    )
    res = runner.run_batch("bad_01", task_path, out_dir, core_text="Prefix")
    assert res.ok is False
    assert res.status == "FATAL"
    err_cls = classify_batch(res.status, res.error_message)
    assert err_cls == MODEL_INVALID

    breakers = Breakers(e2e_env["ops_store"], load_config())
    transition = breakers.record("agy", err_cls)
    assert transition == "opened"
    allowed, state = breakers.allow("agy")
    assert allowed is False
    assert state.state == "OPEN"


def test_e2e_t2_f02_04_openrouter_429_then_truncated_fallback_fails_cleanly(e2e_env: dict[str, Any]) -> None:
    """Verify OpenRouterRunner handles primary 429 + truncated fallback without corrupt output or materiality_score."""
    from src.agent.openrouter_runner import OpenRouterRunner

    calls: list[str] = []

    def handler_factory() -> type[BaseHTTPRequestHandler]:
        class MockFailover(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                calls.append(body.get("model", ""))
                if body.get("model") == "stealth/space-bunny-alpha":
                    msg = json.dumps({"error": {"message": "429 rate limit"}}).encode("utf-8")
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(msg)))
                    self.end_headers()
                    self.wfile.write(msg)
                    return
                trunc = json.dumps(
                    {
                        "choices": [{"message": {"content": '[{"i":0,"e":[["HPG","TIC"]],"s":"Cắt cụt'}, "finish_reason": "length"}],
                        "usage": {"total_tokens": 50},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(trunc)))
                self.end_headers()
                self.wfile.write(trunc)

        return MockFailover

    task_path = e2e_env["tmp_path"] / "or_trunc.task.json"
    out_dir = e2e_env["tmp_path"] / "or_trunc_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    task_path.write_text(
        json.dumps({"w": "W_TR", "b": "or_trunc", "a": [{"i": 0, "t": "HPG", "p": ["Đoạn văn kiểm thử cắt cụt phản hồi JSON."]}]}),
        encoding="utf-8",
    )

    with start_mock_http_server(handler_factory) as base_url:
        runner = OpenRouterRunner(api_key="test-key", base_url=base_url, retry_backoff_seconds=0.01)
        res = runner.run_batch("or_trunc", task_path, out_dir, max_attempts=1, force=True)

    assert res.ok is False
    assert "openrouter/free" in calls
    assert not (out_dir / "or_trunc.output.json").exists()


def test_e2e_t2_f02_05_openrouter_missing_api_key_raises_value_error(
    e2e_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OpenRouterRunner raises ValueError immediately when API key and .env are absent."""
    from src.agent import openrouter_runner

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(openrouter_runner, "OPENROUTER_ENV", e2e_env["tmp_path"] / "missing.env")
    with pytest.raises(ValueError):
        openrouter_runner.OpenRouterRunner(api_key="")


# ---------------------------------------------------------------------------
# Feature 3 Boundaries: Contract Validation, DoD & KG Temporal (E2E-T2-F03-01..06)
# ---------------------------------------------------------------------------


def test_e2e_t2_f03_01_three_tuple_entity_rejected_with_shape_e(e2e_env: dict[str, Any]) -> None:
    """Verify 3-tuple entity element is rejected with shape:e error."""
    from src.agent.article_contract import validate_record

    paras = [
        "Tập đoàn Hòa Phát công bố kết quả kinh doanh quý III tăng trưởng mạnh mẽ.",
        "Sản lượng tiêu thụ thép xây dựng và HRC đạt mức cao nhất từ đầu năm.",
    ]
    rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P"]],
        "s": "Hòa Phát tăng trưởng mạnh kết quả kinh doanh quý III.",
        "k": [
            "Sản lượng thép xây dựng và HRC đạt đỉnh mới trong năm.",
            "Doanh thu tăng trưởng nhờ nhu cầu nội địa cải thiện.",
        ],
        "im": "Triển vọng doanh thu và lợi nhuận quý IV của HPG được đánh giá tích cực.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
    }
    norm, errs = validate_record(rec, paras, title="HPG báo lãi quý III")
    assert norm is None
    assert "shape:e" in errs


def test_e2e_t2_f03_02_qf_p_idx_minus_one_with_empty_title_stripped_safely(e2e_env: dict[str, Any]) -> None:
    """Verify qf with p_idx=-1 when title is empty strips ungrounded qf without failing record."""
    from src.agent.article_contract import resolve_qf_target, validate_record

    paras = [
        "Tập đoàn Hòa Phát ghi nhận sản lượng tiêu thụ thép cải thiện rõ rệt trong quý báo cáo.",
        "Biên lợi nhuận gộp phục hồi nhờ tối ưu hóa chi phí sản xuất và tồn kho nguyên liệu.",
    ]
    assert resolve_qf_target(-1, "", paras) is None
    counters: dict[str, int] = {}
    rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P", "+"]],
        "s": "Sản lượng tiêu thụ thép Hòa Phát phục hồi rõ rệt giúp cải thiện biên gộp.",
        "k": [
            "Tối ưu hóa tồn kho nguyên liệu giúp cải thiện biên lợi nhuận gộp.",
            "Sản lượng tiêu thụ thép cải thiện rõ rệt trong quý báo cáo.",
        ],
        "im": "Hiệu quả vận hành giúp củng cố nền tảng lợi nhuận cho cổ phiếu HPG.",
        "sn": "pos",
        "ts": "today",
        "c": [0, 1],
        "ek": "EARN",
        "hz": "act",
        "qf": [[-1, "NPAT", "3.200 tỷ", "+25%"]],
    }
    norm, errs = validate_record(rec, paras, counters=counters, title="")
    assert errs == []
    assert norm is not None
    assert counters.get("dropped_ungrounded_qf", 0) == 1
    assert not norm.get("qf")


def test_e2e_t2_f03_03_short_implication_and_verbatim_copy_keypoints_rejected(e2e_env: dict[str, Any]) -> None:
    """Verify implication <40 chars and near-copy key_points fail contract/DoD checks."""
    from src.agent.article_contract import validate_record
    from src.agent.dod import check_near_copy_shingles

    para = "Tập đoàn Hòa Phát ghi nhận doanh thu thuần hợp nhất quý III đạt mức 35.000 tỷ đồng tăng mạnh."
    rec = {
        "i": 0,
        "e": [["HPG", "TIC", "P", "+"]],
        "s": "Doanh thu quý III của Hòa Phát đạt 35.000 tỷ đồng.",
        "k": [para, "Sản lượng thép xây dựng tăng nhẹ."],
        "im": "Tin tích cực.",
        "sn": "pos",
        "ts": "today",
        "c": [0],
    }
    norm, errs = validate_record(rec, [para], title="HPG công bố doanh thu")
    assert norm is None
    assert "short:im" in errs
    shingle_errs = check_near_copy_shingles([para], [para])
    assert shingle_errs


def test_e2e_t2_f03_04_fabricated_4_digit_number_fails_number_grounding(e2e_env: dict[str, Any]) -> None:
    """Verify summary fabricating a 4-digit number absent from source text fails check_number_grounding."""
    from src.agent.dod import check_number_grounding

    wp = {
        "title": "HPG công bố sản lượng tháng 10",
        "cleaned_text": "Tập đoàn Hòa Phát đạt sản lượng thép xây dựng 420.000 tấn trong tháng 10.",
    }
    ag = {
        "summary": "Hòa Phát đạt lợi nhuận 9876 tỷ đồng với sản lượng 420.000 tấn.",
        "key_points": ["Sản lượng thép xây dựng duy trì mức ổn định."],
    }
    reasons = check_number_grounding(ag, wp)
    assert reasons and "ungrounded_number" in reasons[0]


def test_e2e_t2_f03_05_expired_kg_person_blocked_both_with_and_without_as_of(e2e_env: dict[str, Any]) -> None:
    """Verify KG relationship with past valid_to is blocked for both post-expiry as_of and as_of=None."""
    from src.agent.kg_resolver import FinancialKG, expand_kg_entities

    kg = FinancialKG(
        {
            "persons": [
                {
                    "id": "PER:EXPIRED_CEO",
                    "canonical_name": "Nguyễn Văn Cũ",
                    "aliases": ["Nguyễn Văn Cũ"],
                    "roles": [
                        {
                            "entity_id": "TICKER:HPG",
                            "role": "CEO",
                            "valid_from": "2018-01-01",
                            "valid_to": "2024-01-01",
                        }
                    ],
                }
            ]
        }
    )
    resolved = [{"entity_id": None, "surface": "Nguyễn Văn Cũ", "type": "PERSON", "in_list": False, "role": "primary"}]
    out_late = expand_kg_entities(resolved, title="Ông Nguyễn Văn Cũ phát biểu", as_of="2026-11-01", kg=kg)
    out_none = expand_kg_entities(resolved, title="Ông Nguyễn Văn Cũ phát biểu", as_of=None, kg=kg)
    assert not any(e.get("via_kg") for e in out_late)
    assert not any(e.get("via_kg") for e in out_none)


def test_e2e_t2_f03_06_l1_ingest_allow_partial_exits_1_on_malformed_json(e2e_env: dict[str, Any]) -> None:
    """Verify l1_ingest.py --allow-partial exits 1 when encountering a corrupt JSON file (file_errors > 0)."""
    bad_json = e2e_env["tmp_path"] / "corrupt_l1.json"
    bad_json.write_text("{corrupt json", encoding="utf-8")
    res = e2e_env["run_cli"]("project/scripts/l1_ingest.py", [str(bad_json), "--no-archive", "--allow-partial"])
    assert res.returncode == 1


# ---------------------------------------------------------------------------
# Feature 4 Boundaries: Falsification Audit & Radar Safety (E2E-T2-F04-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f04_01_falsification_audit_strict_db_missing_exits_1(e2e_env: dict[str, Any]) -> None:
    """Verify falsification_audit.py --strict-db on nonexistent DB exits 1 without falling back to :memory:."""
    missing = e2e_env["tmp_path"] / "does_not_exist.db"
    res = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(missing), "--strict-db", "--json"],
    )
    assert res.returncode == 1
    report = json.loads(res.stdout)
    assert report["all_passed"] is False


def test_e2e_t2_f04_02_falsification_audit_q50_fails_on_empty_entity_id(e2e_env: dict[str, Any]) -> None:
    """Verify falsification_audit.py fails Q50 when DB contains an in_list entity with empty entity_id."""
    now_iso = datetime.now(timezone(timedelta(hours=7))).isoformat(timespec="seconds")
    seed_gold_article(
        e2e_env,
        "f04_bad_eid",
        title="HPG báo cáo định kỳ",
        paragraphs=["Hòa Phát công bố báo cáo hoạt động sản xuất.", "Sản lượng duy trì ổn định."],
        entities=[{"entity_id": "", "type": "TICKER", "surface": "HPG", "in_list": True, "role": "primary", "provenance": "BOTH"}],
        summary="HPG công bố báo cáo hoạt động.",
        key_points=["Sản lượng duy trì ổn định trong kỳ."],
        implication="Không có thay đổi đột biến về triển vọng HPG.",
        published_at=now_iso,
        fetched_at=now_iso,
        created_at=now_iso,
    )
    res = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(e2e_env["db_path"]), "--strict-db", "--days", "14", "--json"],
    )
    assert res.returncode == 1
    report = json.loads(res.stdout)
    q50 = next(q for q in report["questions"] if q["id"] == "Q50")
    assert q50["passed"] is False


def test_e2e_t2_f04_03_falsification_audit_corrupt_0byte_db_exits_1(e2e_env: dict[str, Any]) -> None:
    """Verify falsification_audit.py --strict-db exits 1 on a corrupt DB file."""
    corrupt = e2e_env["tmp_path"] / "empty_corrupt.db"
    corrupt.write_bytes(b"not sqlite data")
    res = e2e_env["run_cli"](
        "project/scripts/falsification_audit.py",
        ["--db", str(corrupt), "--strict-db", "--json"],
    )
    assert res.returncode == 1
    report = json.loads(res.stdout)
    assert report["all_passed"] is False


def test_e2e_t2_f04_04_pipeline_radar_future_empty_date_exits_0(e2e_env: dict[str, Any]) -> None:
    """Verify pipeline_radar.py status handles future empty date gracefully with exit 0."""
    res = e2e_env["run_cli"](
        "project/scripts/pipeline_radar.py",
        ["status", "--date", "2099-01-01", "--json"],
    )
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["crawled_count"] == 0
    assert payload["pending_eligible"] == 0


def test_e2e_t2_f04_05_pipeline_radar_all_excluded_reconciles_to_zero_pending(e2e_env: dict[str, Any]) -> None:
    """Verify pipeline_radar.py reports 0 pending_eligible and emits no --wave command when all articles are excluded."""
    seed_article_with_silver(
        e2e_env,
        "f04_only_excl",
        title="HPG họp ĐHCĐ",
        paragraphs=["Hòa Phát tổ chức đại hội cổ đông.", "Thông qua kế hoạch năm."],
        published_at="2026-11-10T09:00:00+07:00",
    )
    e2e_env["ops_store"].upsert_wave("W_EXCL", status="SENSED", target_date="2026-11-10")
    e2e_env["ops_store"].record_wave_articles("W_EXCL", ["f04_only_excl"])

    res = e2e_env["run_cli"](
        "project/scripts/pipeline_radar.py",
        ["status", "--date", "2026-11-10", "--json"],
    )
    assert res.returncode == 0
    payload = json.loads(res.stdout)
    assert payload["pending_eligible"] == 0
    assert not any("article_run.py --wave" in r["command"] for r in payload["recommendations"])


# ---------------------------------------------------------------------------
# Feature 5 Boundaries: Excel Safety, Manifest Strictness & Lock (E2E-T2-F05-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f05_01_unlisted_user_excluded_under_manifest_default_false(e2e_env: dict[str, Any]) -> None:
    """Verify GhostUser not listed in manifest.yaml (default: false) receives no output folder."""
    from src.agent import entities
    from src.export.user_output import UserOutputWriter
    from src.users.compile import enabled_users

    where_res = e2e_env["run_cli"]("project/scripts/write_user_output.py", ["--where"])
    assert where_res.returncode == 0
    assert str(e2e_env["tmp_path"]) in where_res.stdout

    (e2e_env["users_dir"] / "GhostUser.yaml").write_text("tickers:\n  - HPG\n", encoding="utf-8")
    (e2e_env["subscriptions_dir"] / "GhostUser_news.csv").write_text("tickers\nHPG\n", encoding="utf-8")
    entities.load_registry.cache_clear()

    enabled = enabled_users()
    assert enabled == {"AnPT", "PhoHG"}
    assert "GhostUser" not in enabled

    seed_gold_article(
        e2e_env,
        "f05_ghost_01",
        title="HPG công bố sản lượng",
        paragraphs=["Hòa Phát đạt 500.000 tấn thép.", "Nhu cầu ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 500.000 tấn thép.",
        key_points=["Tiêu thụ nội địa duy trì ổn định."],
        implication="Doanh thu HPG tiếp tục được nâng đỡ.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    writer = UserOutputWriter(
        e2e_env["article_store"],
        entities.load_registry(),
        output_root=e2e_env["output_dir"],
        enabled=enabled,
    )
    counts = writer.write(date="2026-11-10")
    assert counts.get("AnPT", 0) == 1
    assert (e2e_env["output_dir"] / "AnPT" / "2026-11-10.xlsx").exists()
    assert not (e2e_env["output_dir"] / "GhostUser").exists()

    e2e_env["manifest_yaml"].write_text(
        "enabled: true\ndefault: true\nusers:\n  AnPT: true\n  PhoHG: true\n",
        encoding="utf-8",
    )
    entities.load_registry.cache_clear()
    enabled_flipped = enabled_users()
    assert "GhostUser" in enabled_flipped
    writer_flipped = UserOutputWriter(
        e2e_env["article_store"],
        entities.load_registry(),
        output_root=e2e_env["output_dir"],
        enabled=enabled_flipped,
    )
    counts_flipped = writer_flipped.write(date="2026-11-10", force=True)
    assert counts_flipped.get("GhostUser", 0) == 1
    assert (e2e_env["output_dir"] / "GhostUser" / "2026-11-10.xlsx").exists()


def test_e2e_t2_f05_02_formula_injection_cells_stored_as_string_type(e2e_env: dict[str, Any]) -> None:
    """Verify Excel cells beginning with = or + formula triggers are stored strictly with data_type='s'."""
    from src.export.xlsx_delivery import write_delivery_xlsx

    out_xlsx = e2e_env["output_dir"] / "AnPT" / "formula_test.xlsx"
    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "article_id": "f05_inj_01",
            "published_at": "2026-11-10T09:00:00+07:00",
            "source_domain": "cafef.vn",
            "title": "=CMD|'/C calc'!A0",
            "summary": "+1+1 HPG công bố kết quả kinh doanh",
            "key_points": ["@SUM(1+1)"],
            "implication": "-2+3 Hàm ý tài chính đủ dài hơn bốn mươi ký tự cho kiểm thử bảo mật.",
            "sentiment": "positive",
            "time_sensitivity": "today",
            "gold_status": "Full",
            "url": "https://cafef.vn/test.chn",
        }
    ]
    write_delivery_xlsx(out_xlsx, rows)
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    try:
        ws = wb.active
        for cell in ws[2]:
            if cell.value is not None:
                assert cell.data_type == "s"
    finally:
        wb.close()


def test_e2e_t2_f05_03_locked_xlsx_writes_snapshot_without_marking_checkpoint(e2e_env: dict[str, Any]) -> None:
    """Verify locked .xlsx triggers snapshot fallback and records last_locked without losing rewrite."""
    from src.agent.entities import load_registry
    from src.export.user_output import UserOutputWriter

    seed_gold_article(
        e2e_env,
        "f05_lock_01",
        title="HPG báo lãi 3.100 tỷ đồng",
        paragraphs=["Hòa Phát đạt 3.100 tỷ đồng LNST.", "Sản lượng ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 3.100 tỷ đồng LNST.",
        key_points=["Biên lợi nhuận cải thiện."],
        implication="Củng cố dòng tiền cho cổ phiếu HPG.",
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
            "f05_lock_02",
            title="HPG ký hợp đồng xuất khẩu thép mới",
            paragraphs=["Hòa Phát ký kết đơn hàng xuất khẩu mới sang thị trường châu Âu.", "Sản lượng ổn định."],
            entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
            summary="HPG ký hợp đồng xuất khẩu mới.",
            key_points=["Mở rộng doanh thu xuất khẩu."],
            implication="Đơn hàng mới hỗ trợ doanh thu xuất khẩu cho cổ phiếu HPG.",
            published_at="2026-11-10T10:00:00+07:00",
        )
        writer.write(date="2026-11-10", force=True)
    assert len(writer.last_locked) == 1
    assert any(p.name.startswith("2026-11-10_") for p in target.parent.glob("*.xlsx"))


def test_e2e_t2_f05_04_broad_macro_entity_absent_from_title_filtered_by_noise_guard(e2e_env: dict[str, Any]) -> None:
    """Verify article with only broad entity absent from title is filtered out of user .xlsx."""
    from src.agent.entities import EntityRegistry
    from src.export.user_output import UserOutputWriter

    reg = EntityRegistry(
        [
            {
                "entity_id": "ASSET_CLASS:VANG",
                "type": "ASSET_CLASS",
                "code": "VANG",
                "canonical_name": "Vàng",
                "aliases": ["vàng"],
                "attributes": {},
                "sources": [],
            }
        ],
        {"AnPT": {"ASSET_CLASS:VANG"}},
    )
    seed_gold_article(
        e2e_env,
        "f05_broad_01",
        title="Thị trường tài chính thế giới biến động mạnh",
        paragraphs=["Chỉ số chứng khoán Mỹ biến động.", "Nhà đầu tư theo dõi số liệu lạm phát."],
        entities=[{"entity_id": "ASSET_CLASS:VANG", "type": "ASSET_CLASS", "surface": "vàng", "role": "primary", "provenance": "BOTH"}],
        summary="Thị trường tài chính quốc tế biến động trước số liệu vĩ mô.",
        key_points=["Biến động tỷ giá và trái phiếu ảnh hưởng tâm lý."],
        implication="Tâm lý thận trọng gia tăng trên thị trường tài sản rủi ro.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    writer = UserOutputWriter(e2e_env["article_store"], reg, output_root=e2e_env["output_dir"], enabled={"AnPT"})
    counts = writer.write(date="2026-11-10")
    assert counts.get("AnPT", 0) == 0


def test_e2e_t2_f05_05_radar_sheet_skips_2026_08_31_and_09_02_holidays(e2e_env: dict[str, Any]) -> None:
    """Verify radar_rows on 2026-08-28 extends across 2026-08-31..09-02 HOSE holidays to 2026-09-03."""
    from src.export.radar_sheet import add_radar_sheet, radar_rows

    conn = e2e_env["article_store"].connect()
    try:
        for td in ("2026-08-28", "2026-09-03"):
            conn.execute(
                """
                INSERT OR REPLACE INTO signal_daily
                (trade_date, entity_id, n_articles, n_stories, n_sources, share, ama_z,
                 net_sent_volume, net_sent_story, net_sent_norm, built_at)
                VALUES (?, 'TICKER:HPG', 5, 3, 3, 0.2, 3.1, 0.7, 0.7, 0.7, '2026-09-03T09:00:00+07:00')
                """,
                (td,),
            )
        conn.commit()
        rows = radar_rows(conn, {"TICKER:HPG"}, "2026-08-28")
    finally:
        conn.close()

    wb = openpyxl.Workbook()
    add_radar_sheet(wb, rows)
    ws = wb["Radar chú ý"]
    text = "\n".join(" ".join(str(c or "") for c in r) for r in ws.iter_rows(values_only=True))
    wb.close()
    assert "2026-09-03" in text
    assert "2026-08-31" not in text


# ---------------------------------------------------------------------------
# Feature 6 Boundaries: Daily Brief DoD & Fallback (E2E-T2-F06-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f06_01_brief_dod_rejects_fabricated_article_id(e2e_env: dict[str, Any]) -> None:
    """Verify check_brief_dod rejects a draft citing a non-existent article_id."""
    from src.agent.entities import load_registry
    from src.export.daily_brief import check_brief_dod, pack_brief_context

    seed_gold_article(
        e2e_env,
        "f06_real_01",
        title="HPG mở rộng sản xuất",
        paragraphs=["Hòa Phát đạt 500.000 tấn thép.", "Thị trường ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 500.000 tấn thép.",
        key_points=["Sản lượng duy trì ổn định."],
        implication="Củng cố doanh thu quý IV của HPG.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        ctx = pack_brief_context(conn, load_registry(), "AnPT", "2026-11-10")
    finally:
        conn.close()

    bad_md = (
        "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
        "## Điểm nóng theo dõi\n"
        "- **HPG**: Thông tin bịa đặt không có trong kho dữ liệu (FAKE_999).\n\n"
        "## Roll-up chủ đề vĩ mô\n"
        "- Không có dữ liệu mới (FAKE_999).\n\n"
        "## Cần quan sát\n"
        "- Theo dõi thêm (FAKE_999).\n"
    )
    ok, reasons = check_brief_dod(bad_md, ctx)
    assert ok is False
    assert reasons


def test_e2e_t2_f06_02_brief_dod_rejects_off_watchlist_ticker(e2e_env: dict[str, Any]) -> None:
    """Verify check_brief_dod rejects Điểm nóng theo dõi item for ticker not in user's watchlist."""
    from src.agent.entities import load_registry
    from src.export.daily_brief import check_brief_dod, pack_brief_context

    seed_gold_article(
        e2e_env,
        "f06_hpg_ok",
        title="HPG cập nhật sản lượng",
        paragraphs=["Hòa Phát đạt 450.000 tấn thép.", "Thị trường nội địa ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt sản lượng 450.000 tấn thép.",
        key_points=["Thị trường nội địa duy trì ổn định."],
        implication="Doanh thu HPG giữ nhịp tăng trưởng.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        ctx = pack_brief_context(conn, load_registry(), "AnPT", "2026-11-10")
    finally:
        conn.close()

    bad_md = (
        "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
        "## Điểm nóng theo dõi\n"
        "- **VIC**: Triển khai dự án khu đô thị mới tại phía Đông (f06_hpg_ok).\n\n"
        "## Roll-up chủ đề vĩ mô\n"
        "- Không có điểm nhấn vĩ mô.\n\n"
        "## Cần quan sát\n"
        "- Chờ cập nhật tiến độ.\n"
    )
    ok, reasons = check_brief_dod(bad_md, ctx)
    assert ok is False
    assert reasons


def test_e2e_t2_f06_03_brief_dod_rejects_verbatim_gold_summary_copy(e2e_env: dict[str, Any]) -> None:
    """Verify check_brief_dod rejects bullets that copy Gold summary verbatim."""
    from src.agent.entities import load_registry
    from src.export.daily_brief import check_brief_dod, pack_brief_context

    verbatim = "Tập đoàn Hòa Phát công bố doanh thu thuần hợp nhất quý ba đạt mức ba mươi lăm nghìn tỷ đồng tăng trưởng hai mươi lăm phần trăm so với cùng kỳ năm ngoái."
    seed_gold_article(
        e2e_env,
        "f06_copy_sum",
        title="HPG báo cáo doanh thu quý III",
        paragraphs=[verbatim, "Sản lượng thép xây dựng tăng mạnh trên toàn quốc."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary=verbatim,
        key_points=["Sản lượng tiêu thụ tăng mạnh."],
        implication="Doanh thu tăng trưởng hỗ trợ tích cực cho cổ phiếu HPG.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        ctx = pack_brief_context(conn, load_registry(), "AnPT", "2026-11-10")
    finally:
        conn.close()

    bad_md = (
        "# Bản tin cuối ngày — AnPT — 2026-11-10\n\n"
        "## Điểm nóng theo dõi\n"
        f"- **HPG**: {verbatim} (f06_copy_sum).\n\n"
        "## Roll-up chủ đề vĩ mô\n"
        "- Không có dữ liệu vĩ mô nổi bật.\n\n"
        "## Cần quan sát\n"
        "- Theo dõi sản lượng tháng tiếp theo (f06_copy_sum).\n"
    )
    ok, reasons = check_brief_dod(bad_md, ctx)
    assert ok is False
    assert reasons


def test_e2e_t2_f06_04_build_daily_brief_refuses_nonexistent_manifest_user(e2e_env: dict[str, Any]) -> None:
    """Verify build_daily_brief.py refuses/skips generating a brief for NonExistentUser."""
    res = e2e_env["run_cli"](
        "project/scripts/build_daily_brief.py",
        ["--date", "2026-11-10", "--users", "NonExistentUser", "--mode", "deterministic", "--output-root", str(e2e_env["output_dir"])],
    )
    assert not (e2e_env["output_dir"] / "NonExistentUser" / "brief-2026-11-10.md").exists()
    assert res.returncode != 0 or "NonExistentUser" not in {p.parent.name for p in e2e_env["output_dir"].glob("*/brief-*.md")}


def test_e2e_t2_f06_05_build_daily_brief_llm_strict_fails_while_auto_falls_back(e2e_env: dict[str, Any]) -> None:
    """Verify --mode llm exits non-zero on LLM outage while --mode auto falls back deterministically."""
    seed_gold_article(
        e2e_env,
        "f06_fb_01",
        title="HPG mở rộng công suất thép HRC",
        paragraphs=["Hòa Phát đẩy nhanh tiến độ dự án Dung Quất 2.", "Sản lượng dự kiến tăng."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát đẩy nhanh tiến độ dự án Dung Quất 2.",
        key_points=["Gia tăng công suất sản xuất thép cuộn cán nóng."],
        implication="Động lực tăng trưởng trung hạn cho HPG khi nhà máy đi vào vận hành.",
        published_at="2026-11-10T09:00:00+07:00",
    )

    def handler_factory() -> type[BaseHTTPRequestHandler]:
        class BrokenLLM(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def do_POST(self) -> None:
                self.send_response(503)
                self.end_headers()

        return BrokenLLM

    with start_mock_http_server(handler_factory) as base_url:
        strict_res = e2e_env["run_cli"](
            "project/scripts/build_daily_brief.py",
            ["--date", "2026-11-10", "--users", "AnPT", "--mode", "llm", "--provider", "openrouter", "--output-root", str(e2e_env["output_dir"])],
            extra_env={"OPENROUTER_API_KEY": "bad", "ROUTER_BASE_URL": base_url},
        )
        assert strict_res.returncode != 0

        auto_res = e2e_env["run_cli"](
            "project/scripts/build_daily_brief.py",
            ["--date", "2026-11-10", "--users", "AnPT", "--mode", "auto", "--provider", "openrouter", "--output-root", str(e2e_env["output_dir"])],
            extra_env={"OPENROUTER_API_KEY": "bad", "ROUTER_BASE_URL": base_url},
        )
        assert auto_res.returncode == 0, auto_res.stderr + auto_res.stdout
        assert (e2e_env["output_dir"] / "AnPT" / "brief-2026-11-10.md").exists()


# ---------------------------------------------------------------------------
# Feature 7 Boundaries: Periodic Errors, Layout Tables, Drift & Disabled Domains (E2E-T2-F07-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f07_01_periodic_report_source_collects_errors_without_crashing(e2e_env: dict[str, Any]) -> None:
    """Verify PeriodicReportSource records HTTP 500 and corrupt attachment bytes in self.errors without raising."""
    from src.pipeline.periodic_reports import PeriodicReportSource

    class MockResp:
        def __init__(self, status_code: int, content: bytes = b"") -> None:
            self.status_code = status_code
            self.ok = status_code == 200
            self.content = content
            self.encoding = "utf-8"
            self.headers = {"content-type": "application/octet-stream"}

    class FailingHTTP:
        def get_response(self, url: str, **_kwargs: Any) -> MockResp:
            if "wp/v2/posts" in url:
                return MockResp(
                    200,
                    json.dumps(
                        [
                            {
                                "id": 1,
                                "date": "2026-11-01T08:00:00",
                                "link": "https://www.nso.gov.vn/bad-report/",
                                "title": {"rendered": "Báo cáo KTXH tháng 10 năm 2026"},
                            }
                        ]
                    ).encode("utf-8"),
                )
            if url.endswith(".pdf"):
                return MockResp(200, b"%PDF-CORRUPT-BYTES")
            return MockResp(500, b"Internal Server Error")

    src = PeriodicReportSource(
        FailingHTTP(),
        e2e_env["article_store"],
        raw_dir=str(e2e_env["data_dir"] / "raw_reports"),
        silver_dir=e2e_env["data_dir"] / "silver_reports",
        respect_robots=False,
    )
    res = src.run()
    assert isinstance(res, dict)
    assert src.errors


def test_e2e_t2_f07_02_table_distiller_skips_non_numeric_layout_table(e2e_env: dict[str, Any]) -> None:
    """Verify TableDistiller skips HTML layout tables with <20% numeric cells."""
    from src.pipeline.silver_builder import TableDistiller

    layout_rows = [
        ["Chuyên mục", "Mô tả", "Ghi chú"],
        ["Tin nhanh", "Thị trường chứng khoán", "Cập nhật sáng"],
        ["Phân tích", "Báo cáo doanh nghiệp", "Xem chi tiết"],
    ]
    assert TableDistiller.is_data_table(layout_rows) is False
    assert TableDistiller.serialize_table(layout_rows) == []


def test_e2e_t2_f07_03_table_distiller_splits_wide_table_preserving_headers(e2e_env: dict[str, Any]) -> None:
    """Verify wide/tall tables exceeding 1600 chars split into <=1600-char chunks repeating headers."""
    from src.pipeline.silver_builder import TableDistiller

    rows = [["Chỉ tiêu", "Q1/2026", "Q2/2026", "Q3/2026"]]
    for idx in range(40):
        rows.append([f"Khoản mục doanh thu chi phí hoạt động số {idx:02d}", f"{1000 + idx}", f"{1200 + idx}", f"{1500 + idx}"])

    chunks = TableDistiller.serialize_table(rows, caption="BCTC")
    assert len(chunks) >= 2
    for ch in chunks:
        assert len(ch) <= 1600
        assert "Chỉ tiêu | Q1/2026 | Q2/2026 | Q3/2026" in ch


def test_e2e_t2_f07_04_detect_domain_drift_flags_template_drift(e2e_env: dict[str, Any]) -> None:
    """Verify detect_domain_drift flags divergence when latest 10 articles change dom_path_sig."""
    from src.pipeline.change_detect import detect_domain_drift

    baseline = [{"dom_path_sig": "aabbccddeeff", "capture_status": "ok", "state": "NEW"} for _ in range(40)]
    drifted = [{"dom_path_sig": "112233445566", "capture_status": "ok", "state": "TEMPLATE_DRIFT"} for _ in range(10)]
    report = detect_domain_drift(baseline + drifted, window_size=50, recent_slice=10)
    assert report["drifted"] is True
    assert report["divergence_rate"] >= 0.5


def test_e2e_t2_f07_05_disabled_domain_excluded_from_enabled_list(e2e_env: dict[str, Any]) -> None:
    """Verify disabled domain configs are excluded from list_domains(enabled_only=True)."""
    from src.core.config import list_domains, load_domain_config

    all_domains = set(list_domains(enabled_only=False))
    enabled = set(list_domains(enabled_only=True))
    disabled = all_domains - enabled
    assert disabled, "Expected at least one disabled domain config for boundary check"
    sample = sorted(disabled)[0]
    assert load_domain_config(sample)["enabled"] is False


# ---------------------------------------------------------------------------
# Feature 8 Boundaries: PiT Lookahead, 14:45 Cutoff, Holidays & PR_CSR (E2E-T2-F08-01..06)
# ---------------------------------------------------------------------------


def test_e2e_t2_f08_01_post_cutoff_analyzed_at_strictly_excluded(e2e_env: dict[str, Any]) -> None:
    """Verify article with published_at <= cutoff and analyzed_at > cutoff is excluded from pit_features."""
    from src.analytics.pit_features import build_pit_feature_rows

    seed_gold_article(
        e2e_env,
        "f08_late_anal",
        title="HPG thông báo kết quả kinh doanh",
        paragraphs=["Hòa Phát đạt lợi nhuận 3.000 tỷ đồng.", "Sản lượng tăng 15%."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Hòa Phát lãi 3.000 tỷ đồng.",
        key_points=["Sản lượng thép tăng 15%."],
        implication="Hỗ trợ định giá HPG trong ngắn hạn.",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
        created_at="2026-11-10T10:30:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        rows = build_pit_feature_rows(conn, cutoff="2026-11-10T10:00:00+07:00", days=30)
    finally:
        conn.close()
    assert rows == []


def test_e2e_t2_f08_02_1445_vs_1446_atc_session_boundary(e2e_env: dict[str, Any]) -> None:
    """Verify 14:44 stays in current trade_date (ATC_LOCK) while >=14:45 rolls to next trading day (PRE_ATO)."""
    from src.analytics.pit_features import classify_hose_session
    from src.analytics.signals import VN_TZ

    td_in, b_in = classify_hose_session(datetime(2026, 11, 10, 14, 44, 59, tzinfo=VN_TZ))
    td_close, b_close = classify_hose_session(datetime(2026, 11, 10, 14, 45, 0, tzinfo=VN_TZ))
    td_after, b_after = classify_hose_session(datetime(2026, 11, 10, 14, 46, 0, tzinfo=VN_TZ))
    assert td_in.isoformat() == "2026-11-10"
    assert b_in == "ATC_LOCK"
    assert td_close.isoformat() == "2026-11-11"
    assert b_close == "PRE_ATO"
    assert td_after.isoformat() == "2026-11-11"
    assert b_after == "PRE_ATO"


def test_e2e_t2_f08_03_weekend_and_hose_holidays_never_receive_trade_date(e2e_env: dict[str, Any]) -> None:
    """Verify Saturday/Sunday and 2025-05-02 / 2026-08-31 roll forward to open HOSE sessions."""
    from src.analytics.pit_features import classify_hose_session
    from src.analytics.signals import VN_TZ

    td_sat, _ = classify_hose_session(datetime(2026, 11, 7, 10, 0, 0, tzinfo=VN_TZ))
    td_may, _ = classify_hose_session(datetime(2025, 5, 2, 10, 0, 0, tzinfo=VN_TZ))
    td_aug, _ = classify_hose_session(datetime(2026, 8, 31, 10, 0, 0, tzinfo=VN_TZ))
    assert td_sat.isoformat() == "2026-11-09"
    assert td_may.isoformat() == "2025-05-05"
    assert td_aug.isoformat() == "2026-09-03"


def test_e2e_t2_f08_04_causal_source_baseline_unaffected_by_future_days(e2e_env: dict[str, Any]) -> None:
    """Verify source_profile baseline up to day d is unaffected by articles published on d+1..d+5."""
    from datetime import date
    from src.analytics.signals import build_all

    seed_gold_article(
        e2e_env,
        "f08_base_d",
        title="HPG báo lãi ngày D",
        paragraphs=["Hòa Phát đạt lợi nhuận 3.000 tỷ.", "Sản lượng ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG lãi 3.000 tỷ đồng.",
        key_points=["Sản lượng duy trì ổn định."],
        implication="Lợi nhuận hỗ trợ cổ phiếu HPG.",
        domain="cafef.vn",
        published_at="2026-11-10T09:00:00+07:00",
        fetched_at="2026-11-10T09:05:00+07:00",
        created_at="2026-11-10T09:10:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        r1 = build_all(conn, today=date(2026, 11, 10), days=30, write=False)
    finally:
        conn.close()

    seed_gold_article(
        e2e_env,
        "f08_future_d1",
        title="HPG gặp sự cố ngày D+1",
        paragraphs=["Sự cố phát sinh ở ngày sau.", "Ảnh hưởng sản lượng."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Sự cố phát sinh tại dây chuyền ở ngày D+1.",
        key_points=["Sản lượng tạm thời sụt giảm."],
        implication="Tác động tiêu cực tới kết quả ngắn hạn của HPG.",
        sentiment="negative",
        domain="cafef.vn",
        published_at="2026-11-11T09:00:00+07:00",
        fetched_at="2026-11-11T09:05:00+07:00",
        created_at="2026-11-11T09:10:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        r2 = build_all(conn, today=date(2026, 11, 10), days=30, write=False)
    finally:
        conn.close()

    assert r1["source_profile"] == r2["source_profile"]


def test_e2e_t2_f08_05_missing_timestamps_skipped_safely_without_type_error(e2e_env: dict[str, Any]) -> None:
    """Verify pit_three_timestamps and build_pit_feature_rows handle None timestamps without TypeError."""
    from src.analytics.pit_features import build_pit_feature_rows, pit_three_timestamps

    res = pit_three_timestamps(None, None, None)
    assert res["pit_available_at"] is None
    assert res["trade_date"] is None

    conn = e2e_env["article_store"].connect()
    try:
        conn.execute(
            "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at) "
            "VALUES ('https://cafef.vn/null.chn', 'f08_null_ts', 'Null ts', 'cafef.vn', NULL, '')"
        )
        conn.commit()
        rows = build_pit_feature_rows(conn, cutoff="2026-11-10T10:00:00+07:00", days=30)
    finally:
        conn.close()
    assert rows == []


def test_e2e_t2_f08_06_pr_csr_positive_excluded_when_exclude_pr_csr_true(e2e_env: dict[str, Any]) -> None:
    """Verify positive PR_CSR article is excluded from pit_features and signals when exclude_pr_csr=True."""
    from src.analytics.pit_features import build_pit_feature_rows

    seed_gold_article(
        e2e_env,
        "f08_pr_pos",
        title="VCB trao nhà tình nghĩa",
        paragraphs=["Vietcombank tài trợ xây dựng nhà tình nghĩa.", "Hoạt động cộng đồng."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        summary="VCB tài trợ xây dựng nhà tình nghĩa.",
        key_points=["Chương trình an sinh xã hội địa phương."],
        implication="Hoạt động từ thiện không ảnh hưởng lợi nhuận kinh doanh VCB.",
        event_kind="PR_CSR",
        catalyst_score=0.05,
        published_at="2026-11-10T09:00:00+07:00",
    )
    conn = e2e_env["article_store"].connect()
    try:
        rows_excl = build_pit_feature_rows(conn, cutoff="2026-11-10T12:00:00+07:00", days=30, exclude_pr_csr=True)
        rows_incl = build_pit_feature_rows(conn, cutoff="2026-11-10T12:00:00+07:00", days=30, exclude_pr_csr=False)
    finally:
        conn.close()
    assert rows_excl == []
    assert len(rows_incl) == 1


# ---------------------------------------------------------------------------
# Feature 9 Boundaries: Lakehouse Safety, SQL Guard & Atomic Write (E2E-T2-F09-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f09_01_lakehouse_client_missing_manifest_raises_file_not_found(e2e_env: dict[str, Any]) -> None:
    """Verify NewsLakehouseClient raises FileNotFoundError when _manifest/latest.json is absent."""
    lh_mod = load_lakehouse_client_module()
    empty_root = e2e_env["tmp_path"] / "empty_lh"
    empty_root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError):
        lh_mod.NewsLakehouseClient(root=empty_root, cache=False)


def test_e2e_t2_f09_02_lakehouse_client_blocks_write_sql_and_read_parquet(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client.py query rejects DROP TABLE and read_parquet() with exit 1."""
    seed_gold_article(
        e2e_env,
        "f09_sql_guard",
        title="HPG công bố sản lượng",
        paragraphs=["Hòa Phát đạt 400.000 tấn thép.", "Thị trường ổn định."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG đạt 400.000 tấn thép.",
        key_points=["Sản lượng thép ổn định."],
        implication="Doanh thu HPG duy trì ổn định.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_script = str(load_lakehouse_client_module().__file__)
    for bad_sql in ("DROP TABLE articles", "SELECT * FROM read_parquet('/etc/passwd')"):
        res = e2e_env["run_cli"](lh_script, ["--root", str(lh_dir), "--no-cache", "query", "--sql", bad_sql])
        assert res.returncode == 1


def test_e2e_t2_f09_03_lakehouse_excludes_code_only_and_mentioned_unless_flag_set(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client ticker excludes CODE_ONLY/mentioned by default and includes them with --include-mentions."""
    seed_gold_article(
        e2e_env,
        "f09_mentioned",
        title="Thị trường thép quý IV",
        paragraphs=["Ngành thép chuyển biến tích cực.", "Hòa Phát được nhắc đến gián tiếp."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "mentioned", "provenance": "CODE_ONLY"}],
        summary="Ngành thép chuyển biến tích cực trong quý IV.",
        key_points=["Nhu cầu nội địa cải thiện nhẹ."],
        implication="Tác động gián tiếp đến các doanh nghiệp thép.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_mod = load_lakehouse_client_module()
    default_client = lh_mod.NewsLakehouseClient(root=lh_dir, include_mentions=False, cache=False)
    incl_client = lh_mod.NewsLakehouseClient(root=lh_dir, include_mentions=True, cache=False)
    assert len(default_client.query_ticker("HPG")) == 0
    assert len(incl_client.query_ticker("HPG", include_mentions=True)) == 1


def test_e2e_t2_f09_04_lakehouse_atomic_publish_ignores_partial_and_preserves_manifest(e2e_env: dict[str, Any]) -> None:
    """Verify Lakehouse publisher leaves zero .partial artifacts on disk and preserves manifest SHA256."""
    seed_gold_article(
        e2e_env,
        "f09_atomic_1",
        title="VCB tăng vốn",
        paragraphs=["Vietcombank tăng vốn điều lệ.", "Mở rộng quy mô tài sản."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="Vietcombank tăng vốn điều lệ.",
        key_points=["Nâng cao hệ số an toàn vốn CAR."],
        implication="Tạo dư địa tăng trưởng tín dụng cho VCB.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--verify", "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout
    assert list(lh_dir.rglob("*.partial")) == []
    manifest = json.loads((lh_dir / "_manifest" / "latest.json").read_text(encoding="utf-8"))
    for fentry in manifest.get("files", []):
        fpath = lh_dir / fentry["path"]
        assert fpath.exists()
        assert hashlib.sha256(fpath.read_bytes()).hexdigest() == fentry["sha256"]


def test_e2e_t2_f09_05_lakehouse_invalid_universe_or_grain_exits_1(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client exits 1 on unknown --universe or invalid --grain."""
    seed_gold_article(
        e2e_env,
        "f09_arg_err",
        title="HPG cập nhật thị trường",
        paragraphs=["Hòa Phát ổn định sản xuất.", "Doanh số duy trì tốt."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG ổn định sản xuất.",
        key_points=["Doanh số giữ mức ổn định."],
        implication="Không có thay đổi lớn trong ngắn hạn.",
        published_at="2026-11-10T09:00:00+07:00",
    )
    lh_dir = e2e_env["publish_dir"]
    pub = e2e_env["run_cli"](
        "project/scripts/lakehouse_publish.py",
        ["--db", str(e2e_env["db_path"]), "--target", str(lh_dir), "--json"],
    )
    assert pub.returncode == 0, pub.stderr + pub.stdout

    lh_script = str(load_lakehouse_client_module().__file__)
    res_univ = e2e_env["run_cli"](lh_script, ["--root", str(lh_dir), "--no-cache", "buzz", "--universe", "unknown_basket"])
    res_grain = e2e_env["run_cli"](lh_script, ["--root", str(lh_dir), "--no-cache", "timeline", "--target", "HPG", "--grain", "invalid"])
    assert res_univ.returncode != 0
    assert res_grain.returncode != 0


# ---------------------------------------------------------------------------
# Feature 10 Boundaries: CDC Idempotency, DNS Rebinding & Copy Reground (E2E-T2-F10-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f10_01_dod_fail_agent_output_never_emits_cdc_event(e2e_env: dict[str, Any]) -> None:
    """Verify insert_agent_output with dod_pass=0 does not emit any delivery_events row."""
    seed_gold_article(
        e2e_env,
        "f10_fail_dod",
        title="HPG tin lỗi",
        paragraphs=["Đoạn văn mẫu thứ nhất dài hơn hai mươi ký tự.", "Đoạn văn mẫu thứ hai dài hơn hai mươi ký tự."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="Tóm tắt bài lỗi.",
        key_points=["Luận điểm lỗi."],
        implication="Hàm ý đủ dài hơn bốn mươi ký tự cho bài trượt DoD.",
        dod_pass=0,
    )
    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    assert events == []


def test_e2e_t2_f10_02_cdc_replay_with_same_article_and_sha_is_idempotent(e2e_env: dict[str, Any]) -> None:
    """Verify replaying insert_agent_output with identical (article_id, raw_sha256, output_json) emits no duplicate CDC event."""
    info = seed_gold_article(
        e2e_env,
        "f10_replay",
        title="VCB công bố KQKD",
        paragraphs=["Vietcombank báo lãi tăng.", "Nợ xấu thấp."],
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "surface": "VCB", "role": "primary", "provenance": "BOTH"}],
        summary="VCB báo lãi tăng.",
        key_points=["Chất lượng tài sản ổn định."],
        implication="Củng cố triển vọng cổ phiếu VCB.",
    )
    e2e_env["article_store"].insert_agent_output(
        {
            "article_id": "f10_replay",
            "raw_sha256": info["raw_sha256"],
            "work_item_id": None,
            "output_json": info["gold_json"],
            "agent_provider": "mock",
            "model_used": "mock-model",
            "confidence": 0.92,
            "dod_pass": 1,
            "dod_reasons": "[]",
            "created_at": "2026-11-10T09:15:00+07:00",
        }
    )
    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    assert len(events) == 1


def test_e2e_t2_f10_03_control_room_blocks_non_local_host_header_with_403(e2e_env: dict[str, Any]) -> None:
    """Verify ControlRoom rejects GET /api/v1/events with evil Host header (HTTP 403)."""
    import http.client
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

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
        conn = http.client.HTTPConnection("127.0.0.1", cr.port, timeout=5)
        conn.putrequest("GET", "/api/v1/events", skip_host=True)
        conn.putheader("Host", "evil.example.com")
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 403
        conn.close()
    finally:
        cr.stop()


def test_e2e_t2_f10_04_control_room_sanitizes_invalid_since_seq_and_clamps_limit(e2e_env: dict[str, Any]) -> None:
    """Verify GET /api/v1/events?since_seq=abc&limit=99999 sanitizes params and returns HTTP 200."""
    import urllib.request
    from src.ops.breakers import Breakers
    from src.ops.config import load_config, resolve_paths
    from src.ops.control_room import ControlRoom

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
        with urllib.request.urlopen(f"http://127.0.0.1:{cr.port}/api/v1/events?since_seq=abc&limit=99999") as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert "events" in data and data["count"] == 0
    finally:
        cr.stop()


def test_e2e_t2_f10_05_inherit_copy_omitting_title_ticker_regrounds_to_body(e2e_env: dict[str, Any]) -> None:
    """Verify inherit.apply_inheritance moves title-absent entity into inherited_body_entities and emits CDC."""
    from src.pipeline.inherit import apply_inheritance

    seed_gold_article(
        e2e_env,
        "f10_reg_canon",
        title="HPG công bố doanh thu thép quý III tăng mạnh",
        paragraphs=["Hòa Phát đạt doanh thu cao kỷ lục.", "Sản lượng thép tăng trưởng tốt."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH", "source": "title"}],
        summary="HPG đạt doanh thu thép quý III tăng mạnh.",
        key_points=["Sản lượng tiêu thụ thép tăng trưởng tốt."],
        implication="Doanh thu tăng hỗ trợ lợi nhuận HPG.",
        domain="cafef.vn",
    )
    seed_article_with_silver(
        e2e_env,
        "f10_reg_copy",
        title="Doanh nghiệp đầu ngành thép công bố doanh thu quý III tăng mạnh",
        paragraphs=["Hòa Phát đạt doanh thu cao kỷ lục.", "Sản lượng thép tăng trưởng tốt."],
        domain="vietstock.vn",
    )
    insert_cluster(e2e_env["article_store"], "CL_REG", "f10_reg_canon", ["f10_reg_copy"])

    conn = e2e_env["article_store"].connect()
    try:
        stats = apply_inheritance(conn)
        assert stats["inherited"] == 1
    finally:
        conn.close()

    l1_copy = json.loads(e2e_env["article_store"].get_l1_output("f10_reg_copy")["output_json"])
    assert any(e.get("entity_id") == "TICKER:HPG" for e in l1_copy.get("inherited_body_entities", []))
    events = e2e_env["article_store"].list_delivery_events(since_seq=0)
    assert any(ev["article_id"] == "f10_reg_copy" for ev in events)


# ---------------------------------------------------------------------------
# Feature 11 Boundaries: Priority Reject, Alert Suppression & Routing (E2E-T2-F11-01..05)
# ---------------------------------------------------------------------------


def test_e2e_t2_f11_01_request_refresh_blank_target_exits_1(e2e_env: dict[str, Any]) -> None:
    """Verify lakehouse_client.py request-refresh with whitespace target exits 1."""
    lh_script = str(load_lakehouse_client_module().__file__)
    res = e2e_env["run_cli"](
        lh_script,
        ["request-refresh", "--target", "   ", "--ops-db", str(e2e_env["ops_db"])],
    )
    assert res.returncode == 1
    assert "rỗng" in res.stderr


def test_e2e_t2_f11_02_catalyst_alert_suppresses_low_catalyst_today_article(e2e_env: dict[str, Any]) -> None:
    """Verify catalyst_alert suppresses routine today article with low catalyst_score."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    seed_gold_article(
        e2e_env,
        "f11_low_cat",
        title="HPG thông báo lịch họp định kỳ",
        paragraphs=["Hòa Phát thông báo lịch họp hành chính định kỳ.", "Không có số liệu mới."],
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "surface": "HPG", "role": "primary", "provenance": "BOTH"}],
        summary="HPG thông báo lịch họp hành chính định kỳ.",
        key_points=["Thông tin hành chính thường kỳ."],
        implication="Thông báo hành chính không tạo biến động định giá cho cổ phiếu HPG.",
        time_sensitivity="today",
        event_kind="OTHER",
        catalyst_score=0.20,
    )
    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
        enabled={"AnPT", "PhoHG"},
        push_telegram=True,
    )
    assert res["alerted"] == 0


def test_e2e_t2_f11_03_telegram_timeout_keeps_alert_unsent_and_records_error(e2e_env: dict[str, Any]) -> None:
    """Verify network failure during Telegram drain leaves alert unsent (sent_at IS NULL) without crashing."""
    from src.ops.notify import TelegramClient, drain_alerts

    e2e_env["ops_store"].alert("high", "Urgent HPG earnings alert", dedup_key="catalyst:HPG:f11_tg")

    class TimeoutSession:
        def post(self, *_args: Any, **_kwargs: Any) -> Any:
            raise TimeoutError("simulated telegram timeout")

    tg_client = TelegramClient("fake-token", session=TimeoutSession())
    sent, failed = drain_alerts(e2e_env["ops_store"], tg_client, ["12345"])
    assert sent == 0
    assert failed >= 1
    with e2e_env["ops_store"].conn() as c:
        row = c.execute("SELECT sent_at, last_error FROM ops_alerts WHERE dedup_key='catalyst:HPG:f11_tg'").fetchone()
    assert row["sent_at"] is None
    assert row["last_error"]


def test_e2e_t2_f11_04_catalyst_alert_routes_strictly_to_subscribed_user(e2e_env: dict[str, Any]) -> None:
    """Verify urgent VNM catalyst routes strictly to PhoHG and never leaks to AnPT."""
    from src.notifier.catalyst_alert import dispatch_catalyst_alerts

    seed_gold_article(
        e2e_env,
        "f11_vnm_only",
        title="VNM công bố lợi nhuận tăng 35%",
        paragraphs=["Vinamilk đạt lợi nhuận sau thuế tăng 35%.", "Doanh thu xuất khẩu tăng mạnh."],
        entities=[{"entity_id": "TICKER:VNM", "type": "TICKER", "surface": "VNM", "role": "primary", "provenance": "BOTH"}],
        summary="VNM lãi tăng 35% nhờ xuất khẩu.",
        key_points=["Biên lợi nhuận cải thiện mạnh."],
        implication="Hỗ trợ định giá cổ phiếu VNM.",
        time_sensitivity="urgent",
        event_kind="EARN",
        catalyst_score=0.90,
    )
    res = dispatch_catalyst_alerts(
        db_path=e2e_env["db_path"],
        ops_store=e2e_env["ops_store"],
        data_dir=e2e_env["data_dir"],
        enabled={"AnPT", "PhoHG"},
        push_telegram=True,
    )
    assert res["alerted"] >= 1
    with e2e_env["ops_store"].conn() as c:
        msgs = [str(r["text"]) for r in c.execute("SELECT text FROM ops_alerts").fetchall()]
    assert any("PhoHG" in m for m in msgs)
    assert not any("AnPT" in m for m in msgs)


def test_e2e_t2_f11_05_fulfilled_priority_request_not_retriggered(e2e_env: dict[str, Any]) -> None:
    """Verify already fulfilled ops_priority_requests row is ignored by pending_priority_requests and sensor."""
    from src.ops.config import load_config
    from src.ops.sensor import decide, read_pending

    lh_mod = load_lakehouse_client_module()
    req = lh_mod.request_priority_refresh("VCB", reason="check", ops_db=e2e_env["ops_db"])
    e2e_env["ops_store"].fulfill_priority_requests("W_DONE", request_ids=[int(req["request_id"])])

    pending = e2e_env["ops_store"].pending_priority_requests()
    assert pending == []
    cfg = load_config()
    reading = read_pending(e2e_env["db_path"], int(cfg["sensor"]["lookback_days"]))
    fire, rule, _reason = decide(reading, cfg["sensor"], priority_requests=pending or None)
    assert fire is False
    assert rule != "priority_request"
