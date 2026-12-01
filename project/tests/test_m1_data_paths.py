"""Kiểm thử hồi quy cho hợp nhất đường dẫn MONOCLE_DATA_DIR, DataPaths và resolve_harness_db (M1a)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.agent import entities
from src.agent.runner import AgentRunner
from src.core import config
from src.core.config import (
    PROJECT_ROOT,
    REPO_ROOT,
    DataPaths,
    get_data_paths,
    resolve_asset,
    resolve_data_dir,
    resolve_data_path,
    resolve_harness_db,
)
from src.db.store import ArticleStore
from src.ops.config import DEFAULTS as OPS_DEFAULTS, load_config as load_ops_config, resolve_paths
from src.ops.daemon import OpsDaemon
from src.ops.store import OpsStore
from src.ops.wave_flow import WaveSteps


@pytest.fixture
def clean_data_env(monkeypatch: pytest.MonkeyPatch):
    """Xóa biến môi trường đường dẫn trước và sau mỗi test để kiểm chứng độ phản ứng động."""
    for key in ("MONOCLE_DATA_DIR", "MONOCLE_DB_PATH", "MONOCLE_HARNESS_DB", "HARNESS_DB_PATH"):
        monkeypatch.delenv(key, raising=False)


def test_dynamic_data_paths_and_stripping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env):
    """`get_data_paths()` và `resolve_data_path()` phản ứng động theo `MONOCLE_DATA_DIR` và cắt tiền tố `data/`."""
    assert resolve_data_dir() == (PROJECT_ROOT / "data").resolve()

    d1 = tmp_path / "env1"
    d2 = tmp_path / "env2"
    db_override = tmp_path / "custom" / "override.db"
    hdb_override = tmp_path / "custom" / "h_override.db"

    monkeypatch.setenv("MONOCLE_DATA_DIR", str(d1))
    p1 = get_data_paths()
    assert isinstance(p1, DataPaths)
    assert p1.root == d1.resolve()
    assert p1.db == (d1 / "monocle.db").resolve()
    assert p1.harness_db == (d1 / "harness.db").resolve()
    assert p1.work_packages == (d1 / "work_packages").resolve()
    assert p1.article_tasks == (d1 / "agent_tasks" / "article").resolve()
    assert p1.article_outputs == (d1 / "agent_outputs_article").resolve()
    assert p1.l1_outputs == (d1 / "agent_outputs_l1").resolve()
    assert p1.gold_outputs == (d1 / "agent_outputs").resolve()
    assert p1.mentions == (d1 / "article_mentions").resolve()
    assert p1.proposals == (d1 / "proposals").resolve()
    assert p1.state == (d1 / "state").resolve()
    assert resolve_data_path("data/work_packages/a1.json") == (d1 / "work_packages" / "a1.json").resolve()
    assert resolve_data_path(r"data\silver\cafef.vn\20261201\a1.json") == (
        d1 / "silver" / "cafef.vn" / "20261201" / "a1.json"
    ).resolve()
    abs_p = (tmp_path / "abs.json").resolve()
    assert resolve_data_path(abs_p) == abs_p

    # Đổi env ngay trong cùng tiến trình — không được đóng băng tại lúc import.
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(d2))
    monkeypatch.setenv("MONOCLE_DB_PATH", str(db_override))
    monkeypatch.setenv("MONOCLE_HARNESS_DB", str(hdb_override))
    p2 = get_data_paths()
    assert p2.root == d2.resolve()
    assert p2.db == db_override.resolve()
    assert p2.harness_db == hdb_override.resolve()


def test_two_tier_asset_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env):
    """`resolve_asset()` ưu tiên `MONOCLE_DATA_DIR` rồi fallback sang `PROJECT_ROOT/data`, không rò rỉ ra ngoài."""
    d = tmp_path / "data_root"
    (d / "entities").mkdir(parents=True)
    custom_ent = d / "entities" / "entities.json"
    custom_ent.write_text('{"entities": []}', encoding="utf-8")

    monkeypatch.setenv("MONOCLE_DATA_DIR", str(d))
    assert resolve_asset("entities/entities.json") == custom_ent.resolve()
    assert resolve_asset("data/entities/entities.json") == custom_ent.resolve()

    # Prefix tĩnh chỉ nằm trong project/data/prefix/ -> fallback tầng 2.
    assert resolve_asset("prefix/ARTICLE_SYSTEM_CORE.md") == (
        PROJECT_ROOT / "data" / "prefix" / "ARTICLE_SYSTEM_CORE.md"
    )
    assert resolve_asset("lexicon/finance_terms.tsv") == (
        PROJECT_ROOT / "data" / "lexicon" / "finance_terms.tsv"
    )

    # Tài nguyên không tồn tại ở cả 2 tầng -> trỏ tất định về active data root, không rò C:\data\news-scape.
    missing = resolve_asset("entities/nonexistent_asset.json")
    assert missing == (d / "entities" / "nonexistent_asset.json").resolve()


def test_entities_load_registry_dynamic_and_operational_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`load_registry()` tải 163 thực thể fallback khi unset và 1.262 thực thể khi `MONOCLE_DATA_DIR=C:\\data\\news-scape`."""
    entities.load_registry.cache_clear()
    try:
        reg_fallback = entities.load_registry()
        assert len(reg_fallback.entities) == 163

        # Kiểm chứng đổi MONOCLE_DATA_DIR sang tmp_path có danh mục tùy chỉnh
        custom_dir = tmp_path / "custom_data"
        (custom_dir / "entities").mkdir(parents=True)
        (custom_dir / "entities" / "entities.json").write_text(
            json.dumps({
                "entities": [
                    {
                        "entity_id": "TICKER:ZZZ",
                        "type": "TICKER",
                        "code": "ZZZ",
                        "canonical_name": "CTCP Thu Nghiem ZZZ",
                        "aliases": ["ZZZ"],
                    }
                ]
            }),
            encoding="utf-8",
        )
        monkeypatch.setenv("MONOCLE_DATA_DIR", str(custom_dir))
        reg_custom = entities.load_registry()
        assert "TICKER:ZZZ" in reg_custom.entities
        assert len(reg_custom.entities) == 1

        prod_entities = Path(r"C:\data\news-scape\entities\entities.json")
        if prod_entities.is_file():
            monkeypatch.setenv("MONOCLE_DATA_DIR", r"C:\data\news-scape")
            reg_prod = entities.load_registry()
            assert len(reg_prod.entities) == 1262
    finally:
        entities.load_registry.cache_clear()


def test_resolve_harness_db_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env):
    """Kiểm tra đúng thứ tự ưu tiên `explicit > data_dir > MONOCLE_HARNESS_DB > MONOCLE_DATA_DIR > REPO_ROOT/harness.db`."""
    exp = tmp_path / "explicit.db"
    ddir = tmp_path / "ddir"
    env_h = tmp_path / "env_harness.db"
    env_d = tmp_path / "env_data"

    # 5. Mặc định khi unset mọi thứ
    assert resolve_harness_db() == REPO_ROOT / "harness.db"

    # 4. MONOCLE_DATA_DIR
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(env_d))
    assert resolve_harness_db() == (env_d / "harness.db").resolve()

    # 3. MONOCLE_HARNESS_DB thắng MONOCLE_DATA_DIR
    monkeypatch.setenv("MONOCLE_HARNESS_DB", str(env_h))
    assert resolve_harness_db() == env_h.resolve()

    # 2. data_dir thắng MONOCLE_HARNESS_DB
    assert resolve_harness_db(data_dir=ddir) == (ddir / "harness.db").resolve()

    # 1. explicit thắng tất cả (kể cả :memory:)
    assert resolve_harness_db(exp, data_dir=ddir) == exp.resolve()
    assert resolve_harness_db(":memory:", data_dir=ddir) == Path(":memory:")


def test_harness_cli_refuses_stray_db_on_read_only_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """Lệnh chỉ đọc trên `harness_cli.py` tuyệt đối không tạo tệp `harness.db` 4 KB rỗng tại CWD hoặc đích thiếu."""
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    missing_db = tmp_path / "missing" / "harness.db"
    monkeypatch.setenv("MONOCLE_HARNESS_DB", str(missing_db))

    cli_script = REPO_ROOT / "scripts" / "harness_cli.py"
    for subcmd in (
        ["audit"],
        ["--json", "query", "contract"],
        ["query", "agent-metrics"],
        ["query", "matrix"],
        ["propose"],
    ):
        proc = subprocess.run(
            [sys.executable, str(cli_script), *subcmd],
            cwd=str(empty_cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert proc.returncode != 0, f"Lệnh {subcmd} lẽ ra phải thất bại khi thiếu DB"
        assert not (empty_cwd / "harness.db").exists()
        assert not missing_db.exists()
        assert not missing_db.parent.exists()


def test_ops_config_defaults_and_daemon_wave_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`ops/config.py` có `deliver: 10`, `agy_model`, `resolve_paths()` nối `harness_db`, và `OpsDaemon`/`WaveSteps` đọc `DataPaths`."""
    assert OPS_DEFAULTS["wave"]["deadlines_minutes"]["deliver"] == 10
    assert OPS_DEFAULTS["wave"]["agy_model"] == "gemini-4-hydrogen-low"
    cfg = load_ops_config()
    assert cfg["wave"]["deadlines_minutes"]["deliver"] == 10
    assert cfg["wave"]["agy_model"] == "gemini-4-hydrogen-low"

    # resolve_paths(tmp_path) -> tmp_path / harness.db
    p_explicit = resolve_paths(tmp_path / "op_explicit")
    assert p_explicit.harness_db == (tmp_path / "op_explicit" / "harness.db").resolve()

    # resolve_paths() với MONOCLE_DATA_DIR
    op_env = tmp_path / "op_env"
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(op_env))
    p_env = resolve_paths()
    assert p_env.harness_db == (op_env / "harness.db").resolve()

    # resolve_paths() khi unset cả MONOCLE_DATA_DIR lẫn MONOCLE_HARNESS_DB -> C:\data\news-scape\harness.db
    monkeypatch.delenv("MONOCLE_DATA_DIR", raising=False)
    p_default = resolve_paths()
    assert p_default.harness_db == Path(r"C:\data\news-scape\harness.db").resolve()

    # OpsDaemon và WaveSteps nhận task_dir / out_dir từ DataPaths(paths.data_dir)
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(op_env))
    store = OpsStore(p_env.ops_db)
    daemon = OpsDaemon(cfg, p_env, {})
    assert daemon.steps.task_dir == (op_env / "agent_tasks" / "article").resolve()
    assert daemon.steps.out_dir == (op_env / "agent_outputs_article").resolve()

    steps = WaveSteps(store, cfg, p_explicit)
    assert steps.task_dir == (tmp_path / "op_explicit" / "agent_tasks" / "article").resolve()
    assert steps.out_dir == (tmp_path / "op_explicit" / "agent_outputs_article").resolve()


def test_runner_and_article_pack_expand_respect_monocle_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`AgentRunner._register_article_lane_item`, `article_pack.read_cleaned_text`, và `article_expand` ghi/đọc đúng `MONOCLE_DATA_DIR`."""
    from scripts import article_expand, article_pack

    data_root = tmp_path / "runtime_data"
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_root))
    db_file = data_root / "monocle.db"
    data_root.mkdir(parents=True, exist_ok=True)

    store = ArticleStore(db_path=str(db_file))
    conn = store.connect()
    try:
        conn.execute(
            """INSERT INTO articles (url, url_title_hash, title, source_domain, content_text, published_at, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                "https://example.com/tin-1",
                "art001",
                "Hoa Phat dat doanh thu ky luc quy 3",
                "example.com",
                "Doan van thu nhat dai hon hai muoi ky tu cua bai viet thu nghiem nay.",
                "2026-12-01T08:00:00+07:00",
                "2026-12-01T08:05:00+07:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    runner = AgentRunner(store)
    item = runner._register_article_lane_item("art001")
    assert item is not None
    assert item["package_path"] == "data/work_packages/art001.json"
    wp_file = data_root / "work_packages" / "art001.json"
    assert wp_file.is_file()
    assert not (PROJECT_ROOT / "data" / "work_packages" / "art001.json").exists()

    # article_pack.read_cleaned_text phân giải "data/work_packages/art001.json" qua MONOCLE_DATA_DIR
    wp_data = json.loads(wp_file.read_text(encoding="utf-8"))
    wp_data["cleaned_text"] = "Noi dung tang bac da duoc chuan hoa cho art001."
    wp_file.write_text(json.dumps(wp_data, ensure_ascii=False), encoding="utf-8")
    assert article_pack.read_cleaned_text("data/work_packages/art001.json") == wp_data["cleaned_text"]

    # article_expand sentinel helpers tự cập nhật sang MONOCLE_DATA_DIR
    assert article_expand._task_dir() == (data_root / "agent_tasks" / "article").resolve()
    assert article_expand._in_dir() == (data_root / "agent_outputs_article").resolve()
    assert article_expand._l1_out_dir() == (data_root / "agent_outputs_l1").resolve()
    assert article_expand._gold_out_dir() == (data_root / "agent_outputs").resolve()
    assert article_expand._mentions_dir() == (data_root / "article_mentions").resolve()

    # csv_export và silver_manifest cũng xuất sang MONOCLE_DATA_DIR/exports
    from src.export import csv_export, silver_manifest
    assert data_root.resolve() in csv_export._auto_name(True, None).parents
    assert data_root.resolve() in silver_manifest._auto_name(True, None).parents

    # AgentRunner mặc định và DedupCache phân giải theo MONOCLE_DATA_DIR
    assert Path(runner.task_dir) == (data_root / "agent_tasks").resolve()
    from src.db.dedup import DedupCache
    legacy_file = data_root / "dedup_cache.json"
    legacy_file.write_text('{"h1": 1234.0}', encoding="utf-8")
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir(exist_ok=True)
    monkeypatch.chdir(empty_cwd)
    dedup = DedupCache(store)
    try:
        assert not legacy_file.exists()
        assert dedup.count() == 1
    finally:
        dedup.close()


def test_blank_monocle_data_dir_falls_back_in_ops_and_article_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`MONOCLE_DATA_DIR=''` hoặc `'   '` phải rơi về `C:\\data\\news-scape`, không rơi về CWD `.`."""
    expected_root = Path(r"C:\data\news-scape").resolve()
    for blank in ("", "   "):
        monkeypatch.setenv("MONOCLE_DATA_DIR", blank)
        p = resolve_paths()
        assert p.data_dir == expected_root
        assert p.ops_db == expected_root / "ops.db"
        assert p.harness_db == expected_root / "harness.db"
        assert resolve_paths(blank).data_dir == expected_root

    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    tick_script = PROJECT_ROOT / "scripts" / "article_tick.py"
    for blank in ("", "   "):
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["MONOCLE_DATA_DIR"] = blank
        code = (
            "import importlib.util, json; "
            f"spec = importlib.util.spec_from_file_location('tick', {str(tick_script)!r}); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "print(json.dumps({'data_dir': str(mod._INIT_DATA_DIR), 'ks': str(mod._INIT_KILL_SWITCH_PATH)}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(empty_cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        assert Path(out["data_dir"]) == expected_root
        assert Path(out["ks"]) == expected_root / "AGY_STOP"


def test_ops_daemon_and_wave_steps_isolated_from_outer_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`OpsDaemon` và `WaveSteps` với `resolve_paths(iso_dir)` không rò sang `MONOCLE_DATA_DIR`/`MONOCLE_DB_PATH` ngoài."""
    from src.ops.procrun import StepResult

    outer_dir = tmp_path / "outer_prod"
    outer_dir.mkdir()
    iso_dir = tmp_path / "iso_runtime"
    iso_dir.mkdir()

    monkeypatch.setenv("MONOCLE_DATA_DIR", str(outer_dir))
    monkeypatch.setenv("MONOCLE_DB_PATH", str(outer_dir / "monocle.db"))

    cfg = load_ops_config()
    iso_paths = resolve_paths(iso_dir)
    daemon = OpsDaemon(cfg, iso_paths, {})

    assert daemon.monocle_db == (iso_dir / "monocle.db").resolve()
    assert daemon.supervisor.lock_path == (iso_dir / "capture.lock").resolve()

    # Dựng packet + output mẫu chỉ trong iso_dir, không có trong outer_dir.
    wave_id = "WISO01"
    task_dir = iso_dir / "agent_tasks" / "article"
    out_dir = iso_dir / "agent_outputs_article"
    task_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    packet = {
        "d": "2026-12-01",
        "n": 2,
        "a": [
            {"i": 0, "t": "Tieu de bai 0", "p": ["Doan van thu nhat dai hon hai muoi ky tu cua bai so khong."]},
            {"i": 1, "t": "Tieu de bai 1", "p": ["Doan van thu nhat dai hon hai muoi ky tu cua bai so mot."]},
        ],
    }
    (task_dir / f"article_{wave_id}_01.task.json").write_text(json.dumps(packet), encoding="utf-8")
    (task_dir / f"article_{wave_id}_01.map.json").write_text(
        json.dumps({"index": {"0": "aid_0", "1": "aid_1"}}), encoding="utf-8"
    )
    out_rec = [{
        "i": 0,
        "e": [],
        "s": "Tóm tắt ngắn gọn bài viết số 0.",
        "k": [
            "Luận điểm phân tích độc lập thứ nhất",
            "Luận điểm phân tích độc lập thứ hai",
        ],
        "im": "Hàm ý tác động dòng tiền doanh nghiệp dài trên bốn mươi ký tự.",
        "sn": "neu",
        "ts": "week",
        "c": [0],
    }]
    (out_dir / f"article_{wave_id}_01.output.json").write_text(json.dumps(out_rec), encoding="utf-8")

    assert daemon.steps._coverage(wave_id) == (1, 2)
    daemon.steps._count_repair_round(wave_id)
    assert daemon.store.get_state(f"repair_rounds:{wave_id}") == "1"

    captured_envs: list[dict[str, str] | None] = []

    def fake_exec(cmd, **kw):
        captured_envs.append(kw.get("extra_env"))
        return StepResult(0, "ok", 0.1, "", kw["log_path"])

    from src.ops.wave_flow import WaveSpec

    steps = WaveSteps(daemon.store, cfg, iso_paths, executor=fake_exec, db_probe=lambda: (True, ""))
    spec = WaveSpec(wave_id, "2026-12-01", "T1", "L1")
    steps._run(spec, "preflight", "--check-prefix", parent="WISO01.a0.preflight")
    steps.analyze(spec, 0)
    steps._deliver(spec)

    assert len(captured_envs) == 3
    for env_dict in captured_envs:
        assert env_dict is not None
        assert env_dict["MONOCLE_DATA_DIR"] == str(iso_paths.data_dir)
        assert env_dict["MONOCLE_DB_PATH"] == str((iso_dir / "monocle.db").resolve())
        assert env_dict["MONOCLE_HARNESS_DB"] == str(iso_paths.harness_db)


def test_maintenance_scripts_run_directly_without_pythonpath(tmp_path: Path):
    """`cleanup_legacy_tasks.py` và `clean_yahoo_lifestyle.py` chạy trực tiếp không cần `PYTHONPATH=project`."""
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    base_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    base_env["MONOCLE_DATA_DIR"] = str(tmp_path / "maint_data")

    cleanup_script = PROJECT_ROOT / "scripts" / "maintenance" / "cleanup_legacy_tasks.py"
    proc_cleanup = subprocess.run(
        [sys.executable, str(cleanup_script)],
        cwd=str(empty_cwd),
        env=base_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc_cleanup.returncode == 0, proc_cleanup.stderr
    assert "ModuleNotFoundError" not in proc_cleanup.stderr

    yahoo_db = tmp_path / "maint_data" / "monocle.db"
    yahoo_db.parent.mkdir(parents=True, exist_ok=True)
    ArticleStore(db_path=str(yahoo_db)).connect().close()
    yahoo_env = dict(base_env)
    yahoo_env["MONOCLE_DB_PATH"] = str(yahoo_db)

    yahoo_script = PROJECT_ROOT / "scripts" / "maintenance" / "clean_yahoo_lifestyle.py"
    proc_yahoo = subprocess.run(
        [sys.executable, str(yahoo_script), "--dry-run"],
        cwd=str(empty_cwd),
        env=yahoo_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc_yahoo.returncode == 0, proc_yahoo.stderr
    assert "ModuleNotFoundError" not in proc_yahoo.stderr


def test_backfill_find_bronze_uses_monocle_data_dir_from_empty_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_data_env
):
    """`backfill_deferred._find_bronze()` tìm thấy tệp Bronze trong `MONOCLE_DATA_DIR` từ CWD rỗng."""
    import importlib.util

    script_path = PROJECT_ROOT / "scripts" / "maintenance" / "backfill_deferred.py"
    spec = importlib.util.spec_from_file_location("backfill_deferred_m1a", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    data_root = tmp_path / "bronze_data"
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    h = "deadbeef" * 8
    bronze_dir = data_root / "raw_html" / "example.com" / "20261201"
    bronze_dir.mkdir(parents=True)
    html_file = bronze_dir / f"{h}.html"
    meta_file = bronze_dir / f"{h}.meta.json"
    html_file.write_text("<html><body><p>Noi dung thu nghiem</p></body></html>", encoding="utf-8")
    meta_file.write_text(json.dumps({"capture_status": "ok"}), encoding="utf-8")

    monkeypatch.setenv("MONOCLE_DATA_DIR", str(data_root))
    monkeypatch.chdir(empty_cwd)
    found = mod._find_bronze("example.com", h)
    assert found is not None
    assert Path(found).resolve() == html_file.resolve()
