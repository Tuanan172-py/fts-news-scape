"""Kiểm thử M2 Layer 1: nâng cấp ADR-0024 trên Excel/Radar, manifest safety và daily_brief."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

import _userkit as k
from src.analytics import signals as sg
from src.export.daily_brief import (
    check_brief_dod,
    generate_briefs,
    pack_brief_context,
    render_deterministic_brief,
    synthesize_llm_brief,
)
from src.export.radar_sheet import RADAR_FIELDS, _next_session, radar_rows
from src.export.user_output import UserOutputWriter
from src.export.xlsx_delivery import CATALYST_SHEET_NAME
from src.users.compile import enabled_users, resolve_output_root, write_user_xlsx

DATE = "2026-08-18"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _seed_adr24_article(
    store,
    aid: str,
    *,
    title: str,
    entities: list[dict],
    event_kind: str,
    horizon: str = "act",
    time_sensitivity: str = "today",
    sentiment: str = "positive",
    catalyst_score: float | None = None,
    quant_facts: list[dict] | None = None,
    summary: str = "Tóm tắt phân tích độc lập về diễn biến doanh nghiệp trong kỳ báo cáo.",
    implication: str = "Doanh thu và dòng tiền dự kiến cải thiện rõ nét trong quý tới.",
    published: str = "2026-08-18T10:00:00+07:00",
    cluster_id: str | None = None,
    n_sources: int = 1,
) -> None:
    k.seed_article(store, aid, title=title, published=published)
    l1_out = {
        "l1_output_version": "1.0",
        "article_id": aid,
        "title": title,
        "recognized": True,
        "entities": entities,
        "categories": {"ticker_company": "done"},
        "citations": [{"source_span": title}],
        "confidence": 0.95,
        "processing_metadata": {
            "agent_provider": "antigravity",
            "model_used": "flash",
            "intent_source": {
                e["entity_id"]: e.get("provenance", "BOTH")
                for e in entities if e.get("entity_id")
            },
        },
    }
    store.insert_l1_output({
        "article_id": aid,
        "output_json": json.dumps(l1_out, ensure_ascii=False),
        "recognized": 1,
        "agent_provider": "antigravity",
        "model_used": "flash",
        "confidence": 0.95,
        "dod_pass": 1,
        "dod_reasons": "[]",
        "created_at": published,
    })
    ag_out = {
        "article_id": aid,
        "summary": summary,
        "key_points": ["Luận điểm độc lập 1 về doanh thu", "Luận điểm độc lập 2 về biên lợi nhuận"],
        "implication": implication,
        "sentiment": sentiment,
        "time_sensitivity": time_sensitivity,
        "event_kind": event_kind,
        "horizon": horizon,
        "quant_facts": quant_facts or [],
        "citations": ["Đoạn trích dẫn kiểm chứng đủ dài hơn hai mươi ký tự."],
    }
    if catalyst_score is not None:
        ag_out["catalyst_score"] = catalyst_score
    store.insert_agent_output({
        "article_id": aid,
        "raw_sha256": f"sha_{aid}",
        "work_item_id": 1,
        "output_json": json.dumps(ag_out, ensure_ascii=False),
        "agent_provider": "antigravity",
        "model_used": "flash",
        "confidence": 0.92,
        "dod_pass": 1,
        "dod_reasons": "[]",
        "created_at": published,
    })
    if cluster_id:
        conn = store.connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO story_clusters (cluster_id, canonical_id, n_members, n_sources) "
                "VALUES (?,?,?,?)",
                (cluster_id, aid, n_sources, n_sources),
            )
            conn.execute(
                "INSERT OR REPLACE INTO cluster_members (article_id, cluster_id, role, method, score) "
                "VALUES (?,?,?,?,?)",
                (aid, cluster_id, "canonical", "shingle", 0.95),
            )
            conn.commit()
        finally:
            conn.close()


def test_adr24_excel_columns_sort_pr_demotion_and_catalyst_sheet(tmp_path):
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    _seed_adr24_article(
        store,
        "pr_1",
        title="Hòa Phát tài trợ chương trình cộng đồng",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        event_kind="PR_CSR",
        horizon="info",
        time_sensitivity="urgent",
        catalyst_score=0.05,
        published="2026-08-18T15:00:00+07:00",
    )
    _seed_adr24_article(
        store,
        "earn_1",
        title="Hòa Phát báo lãi quý III tăng 32%",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        event_kind="EARN",
        horizon="act",
        time_sensitivity="today",
        catalyst_score=0.92,
        quant_facts=[{"metric": "NPAT", "value_span": "3.450 tỷ đồng", "delta": "+32%"}],
        published="2026-08-18T09:00:00+07:00",
        cluster_id="clu_earn_1",
        n_sources=4,
    )

    counts = UserOutputWriter(store, reg, output_root=tmp_path / "out").write(date=DATE)
    assert counts == {"AnPT": 2}

    xlsx_path = tmp_path / "out" / "AnPT" / f"{DATE}.xlsx"
    rows = k.read_delivery(xlsx_path)
    assert [r["article_id"] for r in rows] == ["earn_1", "pr_1"]
    assert rows[0]["event_kind"] == "EARN"
    assert rows[0]["horizon"] == "act"
    assert rows[0]["catalyst_score"] == "0.92"
    assert rows[0]["ent_sentiment"] == "HPG:+"
    assert "NPAT: 3.450 tỷ đồng (+32%)" in rows[0]["quant_facts"]
    assert rows[0]["story_n_sources"] == "4"

    wb = load_workbook(xlsx_path, read_only=True)
    try:
        assert CATALYST_SHEET_NAME in wb.sheetnames
        cat_rows = list(wb[CATALYST_SHEET_NAME].iter_rows(values_only=True))
        assert len(cat_rows) == 2  # header + earn_1 (PR_CSR không vào catalyst sheet)
    finally:
        wb.close()

    with open(tmp_path / "out" / "_master" / f"{DATE}.csv", encoding="utf-8-sig", newline="") as fh:
        master_rows = list(csv.DictReader(fh))
    assert "quant_facts_json" in master_rows[0]
    earn_master = next(r for r in master_rows if r["article_id"] == "earn_1")
    assert earn_master["story_id"] == "clu_earn_1"
    assert json.loads(earn_master["quant_facts_json"])[0]["metric"] == "NPAT"


def test_exclude_pr_csr_and_mention_code_only_filtering(tmp_path):
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG", "TICKER:VCB"}})

    _seed_adr24_article(
        store,
        "a_code_only",
        title="Tin nhắc từ khóa máy móc HPG",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "CODE_ONLY"}],
        event_kind="OPS_PROJ",
    )
    _seed_adr24_article(
        store,
        "a_mentioned",
        title="HPG được nhắc phụ trong bài",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "mentioned", "provenance": "BOTH"}],
        event_kind="OPS_PROJ",
    )
    _seed_adr24_article(
        store,
        "a_pr",
        title="VCB trao học bổng",
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH"}],
        event_kind="PR_CSR",
    )
    _seed_adr24_article(
        store,
        "a_valid",
        title="VCB công bố cổ tức",
        entities=[{"entity_id": "TICKER:VCB", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "LLM_ONLY"}],
        event_kind="DIV_CAP",
        catalyst_score=0.88,
    )

    # Mặc định: loại mentioned + CODE_ONLY, vẫn giữ PR_CSR nhưng xếp cuối
    UserOutputWriter(store, reg, output_root=tmp_path / "out_default").write(date=DATE)
    rows_default = k.read_delivery(tmp_path / "out_default" / "AnPT" / f"{DATE}.xlsx")
    assert [r["article_id"] for r in rows_default] == ["a_valid", "a_pr"]

    # include_mentions=True + exclude_pr_csr=True
    UserOutputWriter(
        store,
        reg,
        output_root=tmp_path / "out_inc",
        include_mentions=True,
        exclude_pr_csr=True,
    ).write(date=DATE)
    rows_inc = k.read_delivery(tmp_path / "out_inc" / "AnPT" / f"{DATE}.xlsx")
    assert {r["article_id"] for r in rows_inc} == {"a_valid", "a_code_only", "a_mentioned"}


def test_radar_next_session_hose_holidays_and_pit_join(tmp_path):
    # 2026-04-29 (Thứ Tư) -> 2026-04-30 và 2026-05-01 là lễ HOSE, 02-03 cuối tuần -> 2026-05-04
    assert _next_session(date(2026, 4, 29)) == date(2026, 5, 4)

    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})
    k.seed_article(store, "a1", published="2026-08-18T09:00:00+07:00")
    k.seed_l1(store, "a1", ["TICKER:HPG"])
    conn = store._connect()
    try:
        sg.build_all(conn, today=date(2026, 8, 18), days=30)
        # Xoá bảng pit_features nếu đã được dựng sẵn để kiểm tra nhánh fallback thiếu bảng
        conn.execute("DROP TABLE IF EXISTS pit_features")
        conn.commit()
        rows_no_pit = radar_rows(conn, {"TICKER:HPG"}, DATE, registry=reg)
        assert len(rows_no_pit) == 1
        assert rows_no_pit[0]["code"] == "HPG"
        assert "max_catalyst_score" not in rows_no_pit[0]

        # Tạo bảng pit_features (kiểu M3) và kiểm tra left-join
        conn.execute(
            "CREATE TABLE pit_features ("
            "entity_id TEXT, trade_date TEXT, max_catalyst_score REAL, "
            "n_catalysts INTEGER, net_ent_sent REAL, PRIMARY KEY (entity_id, trade_date))"
        )
        conn.execute(
            "INSERT INTO pit_features VALUES ('TICKER:HPG', ?, 0.91, 2, 0.75)",
            (DATE,),
        )
        conn.commit()
        rows_with_pit = radar_rows(conn, {"TICKER:HPG"}, DATE, registry=reg)
        assert rows_with_pit[0]["max_catalyst_score"] == 0.91
        assert rows_with_pit[0]["n_catalysts"] == 2
        assert rows_with_pit[0]["net_ent_sent"] == 0.75
        assert [f[0] for f in RADAR_FIELDS[:3]] == ["trade_date", "entity_id", "n_articles"]
    finally:
        conn.close()


def test_compile_enabled_users_xlsm_and_resolve_output_root(tmp_path, monkeypatch):
    inp = tmp_path / "subs"
    inp.mkdir()
    write_user_xlsx(inp / "Macro_news.xlsx", {"tickers": ["HPG"]})
    (inp / "Macro_news.xlsx").rename(inp / "Macro_news.xlsm")
    (inp / "manifest.yaml").write_text("enabled: false\nusers:\n  Macro: true\n", encoding="utf-8")
    assert enabled_users(inp) == set()

    (inp / "manifest.yaml").write_text("enabled: true\ndefault: false\nusers:\n  Macro: true\n", encoding="utf-8")
    assert enabled_users(inp) == {"Macro"}

    explicit = tmp_path / "custom_out"
    assert resolve_output_root(explicit) == explicit

    monkeypatch.setenv("NEWS_SCAPE_PUBLISH_DIR", str(tmp_path / "pub"))
    assert resolve_output_root() == tmp_path / "pub" / "users" / "output"

    monkeypatch.delenv("NEWS_SCAPE_PUBLISH_DIR")
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data_dir"))
    assert resolve_output_root() == tmp_path / "data_dir" / "users" / "output"


def test_daily_brief_pack_deterministic_llm_dod_and_fallback(tmp_path):
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG", "ASSET_CLASS:VANG"}})

    _seed_adr24_article(
        store,
        "art_hpg_1",
        title="Hòa Phát công bố doanh thu đạt 36.200 tỷ đồng",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH", "ent_sentiment": "positive"}],
        event_kind="EARN",
        horizon="act",
        time_sensitivity="urgent",
        catalyst_score=0.95,
        quant_facts=[{"metric": "REV", "value_span": "36.200 tỷ đồng", "delta": "+18%"}],
        summary="Tập đoàn Hòa Phát ghi nhận doanh thu quý đạt mức 36.200 tỷ đồng nhờ sản lượng thép tăng.",
        implication="Biên lợi nhuận gộp của HPG có thể cải thiện đáng kể trong quý kế tiếp.",
        cluster_id="clu_hpg",
        n_sources=3,
    )
    # Bài trùng story_id nhưng điểm thấp hơn -> phải bị khử trùng giữ art_hpg_1
    _seed_adr24_article(
        store,
        "art_hpg_dup",
        title="Bản sao tin doanh thu Hòa Phát",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH"}],
        event_kind="EARN",
        catalyst_score=0.70,
        cluster_id="clu_hpg",
        n_sources=3,
    )
    # Tin PR_CSR -> bị loại khỏi brief
    _seed_adr24_article(
        store,
        "art_pr",
        title="Hòa Phát tài trợ giải chạy",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True,
                   "role": "primary", "provenance": "BOTH"}],
        event_kind="PR_CSR",
        catalyst_score=0.05,
    )
    # Tin vĩ mô tài sản khớp tiêu đề
    _seed_adr24_article(
        store,
        "art_vang",
        title="Giá vàng thế giới lập đỉnh mới",
        entities=[{"entity_id": "ASSET_CLASS:VANG", "type": "ASSET_CLASS", "in_list": True,
                   "role": "primary", "provenance": "LLM_ONLY"}],
        event_kind="MACRO_POL",
        horizon="watch",
        time_sensitivity="today",
        catalyst_score=0.78,
        summary="Giá vàng tăng mạnh do kỳ vọng hạ lãi suất toàn cầu.",
        implication="Dòng tiền phòng thủ có xu hướng gia tăng tỷ trọng tài sản trú ẩn.",
    )

    conn = store._connect_ro()
    try:
        ctx = pack_brief_context(conn, reg, "AnPT", DATE)
        assert ctx["pr_excluded_count"] == 1
        assert [it["article_id"] for it in ctx["items"]] == ["art_hpg_1", "art_vang"]

        det_md = render_deterministic_brief(ctx)
        ok, reasons = check_brief_dod(det_md, ctx)
        assert ok, f"Deterministic brief failed DoD: {reasons}"
        assert "(art_hpg_1)" in det_md

        # Kiểm định DoD bắt lỗi giả mạo
        bad_id = det_md.replace("(art_hpg_1)", "(fake_id_999)")
        ok_id, r_id = check_brief_dod(bad_id, ctx)
        assert not ok_id and any("hallucinated_article_id" in r for r in r_id)

        bad_ticker = det_md + "\n- Cổ phiếu VIC tăng trần phiên chiều. (art_hpg_1)\n"
        ok_tk, r_tk = check_brief_dod(bad_ticker, ctx)
        assert not ok_tk and any("out_of_watchlist_ticker" in r for r in r_tk)

        bad_num = det_md.replace("36.200", "99.888")
        ok_num, r_num = check_brief_dod(bad_num, ctx)
        assert not ok_num and any("ungrounded_number" in r for r in r_num)

        bad_verbatim = det_md + "\n- Tập đoàn Hòa Phát ghi nhận doanh thu quý đạt mức 36.200 tỷ đồng nhờ sản lượng thép tăng. (art_hpg_1)\n"
        ok_verb, r_verb = check_brief_dod(bad_verbatim, ctx)
        assert not ok_verb and any("verbatim_summary_copy" in r for r in r_verb)

        # Kiểm tra synthesize_llm_brief với mock llm_fn
        good_llm = synthesize_llm_brief(ctx, llm_fn=lambda _sys, _usr: det_md)
        assert check_brief_dod(good_llm, ctx)[0] is True

        # Empty watchlist day
        empty_ctx = pack_brief_context(conn, reg, "AnPT", "2026-08-19")
        empty_md = render_deterministic_brief(empty_ctx)
        assert "Không có tin chạm watchlist trong ngày." in empty_md
        assert check_brief_dod(empty_md, empty_ctx)[0] is True
    finally:
        conn.close()

    # Auto mode fallback: LLM output bịa article_id -> tự động rơi về deterministic
    out_dir = tmp_path / "brief_out"
    res = generate_briefs(
        store,
        reg,
        target_date=DATE,
        users={"AnPT"},
        mode="auto",
        output_root=out_dir,
        llm_fn=lambda _s, _u: "# Bản tin cuối ngày — AnPT — 2026-08-18\n## Điểm nóng theo dõi\n- Bịa (hallucinated)\n",
    )
    assert res["AnPT"]["mode"] == "deterministic"
    assert res["AnPT"]["dod_pass"] is True
    brief_file = out_dir / "AnPT" / f"brief-{DATE}.md"
    assert brief_file.exists()
    assert "(art_hpg_1)" in brief_file.read_text(encoding="utf-8")


def test_cli_build_daily_brief_and_write_user_output_smoke(tmp_path):
    env = {
        **os.environ,
        "MONOCLE_DATA_DIR": str(tmp_path / "isolated_data"),
        "MONOCLE_ALLOW_SYNCED_DB": "1",
    }
    for script, args in (
        ("scripts/build_daily_brief.py", ["--help"]),
        ("scripts/build_daily_brief.py", ["--where", "--json"]),
        ("scripts/write_user_output.py", ["--where"]),
    ):
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / script), *args],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
        )
        assert proc.returncode == 0, f"{script} failed: {proc.stderr}"
        assert "Traceback" not in proc.stderr


def test_call_agy_brief_uses_stream_json_and_isolated_env(monkeypatch):
    import types
    from src.export import daily_brief as db_mod

    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["kwargs"] = dict(kwargs)
        env = kwargs.get("env") or {}
        captured["profile_exists"] = Path(env["USERPROFILE"]).exists()
        captured["agent_md_exists"] = (
            Path(env["USERPROFILE"]) / ".gemini" / "config" / "agents" / "daily-brief-synthesizer.md"
        ).exists()
        stdout = "\n".join([
            json.dumps({"type": "init", "init": {"model": "gemini-4-hydrogen-low"}}),
            json.dumps({"type": "result", "result": {"response": "```markdown\n# Bản tin cuối ngày — AnPT — 2026-08-18\n```"}}),
        ]) + "\n"
        return types.SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr("src.agent.agy_runner.resolve_agy", lambda: "C:/fake/agy.exe")
    monkeypatch.setattr(
        "src.agent.agy_runner.discover_agy_models",
        lambda agy_bin=None: {"gemini-4-hydrogen-low": "Gemini 4 Hydrogen (Low)"},
    )
    monkeypatch.setattr(
        "src.agent.agy_runner.resolve_agy_model",
        lambda available=None: ("gemini-4-hydrogen-low", {}),
    )
    monkeypatch.setattr(db_mod.subprocess, "run", fake_run)

    out = db_mod._call_agy_brief("SYSTEM", '{"items":[]}')
    cmd = captured["cmd"]
    assert cmd[0] == "C:/fake/agy.exe"
    assert "run" not in cmd
    assert "--profile" not in cmd
    assert "-p=" in cmd
    assert "--agent" in cmd and cmd[cmd.index("--agent") + 1] == "daily-brief-synthesizer"
    assert "--input-format" in cmd and cmd[cmd.index("--input-format") + 1] == "stream-json"
    assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert "--disable-slash-commands" in cmd
    assert "--print-timeout=120s" in cmd

    kwargs = captured["kwargs"]
    env = kwargs["env"]
    assert env["USERPROFILE"] == env["HOME"]
    assert env["ANTIGRAVITY_APP_DATA_DIR"].startswith(env["USERPROFILE"])
    assert Path(kwargs["cwd"]).name == "work"
    assert captured["profile_exists"] is True
    assert captured["agent_md_exists"] is True

    stdin_obj = json.loads(kwargs["input"].strip())
    assert stdin_obj == {"event": "user", "message": {"content": '{"items":[]}'}}
    assert out == "# Bản tin cuối ngày — AnPT — 2026-08-18\n"


def test_check_brief_dod_fixes_empty_numbers_acronyms_placeholder_and_story_role(tmp_path):
    from src.agent.entities import EntityRegistry

    store = k.make_store(tmp_path)
    entities = [
        {"entity_id": "TICKER:HPG", "type": "TICKER", "code": "HPG", "canonical_name": "Hòa Phát", "aliases": ["Hòa Phát"]},
        *[
            {"entity_id": f"TICKER:T{i:02d}", "type": "TICKER", "code": f"T{i:02d}", "canonical_name": f"Cty {i}", "aliases": []}
            for i in range(55)
        ],
        {"entity_id": "TICKER:MWG", "type": "TICKER", "code": "MWG", "canonical_name": "Thế Giới Di Động", "aliases": []},
        {"entity_id": "TICKER:VCB", "type": "TICKER", "code": "VCB", "canonical_name": "Vietcombank", "aliases": []},
        {"entity_id": "TICKER:FPT", "type": "TICKER", "code": "FPT", "canonical_name": "FPT", "aliases": []},
        {"entity_id": "TICKER:VIC", "type": "TICKER", "code": "VIC", "canonical_name": "Vingroup", "aliases": []},
    ]
    reg = EntityRegistry(entities, {"AnPT": {"TICKER:HPG"}})

    # Hai bài cùng cụm story và bằng điểm catalyst -> phải chọn bài canonical nhờ cm.role AS story_role
    _seed_adr24_article(
        store,
        "hpg_copy",
        title="Hòa Phát bổ nhiệm nhân sự mới (bản sao)",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}],
        event_kind="MGMT_GOV",
        catalyst_score=0.70,
        summary="Hòa Phát thông báo kiện toàn ban điều hành trong tháng này.",
        implication="Hoạt động quản trị của HPG được củng cố theo hướng ổn định.",
        cluster_id="clu_tie",
        n_sources=2,
    )
    _seed_adr24_article(
        store,
        "hpg_canon",
        title="Hòa Phát bổ nhiệm tổng giám đốc mới",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}],
        event_kind="MGMT_GOV",
        catalyst_score=0.70,
        summary="Hòa Phát công bố quyết định bổ nhiệm tổng giám đốc điều hành mới.",
        implication="Bộ máy lãnh đạo mới giúp HPG thúc đẩy tiến độ các dự án chiến lược.",
        cluster_id="clu_tie",
        n_sources=2,
    )
    conn = store.connect()
    try:
        conn.execute("UPDATE cluster_members SET role = 'copy' WHERE article_id = 'hpg_copy'")
        conn.execute("UPDATE cluster_members SET role = 'canonical' WHERE article_id = 'hpg_canon'")
        conn.commit()
    finally:
        conn.close()

    conn = store._connect_ro()
    try:
        ctx = pack_brief_context(conn, reg, "AnPT", DATE)
        assert [it["article_id"] for it in ctx["items"]] == ["hpg_canon"]
        assert "070" in ctx["allowed_numbers"] and "888" not in ctx["allowed_numbers"]

        # 1. Bịa số 888 tỷ đồng khi allowed_numbers rỗng hoặc chỉ có catalyst_score -> PHẢI TRƯỢT
        fake_num_md = (
            f"# Bản tin cuối ngày — AnPT — {DATE}\n\n"
            "## Điểm nóng theo dõi\n"
            "- **HPG** [MGMT_GOV] Đầu tư thêm 888 tỷ đồng sau khi thay lãnh đạo. (hpg_canon)\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **HPG** [today]: Bộ máy lãnh đạo mới của HPG cần theo dõi thêm. (hpg_canon)\n"
        )
        ok_num, r_num = check_brief_dod(fake_num_md, ctx)
        assert not ok_num and any("ungrounded_number" in r for r in r_num)
        ok_empty, r_empty = check_brief_dod(fake_num_md, {**ctx, "allowed_numbers": []})
        assert not ok_empty and any("ungrounded_number" in r for r in r_empty)

        # 2. Dòng bắt đầu bằng "Không có " nhưng không phải placeholder chuẩn -> PHẢI TRƯỢT missing_citation
        bypass_md = (
            f"# Bản tin cuối ngày — AnPT — {DATE}\n\n"
            "## Điểm nóng theo dõi\n"
            "- Không có căn cứ nhưng HPG sắp lỗ nặng.\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **HPG** [today]: Theo dõi tiến độ chiến lược mới. (hpg_canon)\n"
        )
        ok_byp, r_byp = check_brief_dod(bypass_md, ctx)
        assert not ok_byp and any("missing_citation" in r for r in r_byp)

        # 3. Placeholder mục rỗng đặt vào mục KHÔNG rỗng (hotspots có tin) -> PHẢI TRƯỢT
        wrong_empty_md = (
            f"# Bản tin cuối ngày — AnPT — {DATE}\n\n"
            "## Điểm nóng theo dõi\n"
            "- Không có tin chạm watchlist trong ngày.\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **HPG** [today]: Theo dõi tiến độ chiến lược mới. (hpg_canon)\n"
        )
        ok_we, r_we = check_brief_dod(wrong_empty_md, ctx)
        assert not ok_we and any("missing_citation" in r for r in r_we)

        # 4. Viết tắt vĩ mô/tài chính 3 chữ cái hợp lệ -> PHẢI ĐẠT; mã CP ngoài watchlist -> PHẢI TRƯỢT
        acronyms_md = (
            f"# Bản tin cuối ngày — AnPT — {DATE}\n\n"
            "## Điểm nóng theo dõi\n"
            "- **HPG** [MGMT_GOV] Triển khai mở rộng KCN giữa bối cảnh DXY, IMF, WTO, ADB, EVN, PVN, LNG, PCE, NFP, VNI, ICT, FDI, PMI, ROE, ROA, NIM, CAR, NPL, ETF, IPO, CPI, GDP, FED, ECB, BOJ và NHN ổn định. (hpg_canon)\n\n"
            "## Roll-up chủ đề vĩ mô\n"
            "- Không ghi nhận chủ đề vĩ mô hoặc ngành nổi bật trong ngày.\n\n"
            "## Cần quan sát\n"
            "- **HPG** [today]: Tiếp tục theo dõi định hướng điều hành mới. (hpg_canon)\n"
        )
        ok_acr, r_acr = check_brief_dod(acronyms_md, ctx)
        assert ok_acr, f"Macro acronyms falsely rejected: {r_acr}"

        for bad_tk in ("MWG", "VCB", "FPT", "VIC"):
            bad_md = acronyms_md.replace("mở rộng KCN", f"cạnh tranh {bad_tk}")
            ok_tk, r_tk = check_brief_dod(bad_md, ctx)
            assert not ok_tk and any(f"'{bad_tk}'" in r for r in r_tk), f"{bad_tk} must be rejected"
    finally:
        conn.close()


def test_xlsx_excludes_pr_csr_with_quant_facts_from_catalyst_sheet(tmp_path):
    store = k.make_store(tmp_path)
    reg = k.make_registry({"AnPT": {"TICKER:HPG"}})

    _seed_adr24_article(
        store,
        "pr_with_qf",
        title="Hòa Phát tài trợ 5 tỷ đồng cho chương trình cộng đồng",
        entities=[{"entity_id": "TICKER:HPG", "type": "TICKER", "in_list": True, "role": "primary", "provenance": "BOTH"}],
        event_kind="PR_CSR",
        horizon="info",
        time_sensitivity="today",
        catalyst_score=0.05,
        quant_facts=[{"metric": "CSR", "value_span": "5 tỷ đồng", "delta": ""}],
    )
    UserOutputWriter(store, reg, output_root=tmp_path / "out").write(date=DATE)
    xlsx_path = tmp_path / "out" / "AnPT" / f"{DATE}.xlsx"
    wb = load_workbook(xlsx_path, read_only=True)
    try:
        assert CATALYST_SHEET_NAME not in wb.sheetnames
    finally:
        wb.close()
