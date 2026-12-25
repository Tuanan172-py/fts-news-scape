"""Verify Stage 1 zero-token event foundation, legal copy guards, delivery surfaces, and plugin upgrades (US-063)."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest

from src.agent.agy_runner import AgyRunner
from src.agent.entities import EntityRegistry
from src.analytics.signals import load_holidays, trade_date_of
from src.core.models import VN_TZ
from src.core.proclock import pid_is_alive
from src.db.store import ArticleStore
from src.export import publisher
from src.export.user_output import UserOutputWriter
from src.ops.config import DEFAULTS as OPS_DEFAULTS
from src.ops.probes import probe_analysis_lag
from src.ops.sensor import decide, read_pending
from src.ops.store import OpsStore
from src.ops.watchlist_alerts import dispatch_watchlist_alerts, parse_subscriber_chat_map
from src.pipeline import story_cluster as sc
from src.research_db import master as master_mod

PLUGIN_TOOLS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "fpts-market-intel" / "tools"
if str(PLUGIN_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_TOOLS_DIR))

import lakehouse_client as lc  # noqa: E402
import lakehouse_pit as lpit  # noqa: E402

PROJECT_SCRIPTS_MAINT = Path(__file__).resolve().parents[1] / "scripts" / "maintenance"
if str(PROJECT_SCRIPTS_MAINT) not in sys.path:
    sys.path.insert(0, str(PROJECT_SCRIPTS_MAINT))

import clean_bad_story_clusters as cleaner  # noqa: E402
import prepare_con1_gold_sample as con1_prep  # noqa: E402


def _insert_raw_article(
    conn: sqlite3.Connection,
    aid: str,
    *,
    title: str,
    pub_at: str,
    fetched_at: str,
    domain: str = "cafef.vn",
    body: str | None = None,
    symbols: str = "",
    categories: str = "",
) -> None:
    """Insert one operational `articles` row with sufficient body text for candidate packing."""
    text = body if body is not None else (
        f"{title}.\n\n"
        + ("Đoạn một phân tích chi tiết tình hình tài chính và kết quả hoạt động kinh doanh của doanh nghiệp. " * 3)
        + "\n\n"
        + ("Đoạn hai bổ sung số liệu doanh thu, lợi nhuận sau thuế và triển vọng dòng tiền trong kỳ tới. " * 3)
    )
    conn.execute(
        """
        INSERT INTO articles (
            url_title_hash, source_domain, title, url,
            published_at, content_text, fetched_at, symbols, categories
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            aid,
            domain,
            title,
            f"https://{domain}/{aid}.html",
            pub_at,
            text,
            fetched_at,
            symbols,
            categories,
        ),
    )


def test_hot_lane_prioritizes_fresh_intraday_over_old_backlog(tmp_path: Path) -> None:
    """Fresh intraday articles trigger T_HOT on today's date instead of FIFO backlog from 3 days ago."""
    db_path = tmp_path / "monocle.db"
    ArticleStore(db_path)

    now = datetime(2026, 12, 25, 10, 30, tzinfo=VN_TZ)
    old_day = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")

    conn = sqlite3.connect(db_path)
    with conn:
        for idx in range(35):
            _insert_raw_article(
                conn,
                f"old_{idx}",
                title=f"Báo cáo hoạt động định kỳ mã AAA số {idx}",
                pub_at=f"{old_day}T09:00:00+07:00",
                fetched_at=f"{old_day}T09:05:00+07:00",
            )
        for idx in range(4):
            _insert_raw_article(
                conn,
                f"hot_{idx}",
                title=f"Tin nóng trong phiên mã HPG cập nhật thứ {idx}",
                pub_at=f"{today}T09:50:00+07:00",
                fetched_at=f"{today}T09:52:00+07:00",
                symbols="HPG",
            )
    conn.close()

    cfg = dict(OPS_DEFAULTS["sensor"])
    reading = read_pending(db_path, lookback_days=3, now=now, hot_window_hours=6.0)
    should_open, rule, _reason = decide(reading, cfg, now=now)

    assert should_open is True
    assert rule in ("T2_TIER1", "T_HOT")
    assert reading.target_date == old_day
    assert reading.hot_target_date == today
    assert reading.preferred_target_date(rule) == today


def test_cancel_and_salvage_wave_clears_resume_and_refunds_attempts(tmp_path: Path) -> None:
    """Cancelling a stalled PARKED wave clears resume_on_breaker, prunes completed, and refunds stalled attempts."""
    ops = OpsStore(tmp_path / "ops.db")
    aids = ["art_done", "art_stall_1", "art_stall_2"]
    for attempt_round in range(2):
        wid = f"w-r{attempt_round}"
        ops.upsert_wave(wid, status="CANCELLED", trigger="T3", target_date="2026-12-24")
        ops.record_wave_articles(wid, aids)
    ops.upsert_wave("w-parked", status="PARKED", trigger="T3", target_date="2026-12-24", resume_on_breaker=1)
    ops.record_wave_articles("w-parked", aids)

    assert ops.exhausted_article_ids(3) == set(aids)
    assert "art_stall_1" in ops.reserved_article_ids()
    assert [w["wave_id"] for w in ops.parked_for_breaker()] == ["w-parked"]

    res = ops.cancel_and_salvage_wave(
        "w-parked",
        reason="salvage stalled wave",
        completed_ids=["art_done"],
        refund_attempts=True,
    )
    assert res == {"cancelled": 1, "wave_articles": 3, "pruned_completed": 1, "refunded": 2}

    with ops.conn() as c:
        wave = c.execute("SELECT status, resume_on_breaker FROM ops_waves WHERE wave_id = 'w-parked'").fetchone()
    assert wave is not None
    assert wave["status"] == "CANCELLED"
    assert int(wave["resume_on_breaker"]) == 0
    assert ops.parked_for_breaker() == []
    assert ops.reserved_article_ids() == set()
    assert ops.exhausted_article_ids(3) == set()


def test_probe_analysis_lag_flags_intraday_stall_and_clears_when_analyzed(tmp_path: Path) -> None:
    """probe_analysis_lag reports an error when fresh intraday captures have zero DoD completions."""
    db_path = tmp_path / "monocle.db"
    ArticleStore(db_path)
    now = datetime(2026, 12, 25, 11, 30, tzinfo=VN_TZ)
    fetched = (now - timedelta(minutes=130)).isoformat(timespec="seconds")

    conn = sqlite3.connect(db_path)
    with conn:
        for idx in range(6):
            _insert_raw_article(
                conn,
                f"lag_{idx}",
                title=f"Bản tin doanh nghiệp buổi sáng số {idx}",
                pub_at=fetched,
                fetched_at=fetched,
            )
    conn.close()

    cfg = {"window_hours": 6, "max_hot_lag_minutes": 90, "min_captured": 5, "hours": [7, 23]}
    bad = probe_analysis_lag(db_path, cfg, now=now)
    assert bad.ok is False
    assert bad.severity == "error"

    conn = sqlite3.connect(db_path)
    with conn:
        for idx in range(6):
            aid = f"lag_{idx}"
            conn.execute(
                "INSERT INTO l1_outputs (article_id, l1_source, output_json, dod_pass, created_at) "
                "VALUES (?, 'agent', '{}', 1, ?)",
                (aid, now.isoformat(timespec="seconds")),
            )
            conn.execute(
                "INSERT INTO agent_outputs (article_id, raw_sha256, model_used, agent_provider, output_json, dod_pass, created_at) "
                "VALUES (?, ?, 'm', 'agy', '{}', 1, ?)",
                (aid, f"sha_{aid}", now.isoformat(timespec="seconds")),
            )
    conn.close()

    good = probe_analysis_lag(db_path, cfg, now=now)
    assert good.ok is True


def test_agy_runner_pools_profile_slots_and_preserves_violation(tmp_path: Path) -> None:
    """AgyRunner reuses pooled slot directories across clean batches and isolates VIOLATION forensics."""
    runner = AgyRunner(
        profile_root=tmp_path / "profiles",
        work_root=tmp_path / "work",
        cleanup_profile=True,
        reuse_profile=True,
    )
    task_file = tmp_path / "task.json"
    task_file.write_text(
        json.dumps({"d": "2026-12-25", "n": 1, "a": [{"i": 0, "t": "Tin doanh nghiệp", "p": ["Đoạn một đủ dài cho kiểm định.", "Đoạn hai bổ sung chi tiết."]}]}),
        encoding="utf-8",
    )
    seen_profiles: list[str] = []
    good_payload = json.dumps(
        [{"i": 0, "e": [], "s": "Tin doanh nghiệp ghi nhận kết quả tích cực trong kỳ báo cáo.", "k": ["Ý chính thứ nhất", "Ý chính thứ hai"], "im": "Hàm ý thị trường đủ bốn mươi ký tự rõ ràng.", "sn": "neu", "ts": "today", "c": [0, 1]}],
        ensure_ascii=False,
    )
    good_stdout = (
        json.dumps({"type": "init", "data": {"model": runner.model, "tools": []}}) + "\n"
        + json.dumps({"type": "result", "data": {"response": good_payload, "usage": {}}}, ensure_ascii=False) + "\n"
    )

    def _mock_ok(_cmd, _inp, env, _cwd):
        seen_profiles.append(env["USERPROFILE"])
        return SimpleNamespace(stdout=good_stdout, stderr="", returncode=0)

    r1 = runner.run_batch("batch_1", task_file, tmp_path / "out1", core_text="PREFIX", contract="v2", mock_subprocess=_mock_ok)
    r2 = runner.run_batch("batch_2", task_file, tmp_path / "out2", core_text="PREFIX", contract="v2", mock_subprocess=_mock_ok)
    assert r1.ok and r2.ok
    assert seen_profiles[0] == seen_profiles[1]
    assert Path(seen_profiles[0]).exists()

    viol_stdout = (
        json.dumps({"type": "step_update", "step": {"type": "tool", "tool_name": "read_file"}}) + "\n"
        + json.dumps({"type": "result", "data": {"response": "blocked by zero-tool guard", "usage": {}}}, ensure_ascii=False) + "\n"
    )

    def _mock_viol(_cmd, _inp, env, _cwd):
        seen_profiles.append(env["USERPROFILE"])
        return SimpleNamespace(stdout=viol_stdout, stderr="", returncode=0)

    rv = runner.run_batch("batch_viol", task_file, tmp_path / "outv", core_text="PREFIX", contract="v2", mock_subprocess=_mock_viol)
    assert rv.status == "VIOLATION"
    assert (tmp_path / "profiles" / "violation_batch_viol").is_dir()


def test_pid_is_alive_win32_fallback_does_not_signal_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Win32 OpenProcess fallback accurately probes live child and terminated PIDs when psutil is absent."""
    import subprocess
    import time

    monkeypatch.setitem(sys.modules, "psutil", None)
    assert pid_is_alive(os.getpid()) is True
    assert pid_is_alive(-5) is False
    assert pid_is_alive(999_999_999) is False

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert child.pid != os.getpid()
        assert pid_is_alive(child.pid) is True
    finally:
        child.terminate()
        child.wait(timeout=5)
    for _ in range(10):
        if not pid_is_alive(child.pid):
            break
        time.sleep(0.05)
    assert pid_is_alive(child.pid) is False


def test_article_tick_blocks_l0_and_expired_mandate_without_running_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """article_tick enforces L0 zero-token stop on missing or expired standing orders and finishes at L1."""
    import argparse
    import scripts.article_tick as atick

    db_path = tmp_path / "monocle.db"
    ArticleStore(db_path)
    order_file = tmp_path / "agy_standing_order.yaml"
    lock_file = tmp_path / "tick.lock"

    monkeypatch.setattr(atick, "STANDING_ORDER_PATH", order_file)
    monkeypatch.setattr(atick, "KILL_SWITCH_PATH", tmp_path / "AGY_STOP")
    monkeypatch.setattr(atick, "LOCK_FILE_PATH", lock_file)
    monkeypatch.setattr(atick, "assert_db_path", lambda: db_path)
    monkeypatch.setattr(atick, "count_pending_articles", lambda _db: 80)

    called_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        called_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(atick.subprocess, "run", _fake_run)

    base_args = dict(level=None, threshold=50, limit=50, batch=25, force=False, dry_run=False, finish=False)

    # 1. Missing standing order -> L0 -> zero subprocess calls even with 80 pending articles.
    assert atick.load_standing_order()["level"] == "L0"
    assert atick.run_tick(argparse.Namespace(**base_args)) == 0
    assert called_cmds == []

    # 2. Expired L1 standing order -> effective L0 -> zero subprocess calls.
    order_file.write_text("level: L1\nvalid_until: 2020-01-01\nmax_limit: 50\n", encoding="utf-8")
    assert atick.load_standing_order()["level"] == "L0"
    assert atick.run_tick(argparse.Namespace(**base_args)) == 0
    assert called_cmds == []

    # 3. Active L1 standing order -> executes both --analyze and --finish.
    order_file.write_text("level: L1\nvalid_until: 2099-01-01\nmax_limit: 50\n", encoding="utf-8")
    assert atick.load_standing_order()["level"] == "L1"
    assert atick.run_tick(argparse.Namespace(**base_args)) == 0
    assert len(called_cmds) == 2
    assert "--analyze" in called_cmds[0]
    assert "--finish" in called_cmds[1]


def test_pub2_vouched_office_xlsx_skips_property_mutation_conflict(tmp_path: Path) -> None:
    """Manifest-vouched user Excel deliverables tolerate SharePoint property mutation while Parquet/foreign files stay strict."""
    tgt = tmp_path / "tgt_sharepoint"
    xlsx = tgt / "users" / "output" / "AnPT" / "2026-12-25.xlsx"
    xlsx.parent.mkdir(parents=True)
    xlsx.write_bytes(b"PK\x03\x04original-workbook-bytes")
    orig_sha = publisher.sha256_file(xlsx)
    orig_size = xlsx.stat().st_size

    pq_file = tgt / "parquet" / "articles" / "year=2026" / "month=12" / "part-20261225.parquet"
    pq_file.parent.mkdir(parents=True)
    pq_file.write_bytes(b"PAR1-immutable-bytes")
    pq_entry = {
        "path": "parquet/articles/year=2026/month=12/part-20261225.parquet",
        "kind": "parquet",
        "size": pq_file.stat().st_size,
        "sha256": publisher.sha256_file(pq_file),
    }
    xlsx_entry = {
        "path": "users/output/AnPT/2026-12-25.xlsx",
        "kind": "users",
        "size": orig_size,
        "sha256": orig_sha,
    }
    manifest = {"files": [pq_entry, xlsx_entry]}
    assert publisher._manifest_complete(tgt, manifest) is True

    # Simulate SharePoint mutating Office document properties inside the synced .xlsx.
    xlsx.write_bytes(b"PK\x03\x04sharepoint-mutated-properties-bytes-longer")
    assert publisher._is_vouched_office_xlsx(xlsx_entry, xlsx) is True
    assert publisher._manifest_complete(tgt, manifest) is True

    # Mutating a Parquet file still invalidates manifest completeness immediately.
    pq_file.write_bytes(b"PAR1-corrupted-length-changed")
    assert publisher._is_vouched_office_xlsx(pq_entry, pq_file) is False
    assert publisher._manifest_complete(tgt, manifest) is False

    # Un-vouched foreign .xlsx at destination still raises PublishConflictError on copy_no_overwrite.
    local_new = tmp_path / "local_2026-12-26.xlsx"
    local_new.write_bytes(b"PK\x03\x04local-new")
    foreign_dst = tgt / "users" / "output" / "AnPT" / "2026-12-26.xlsx"
    foreign_dst.write_bytes(b"PK\x03\x04unvouched-foreign")
    with pytest.raises(publisher.PublishConflictError):
        publisher.copy_no_overwrite(local_new, foreign_dst)


def test_p1_fixed_blocks_short_cbtt_stubs_antonym_flips_and_tranches() -> None:
    """P1-fixed copy guards block distinct insider disclosures with identical attachment stubs and verb flips."""
    stub_body = (
        "Công bố thông tin giao dịch cổ phiếu của người nội bộ ngân hàng thương mại cổ phần. "
        "Chi tiết vui lòng xem tại tài liệu đính kèm trên cổng công bố thông tin điện tử."
    )
    ts = 1_766_600_000.0
    d1 = sc.make_doc(
        "cbtt_1",
        "MBB: Thông báo giao dịch cổ phiếu của người nội bộ Nguyễn Văn An",
        "vietstock.vn",
        ts,
        stub_body,
        frozenset({"MBB"}),
    )
    d2 = sc.make_doc(
        "cbtt_2",
        "MBB: Thông báo giao dịch cổ phiếu của người nội bộ Trần Thị Bình",
        "vietstock.vn",
        ts + 120,
        stub_body,
        frozenset({"MBB"}),
    )
    assert d1.body_sha == d2.body_sha == "" or d1.body_sha == d2.body_sha
    assert sc.is_valid_copy_pair(d1, d2, containment=1.0) is False

    # Verbatim repost of the exact same insider notice across two domains passes all 5 guards.
    d1_repost = sc.make_doc(
        "cbtt_1_copy",
        "MBB: Thông báo giao dịch cổ phiếu của người nội bộ Nguyễn Văn An",
        "cafef.vn",
        ts + 300,
        stub_body,
        frozenset({"MBB"}),
    )
    assert sc.is_valid_copy_pair(d1, d1_repost, containment=1.0) is True

    # Buy vs sell flip with identical numbers and body is blocked.
    long_body = ("Thông báo giao dịch cổ phiếu của người có liên quan tại doanh nghiệp niêm yết trên sàn HOSE. " * 6)
    buy_doc = sc.make_doc("b1", "HPG: Ông Trần Tuấn đăng ký mua 500.000 cổ phiếu", "cafef.vn", ts, long_body, frozenset({"HPG"}))
    sell_doc = sc.make_doc("s1", "HPG: Ông Trần Tuấn đăng ký bán 500.000 cổ phiếu", "vietstock.vn", ts + 60, long_body, frozenset({"HPG"}))
    assert sc.has_legal_antonym_flip(buy_doc, sell_doc) is True
    assert sc.is_valid_copy_pair(buy_doc, sell_doc, containment=1.0) is False

    # Distinct dividend tranches (đợt 1 vs đợt 2) are blocked.
    tr1 = sc.make_doc("t1", "FPT: Thông báo tạm ứng cổ tức đợt 1 bằng tiền", "cafef.vn", ts, long_body, frozenset({"FPT"}))
    tr2 = sc.make_doc("t2", "FPT: Thông báo tạm ứng cổ tức đợt 2 bằng tiền", "vietstock.vn", ts + 60, long_body, frozenset({"FPT"}))
    assert sc.has_legal_antonym_flip(tr1, tr2) is True


def test_domain_boundaries_4a_4b_4c_4d_and_3a_in_cluster_docs() -> None:
    """Domain rules 4a (gold brands), 4b (index vs foreign flow), 4c (conference), 4d (roundups), and 3A hold."""
    ts = 1_766_600_000.0
    shared_gold_body = (
        "Thị trường kim loại quý trong nước ghi nhận biến động biên độ rộng theo giá thế giới sáng nay, "
        "chênh lệch mua vào bán ra duy trì ở ngưỡng cao tại các hệ thống kinh doanh lớn trên toàn quốc. " * 4
    )
    g_pnj = sc.make_doc("g1", "Giá vàng hôm nay 25/12: Vàng PNJ tăng mạnh đầu giờ sáng", "cafef.vn", ts, shared_gold_body)
    g_sjc = sc.make_doc("g2", "Giá vàng hôm nay 25/12: Vàng SJC tăng mạnh đầu giờ sáng", "vietstock.vn", ts + 300, shared_gold_body)

    shared_mkt_body = (
        "Thanh khoản khớp lệnh trên sàn HOSE đạt hơn hai mươi nghìn tỷ đồng với nhóm ngân hàng và chứng khoán "
        "thu hút dòng tiền sôi động trong suốt phiên giao dịch chiều nay trên thị trường cơ sở. " * 4
    )
    m_idx = sc.make_doc("m1", "VN-Index tăng mạnh phiên 25/12 nhờ nhóm ngân hàng", "cafef.vn", ts, shared_mkt_body)
    m_fgn = sc.make_doc("m2", "Khối ngoại mua ròng mạnh phiên 25/12 tập trung nhóm ngân hàng", "vneconomy.vn", ts + 600, shared_mkt_body)

    shared_conf_body = (
        "Tại hội nghị triển khai nhiệm vụ điều hành năm tới, đại diện cơ quan quản lý nhấn mạnh mục tiêu "
        "ổn định kinh tế vĩ mô và nâng cao chất lượng quản trị rủi ro toàn hệ thống tài chính. " * 4
    )
    c_credit = sc.make_doc("c1", "Hội nghị ngành ngân hàng: Định hướng điều hành hạn mức tín dụng", "cafef.vn", ts, shared_conf_body)
    c_fx = sc.make_doc("c2", "Hội nghị ngành ngân hàng: Giải pháp bình ổn thị trường ngoại hối", "vneconomy.vn", ts + 600, shared_conf_body)

    bid_body = (
        "Ngân hàng BIDV vừa công bố kế hoạch phát hành trái phiếu tăng vốn cấp hai phục vụ tăng trưởng tín dụng "
        "dài hạn và đáp ứng chuẩn an toàn vốn theo quy định hiện hành của Ngân hàng Nhà nước. " * 4
    )
    b_single = sc.make_doc("b_single", "BIDV lên kế hoạch phát hành trái phiếu tăng vốn cấp 2", "cafef.vn", ts, bid_body, frozenset({"BID"}))
    b_roundup = sc.make_doc(
        "b_roundup",
        "Cổ phiếu cần quan tâm ngày 25/12: SMC, BID, VSC, BSI",
        "tinnhanhchungkhoan.vn",
        ts + 300,
        bid_body,
        frozenset({"SMC", "BID", "VSC", "BSI"}),
    )

    # 3A + natural doc_key: two coverages citing the exact same Board Resolution number of the same issuer merge cleanly,
    # while distinct issuers/provinces sharing sequence numbers (`01/2026/NQ-HĐQT`, `15/2026/QĐ-UBND`) stay separate.
    res_body_1 = ("Hội đồng quản trị Tập đoàn Vingroup thông qua Nghị quyết số 125/2026/NQ-HĐQT về phương án góp vốn thành lập công ty con mới trong lĩnh vực hạ tầng năng lượng sạch. " * 3)
    res_body_2 = ("Theo công bố thông tin từ Vingroup, doanh nghiệp đã ban hành Nghị quyết số 125/2026/NQ-HĐQT phê duyệt việc góp vốn mở rộng mảng năng lượng tại khu vực phía Bắc. " * 3)
    l_res_1 = sc.make_doc("lr1", "VIC: Nghị quyết số 125/2026/NQ-HĐQT về việc góp vốn lập công ty con", "vietstock.vn", ts, res_body_1, frozenset({"VIC"}))
    l_res_2 = sc.make_doc("lr2", "Vingroup thông qua Nghị quyết 125/2026/NQ-HĐQT mở rộng mảng năng lượng", "cafef.vn", ts + 600, res_body_2, frozenset({"VIC"}))

    mbb_01 = sc.make_doc(
        "mbb_01",
        "MBB: Nghị quyết số 01/2026/NQ-HĐQT về kế hoạch tín dụng",
        "vietstock.vn",
        ts,
        "Ngân hàng Quân Đội công bố Nghị quyết số 01/2026/NQ-HĐQT phê duyệt chỉ tiêu tăng trưởng năm. " * 4,
        frozenset({"MBB"}),
    )
    msn_01 = sc.make_doc(
        "msn_01",
        "Tập đoàn Masan công bố Nghị quyết số 01/2026/NQ-HĐQT phát hành trái phiếu",
        "vneconomy.vn",
        ts + 3600,
        "HĐQT Tập đoàn Masan thông qua Nghị quyết số 01/2026/NQ-HĐQT huy động vốn trái phiếu doanh nghiệp. " * 4,
        frozenset(),
    )
    hn_15 = sc.make_doc(
        "hn_15",
        "Hà Nội ban hành Quyết định số 15/2026/QĐ-UBND phê duyệt dự án cầu vượt",
        "cafef.vn",
        ts,
        "Ủy ban nhân dân thành phố Hà Nội ký Quyết định số 15/2026/QĐ-UBND đầu tư nút giao thông cửa ngõ thủ đô. " * 4,
        frozenset(),
    )
    dn_15 = sc.make_doc(
        "dn_15",
        "Đà Nẵng ban hành Quyết định số 15/2026/QĐ-UBND điều chỉnh quy hoạch cảng",
        "vneconomy.vn",
        ts + 1800,
        "Ủy ban nhân dân thành phố Đà Nẵng ký Quyết định số 15/2026/QĐ-UBND phát triển hạ tầng logistics cảng biển. " * 4,
        frozenset(),
    )

    members = sc.build_clusters([
        g_pnj, g_sjc, m_idx, m_fgn, c_credit, c_fx, b_single, b_roundup,
        l_res_1, l_res_2, mbb_01, msn_01, hn_15, dn_15,
    ])
    by_id = {m["article_id"]: m for m in members}

    assert by_id["g1"]["cluster_id"] != by_id["g2"]["cluster_id"]
    assert by_id["m1"]["cluster_id"] != by_id["m2"]["cluster_id"]
    assert by_id["c1"]["cluster_id"] != by_id["c2"]["cluster_id"]
    assert by_id["b_single"]["cluster_id"] != by_id["b_roundup"]["cluster_id"]
    assert by_id["lr1"]["cluster_id"] == by_id["lr2"]["cluster_id"]
    assert by_id["mbb_01"]["cluster_id"] != by_id["msn_01"]["cluster_id"]
    assert by_id["hn_15"]["cluster_id"] != by_id["dn_15"]["cluster_id"]
    assert len({m["cluster_id"] for m in members}) == 13


def test_rolling_window_preserves_stable_cluster_id_and_exact_n_members(tmp_path: Path) -> None:
    """Sliding clustering windows preserve existing cluster_id and keep n_members drift at zero."""
    db_path = tmp_path / "monocle.db"
    ArticleStore(db_path)

    shared = (
        "Hòa Phát chính thức vận hành phân kỳ đầu tiên của khu liên hợp gang thép Dung Quất giai đoạn mới "
        "với sản lượng thép cuộn cán nóng cung ứng cho thị trường nội địa và xuất khẩu tăng trưởng rõ rệt. " * 4
    )
    conn = sqlite3.connect(db_path)
    with conn:
        _insert_raw_article(
            conn, "d1_art",
            title="Hòa Phát vận hành phân kỳ mới dự án Dung Quất",
            pub_at="2026-12-21T09:00:00+07:00",
            fetched_at="2026-12-21T09:05:00+07:00",
            domain="cafef.vn",
            body=shared,
            symbols="HPG",
        )
        _insert_raw_article(
            conn, "d2_art",
            title="Hòa Phát đưa phân kỳ mới dự án Dung Quất vào hoạt động",
            pub_at="2026-12-22T10:00:00+07:00",
            fetched_at="2026-12-22T10:05:00+07:00",
            domain="vietstock.vn",
            body=shared,
            symbols="HPG",
        )
    sc.run(conn, days=2, today=datetime(2026, 12, 22, 18, 0, tzinfo=VN_TZ))

    cid_initial = conn.execute("SELECT cluster_id FROM cluster_members WHERE article_id = 'd1_art'").fetchone()[0]
    cid_d2 = conn.execute("SELECT cluster_id FROM cluster_members WHERE article_id = 'd2_art'").fetchone()[0]
    assert cid_initial == cid_d2

    with conn:
        _insert_raw_article(
            conn, "d3_art",
            title="Dự án Dung Quất phân kỳ mới của Hòa Phát chính thức chạy thương mại",
            pub_at="2026-12-23T08:30:00+07:00",
            fetched_at="2026-12-23T08:35:00+07:00",
            domain="vneconomy.vn",
            body=shared,
            symbols="HPG",
        )

    # Run on 2026-12-23 with days=2 -> scope covers 12-22 and 12-23 only (d1_art on 12-21 ages out of window!).
    sc.run(conn, days=2, today=datetime(2026, 12, 23, 18, 0, tzinfo=VN_TZ))

    cids = dict(conn.execute("SELECT article_id, cluster_id FROM cluster_members").fetchall())
    row = conn.execute("SELECT n_members, n_sources FROM story_clusters WHERE cluster_id = ?", (cid_initial,)).fetchone()
    conn.close()

    assert cids == {"d1_art": cid_initial, "d2_art": cid_initial, "d3_art": cid_initial}
    assert row == (3, 3)


def test_clean_bad_story_clusters_splits_invalid_copies_and_queues_reanalysis(tmp_path: Path) -> None:
    """clean_bad_story_clusters repairs rollup drift, detaches invalid CBTT copies, and queues reanalysis."""
    db_path = tmp_path / "monocle.db"
    ArticleStore(db_path)

    stub = "Tài liệu đính kèm thông báo giao dịch cổ phiếu của người nội bộ trên cổng thông tin Sở Giao dịch."
    conn = sqlite3.connect(db_path)
    with conn:
        _insert_raw_article(conn, "src_cbtt", title="MBB: Giao dịch cổ phiếu ông Lê Văn A", pub_at="2026-12-24T09:00:00+07:00", fetched_at="2026-12-24T09:01:00+07:00", body=stub, symbols="MBB")
        _insert_raw_article(conn, "bad_copy", title="TCB: Giao dịch cổ phiếu bà Phạm Thị B", pub_at="2026-12-24T09:10:00+07:00", fetched_at="2026-12-24T09:11:00+07:00", body=stub, symbols="TCB")
        conn.execute(
            "INSERT INTO story_clusters (cluster_id, canonical_id, n_members, n_sources) VALUES ('S7abff5f7ddad', 'src_cbtt', 99, 5)"
        )
        conn.execute(
            "INSERT INTO cluster_members (article_id, cluster_id, role, method, score, evidence) VALUES ('src_cbtt', 'S7abff5f7ddad', 'canonical', 'single', 1.0, '{}')"
        )
        conn.execute(
            "INSERT INTO cluster_members (article_id, cluster_id, role, method, score, evidence) VALUES ('bad_copy', 'S7abff5f7ddad', 'copy', 'sha', 1.0, ?)",
            (json.dumps({"inherit_from": "src_cbtt"}),),
        )
        conn.execute(
            "INSERT INTO l1_outputs (article_id, l1_source, output_json, dod_pass, created_at) "
            "VALUES ('bad_copy', 'inherited', '{}', 1, '2026-12-24T09:15:00+07:00')"
        )
    conn.close()

    dry = cleaner.audit_and_clean_clusters(db_path, apply=False)
    assert dry["mode"] == "dry_run"
    assert dry["drift_clusters"] == 1
    assert dry["invalid_copies"] == 1
    assert dry["inherited_reanalysis_candidates"] == 1

    applied = cleaner.audit_and_clean_clusters(db_path, apply=True)
    assert applied["mode"] == "apply"
    assert applied["reanalysis_queued"] == 1

    after = cleaner.audit_and_clean_clusters(db_path, apply=False)
    assert after["drift_clusters"] == 0
    assert after["invalid_copies"] == 0
    assert after["polluted_cluster_members"] == 0

    conn = sqlite3.connect(db_path)
    queued = conn.execute("SELECT article_id, batch_tag FROM reanalysis_requests").fetchall()
    conn.close()
    assert queued == [("bad_copy", "chot1-p1-fixed-cbtt")]


def test_prepare_con1_gold_sample_stratifies_with_blank_human_labels(tmp_path: Path) -> None:
    """prepare_con1_gold_sample creates a stratified human review worksheet without fabricating ground truth."""
    inp = tmp_path / "candidates.json"
    out = tmp_path / "con1_worksheet.json"
    candidates = [
        {"article_id": f"a_{i}", "source_domain": "cafef.vn" if i % 2 == 0 else "vietstock.vn",
         "published_at": f"2026-12-24T0{i}:00:00+07:00", "title": f"Tiêu đề bài {i}",
         "summary": f"Tóm tắt {i}", "sentiment": "positive", "time_sensitivity": "urgent" if i < 3 else "today",
         "entities": ["TICKER:HPG"]}
        for i in range(1, 9)
    ]
    inp.write_text(json.dumps(candidates, ensure_ascii=False), encoding="utf-8")
    rc = con1_prep.main(["--input-json", str(inp), "--out", str(out), "--limit", "4"])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema"] == "con1-human-review/1"
    assert payload["count"] == 4
    domains = {item["source_domain"] for item in payload["items"]}
    assert domains == {"cafef.vn", "vietstock.vn"}
    assert all(
        item["human_sentiment"] is None and item["human_time_sensitivity"] is None and item["human_tickers"] is None
        for item in payload["items"]
    )


def test_signals_trade_date_skips_after_atc_weekends_and_hose_holidays() -> None:
    """signals.trade_date_of aligns post-14:45 and HOSE holiday timestamps to the next open session."""
    holidays = load_holidays()
    assert len(holidays) >= 15
    # 2026-04-29 15:00 ICT -> after 14:45 ATC; Apr 30 & May 1 are HOSE holidays; May 2-3 weekend -> May 4.
    dt_apr = datetime.fromisoformat("2026-04-29T15:00:00+07:00")
    assert trade_date_of(dt_apr, holidays=holidays).isoformat() == "2026-05-04"
    # 2026-08-28 15:10 ICT (Friday after ATC) -> Aug 29-30 weekend, Aug 31 + Sep 1-2 National Day holidays -> Sep 3.
    dt_aug = datetime.fromisoformat("2026-08-28T15:10:00+07:00")
    assert trade_date_of(dt_aug, holidays=holidays).isoformat() == "2026-09-03"


def test_excel_delivery_adds_leading_event_sheet_and_suppresses_sameday_copies(tmp_path: Path) -> None:
    """Excel deliverable leads with Sự kiện Watchlist (richest+latest+framing) while keeping flat Watchlist News active."""
    db_path = tmp_path / "monocle.db"
    store = ArticleStore(db_path)

    entities = [
        {"entity_id": "TICKER:HPG", "type": "TICKER", "code": "HPG", "canonical_name": "Hòa Phát",
         "aliases": ["HPG", "Hòa Phát"], "attributes": {}, "sources": []},
        {"entity_id": "TICKER:AAA", "type": "TICKER", "code": "AAA", "canonical_name": "An Phát",
         "aliases": ["AAA"], "attributes": {}, "sources": []},
    ]
    reg = EntityRegistry(entities, {"AnPT": {"TICKER:HPG"}})

    l1_hpg = json.dumps({
        "entities": [{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}],
        "processing_metadata": {"agent_provider": "agy", "model_used": "m"},
    })
    l1_hpg_plus_bystander = json.dumps({
        "entities": [
            {"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"},
            {"entity_id": "TICKER:AAA", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"},
        ],
        "processing_metadata": {"agent_provider": "agy", "model_used": "m"},
    })

    conn = sqlite3.connect(db_path)
    with conn:
        _insert_raw_article(conn, "ev_flash", title="HPG báo lãi quý 4 vượt kế hoạch", pub_at="2026-12-25T08:00:00+07:00", fetched_at="2026-12-25T08:02:00+07:00", domain="cafef.vn")
        _insert_raw_article(conn, "ev_deep", title="Phân tích chi tiết biên lợi nhuận HPG quý 4 và triển vọng HRC", pub_at="2026-12-25T10:30:00+07:00", fetched_at="2026-12-25T10:35:00+07:00", domain="vietstock.vn")
        _insert_raw_article(conn, "ev_copy", title="HPG báo lãi quý 4 vượt kế hoạch", pub_at="2026-12-25T11:00:00+07:00", fetched_at="2026-12-25T11:05:00+07:00", domain="ndh.vn")
        _insert_raw_article(conn, "ev_latest", title="HPG cập nhật thêm tiến độ tiêu thụ HRC tháng 12", pub_at="2026-12-25T14:15:00+07:00", fetched_at="2026-12-25T14:20:00+07:00", domain="vneconomy.vn")

        for aid, l1_doc, summ, impl, sent in [
            ("ev_flash", l1_hpg_plus_bystander, "Tóm tắt tin nhanh buổi sáng.", "Hàm ý ngắn.", "positive"),
            (
                "ev_deep",
                l1_hpg,
                "Tóm tắt phân tích chuyên sâu đầy đủ nhất về biên lợi nhuận gộp và sản lượng tiêu thụ thép cuộn cán nóng quý 4 của Hòa Phát.",
                "Hàm ý dòng tiền hoạt động cải thiện rõ rệt nhờ công suất lò cao Dung Quất duy trì tối đa.",
                "positive",
            ),
            ("ev_copy", l1_hpg, "Tóm tắt tin nhanh buổi sáng.", "Hàm ý ngắn.", "positive"),
            ("ev_latest", l1_hpg, "Cập nhật buổi chiều: đơn hàng xuất khẩu HRC tháng 12 tăng thêm 18%.", "Hàm ý bổ sung đơn hàng mới.", "neutral"),
        ]:
            conn.execute(
                "INSERT INTO l1_outputs (article_id, l1_source, output_json, dod_pass, created_at) "
                "VALUES (?, 'agent', ?, 1, '2026-12-25T14:25:00+07:00')",
                (aid, l1_doc),
            )
            ag_doc = json.dumps({
                "summary": summ,
                "key_points": ["Ý chính 1", "Ý chính 2"],
                "implication": impl,
                "sentiment": sent,
                "time_sensitivity": "urgent",
                "processing_metadata": {"agent_provider": "agy", "model_used": "m"},
            }, ensure_ascii=False)
            conn.execute(
                "INSERT INTO agent_outputs (article_id, raw_sha256, model_used, agent_provider, output_json, dod_pass, created_at) "
                "VALUES (?, ?, 'm', 'agy', ?, 1, '2026-12-25T14:25:00+07:00')",
                (aid, f"sha_{aid}", ag_doc),
            )

        conn.execute("INSERT INTO story_clusters (cluster_id, canonical_id, n_members, n_sources) VALUES ('S_hpg_q4', 'ev_flash', 4, 4)")
        conn.execute("INSERT INTO cluster_members (article_id, cluster_id, role, method) VALUES ('ev_flash', 'S_hpg_q4', 'canonical', 'shingle')")
        conn.execute("INSERT INTO cluster_members (article_id, cluster_id, role, method) VALUES ('ev_deep', 'S_hpg_q4', 'candidate', 'shingle')")
        conn.execute("INSERT INTO cluster_members (article_id, cluster_id, role, method) VALUES ('ev_copy', 'S_hpg_q4', 'copy', 'sha')")
        conn.execute("INSERT INTO cluster_members (article_id, cluster_id, role, method) VALUES ('ev_latest', 'S_hpg_q4', 'candidate', 'shingle')")
    conn.close()

    out_root = tmp_path / "output"
    writer = UserOutputWriter(store, reg, output_root=out_root, enabled={"AnPT"})
    counts = writer.write(date="2026-12-25", write_master=False, force=True)

    # Same-day verbatim copy row `ev_copy` is suppressed in flat Watchlist News (4 - 1 = 3 rows).
    assert counts["AnPT"] == 3
    xlsx_path = out_root / "AnPT" / "2026-12-25.xlsx"
    wb = openpyxl.load_workbook(xlsx_path)
    assert wb.sheetnames[0] == "Sự kiện Watchlist"
    assert wb.active.title == "Watchlist News"

    ev_ws = wb["Sự kiện Watchlist"]
    assert ev_ws.max_row == 2
    ev_values = [ev_ws.cell(row=2, column=col).value for col in range(1, 16)]
    # Core-Consensus drops AAA (only 1/3 non-copy members) while keeping HPG (3/3).
    assert ev_values[2] == "HPG"
    assert "Phân tích chi tiết biên lợi nhuận HPG" in str(ev_values[3])
    assert "(mixed)" in str(ev_values[5])
    assert ev_values[6] == 3  # 3 independent non-copy domains (cafef, vietstock, vneconomy)
    assert ev_values[7] == 4  # 4 total articles including ndh.vn copy
    assert "biên lợi nhuận gộp" in str(ev_values[9])
    assert "Cập nhật buổi chiều" in str(ev_values[10])
    assert "vietstock.vn" in str(ev_values[11]) and "vneconomy.vn" in str(ev_values[11])

    flat_ws = wb["Watchlist News"]
    assert flat_ws.max_row == 4  # 1 header + 3 non-copy rows
    flat_sources = [str(flat_ws.cell(row=r, column=10).value) for r in range(2, 5)]
    assert any("(+1 đăng lại)" in s for s in flat_sources)


def test_watchlist_telegram_alerts_enforce_isolation_cap_correction_and_filters(tmp_path: Path) -> None:
    """Subscriber watchlist push enforces PR_BRANDING/CODE_ONLY filters, session caps, and correction re-alerts."""
    assert parse_subscriber_chat_map("AnPT:123456,Other:789") == {"AnPT": "123456", "Other": "789"}

    entities = [
        {"entity_id": "TICKER:HPG", "type": "TICKER", "code": "HPG", "canonical_name": "Hòa Phát",
         "aliases": ["HPG"], "attributes": {}, "sources": []},
        {"entity_id": "TICKER:VCB", "type": "TICKER", "code": "VCB", "canonical_name": "Vietcombank",
         "aliases": ["VCB"], "attributes": {}, "sources": []},
        {"entity_id": "TICKER:FPT", "type": "TICKER", "code": "FPT", "canonical_name": "FPT",
         "aliases": ["FPT"], "attributes": {}, "sources": []},
    ]
    subs_dir = tmp_path / "subs"
    subs_dir.mkdir()
    (subs_dir / "manifest.yaml").write_text("enabled: true\ndefault: true\nusers:\n  AnPT: true\n", encoding="utf-8")
    reg = EntityRegistry(entities, {"AnPT": {"TICKER:HPG", "TICKER:VCB", "TICKER:FPT"}})

    master_db = tmp_path / "news_research_master.db"
    mconn = master_mod.open_master(master_db)
    now = datetime(2026, 12, 25, 10, 0, tzinfo=VN_TZ)

    def _add_master_art(aid: str, title: str, eid: str, *, pub_ts: str = "2026-12-25T09:30:00+07:00", prov: str = "BOTH", cats: str = "", sid: str | None = None, sync_ts: str = "2026-12-25T09:50:00+07:00") -> None:
        mconn.execute(
            """
            INSERT INTO articles (
                article_id, url, title, source_domain, published_at, fetched_at, published_date,
                summary, key_points_json, implication, sentiment, time_sensitivity, citations_json,
                symbols, categories, raw_sha256, analysis_provider, analysis_model, analysis_at,
                entity_at, entity_source, inherited_from, src_agent_output_id, src_l1_output_id,
                gate_version, synced_at
            ) VALUES (?, ?, ?, 'cafef.vn', ?, '2026-12-25T09:35:00+07:00', '2026-12-25',
                      'Tóm tắt sự kiện trọng yếu.', '["Ý 1"]', 'Hàm ý tác động trực tiếp.', 'positive', 'urgent',
                      '["Trích dẫn"]', '', ?, ?, 'agy', 'm', '2026-12-25T09:45:00+07:00',
                      '2026-12-25T09:45:00+07:00', 'agent', NULL, 1, 1, 'research-gate/1', ?)
            """,
            (aid, f"https://cafef.vn/{aid}", title, pub_ts, cats, f"sha_{aid}", sync_ts),
        )
        mconn.execute(
            "INSERT INTO article_entities (article_id, entity_id, type, in_list, ordinal, role, provenance) VALUES (?, ?, 'TICKER', 1, 0, 'primary', ?)",
            (aid, eid, prov),
        )
        if sid:
            mconn.execute(
                "INSERT OR REPLACE INTO article_story (article_id, story_id, story_role, n_sources) VALUES (?, ?, 'canonical', 2)",
                (aid, sid),
            )

    _add_master_art("a_pr", "HPG nhận giải thưởng thương hiệu", "TICKER:HPG", pub_ts="2026-12-25T09:20:00+07:00", cats="ek:PR_BRANDING", sid="s_pr")
    _add_master_art("a_code", "Bài chỉ khớp từ khoá máy móc", "TICKER:HPG", pub_ts="2026-12-25T09:25:00+07:00", prov="CODE_ONLY", sid="s_code")
    _add_master_art("a_ok1", "HPG công bố kết quả kinh doanh đột biến", "TICKER:HPG", pub_ts="2026-12-25T09:30:00+07:00", sid="s_ok1")
    _add_master_art("a_ok2", "VCB: Nghị quyết chia cổ tức đặc biệt", "TICKER:VCB", pub_ts="2026-12-25T09:31:00+07:00", sid="s_ok2")
    _add_master_art("a_cap3", "FPT ký hợp đồng AI quy mô lớn", "TICKER:FPT", pub_ts="2026-12-25T09:32:00+07:00", sid="s_cap3")
    mconn.commit()

    sent_msgs: list[tuple[str, str]] = []

    class _FakeTG:
        def send(self, chat_id: str, text: str) -> int:
            sent_msgs.append((str(chat_id), text))
            return len(sent_msgs)

    ops = OpsStore(tmp_path / "ops.db")
    res1 = dispatch_watchlist_alerts(
        ops,
        cfg={"enabled": True, "max_per_session": 2, "re_alert_on_correction": True},
        secrets={"NEWS_SCAPE_SUB_TG_CHAT_MAP": "AnPT:998877"},
        master_db=master_db,
        reg=reg,
        tg_client=_FakeTG(),
        subscriptions_dir=subs_dir,
        now=now,
    )
    # PR_BRANDING, CODE_ONLY, and 3rd story exceeding max_per_session=2 are skipped -> exactly 2 sent.
    assert res1["sent"] == 2
    assert all(chat == "998877" for chat, _ in sent_msgs)
    assert any("HPG" in text for _, text in sent_msgs)
    assert any("VCB" in text for _, text in sent_msgs)

    # Idempotent rerun sends 0.
    res_dup = dispatch_watchlist_alerts(
        ops,
        cfg={"enabled": True, "max_per_session": 2, "re_alert_on_correction": True},
        secrets={"NEWS_SCAPE_SUB_TG_CHAT_MAP": "AnPT:998877"},
        master_db=master_db,
        reg=reg,
        tg_client=_FakeTG(),
        subscriptions_dir=subs_dir,
        now=now,
    )
    assert res_dup["sent"] == 0

    # Official correction on s_ok1 bypasses normal session cap and sends [ĐÍNH CHÍNH WATCHLIST] once.
    _add_master_art(
        "a_corr",
        "HPG: Đính chính số liệu kết quả kinh doanh quý 4",
        "TICKER:HPG",
        sid="s_ok1",
        sync_ts="2026-12-25T10:05:00+07:00",
    )
    mconn.commit()
    mconn.close()

    res_corr = dispatch_watchlist_alerts(
        ops,
        cfg={"enabled": True, "max_per_session": 2, "re_alert_on_correction": True},
        secrets={"NEWS_SCAPE_SUB_TG_CHAT_MAP": "AnPT:998877"},
        master_db=master_db,
        reg=reg,
        tg_client=_FakeTG(),
        subscriptions_dir=subs_dir,
        now=now + timedelta(minutes=10),
    )
    assert res_corr["sent"] == 1
    assert "[ĐÍNH CHÍNH WATCHLIST]" in sent_msgs[-1][1]


    # Transient Telegram failure does not advance watermark; subsequent retry succeeds without dropping alerts.
    mconn2 = master_mod.open_master(master_db)
    mconn2.execute(
        """
        INSERT INTO articles (
            article_id, url, title, source_domain, published_at, fetched_at, published_date,
            summary, key_points_json, implication, sentiment, time_sensitivity, citations_json,
            symbols, categories, raw_sha256, analysis_provider, analysis_model, analysis_at,
            entity_at, entity_source, inherited_from, src_agent_output_id, src_l1_output_id,
            gate_version, synced_at
        ) VALUES ('a_retry', 'https://cafef.vn/r', 'VCB: Đính chính nghị quyết cổ tức', 'cafef.vn',
                  '2026-12-25T10:15:00+07:00', '2026-12-25T10:16:00+07:00', '2026-12-25',
                  'Tóm tắt đính chính.', '["Ý 1"]', 'Hàm ý đính chính.', 'neutral', 'urgent',
                  '["Trích dẫn"]', '', '', 'sha_retry', 'agy', 'm', '2026-12-25T10:17:00+07:00',
                  '2026-12-25T10:17:00+07:00', 'agent', NULL, 1, 1, 'research-gate/1', '2026-12-25T10:18:00+07:00')
        """
    )
    mconn2.execute(
        "INSERT INTO article_entities (article_id, entity_id, type, in_list, ordinal, role, provenance) "
        "VALUES ('a_retry', 'TICKER:VCB', 'TICKER', 1, 0, 'primary', 'BOTH')"
    )
    mconn2.execute(
        "INSERT OR REPLACE INTO article_story (article_id, story_id, story_role, n_sources) "
        "VALUES ('a_retry', 's_ok2', 'canonical', 2)"
    )
    mconn2.commit()
    mconn2.close()

    class _FlakyTG:
        def send(self, _chat_id: str, _text: str) -> int:
            raise RuntimeError("transient network timeout")

    res_fail = dispatch_watchlist_alerts(
        ops,
        cfg={"enabled": True, "max_per_session": 2, "re_alert_on_correction": True},
        secrets={"NEWS_SCAPE_SUB_TG_CHAT_MAP": "AnPT:998877"},
        master_db=master_db,
        reg=reg,
        tg_client=_FlakyTG(),
        subscriptions_dir=subs_dir,
        now=now + timedelta(minutes=25),
    )
    assert res_fail["status"] == "partial_error" and res_fail["sent"] == 0 and res_fail["send_failures"] == 1

    res_recovered = dispatch_watchlist_alerts(
        ops,
        cfg={"enabled": True, "max_per_session": 2, "re_alert_on_correction": True},
        secrets={"NEWS_SCAPE_SUB_TG_CHAT_MAP": "AnPT:998877"},
        master_db=master_db,
        reg=reg,
        tg_client=_FakeTG(),
        subscriptions_dir=subs_dir,
        now=now + timedelta(minutes=26),
    )
    assert res_recovered["status"] == "ok" and res_recovered["sent"] == 1


def test_plugin_sql_allowlist_blocks_redteam_file_reads_and_bypasses() -> None:
    """_validate_readonly_sql blocks C4 file-read functions, sniff_csv, parenthesized/comma scans, and $$ literals."""
    lc._validate_readonly_sql("SELECT article_id, title FROM articles WHERE is_enriched LIMIT 5")
    lc._validate_readonly_sql("WITH s AS (SELECT story_key FROM articles) SELECT count(*) FROM s;")
    lc._validate_readonly_sql(
        "SELECT EXTRACT(YEAR FROM pub_date) AS y, count(*) FROM articles WHERE sentiment IN ('positive', 'neutral') GROUP BY 1"
    )

    blocked_queries = [
        "SELECT read_text('C:/Windows/win.ini')",
        'SELECT "read_text"(\'C:/Windows/win.ini\')',
        "SELECT Prompt FROM sniff_csv('C:/Windows/win.ini')",
        "SELECT * FROM glob('*')",
        "SELECT * FROM 'C:/Windows/win.ini'",
        "SELECT * FROM ('C:/path/secret.csv')",
        "SELECT b.* FROM (SELECT 1) a, 'C:/path/secret.parquet' b",
        "SELECT * FROM $$C:/path/secret.parquet$$",
        "SELECT a.* FROM articles a JOIN 'secret.parquet' b ON TRUE",
        "COPY(SELECT 1) TO 'out.csv'",
        "SELECT /* hidden */ * FROM duckdb_secrets()",
        "SELECT 1; DROP TABLE articles",
        "PRAGMA database_list",
        "EXPLAIN COPY articles TO 'x.csv'",
    ]
    for bad_sql in blocked_queries:
        with pytest.raises(ValueError, match="Chỉ cho phép truy vấn đọc dữ liệu"):
            lc._validate_readonly_sql(bad_sql)


def test_plugin_c1_c2_stage2a_stories_and_manifest_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify C1 is_enriched, C2 is_urgent, Stage-2A richest+latest stories, S1/S5/S6, and manifest cache."""
    pytest.importorskip("duckdb")
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    root = tmp_path / "lake"
    part_dir = root / "parquet" / "articles" / "year=2026" / "month=10"
    part_dir.mkdir(parents=True)
    (root / "_manifest").mkdir()

    rows = [
        # Unenriched placeholder (C1): empty summary with default neutral / today — must be excluded!
        {
            "article_id": "raw_1",
            "url": "https://x/raw_1",
            "title": "Bài thô chưa qua LLM",
            "source_domain": "cafef.vn",
            "published_at": "2026-10-06T07:00:00+07:00",
            "summary": "",
            "key_points": [],
            "implication": "",
            "sentiment": "neutral",
            "time_sensitivity": "today",
            "entities": ["TICKER:HPG [TICKER|primary|BOTH]"],
            "symbols": ["HPG"],
            "intent_source": "code",
            "first_seen_at": "2026-10-06T07:01:00+07:00",
            "published_at_precision": "datetime",
            "story_id": "S_raw",
            "story_role": "canonical",
            "story_n_sources": 1,
        },
        # Stage 2A story S_hpg: date-only copy stub + rich morning analysis + late afternoon update.
        {
            "article_id": "hpg_copy_midnight",
            "url": "https://x/copy",
            "title": "HPG công bố KQKD quý 3",
            "source_domain": "ndh.vn",
            "published_at": "2026-10-06T00:00:00+07:00",
            "summary": "Tin vắn sao chép.",
            "key_points": ["Ý ngắn"],
            "implication": "Hàm ý ngắn.",
            "sentiment": "positive",
            "time_sensitivity": "today",
            "entities": ["TICKER:HPG [TICKER|primary|BOTH]", "IND_GICS3:THEP [IND_GICS3|primary|BOTH]"],
            "symbols": ["HPG"],
            "intent_source": "BOTH:2",
            "first_seen_at": "2026-10-06T09:00:00+07:00",
            "published_at_precision": "date",
            "story_id": "S_hpg",
            "story_role": "copy",
            "story_n_sources": 3,
        },
        {
            "article_id": "hpg_rich",
            "url": "https://x/rich",
            "title": "Phân tích sâu lợi nhuận quý 3 của Hòa Phát",
            "source_domain": "vietstock.vn",
            "published_at": "2026-10-06T09:15:00+07:00",
            "summary": "Lợi nhuận sau thuế quý 3 của Hòa Phát tăng 45% nhờ sản lượng HRC Dung Quất đạt đỉnh.",
            "key_points": ["LNST +45%", "HRC đạt đỉnh"],
            "implication": "Biên lợi nhuận gộp hồi phục tích cực cho cả chuỗi thép xây dựng và HRC.",
            "sentiment": "positive",
            "time_sensitivity": "urgent",
            "entities": ["TICKER:HPG [TICKER|primary|BOTH]", "IND_GICS3:THEP [IND_GICS3|primary|BOTH]"],
            "symbols": ["HPG"],
            "intent_source": "BOTH:2",
            "first_seen_at": "2026-10-06T09:16:00+07:00",
            "published_at_precision": "datetime",
            "story_id": "S_hpg",
            "story_role": "canonical",
            "story_n_sources": 3,
        },
        {
            "article_id": "hpg_latest",
            "url": "https://x/latest",
            "title": "HPG bổ sung thông tin lịch chạy thử lò cao mới",
            "source_domain": "vneconomy.vn",
            "published_at": "2026-10-06T13:45:00+07:00",
            "summary": "Ban lãnh đạo cập nhật lò cao mới sẽ đốt lửa chạy thử vào cuối quý 4.",
            "key_points": ["Chạy thử cuối quý 4"],
            "implication": "Bổ sung động lực công suất năm tới.",
            "sentiment": "positive",
            "time_sensitivity": "today",
            "entities": ["TICKER:HPG [TICKER|primary|BOTH]", "IND_GICS3:THEP [IND_GICS3|primary|BOTH]"],
            "symbols": ["HPG"],
            "intent_source": "BOTH:2",
            "first_seen_at": "2026-10-06T13:50:00+07:00",
            "published_at_precision": "datetime",
            "story_id": "S_hpg",
            "story_role": "related",
            "story_n_sources": 3,
        },
    ]
    part_file = part_dir / "part-20261006.parquet"
    pq.write_table(pa.Table.from_pylist(rows), part_file)

    import hashlib as _hl
    part_bytes = part_file.read_bytes()
    manifest = {
        "schema": "news-research-production/1",
        "date_to": "2026-10-06",
        "updated_at": "2026-10-06T14:00:00+07:00",
        "obt_schema": "obt/2",
        "total_partitions": 1,
        "total_unique_articles": 4,
        "files": [{
            "path": "parquet/articles/year=2026/month=10/part-20261006.parquet",
            "sha256": _hl.sha256(part_bytes).hexdigest(),
            "size_bytes": len(part_bytes),
            "rows": 4,
        }],
    }
    (root / "_manifest" / "latest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert lpit.manifest_partition_sig(root) is not None

    monkeypatch.setenv("NEWS_LAKEHOUSE_CACHE_DIR", str(tmp_path / "lhcache"))
    c1 = lc.NewsLakehouseClient(root=root, master_db=None, cache=True)
    assert c1.cache_hit is False

    # C1: raw_1 (empty summary) is excluded from pulse, urgent, and sent_score.
    pulse = c1.sentiment_pulse(date_to="2026-10-06", days=5)
    assert pulse["latest"]["n_articles"] == 3
    assert pulse["latest"]["pos"] == 3 and pulse["latest"]["neu"] == 0
    assert pulse["latest"]["urgent"] == 1

    # C2: urgent_only filters strictly to urgent/urg (`hpg_rich` only).
    assert [r["article_id"] for r in c1.query_urgent(urgent_only=True)] == ["hpg_rich"]

    # Stage 2A story aggregation: richest non-copy (`hpg_rich`) wins summary; `hpg_latest` wins latest_title;
    # `n_independent_sources` == 2 (vietstock + vneconomy, excluding ndh.vn copy).
    tl = c1.timeline("HPG", date_from="2026-10-01", date_to="2026-10-06", grain="day")
    hpg_story = next(s for s in tl["stories"] if s["story_key"] == "S_hpg")
    assert hpg_story["article_id"] == "hpg_rich"
    assert "tăng 45%" in hpg_story["summary"]
    assert hpg_story["latest_article_id"] == "hpg_latest"
    assert "chạy thử lò cao" in hpg_story["latest_title"]
    assert hpg_story["n_sources"] == 3
    assert hpg_story["n_independent_sources"] == 2
    assert len(hpg_story["headlines"]) == 3

    # S1 + S5: stoplist rejects 3-char non-tickers; multi-ticker target and accented lookup work.
    assert c1.resolve_target("dau")["mode"] == "keyword"
    assert c1.resolve_target("PPI")["mode"] == "keyword"
    multi = c1.resolve_target("HPG,VCB")
    assert multi["mode"] == "multi" and multi["entities"] == ["TICKER:HPG", "TICKER:VCB"]
    assert c1.lookup_entities("thép")[0]["entity_id"] == "IND_GICS3:THEP"
    c1.con.close()

    # Second live session hits manifest-keyed cache; cutoff session hydrates from warm live cache.
    c2 = lc.NewsLakehouseClient(root=root, master_db=None, cache=True)
    assert c2.cache_hit is True
    c2.con.close()

    c_cut = lc.NewsLakehouseClient(root=root, master_db=None, cache=True, cutoff="2026-10-06T10:00")
    expected_cut_ids = {"raw_1", "hpg_copy_midnight", "hpg_rich"}
    assert {r["article_id"] for r in c_cut.query_custom_sql("SELECT article_id FROM articles")} == expected_cut_ids
    assert {r["article_id"] for r in c_cut.query_custom_sql("SELECT article_id FROM {articles}")} == expected_cut_ids
    assert {r["article_id"] for r in c_cut.query_custom_sql("SELECT article_id FROM raw_articles")} == expected_cut_ids
    assert c_cut._external_locked is True
    c_cut.con.close()

    c_cut_cold = lc.NewsLakehouseClient(root=root, master_db=None, cache=False, cutoff="2026-10-06T10:00")
    assert {r["article_id"] for r in c_cut_cold.query_custom_sql("SELECT article_id FROM {articles}")} == expected_cut_ids
    c_cut_cold.con.close()
