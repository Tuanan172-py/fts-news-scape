"""Cờ hợp đồng bài viết (ADR-0028, US-058): mặc định v2 và không đổi; v3 kiểm `x` và đóng dấu từng dòng."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.agent import article_contract as ac
from src.agent import prefix
from src.lakehouse.ingest import (LAKEHOUSE_ARTICLE_SCHEMA, PROVENANCE_COLUMNS,
                                  records_to_parquet_bytes, sanitize_article_record)
from src.ops import config as ops_config
from src.research_db import master, production
from tests.test_research_production import DAY, _publish, env  # noqa: F401  (fixture)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PARAS = ["Đoạn văn đủ dài để làm chứng cứ trích dẫn trong bài.",
         "Đoạn văn thứ hai cũng đủ dài để trích dẫn."]
PACKET = {"a": [{"i": 0, "t": "", "p": PARAS}]}
GOOD_X = [["HPG", "TIC", "+", 2, "s", "earnings", "Giá thép tăng nâng biên lợi nhuận quý tới."]]
RATED_X = [{"surface": "HPG", "group": "TIC", "dir": "+", "sev": 2, "horizon": "short",
            "channel": "earnings", "why": "Giá thép tăng nâng biên lợi nhuận quý tới."}]


def rec(**over):
    base = {"i": 0, "e": [["Hòa Phát", "COM"], ["HPG", "TIC"]], "s": "Tóm tắt một câu.",
            "k": ["Luận điểm một", "Luận điểm hai"],
            "im": "Hàm ý thị trường đủ dài để vượt qua ngưỡng bốn mươi ký tự.",
            "sn": "pos", "ts": "today", "c": [0, 1]}
    base.update(over)
    return base


@pytest.fixture
def flag(tmp_path, monkeypatch):
    """Đặt `article.contract` qua một ops.yaml tạm, đi đúng đường đọc duy nhất."""
    def set_(value: str) -> None:
        cfg = tmp_path / "ops.yaml"
        cfg.write_text(f"article:\n  contract: {value}\n", encoding="utf-8")
        monkeypatch.setattr(ops_config, "CONFIG_PATH", cfg)
    return set_


# --------------------------------------------------------------------------
# Cờ và prefix
# --------------------------------------------------------------------------
def test_flag_defaults_to_v2():
    assert ops_config.DEFAULTS["article"]["contract"] == "v2"
    assert ops_config.load_config()["article"]["contract"] == "v2"
    assert ops_config.article_contract() == "v2"
    assert ops_config.article_contract({}) == "v2"


def test_unknown_flag_value_fails_closed(flag):
    flag("v4")
    with pytest.raises(ValueError):
        ops_config.article_contract()


def test_prefix_follows_the_flag(flag):
    flag("v2")
    assert prefix.prefix_path() == prefix.PREFIX_PATH
    assert prefix.prefix_path().name == "ARTICLE_SYSTEM_CORE.md"
    v2_meta = json.loads(prefix.PREFIX_META.read_text(encoding="utf-8"))
    assert prefix.prefix_hash() == v2_meta["hash"]
    flag("v3")
    path = prefix.prefix_path()
    assert path.name == "ARTICLE_SYSTEM_CORE_V3.md" and path.exists()
    h = prefix.prefix_hash()
    assert re.fullmatch(r"[0-9a-f]{16}", h)
    assert h == prefix.digest(path.read_text(encoding="utf-8"))
    assert prefix.read_meta()["variants"]["impacts"] is True
    # The DSH preset persona mirrors the v2 file whatever the flag says.
    assert prefix.PREFIX_PATH.name == "ARTICLE_SYSTEM_CORE.md"


def test_stamps_by_variant(flag):
    flag("v2")
    assert prefix.contract_stamps() == {"contract_version": "article-compact-v2",
                                        "rubric_version": None,
                                        "prompt_hash": prefix.prefix_hash("v2")}
    flag("v3")
    assert prefix.contract_stamps() == {"contract_version": "article-compact-v3",
                                        "rubric_version": "r3",
                                        "prompt_hash": prefix.prefix_hash("v3")}


def test_runner_loads_the_active_prefix(flag):
    from src.agent.opencode_runner import OpencodeRunner

    for variant in ("v2", "v3"):
        flag(variant)
        runner = OpencodeRunner(opencode_bin="opencode")
        assert runner.core_text == prefix.prefix_path(variant).read_text(encoding="utf-8")


def test_no_hardcoded_prefix_path_outside_the_lookup():
    allowed = {PROJECT_ROOT / "src" / "agent" / "prefix.py",
               PROJECT_ROOT / "scripts" / "build_article_prefix.py"}
    offenders = [str(p.relative_to(PROJECT_ROOT))
                 for root in ("src", "scripts") for p in (PROJECT_ROOT / root).rglob("*.py")
                 if p not in allowed and "ARTICLE_SYSTEM_CORE" in p.read_text(encoding="utf-8")]
    assert offenders == []


# --------------------------------------------------------------------------
# Kiểm hợp đồng
# --------------------------------------------------------------------------
def test_flag_off_validation_is_unchanged(flag):
    flag("v2")
    text = json.dumps([rec()], ensure_ascii=False)
    res = ac.parse_and_validate(text, PACKET)
    expected, errs = ac.validate_record(rec(), PARAS)
    assert errs == [] and res.records == {0: expected}
    assert res.records == ac.parse_and_validate(text, PACKET, impacts=False).records
    assert ac.result_meta(res)["contract_version"] == "article-compact-v2"
    with_x = ac.parse_and_validate(json.dumps([rec(x=GOOD_X)]), PACKET)
    assert with_x.errors == {0: ["unknown_key:x"]}


def test_flag_on_validates_x(flag):
    flag("v3")
    res = ac.parse_and_validate(json.dumps([rec(x=GOOD_X)], ensure_ascii=False), PACKET)
    assert res.errors == {} and res.records[0]["x"] == RATED_X
    assert ac.result_meta(res)["contract_version"] == "article-compact-v3"
    assert ac.parse_and_validate(json.dumps([rec()]), PACKET).errors == {0: ["missing:x"]}
    bad = [["VNM", "TIC", "+", 2, "s", "earnings", "Không có trong e."]]
    assert ac.parse_and_validate(json.dumps([rec(x=bad)]), PACKET).errors == {0: ["unlisted:x:VNM"]}
    bad_sev = [["HPG", "TIC", "+", 0, "s", "earnings", "sev 0 phải đi với dir 0."]]
    assert ac.parse_and_validate(json.dumps([rec(x=bad_sev)]), PACKET).errors == {
        0: ["rule:x.sev0_dir"]}


def test_v3_output_on_disk_validates_again():
    first = ac.parse_and_validate(json.dumps([rec(x=GOOD_X)], ensure_ascii=False), PACKET,
                                  impacts=True)
    on_disk = json.dumps(list(first.records.values()), ensure_ascii=False)
    again = ac.parse_and_validate(on_disk, PACKET, impacts=True)
    assert again.errors == {} and again.records == first.records


def test_on_disk_contract_comes_from_batch_meta():
    assert ac.impacts_from_meta({}) is False
    assert ac.impacts_from_meta(None) is False
    assert ac.impacts_from_meta({"contract_version": "article-compact-v2"}) is False
    assert ac.impacts_from_meta({"contract_version": "article-compact-v3"}) is True


def test_request_meta_carries_stamps(flag):
    for variant in ("v2", "v3"):
        flag(variant)
        meta = ac.request_meta("openrouter", "m", sampling={})
        assert meta["agent_provider"] == "openrouter" and meta["model_used"] == "m"
        assert {k: meta[k] for k in ("contract_version", "rubric_version", "prompt_hash")} == \
            prefix.contract_stamps(variant)


@dataclass
class _Proc:
    stdout: str
    stderr: str
    returncode: int


def _agy_batch(tmp_path, record: dict, *, on_invoke=None, contract: str | None = None,
               core_text: str | None = "CORE"):
    from src.agent.agy_runner import AgyRunner

    batch_id = "article_FLAG_01"
    task = tmp_path / f"{batch_id}.task.json"
    task.write_text(json.dumps({"d": DAY, "n": 1, "a": PACKET["a"]}, ensure_ascii=False),
                    encoding="utf-8")
    out = tmp_path / "out"
    runner = AgyRunner(profile_root=tmp_path / "profiles", work_root=tmp_path / "work")
    events = [{"type": "init", "data": {"model": runner.model, "tools": []}},
              {"type": "result", "data": {"response": json.dumps([record], ensure_ascii=False),
                                          "usage": {"input_tokens": 1, "output_tokens": 1}}}]
    stdout = "\n".join(json.dumps(e) for e in events) + "\n"

    def _mock(cmd, stdin_data, env, cwd):
        if on_invoke is not None:
            on_invoke()
        return _Proc(stdout, "", 0)

    res = runner.run_batch(batch_id, task, out, core_text=core_text, contract=contract,
                           mock_subprocess=_mock)
    meta = json.loads((out / f"{batch_id}.meta.json").read_text(encoding="utf-8"))
    output = json.loads((out / f"{batch_id}.output.json").read_text(encoding="utf-8"))
    return res, meta, output


def test_agy_flag_off_record_unchanged_and_stamped(flag, tmp_path):
    flag("v2")
    res, meta, output = _agy_batch(tmp_path, rec())
    assert res.status == "OK"
    assert output == [ac.validate_record(rec(), PARAS)[0]]
    assert meta["contract_version"] == "article-compact-v2"
    assert meta["rubric_version"] is None
    assert meta["prompt_hash"] == prefix.prefix_hash("v2") == meta["prefix_hash"]


def test_agy_flag_on_validates_x_and_stamps(flag, tmp_path):
    flag("v3")
    res, meta, output = _agy_batch(tmp_path, rec(x=GOOD_X))
    assert res.status == "OK" and output[0]["x"] == RATED_X
    assert meta["contract_version"] == "article-compact-v3"
    assert meta["rubric_version"] == "r3"
    assert meta["prompt_hash"] == prefix.prefix_hash("v3")


def test_agy_reads_contract_once_per_batch_even_if_flag_flips_mid_run(flag, tmp_path, monkeypatch):
    from src.agent import agy_runner as agy_mod

    flag("v2")
    reads = []
    real_active = agy_mod.active_contract

    def _counting_active():
        val = real_active()
        reads.append(val)
        return val

    monkeypatch.setattr(agy_mod, "active_contract", _counting_active)
    res, meta, output = _agy_batch(
        tmp_path,
        rec(),
        on_invoke=lambda: flag("v3"),
        core_text=None,
    )
    assert reads == ["v2"]
    assert res.status == "OK"
    assert meta["contract_version"] == "article-compact-v2"
    assert meta["rubric_version"] is None
    assert meta["prompt_hash"] == prefix.prefix_hash("v2") == meta["prefix_hash"]
    assert "x" not in output[0]


def test_agy_reads_contract_once_when_flipping_v3_to_v2_mid_run(flag, tmp_path, monkeypatch):
    from src.agent import agy_runner as agy_mod

    flag("v3")
    reads = []
    real_active = agy_mod.active_contract

    def _counting_active():
        val = real_active()
        reads.append(val)
        return val

    monkeypatch.setattr(agy_mod, "active_contract", _counting_active)
    res, meta, output = _agy_batch(
        tmp_path,
        rec(x=GOOD_X),
        on_invoke=lambda: flag("v2"),
        core_text=None,
    )
    assert reads == ["v3"]
    assert res.status == "OK"
    assert output[0]["x"] == RATED_X
    assert meta["contract_version"] == "article-compact-v3"
    assert meta["rubric_version"] == "r3"
    assert meta["prompt_hash"] == prefix.prefix_hash("v3") == meta["prefix_hash"]


def test_opencode_and_openrouter_pin_contract_at_init(flag, tmp_path, monkeypatch):
    from src.agent import opencode_runner as oc_mod
    from src.agent import openrouter_runner as or_mod

    flag("v3")
    oc = oc_mod.OpencodeRunner(core_text="CORE")
    or_runner = or_mod.OpenRouterRunner(api_key="test-key")
    flag("v2")
    assert oc.contract == "v3"
    assert or_runner.contract == "v3"
    meta_oc = ac.request_meta("opencode-native", oc.model, sampling={}, contract=oc.contract)
    assert meta_oc["contract_version"] == "article-compact-v3"
    assert meta_oc["rubric_version"] == "r3"


# --------------------------------------------------------------------------
# Bung bản ghi và cột Parquet
# --------------------------------------------------------------------------
def _expand(tmp_path, monkeypatch, records: list[dict], meta: dict) -> dict:
    from scripts import article_expand as ex
    from src.agent.entities import load_registry
    from src.agent.intent_resolve import IntentResolver, ResolveReport

    for name in ("IN_DIR", "L1_OUT_DIR", "GOLD_OUT_DIR", "MENTIONS_DIR"):
        monkeypatch.setattr(ex, name, tmp_path / name.lower())
    ex.IN_DIR.mkdir(parents=True)
    (ex.IN_DIR / "article_FLAG_01.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    reg = load_registry()
    stats = ex.process_batch("article_FLAG_01", json.dumps(records, ensure_ascii=False), PACKET,
                             {"index": {"0": "aid-1"}}, IntentResolver(reg), reg, ResolveReport())
    assert stats["gold"] == 1, stats
    return json.loads((ex.GOLD_OUT_DIR / "article_FLAG_01.output.json")
                      .read_text(encoding="utf-8"))[0]


def test_expand_flag_off_adds_only_stamps(tmp_path, monkeypatch):
    from scripts.article_expand import build_gold_output

    clean = ac.validate_record(rec(), PARAS)[0]
    meta = {"agent_provider": "agy", "model_used": "m", "contract_version": "article-compact-v2",
            "rubric_version": None, "prompt_hash": "0123456789abcdef"}
    gold = _expand(tmp_path, monkeypatch, [clean], meta)
    before, _ = build_gold_output("aid-1", clean, PARAS)
    extra = set(PROVENANCE_COLUMNS) | {"processing_metadata"}
    assert {k: v for k, v in gold.items() if k not in extra} == before
    assert gold["contract_version"] == "article-compact-v2"
    assert gold["prompt_hash"] == "0123456789abcdef"
    assert gold["processing_metadata"] == {"agent_provider": "agy", "model_used": "m"}
    assert "x" not in gold and "rubric_version" not in gold


def test_expand_v3_batch_carries_x(tmp_path, monkeypatch):
    clean = ac.validate_record(rec(x=GOOD_X), PARAS, impacts=True)[0]
    meta = {"agent_provider": "agy", "model_used": "gemini-4-hydrogen-high",
            "contract_version": "article-compact-v3",
            "rubric_version": "r3", "prompt_hash": "fedcba9876543210"}
    gold = _expand(tmp_path, monkeypatch, [clean], meta)
    assert gold["x"] == RATED_X and gold["rubric_version"] == "r3"
    assert gold["processing_metadata"] == {
        "agent_provider": "agy",
        "model_used": "gemini-4-hydrogen-high",
    }


def test_provenance_columns_are_last_and_nullable_strings():
    names = [f.name for f in LAKEHOUSE_ARTICLE_SCHEMA]
    assert tuple(names[-6:]) == PROVENANCE_COLUMNS == (
        "x", "contract_version", "rubric_version", "prompt_hash",
        "agent_provider", "model_used")
    for name in PROVENANCE_COLUMNS:
        field = LAKEHOUSE_ARTICLE_SCHEMA.field(name)
        assert field.type == pa.string() and field.nullable
    assert production.OBT_SCHEMA == "obt/3"


def test_sanitize_flag_off_differs_only_in_new_columns():
    base = {"article_id": "a1", "url": "u", "title": "t", "summary": "s", "key_points": ["k"],
            "citations": ["c"], "entities": ["E"], "published_at": "2026-11-09T09:00:00+07:00"}
    stamped = {**base, "contract_version": "article-compact-v2",
               "prompt_hash": "0123456789abcdef",
               "agent_provider": "agy", "model_used": "gemini-4-hydrogen-high"}
    old = sanitize_article_record(base, "d", "b", "2026-11-09T00:00:00Z")
    new = sanitize_article_record(stamped, "d", "b", "2026-11-09T00:00:00Z")
    assert {k: v for k, v in new.items() if k not in PROVENANCE_COLUMNS} == \
        {k: v for k, v in old.items() if k not in PROVENANCE_COLUMNS}
    assert (new["x"], new["contract_version"], new["rubric_version"], new["prompt_hash"],
            new["agent_provider"], new["model_used"]) == \
        (None, "article-compact-v2", None, "0123456789abcdef", "agy", "gemini-4-hydrogen-high")
    assert all(old[k] is None for k in PROVENANCE_COLUMNS)


def test_sanitize_writes_x_as_json_text():
    out = sanitize_article_record({"article_id": "a", "x": RATED_X}, "d", "b", "t")
    assert json.loads(out["x"]) == RATED_X
    assert sanitize_article_record({"article_id": "a", "x": []}, "d", "b", "t")["x"] == "[]"


def test_obt2_and_obt3_partitions_read_together(tmp_path):
    old_schema = pa.schema([f for f in LAKEHOUSE_ARTICLE_SCHEMA if f.name not in PROVENANCE_COLUMNS])
    old_row = {f.name: ([] if pa.types.is_list(f.type) else None) for f in old_schema}
    old_row.update(article_id="old", published_at=f"{DAY}T08:00:00+07:00")
    old_path = tmp_path / "obt2.parquet"
    pq.write_table(pa.Table.from_pylist([old_row], schema=old_schema), old_path)
    new_path = tmp_path / "obt3.parquet"
    new_path.write_bytes(records_to_parquet_bytes(
        [{"article_id": "new", "x": RATED_X, "contract_version": "article-compact-v3",
          "rubric_version": "r3", "prompt_hash": "fedcba9876543210",
          "agent_provider": "agy", "model_used": "gemini-4-hydrogen-high"}], "d", "b"))
    con = duckdb.connect()
    rows = con.execute(
        "SELECT article_id, x, contract_version, rubric_version, prompt_hash, "
        "agent_provider, model_used FROM read_parquet(?, "
        "union_by_name = true) ORDER BY article_id",
        [[old_path.as_posix(), new_path.as_posix()]]).fetchall()
    assert rows[0][0] == "new" and json.loads(rows[0][1]) == RATED_X
    assert rows[0][2:] == (
        "article-compact-v3", "r3", "fedcba9876543210", "agy", "gemini-4-hydrogen-high")
    assert rows[1] == ("old", None, None, None, None, None, None)


def test_research_partition_fills_the_columns(env):
    ids = env["ids"]
    env["both"]("ok", model_used="gemini-4-hydrogen-high", x=RATED_X,
                contract_version="article-compact-v3", rubric_version="r3",
                prompt_hash="fedcba9876543210")
    out = _publish(env)
    assert out.status == "published", out.message
    rows = {r["article_id"]: r for r in pq.read_table(
        env["target"] / production.partition_path(DAY)).to_pylist()}
    ok = rows[ids["ok"]]
    assert json.loads(ok["x"]) == RATED_X
    assert (ok["contract_version"], ok["rubric_version"], ok["prompt_hash"]) == (
        "article-compact-v3", "r3", "fedcba9876543210")
    assert ok["agent_provider"] == "agy" and ok["model_used"] == "gemini-4-hydrogen-high"
    legacy = rows[ids["inh"]]
    assert all(legacy[k] is None for k in ("x", "contract_version", "rubric_version", "prompt_hash", "model_used"))
    assert legacy["agent_provider"] == "agy"
    man = json.loads((env["target"] / production.MANIFEST).read_text(encoding="utf-8"))
    assert man["obt_schema"] == "obt/3" and man["columns"][-6:] == list(PROVENANCE_COLUMNS)


def test_sandbox_obt_fills_the_columns(env, tmp_path):
    from src.export.publisher import _build_obt_parquet

    ids = env["ids"]
    env["both"]("ok", model_used="gemini-4-hydrogen-high",
                contract_version="article-compact-v2", prompt_hash="0123456789abcdef")
    out = tmp_path / "obt.parquet"
    _build_obt_parquet(env["db"], date.fromisoformat(DAY), out)
    rows = {r["article_id"]: r for r in pq.read_table(out).to_pylist()}
    ok = rows[ids["ok"]]
    assert (ok["x"], ok["contract_version"], ok["rubric_version"], ok["prompt_hash"],
            ok["agent_provider"], ok["model_used"]) == (
        None, "article-compact-v2", None, "0123456789abcdef", "agy", "gemini-4-hydrogen-high")


def test_expand_to_runner_ingest_preserves_provider_and_model(tmp_path, monkeypatch):
    from src.agent.runner import AgentRunner
    from src.core.models import Article
    from src.db.store import ArticleStore

    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data"))
    store = ArticleStore(db_path=tmp_path / "data" / "monocle.db")
    art = Article(
        url="https://cafef.vn/hpg-q3.chn",
        title="HPG báo lãi quý 3 tăng 25%",
        source_domain="cafef.vn",
        content_text="\n\n".join(PARAS),
        fetched_at=f"{DAY}T09:00:00+07:00",
        published_at=f"{DAY}T08:50:00+07:00",
        symbols=["HPG"],
    )
    store.insert(art)
    conn = sqlite3.connect(tmp_path / "data" / "monocle.db")
    aid = conn.execute("SELECT url_title_hash FROM articles").fetchone()[0]
    conn.close()

    clean = ac.validate_record(rec(x=GOOD_X), PARAS, impacts=True)[0]
    meta = {
        "agent_provider": "agy",
        "model_used": "gemini-4-hydrogen-high",
        "contract_version": "article-compact-v3",
        "rubric_version": "r3",
        "prompt_hash": "fedcba9876543210",
    }
    gold = _expand(tmp_path, monkeypatch, [clean], meta)
    gold["article_id"] = aid
    runner = AgentRunner(store=store, task_dir=tmp_path / "tasks")
    res = runner.ingest_output(gold)
    assert res["ok"] is True, res

    conn = sqlite3.connect(tmp_path / "data" / "monocle.db")
    row = conn.execute("SELECT agent_provider, model_used FROM agent_outputs WHERE article_id = ?", (aid,)).fetchone()
    conn.close()
    assert row == ("agy", "gemini-4-hydrogen-high")


def test_master_migration_adds_the_nullable_column(tmp_path):
    db = tmp_path / "old_master.db"
    conn = sqlite3.connect(db)
    conn.executescript(master._DDL.replace("  analysis_meta_json TEXT,\n", ""))
    conn.close()
    conn = master.open_master(db)
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(articles)")}
    conn.close()
    assert "analysis_meta_json" in cols and cols["analysis_meta_json"][3] == 0  # notnull = 0


# --------------------------------------------------------------------------
# check_prefix
# --------------------------------------------------------------------------
@dataclass
class _Res:
    returncode: int
    stdout: str = "ok"
    stderr: str = ""


def test_check_prefix_blocks_on_v3_only_when_active(flag, monkeypatch):
    from scripts import article_run

    monkeypatch.setattr(article_run.subprocess, "run", lambda *a, **k: _Res(0))
    monkeypatch.setattr(article_run, "catalog_side_v3", lambda: (False, "lệch"))
    flag("v2")
    assert article_run.check_prefix() is True
    flag("v3")
    assert article_run.check_prefix() is False
    monkeypatch.setattr(article_run, "catalog_side_v3", lambda: (True, "khớp"))
    assert article_run.check_prefix() is True
    monkeypatch.setattr(article_run.subprocess, "run", lambda *a, **k: _Res(1))
    assert article_run.check_prefix() is False


def test_catalog_side_v3_compares_with_the_catalog(tmp_path, monkeypatch):
    import sys

    from scripts import article_run

    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import build_article_prefix as gen

    monkeypatch.setattr(prefix, "PREFIX_DIR", tmp_path)
    assert article_run.catalog_side_v3()[0] is False
    content = gen.build(gen.load_catalog(), impacts=True)
    (tmp_path / "ARTICLE_SYSTEM_CORE_V3.md").write_text(content, encoding="utf-8")
    (tmp_path / "ARTICLE_SYSTEM_CORE_V3.meta.json").write_text(
        json.dumps({"hash": prefix.digest(content), "variants": {"impacts": True}}),
        encoding="utf-8")
    assert article_run.catalog_side_v3()[0] is True
    (tmp_path / "ARTICLE_SYSTEM_CORE_V3.md").write_text(content + "\nlệch\n", encoding="utf-8")
    assert article_run.catalog_side_v3()[0] is False


def test_contract_flag_reads_only_the_given_config_and_rejects_empty():
    """An empty config means the default; an explicit empty value is an error (R2 finding)."""
    from src.ops.config import article_contract
    assert article_contract({}) == "v2"
    assert article_contract({"article": {}}) == "v2"
    assert article_contract({"article": {"contract": "v3"}}) == "v3"
    with pytest.raises(ValueError):
        article_contract({"article": {"contract": ""}})
