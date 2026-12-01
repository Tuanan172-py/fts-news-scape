"""Kiểm thử đầy đủ cho M1d: kiểm toán bác bỏ thật, radar/packer dưới 5 giây và tinh chỉnh M1."""

from __future__ import annotations

import argparse
import ast
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from scripts import article_pack, article_run, falsification_audit, handoff, pipeline_radar  # noqa: E402
from src.agent import agy_runner  # noqa: E402
from src.agent.distill import distill_stats  # noqa: E402
from src.core import config as core_config  # noqa: E402
from src.db.store import _SCHEMA  # noqa: E402
from src.ops import config as ops_config  # noqa: E402
from src.ops.store import OpsStore  # noqa: E402


# ── ISS-06: Falsification Audit ──────────────────────────────────────────────
def test_falsification_audit_has_zero_hardcoded_true_stubs():
    """Quét AST toàn bộ `falsification_audit.py` để bảo đảm không còn lời gọi `_record(..., True, ...)` cứng."""
    audit_path = PROJECT_ROOT / "scripts" / "falsification_audit.py"
    source = audit_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    hardcoded_true_calls: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_record":
            if len(node.args) >= 2:
                arg1 = node.args[1]
                if isinstance(arg1, ast.Constant) and arg1.value is True:
                    hardcoded_true_calls.append(node.lineno)
            for kw in node.keywords:
                if kw.arg == "passed" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                    hardcoded_true_calls.append(node.lineno)

    assert hardcoded_true_calls == [], f"Phát hiện _record(..., True, ...) tại dòng: {hardcoded_true_calls}"
    assert "db_ok = True" not in source


def test_q47_catches_unpatched_iss03_and_passes_when_avail_dt_enforced(monkeypatch):
    """Q47 phải đạt 50/50 sau khi vá `avail_dt` và bắt được hồi quy nếu chỉ lọc `ingest_dt`."""
    from src.analytics import pit_features

    mem = sqlite3.connect(":memory:")
    try:
        report_post = falsification_audit.run_falsification_audit(mem, days=14)
        assert report_post["passed_questions"] == 50
        assert report_post["failed_questions"] == 0
        assert report_post["all_passed"] is True

        orig_build = pit_features.build_pit_feature_rows

        def regressed_ingest_only(conn, *, cutoff=None, days=30, exclude_pr_csr=True, **kwargs):
            if cutoff is not None:
                cutoff_dt = pit_features._coerce_cutoff(cutoff)
                rows = conn.execute(
                    """
                    SELECT a.url_title_hash, a.published_at, a.fetched_at, l1.created_at, ag.created_at
                    FROM articles a
                    JOIN l1_outputs l1 ON l1.article_id = a.url_title_hash AND l1.dod_pass = 1
                    LEFT JOIN agent_outputs ag ON ag.article_id = a.url_title_hash AND ag.dod_pass = 1
                    """
                ).fetchall()
                backdated_ids = []
                for aid, pub_raw, fetch_raw, l1_c, ag_c in rows:
                    ingest_dt = pit_features.pit_ingest_ts(pub_raw, fetch_raw)
                    anal_dt = pit_features.parse_ts(ag_c or l1_c)
                    if (
                        ingest_dt is not None
                        and anal_dt is not None
                        and cutoff_dt is not None
                        and ingest_dt <= cutoff_dt
                        and anal_dt > cutoff_dt
                    ):
                        backdated_ids.append((aid, ingest_dt.isoformat(timespec="seconds")))
                if backdated_ids:
                    conn.execute("SAVEPOINT _test_pit_regress")
                    try:
                        for aid, safe_ts in backdated_ids:
                            conn.execute("UPDATE l1_outputs SET created_at = ? WHERE article_id = ?", (safe_ts, aid))
                            conn.execute("UPDATE agent_outputs SET created_at = ? WHERE article_id = ?", (safe_ts, aid))
                        return orig_build(conn, cutoff=cutoff, days=days, exclude_pr_csr=exclude_pr_csr, **kwargs)
                    finally:
                        conn.execute("ROLLBACK TO SAVEPOINT _test_pit_regress")
                        conn.execute("RELEASE SAVEPOINT _test_pit_regress")
            return orig_build(conn, cutoff=cutoff, days=days, exclude_pr_csr=exclude_pr_csr, **kwargs)

        monkeypatch.setattr(pit_features, "build_pit_feature_rows", regressed_ingest_only)
        report_regress = falsification_audit.run_falsification_audit(mem, days=14)
        assert report_regress["passed_questions"] == 49
        assert report_regress["failed_questions"] == 1
        assert [q["id"] for q in report_regress["questions"] if not q["passed"]] == ["Q47"]
    finally:
        mem.close()


def test_q50_strict_db_and_sqlite_error_never_swallowed(tmp_path):
    """Q50 phải thất bại khi `--strict-db` gặp DB thiếu/trống hoặc gặp lỗi SQLite."""
    missing_db = tmp_path / "missing.db"
    rc_miss = falsification_audit.main(["--db", str(missing_db), "--strict-db", "--json"])
    assert rc_miss == 1

    empty_db = tmp_path / "empty.db"
    sqlite3.connect(empty_db).close()
    conn_empty = sqlite3.connect(empty_db)
    try:
        rep_empty = falsification_audit.run_falsification_audit(conn_empty, days=14, strict_db=True)
        q50 = next(q for q in rep_empty["questions"] if q["id"] == "Q50")
        assert q50["passed"] is False
    finally:
        conn_empty.close()

    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"not a sqlite file at all")
    conn_corrupt = sqlite3.connect(corrupt_db)
    try:
        rep_corrupt = falsification_audit.run_falsification_audit(conn_corrupt, days=14, strict_db=True)
        q50_corrupt = next(q for q in rep_corrupt["questions"] if q["id"] == "Q50")
        assert q50_corrupt["passed"] is False
        assert "sqlite_error" in q50_corrupt["evidence"]
    finally:
        conn_corrupt.close()


def test_falsification_audit_catches_q01_q18_q27_regressions(monkeypatch):
    """Các câu hỏi Q01, Q18, Q27 phải thất bại khi thành phần tương ứng bị làm sai lệch."""
    from scripts import build_article_prefix
    from src.agent import dod, kg_resolver

    mem = sqlite3.connect(":memory:")
    try:
        monkeypatch.setattr(dod, "verify_preconditions", lambda *_a, **_kw: (True, []))
        rep_q01 = falsification_audit.run_falsification_audit(mem, days=14)
        assert next(q for q in rep_q01["questions"] if q["id"] == "Q01")["passed"] is False
    finally:
        mem.close()

    monkeypatch.undo()
    mem = sqlite3.connect(":memory:")
    try:
        monkeypatch.setattr(
            kg_resolver.FinancialKG,
            "resolve_person",
            lambda self, surface, *, as_of=None: ("TICKER:HPG", "bypass"),
        )
        rep_q18 = falsification_audit.run_falsification_audit(mem, days=14)
        assert next(q for q in rep_q18["questions"] if q["id"] == "Q18")["passed"] is False
    finally:
        mem.close()

    monkeypatch.undo()
    mem = sqlite3.connect(":memory:")
    try:
        monkeypatch.setitem(build_article_prefix._EVENT_KIND_DESC, "DRIFT_KEY", "x")
        rep_q27 = falsification_audit.run_falsification_audit(mem, days=14)
        assert next(q for q in rep_q27["questions"] if q["id"] == "Q27")["passed"] is False
    finally:
        mem.close()


# ── ISS-A1: Index Range, Fast Thin Check, Ops RO Reconciliation ────────────────
def test_load_candidates_uses_published_index_and_works_without_work_items_id(tmp_path):
    """Truy vấn `load_candidates` phải dùng `idx_articles_published` và hoạt động với bảng `work_items` không có cột `id`."""
    db_path = tmp_path / "m.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
        "VALUES ('https://cafef.vn/1.html', 'h1', 'HPG Q4', 'cafef.vn', '2026-12-01T08:00:00+07:00', '2026-12-01T08:01:00+07:00', ?)",
        ("Đoạn một đủ dài để vượt kiểm tra nội dung.\nĐoạn hai đủ dài để vượt kiểm tra nội dung.",),
    )
    conn.commit()

    lo, hi = article_pack.date_bounds("2026-12-01")
    assert (lo, hi) == ("2026-12-01", "2026-12-02")

    plan_rows = conn.execute(
        """
        EXPLAIN QUERY PLAN
        SELECT a.url_title_hash AS article_id, a.title, a.published_at, a.source_domain,
               (SELECT w.package_path FROM work_items w
                WHERE w.article_id = a.url_title_hash AND w.package_path IS NOT NULL
                ORDER BY w.rowid DESC LIMIT 1) AS package_path
        FROM articles a
        WHERE ((a.content_text IS NOT NULL AND length(a.content_text) > 100)
               OR EXISTS (SELECT 1 FROM work_items w
                          WHERE w.article_id = a.url_title_hash AND w.package_path IS NOT NULL))
          AND a.published_at >= ? AND a.published_at < ?
        ORDER BY a.published_at DESC, a.url_title_hash
        LIMIT 100
        """,
        (lo, hi),
    ).fetchall()
    plan_txt = " | ".join(str(tuple(r)) for r in plan_rows)
    assert "idx_articles_published" in plan_txt
    assert "SCAN a" not in plan_txt
    conn.close()

    # Bảng tối giản không có cột id trong work_items vẫn phải hoạt động qua rowid
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.executescript(
        """
        CREATE TABLE articles (url_title_hash TEXT, title TEXT, published_at TEXT, source_domain TEXT, content_text TEXT);
        CREATE TABLE work_items (article_id TEXT, package_path TEXT);
        CREATE TABLE l1_outputs (article_id TEXT, dod_pass INTEGER, l1_source TEXT);
        INSERT INTO articles VALUES ('a1', 'T1', '2026-12-01T09:00:00+07:00', 'cafef.vn', NULL);
        INSERT INTO work_items VALUES ('a1', 'pkg_old.json');
        INSERT INTO work_items VALUES ('a1', 'pkg_new.json');
        """
    )
    rows = article_pack.load_candidates(mem, date="2026-12-01", limit=10, only_pending=True, exclude_thin=False)
    assert len(rows) == 1 and rows[0]["package_path"] == "pkg_new.json"
    mem.close()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Đoạn quá ngắn.",
        "HPG: Hội đồng quản trị thông qua cổ tức tiền mặt tỷ lệ 15% cho cổ đông hiện hữu trong năm tài chính 2026.",
        "Đoạn một đủ dài hơn hai mươi ký tự để làm trích dẫn.\nĐoạn hai đủ dài hơn hai mươi ký tự để làm trích dẫn.",
        "Xem thêm các bài viết liên quan tại chuyên mục.\nĐoạn duy nhất đủ dài hơn bốn mươi ký tự nhưng không có số liệu.",
    ],
)
def test_is_thin_text_parity_with_distill_stats(text):
    """Hàm thoát sớm `is_thin_text` phải cho kết quả đồng nhất với `is_thin(distill_stats(...))`."""
    if not text:
        assert article_pack.is_thin_text(text) is False
        return
    paras = distill_stats(text, max_tokens=0)["paragraphs"]
    expected = bool(paras) and article_pack.is_thin(paras)
    assert article_pack.is_thin_text(text) == expected


def test_thin_ids_for_rows_uses_silver_day_and_next_day_and_batches_content(tmp_path, monkeypatch):
    """`thin_ids_for_rows` đọc được gói Silver ở ngày đăng hoặc ngày kế tiếp và tải bù `content_text`."""
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    silver_next = tmp_path / "data" / "silver" / "cafef.vn" / "20261202"
    silver_next.mkdir(parents=True)
    (silver_next / "aid_thick.json").write_text(
        json.dumps(
            {
                "cleaned_text": (
                    "Đoạn một đủ dài trên bốn mươi ký tự để vượt ngưỡng trích dẫn chuẩn.\n"
                    "Đoạn hai đủ dài trên bốn mươi ký tự để vượt ngưỡng trích dẫn chuẩn."
                )
            }
        ),
        encoding="utf-8",
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.execute(
        "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
        "VALUES ('https://cafef.vn/1.html', 'aid_thick', 'Thick', 'cafef.vn', '2026-12-01T23:55:00+07:00', '2026-12-02T00:05:00+07:00', 'Ngắn')"
    )
    conn.execute(
        "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
        "VALUES ('https://cafef.vn/2.html', 'aid_thin', 'Thin', 'cafef.vn', '2026-12-01T10:00:00+07:00', '2026-12-01T10:05:00+07:00', ?)",
        ("Tin ngắn một dòng. " * 15,),
    )
    conn.execute("INSERT INTO work_items (article_id, raw_sha256, domain, package_path) VALUES ('aid_thick', 's1', 'cafef.vn', 'x.json')")

    rows = article_pack.load_candidates(
        conn, date="2026-12-01", limit=10, only_pending=True, exclude_thin=False, with_content=False
    )
    thin = article_pack.thin_ids_for_rows(conn, rows)
    assert thin == {"aid_thin"}
    conn.close()


def test_pipeline_radar_json_reconciles_ops_exclusions_and_handoff_fast(tmp_path, monkeypatch, capsys):
    """`pipeline_radar.py status --json` đối soát bài bị giữ chỗ/hết lượt trong `ops.db` ở chế độ chỉ đọc và `handoff` trả đúng số liệu."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MONOCLE_DB_PATH", str(data_dir / "monocle.db"))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")

    db_path = data_dir / "monocle.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA)
    body = (
        "Đoạn một đủ dài trên năm mươi ký tự để đạt chuẩn trích dẫn của pipeline.\n"
        "Đoạn hai đủ dài trên năm mươi ký tự để đạt chuẩn trích dẫn của pipeline."
    )
    for aid in ("art_avail", "art_reserved", "art_exhausted", "art_thin"):
        ct = "Tin ngắn một dòng. " * 15 if aid == "art_thin" else body
        conn.execute(
            "INSERT INTO articles (url, url_title_hash, title, source_domain, published_at, fetched_at, content_text) "
            "VALUES (?, ?, ?, 'cafef.vn', '2026-12-01T10:00:00+07:00', '2026-12-01T10:01:00+07:00', ?)",
            (f"https://cafef.vn/{aid}.html", aid, f"Title {aid}", ct),
        )
    conn.commit()
    conn.close()

    ops_store = OpsStore(data_dir / "ops.db")
    ops_store.upsert_wave("W_ACTIVE", status="ANALYZING", target_date="2026-12-01")
    ops_store.record_wave_articles("W_ACTIVE", ["art_reserved"])
    ops_store.upsert_wave("W_OLD1", status="DONE", target_date="2026-12-01")
    ops_store.record_wave_articles("W_OLD1", ["art_exhausted"])
    ops_store.upsert_wave("W_OLD2", status="DONE", target_date="2026-12-01")
    ops_store.record_wave_articles("W_OLD2", ["art_exhausted"])

    task_dir = data_dir / "agent_tasks" / "article"
    out_dir = data_dir / "agent_outputs_article"
    task_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)
    (task_dir / "wave_W_OLD.json").write_text(json.dumps({"wave": "W_OLD", "created_epoch": 100}), encoding="utf-8")
    (task_dir / "wave_W_NEW.json").write_text(json.dumps({"wave": "W_NEW", "created_epoch": 200}), encoding="utf-8")
    assert pipeline_radar.latest_wave()["wave"] == "W_NEW"

    monkeypatch.setattr(pipeline_radar, "ARTICLE_TASK_DIR", task_dir)
    monkeypatch.setattr(article_run, "TASK_DIR", task_dir)
    monkeypatch.setattr(article_run, "OUT_DIR", out_dir)
    (task_dir / "article_W1_01.task.json").write_text("{}", encoding="utf-8")
    (out_dir / "article_W1_01.output.json").write_text("[]", encoding="utf-8")
    (out_dir / "article_OTHER_01.output.json").write_text("[]", encoding="utf-8")
    have, missing = article_run.pending_batches("W1")
    assert have == ["article_W1_01"] and missing == []

    ns = argparse.Namespace(date="2026-12-01", json=True, full_deleted=False)
    pipeline_radar.cmd_status(ns)
    payload = json.loads(capsys.readouterr().out)
    assert payload["crawled_count"] == 4
    assert payload["thin_today"] == 1
    assert payload["pending_total"] == 3
    assert payload["ops_excluded_today"] == 2
    assert payload["pending_eligible"] == 1
    assert payload["ops_db_exists"] is True

    st = handoff.collect_state("2026-12-01", wave="W1")
    assert st["articles_today"] == 4
    assert st["pending_today"] == 3


# ── M1 Integration Polish ────────────────────────────────────────────────────
def test_config_whitespace_env_vars_fallback_cleanly(tmp_path, monkeypatch):
    """Biến môi trường chỉ chứa khoảng trắng không được chặn đường dự phòng."""
    h_fallback = tmp_path / "fallback_harness.db"
    monkeypatch.setenv("MONOCLE_HARNESS_DB", "   ")
    monkeypatch.setenv("HARNESS_DB_PATH", str(h_fallback))
    monkeypatch.setenv("MONOCLE_DATA_DIR", "   ")
    monkeypatch.setenv("MONOCLE_DB_PATH", "   ")

    assert core_config.resolve_harness_db() == h_fallback.resolve()

    data_dir = tmp_path / "ops_data"
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    paths = ops_config.resolve_paths()
    assert paths.harness_db == h_fallback.resolve()

    monkeypatch.setenv("HARNESS_DB_PATH", "  ")
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_dir))
    assert core_config.resolve_harness_db() == (data_dir / "harness.db").resolve()
    settings = core_config.load_settings()
    assert Path(settings["database"]["path"]) == (data_dir / "monocle.db").resolve()


def test_agy_models_parsing_and_exact_matching():
    """`parse_agy_models` giữ nguyên ID khi tên hiển thị rỗng và `models_match` không khớp nhầm tiền tố."""
    parsed = agy_runner.parse_agy_models("m1\t\r\ngemini-pro-orchestrator\tOrchestrator (Carbon)\r\n")
    assert parsed["m1"] == "m1"
    assert parsed["gemini-pro-orchestrator"] == "Orchestrator (Carbon)"

    assert agy_runner.models_match("gemini-pro-orchestrator", "gemini-pro-orchestrator-neon") is False
    assert agy_runner.models_match("gemini-4-hydrogen", "gemini-4-hydrogen-high") is False
    assert agy_runner.models_match("gemini-4-hydrogen-low", "models/gemini-4-hydrogen-low") is True
    assert agy_runner.models_match("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)") is True


def test_cmd_repair_deduplicates_boilerplate_and_propagates_published_at(tmp_path, monkeypatch):
    """`cmd_repair` đếm đoạn đủ chuẩn sau khử trùng lặp và giữ nguyên `published_at` trong tệp `.map.json` mới."""
    task_dir = tmp_path / "tasks"
    out_dir = tmp_path / "outs"
    task_dir.mkdir()
    out_dir.mkdir()
    monkeypatch.setattr(article_run, "TASK_DIR", task_dir)
    monkeypatch.setattr(article_run, "OUT_DIR", out_dir)
    monkeypatch.setattr(article_run, "resolve_db_path", lambda: tmp_path / "missing_ro.db")
    monkeypatch.setattr(
        article_pack,
        "fresh_wave_paragraphs",
        lambda _ids: {
            "id_dup": [
                "Đoạn boilerplate lặp lại đủ dài hơn hai mươi ký tự.",
                "Đoạn boilerplate lặp lại đủ dài hơn hai mươi ký tự.",
            ],
            "id_rich": [
                "Đoạn thân bài thứ nhất đủ dài hơn hai mươi ký tự.",
                "Đoạn thân bài thứ hai đủ dài hơn hai mươi ký tự.",
            ],
        },
    )

    packet = {
        "d": "2026-12-01",
        "n": 3,
        "a": [
            {"i": 0, "t": "Bài 0", "p": ["Đoạn boilerplate lặp lại đủ dài hơn hai mươi ký tự."]},
            {"i": 1, "t": "Bài 1", "p": ["Đoạn ngắn ban đầu đủ dài hơn hai mươi ký tự."]},
            {"i": 2, "t": "Bài 2", "p": ["Đoạn bài hai đủ dài hơn hai mươi ký tự."]},
        ],
    }
    mapping = {
        "batch_id": "article_W_01",
        "wave": "W",
        "index": {"0": "id_dup", "1": "id_rich", "2": "id_missing"},
        "tier": {"0": 1, "1": 1, "2": 2},
        "reason": {"0": "w", "1": "w", "2": "b"},
        "published_at": {
            "0": "2026-12-01T08:00:00+07:00",
            "1": "2026-12-01T09:00:00+07:00",
            "2": "2026-12-01T10:00:00+07:00",
        },
    }
    (task_dir / "article_W_01.task.json").write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
    (task_dir / "article_W_01.map.json").write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")

    # id_dup (i=0) và id_rich (i=1) đã có trong output; id_missing (i=2) bị thiếu.
    valid_rec = lambda i: {
        "i": i,
        "e": [],
        "s": "Tóm tắt bài viết hợp lệ có dấu.",
        "k": ["Luận điểm phân tích một", "Luận điểm phân tích hai"],
        "im": "Hàm ý thị trường đủ dài hơn bốn mươi ký tự theo hợp đồng.",
        "sn": "neu",
        "ts": "today",
        "c": [0],
    }
    (out_dir / "article_W_01.output.json").write_text(
        json.dumps([valid_rec(0), valid_rec(1)], ensure_ascii=False),
        encoding="utf-8",
    )

    rc = article_run.cmd_repair(argparse.Namespace(wave="W"))
    assert rc == 0

    r01_map = json.loads((task_dir / "article_W_01_r01.map.json").read_text(encoding="utf-8"))
    r02_map = json.loads((task_dir / "article_W_01_r02.map.json").read_text(encoding="utf-8"))
    assert r01_map["index"] == {"0": "id_missing"}
    assert r01_map["published_at"] == {"0": "2026-12-01T10:00:00+07:00"}
    assert r02_map["kind"] == "refresh"
    assert r02_map["index"] == {"0": "id_rich"}
    assert r02_map["published_at"] == {"0": "2026-12-01T09:00:00+07:00"}
