"""Hermetic fixtures and opaque-box helpers for the 4-Tier E2E test suite."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = PROJECT_ROOT.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

LAKEHOUSE_CLIENT_PATH = Path(
    r"C:\Users\anpt\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
)
PLUGIN_TRADING_CALENDAR_PATH = Path(
    r"C:\Users\anpt\.gemini\config\plugins\fpts-market-intel\config\trading_calendar.json"
)


def default_entities_doc() -> dict[str, Any]:
    """Return a deterministic entity catalog covering all required test domains."""
    return {
        "entities": [
            {
                "entity_id": "TICKER:HPG",
                "type": "TICKER",
                "code": "HPG",
                "canonical_name": "Hòa Phát",
                "aliases": ["Hòa Phát", "Tập đoàn Hòa Phát", "CTCP Tập đoàn Hòa Phát"],
                "attributes": {"exchange": "HOSE", "sector": "THEP"},
                "sources": [],
            },
            {
                "entity_id": "TICKER:VCB",
                "type": "TICKER",
                "code": "VCB",
                "canonical_name": "Vietcombank",
                "aliases": ["Vietcombank", "Ngân hàng Vietcombank"],
                "attributes": {"exchange": "HOSE", "sector": "NGAN_HANG"},
                "sources": [],
            },
            {
                "entity_id": "TICKER:HSG",
                "type": "TICKER",
                "code": "HSG",
                "canonical_name": "Hoa Sen",
                "aliases": ["Hoa Sen", "Tập đoàn Hoa Sen"],
                "attributes": {"exchange": "HOSE", "sector": "THEP"},
                "sources": [],
            },
            {
                "entity_id": "TICKER:FPT",
                "type": "TICKER",
                "code": "FPT",
                "canonical_name": "FPT",
                "aliases": ["FPT Corp", "Công ty Cổ phần FPT"],
                "attributes": {"exchange": "HOSE", "sector": "CNTT"},
                "sources": [],
            },
            {
                "entity_id": "TICKER:VNM",
                "type": "TICKER",
                "code": "VNM",
                "canonical_name": "Vinamilk",
                "aliases": ["Vinamilk", "Sữa Việt Nam"],
                "attributes": {"exchange": "HOSE", "sector": "THUC_PHAM"},
                "sources": [],
            },
            {
                "entity_id": "TICKER:VIC",
                "type": "TICKER",
                "code": "VIC",
                "canonical_name": "Vingroup",
                "aliases": ["Vingroup", "Tập đoàn Vingroup"],
                "attributes": {"exchange": "HOSE", "sector": "BDS"},
                "sources": [],
            },
            {
                "entity_id": "IND_GICS3:THEP",
                "type": "INDUSTRY_GICS3",
                "code": "THEP",
                "canonical_name": "Thép",
                "aliases": ["Thép", "ngành thép"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "IND_GICS3:NGAN_HANG",
                "type": "INDUSTRY_GICS3",
                "code": "NGAN_HANG",
                "canonical_name": "Ngân hàng",
                "aliases": ["ngành ngân hàng", "ngân hàng"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "INSTITUTION:NHNN",
                "type": "INSTITUTION",
                "code": "NHNN",
                "canonical_name": "Ngân hàng Nhà nước",
                "aliases": ["NHNN", "Ngân hàng Nhà nước"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "MACRO_THEME:LAI_SUAT",
                "type": "MACRO_THEME",
                "code": "LAI_SUAT",
                "canonical_name": "Lãi suất",
                "aliases": ["lãi suất", "lãi suất điều hành"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "MACRO_THEME:TY_GIA",
                "type": "MACRO_THEME",
                "code": "TY_GIA",
                "canonical_name": "Tỷ giá",
                "aliases": ["tỷ giá", "tỷ giá USD/VND"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "MACRO_GEO:MY",
                "type": "MACRO_GEO",
                "code": "MY",
                "canonical_name": "Mỹ",
                "aliases": ["Mỹ", "Hoa Kỳ"],
                "attributes": {},
                "sources": [],
            },
            {
                "entity_id": "ASSET_CLASS:VANG",
                "type": "ASSET_CLASS",
                "code": "VANG",
                "canonical_name": "Vàng",
                "aliases": ["vàng", "giá vàng"],
                "attributes": {},
                "sources": [],
            },
        ]
    }


def load_lakehouse_client_module() -> Any:
    """Import the fpts-market-intel lakehouse_client module dynamically."""
    if not LAKEHOUSE_CLIENT_PATH.exists():
        raise FileNotFoundError(f"Missing lakehouse_client.py at {LAKEHOUSE_CLIENT_PATH}")
    tools_dir = str(LAKEHOUSE_CLIENT_PATH.parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    spec = importlib.util.spec_from_file_location("e2e_lakehouse_client", LAKEHOUSE_CLIENT_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load spec from {LAKEHOUSE_CLIENT_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def start_mock_http_server(
    handler_factory: Callable[[], type[BaseHTTPRequestHandler]],
) -> Iterator[str]:
    """Start a local ThreadingHTTPServer bound to 127.0.0.1:0 and yield base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory())
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def create_mock_agy_bin(
    target_dir: Path,
    *,
    models_stdout: str = "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n",
    init_model: str = "Gemini 4 Hydrogen (Low)",
    exit_code: int = 0,
    stderr_text: str = "",
) -> Path:
    """Create a Windows-executable mock agy binary (.cmd + .py) in target_dir."""
    target_dir.mkdir(parents=True, exist_ok=True)
    py_script = target_dir / "mock_agy.py"
    cmd_wrapper = target_dir / "mock_agy.cmd"

    script_body = f'''import json
import sys

args = sys.argv[1:]
if args and args[0] == "models":
    sys.stdout.write({models_stdout!r})
    sys.exit(0)

if {exit_code} != 0:
    sys.stderr.write({stderr_text!r})
    sys.exit({exit_code})

raw_in = sys.stdin.read()
packet = {{"a": []}}
for ln in raw_in.splitlines():
    ln = ln.strip()
    if not ln:
        continue
    try:
        ev = json.loads(ln)
        content = (ev.get("message") or {{}}).get("content") or ""
        idx = content.find("{{")
        if idx >= 0:
            packet = json.loads(content[idx:])
            break
    except Exception:
        pass

articles = packet.get("a") or []
records = []
for a in articles:
    records.append({{
        "i": a["i"],
        "e": [["HPG", "TIC", "P", "+"]],
        "s": "Doanh nghiệp công bố kết quả kinh doanh tích cực trong kỳ báo cáo.",
        "k": [
            "Lợi nhuận duy trì đà tăng trưởng ổn định so với cùng kỳ.",
            "Sản lượng tiêu thụ thép cải thiện rõ rệt tại thị trường nội địa.",
        ],
        "im": "Thông tin hỗ trợ triển vọng dòng tiền và tâm lý nắm giữ cổ phiếu HPG.",
        "sn": "pos",
        "ts": "today",
        "c": [0],
        "ek": "EARN",
        "hz": "act",
    }})

sys.stdout.write(json.dumps({{"event": "init", "init": {{"model": {init_model!r}}}}}) + "\\n")
sys.stdout.write(json.dumps({{
    "event": "result",
    "result": {{
        "response": json.dumps(records, ensure_ascii=False),
        "usage": {{"input_tokens": 120, "output_tokens": 80, "total_tokens": 200}},
        "denied_actions": False,
    }},
}}, ensure_ascii=False) + "\\n")
'''
    py_script.write_text(script_body, encoding="utf-8")
    cmd_wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
    return cmd_wrapper


def insert_cluster(
    store: Any,
    cluster_id: str,
    canonical_id: str,
    copy_ids: list[str],
    *,
    first_seen_at: str = "2026-11-10T09:00:00+07:00",
    last_seen_at: str = "2026-11-10T09:10:00+07:00",
) -> None:
    """Insert a story_clusters row and canonical/copy cluster_members rows."""
    conn = store.connect()
    try:
        n_members = 1 + len(copy_ids)
        conn.execute(
            "INSERT OR REPLACE INTO story_clusters "
            "(cluster_id, canonical_id, first_seen_at, last_seen_at, n_members, n_sources, built_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cluster_id, canonical_id, first_seen_at, last_seen_at, n_members, n_members, last_seen_at),
        )
        conn.execute(
            "INSERT OR REPLACE INTO cluster_members "
            "(cluster_id, article_id, role, method, score, decided_by, decided_at) "
            "VALUES (?, ?, 'canonical', 'simhash', 1.0, 'test', ?)",
            (cluster_id, canonical_id, first_seen_at),
        )
        for cid in copy_ids:
            conn.execute(
                "INSERT OR REPLACE INTO cluster_members "
                "(cluster_id, article_id, role, method, score, evidence, decided_by, decided_at) "
                "VALUES (?, ?, 'copy', 'simhash', 0.99, ?, 'test', ?)",
                (cluster_id, cid, json.dumps({"inherit_from": canonical_id}), last_seen_at),
            )
        conn.commit()
    finally:
        conn.close()


def seed_intraday_master_db(
    master_db_path: Path,
    article_id: str,
    *,
    title: str,
    entities: list[tuple[str, str, str, str]],
    summary: str,
    key_points: list[str],
    implication: str,
    published_at: str,
    fetched_at: str,
    analysis_at: str,
    sentiment: str = "positive",
    time_sensitivity: str = "urgent",
    domain: str = "cafef.vn",
) -> None:
    """Seed an isolated news_research_master.db SQLite row matching NewsLakehouseClient delta schema."""
    import sqlite3

    master_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(master_db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS articles (
                article_id TEXT PRIMARY KEY,
                url TEXT,
                title TEXT,
                source_domain TEXT,
                published_at TEXT,
                fetched_at TEXT,
                published_date TEXT,
                summary TEXT,
                key_points_json TEXT,
                implication TEXT,
                sentiment TEXT,
                time_sensitivity TEXT,
                symbols TEXT,
                entity_source TEXT,
                analysis_at TEXT
            );
            CREATE TABLE IF NOT EXISTS article_entities (
                article_id TEXT,
                entity_id TEXT,
                type TEXT,
                role TEXT,
                provenance TEXT,
                ordinal INTEGER
            );
            CREATE TABLE IF NOT EXISTS article_story (
                article_id TEXT PRIMARY KEY,
                story_id TEXT,
                story_role TEXT,
                n_sources INTEGER
            );
            """
        )
        symbols = [eid.split(":", 1)[1] for eid, etype, _role, _prov in entities if etype == "TICKER"]
        conn.execute(
            """
            INSERT OR REPLACE INTO articles (
                article_id, url, title, source_domain, published_at, fetched_at,
                published_date, summary, key_points_json, implication, sentiment,
                time_sensitivity, symbols, entity_source, analysis_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                article_id,
                f"https://{domain}/news/{article_id}.htm",
                title,
                domain,
                published_at,
                fetched_at,
                published_at[:10],
                summary,
                json.dumps(key_points, ensure_ascii=False),
                implication,
                sentiment,
                time_sensitivity,
                ",".join(symbols),
                "BOTH",
                analysis_at,
            ),
        )
        conn.execute("DELETE FROM article_entities WHERE article_id = ?", (article_id,))
        for ord_idx, (eid, etype, role, prov) in enumerate(entities):
            conn.execute(
                "INSERT INTO article_entities (article_id, entity_id, type, role, provenance, ordinal) VALUES (?, ?, ?, ?, ?, ?)",
                (article_id, eid, etype, role, prov, ord_idx),
            )
        conn.commit()
    finally:
        conn.close()


def seed_article_with_silver(
    e2e_env: dict[str, Any],
    article_id: str,
    *,
    title: str,
    paragraphs: list[str],
    domain: str = "cafef.vn",
    published_at: str = "2026-11-10T09:00:00+07:00",
    fetched_at: str = "2026-11-10T09:05:00+07:00",
    tickers: list[str] | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Insert an article into monocle.db and write its matching Silver JSON artifact."""
    store = e2e_env["article_store"]
    data_dir = e2e_env["data_dir"]
    art_url = url or f"https://{domain}/news/{article_id}.htm"
    cleaned_text = "\n\n".join(paragraphs)
    raw_sha = hashlib.sha256(cleaned_text.encode("utf-8")).hexdigest()

    date_part = (published_at or "2026-11-10")[:10].replace("-", "")
    silver_dir = data_dir / "silver" / domain / date_part
    silver_dir.mkdir(parents=True, exist_ok=True)
    silver_path = silver_dir / f"{article_id}.json"

    silver_doc = {
        "silver_schema_version": "1.0",
        "article_id": article_id,
        "source_url": art_url,
        "domain": domain,
        "content_sha256": raw_sha,
        "title": title,
        "title_verified": True,
        "cleaned_text": cleaned_text,
        "extraction_quality": "high",
        "structure": {"headings": [{"level": 1, "text": title}], "paragraphs": paragraphs, "tables": [], "links": []},
        "images": [],
        "language": "vi",
        "built_at": fetched_at,
        "built_from_raw_path": str(data_dir / "raw_html" / domain / date_part / f"{article_id}.html"),
    }
    silver_path.write_text(json.dumps(silver_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    meta_json = json.dumps(
        {
            "capture": {
                "capture_status": "ok",
                "html_path": str(data_dir / "raw_html" / domain / date_part / f"{article_id}.html"),
                "content_sha256": raw_sha,
            }
        },
        ensure_ascii=False,
    )
    conn = store.connect()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO articles (
                url, url_title_hash, title, summary, content_text,
                published_at, source_domain, symbols, fetched_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                art_url,
                article_id,
                title,
                paragraphs[0][:240] if paragraphs else title,
                cleaned_text,
                published_at,
                domain,
                json.dumps(tickers or []),
                fetched_at,
                meta_json,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return {"article_id": article_id, "raw_sha256": raw_sha, "silver_path": silver_path, "url": art_url}


def seed_gold_article(
    e2e_env: dict[str, Any],
    article_id: str,
    *,
    title: str,
    paragraphs: list[str],
    entities: list[dict[str, Any]],
    summary: str,
    key_points: list[str],
    implication: str,
    sentiment: str = "positive",
    time_sensitivity: str = "today",
    event_kind: str = "EARN",
    horizon: str = "act",
    catalyst_score: float = 0.85,
    quant_facts: list[dict[str, Any]] | None = None,
    domain: str = "cafef.vn",
    published_at: str = "2026-11-10T09:00:00+07:00",
    fetched_at: str = "2026-11-10T09:05:00+07:00",
    created_at: str = "2026-11-10T09:10:00+07:00",
    dod_pass: int = 1,
    l1_source: str = "agent",
) -> dict[str, Any]:
    """Seed an article, passing L1 output, and Gold agent output through ArticleStore."""
    info = seed_article_with_silver(
        e2e_env,
        article_id,
        title=title,
        paragraphs=paragraphs,
        domain=domain,
        published_at=published_at,
        fetched_at=fetched_at,
    )
    store = e2e_env["article_store"]
    enriched_entities = [
        {"in_list": True, **ent} if "in_list" not in ent else ent
        for ent in entities
    ]
    l1_doc = {
        "l1_output_version": "1.0",
        "article_id": article_id,
        "title": title,
        "recognized": bool(enriched_entities),
        "entities": enriched_entities,
        "categories": {
            "ticker_company": "done" if any(e.get("type") == "TICKER" for e in enriched_entities) else "none",
            "etf_fund": "none",
            "index": "none",
            "exchange": "none",
            "industry_sector": "done" if any(str(e.get("type", "")).startswith("INDUSTRY") for e in enriched_entities) else "none",
            "macro_geo": "done" if any(e.get("type") == "MACRO_GEO" for e in enriched_entities) else "none",
            "asset_class": "none",
            "institution": "done" if any(e.get("type") == "INSTITUTION" for e in enriched_entities) else "none",
        },
        "citations": [{"source_span": title}],
        "confidence": 0.92,
        "processing_metadata": {"agent_provider": "mock", "model_used": "mock-model", "timestamp": created_at},
    }
    store.insert_l1_output(
        {
            "article_id": article_id,
            "output_json": json.dumps(l1_doc, ensure_ascii=False),
            "recognized": 1 if enriched_entities else 0,
            "agent_provider": "mock",
            "model_used": "mock-model",
            "confidence": 0.92,
            "dod_pass": dod_pass,
            "dod_reasons": "[]",
            "created_at": created_at,
            "l1_source": l1_source,
        }
    )

    citations = [
        {"claim": summary, "source_span": p, "source_offset": idx}
        for idx, p in enumerate(paragraphs[:2])
    ]
    gold_doc = {
        "output_schema_version": "2.0-lean",
        "article_id": article_id,
        "summary": summary,
        "key_points": key_points,
        "implication": implication,
        "sentiment": sentiment,
        "time_sensitivity": time_sensitivity,
        "event_kind": event_kind,
        "horizon": horizon,
        "catalyst_score": catalyst_score,
        "quant_facts": quant_facts or [],
        "citations": citations,
        "citation_basis": "single-paragraph" if len(paragraphs) == 1 else "multi-paragraph",
        "processing_metadata": {"agent_provider": "mock", "model_used": "mock-model", "timestamp": created_at},
    }
    store.insert_agent_output(
        {
            "article_id": article_id,
            "raw_sha256": info["raw_sha256"],
            "work_item_id": None,
            "output_json": json.dumps(gold_doc, ensure_ascii=False),
            "agent_provider": "mock",
            "model_used": "mock-model",
            "confidence": 0.92,
            "dod_pass": dod_pass,
            "dod_reasons": "[]",
            "created_at": created_at,
        }
    )
    return {**info, "gold_json": json.dumps(gold_doc, ensure_ascii=False)}


@pytest.fixture
def e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Create a completely isolated MONOCLE_DATA_DIR environment under tmp_path."""
    data_dir = tmp_path / "data"
    entities_dir = data_dir / "entities"
    entities_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "users" / "output").mkdir(parents=True, exist_ok=True)
    publish_dir = tmp_path / "publish"
    publish_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = tmp_path / "lakehouse_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    (entities_dir / "entities.json").write_text(
        json.dumps(default_entities_doc(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (entities_dir / "taxonomy.json").write_text(
        json.dumps({"types": []}, ensure_ascii=False),
        encoding="utf-8",
    )

    users_dir = tmp_path / "users_cfg"
    users_dir.mkdir(parents=True, exist_ok=True)
    (users_dir / "AnPT.yaml").write_text("tickers:\n  - HPG\n  - VCB\n  - FPT\n", encoding="utf-8")
    (users_dir / "PhoHG.yaml").write_text("tickers:\n  - VNM\n", encoding="utf-8")

    subscriptions_dir = tmp_path / "subscriptions"
    subscriptions_dir.mkdir(parents=True, exist_ok=True)
    (subscriptions_dir / "AnPT_news.csv").write_text("tickers\nHPG\nVCB\nFPT\n", encoding="utf-8")
    (subscriptions_dir / "PhoHG_news.csv").write_text("tickers\nVNM\n", encoding="utf-8")
    manifest_yaml = subscriptions_dir / "manifest.yaml"
    manifest_yaml.write_text(
        "enabled: true\ndefault: false\nusers:\n  AnPT: true\n  PhoHG: true\n",
        encoding="utf-8",
    )

    db_path = data_dir / "monocle.db"
    harness_db = data_dir / "harness.db"
    ops_db = data_dir / "ops.db"

    env_vars = {
        "MONOCLE_DATA_DIR": str(data_dir),
        "MONOCLE_DB_PATH": str(db_path),
        "MONOCLE_HARNESS_DB": str(harness_db),
        "HARNESS_DB_PATH": str(harness_db),
        "NEWS_DATA_ROOT": str(publish_dir),
        "NEWS_SCAPE_PUBLISH_DIR": str(publish_dir),
        "NEWS_MASTER_DB_PATH": str(db_path),
        "NEWS_LAKEHOUSE_CACHE_DIR": str(cache_dir),
        "NEWS_LAKEHOUSE_DISABLE_CACHE": "1",
        "NEWS_LAKEHOUSE_DISABLE_DELTA": "1",
    }
    for k, v in env_vars.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MONOCLE_ALLOW_SYNCED_DB", raising=False)

    from scripts import harness_cli
    from src.agent import entities, kg_resolver
    from src.db.store import ArticleStore
    from src.ops.store import OpsStore
    from src.users import compile as users_compile

    monkeypatch.setattr(entities, "USERS_DIR", users_dir)
    monkeypatch.setattr(entities, "MANIFEST_YAML", manifest_yaml)
    monkeypatch.setattr(users_compile, "DEFAULT_SUBSCRIPTIONS_ROOT", subscriptions_dir)
    entities.load_registry.cache_clear()
    kg_resolver.load_kg.cache_clear()

    article_store = ArticleStore(db_path=db_path, init_schema=True)
    ops_store = OpsStore(ops_db, log_dir=data_dir / "ops_logs")
    harness_cli.init_db(harness_db)

    def run_cli(
        script_rel: str,
        args: list[str],
        *,
        cwd: Path | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: int = 60,
        as_module: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Run a project or repo CLI script inside the isolated E2E environment."""
        if as_module:
            base = REPO_ROOT
            cmd = [sys.executable, "-m", script_rel, *args]
        else:
            script_path = Path(script_rel)
            if script_path.is_absolute():
                target = script_path
                base = PROJECT_ROOT
            else:
                base = PROJECT_ROOT if (PROJECT_ROOT / script_rel).exists() else REPO_ROOT
                target = base / script_rel
            cmd = [sys.executable, str(target), *args]
        proc_env = {**os.environ, **env_vars, **(extra_env or {})}
        return subprocess.run(
            cmd,
            cwd=str(cwd or base),
            env=proc_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    try:
        yield {
            "tmp_path": tmp_path,
            "data_dir": data_dir,
            "db_path": db_path,
            "harness_db": harness_db,
            "ops_db": ops_db,
            "output_dir": data_dir / "users" / "output",
            "publish_dir": publish_dir,
            "cache_dir": cache_dir,
            "users_dir": users_dir,
            "subscriptions_dir": subscriptions_dir,
            "manifest_yaml": manifest_yaml,
            "article_store": article_store,
            "ops_store": ops_store,
            "env_vars": env_vars,
            "run_cli": run_cli,
        }
    finally:
        entities.load_registry.cache_clear()
        kg_resolver.load_kg.cache_clear()
