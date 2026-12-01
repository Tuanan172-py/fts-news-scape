"""Tầng truy cập và lưu trữ dữ liệu SQLite (Schema v2, chế độ WAL)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sqlite3
import time

from loguru import logger

from datetime import datetime

from src.core.config import PROJECT_ROOT, resolve_db_path
from src.core.models import VN_TZ, Article, normalize_title, now_vn_iso
from src.db import registry


def _is_owner_alive(owner: str) -> bool:
    """Kiểm tra tiến trình sở hữu khóa có còn hoạt động hay không.

    Args:
        owner: Chuỗi định danh tiến trình dạng hostname:pid.

    Returns:
        True nếu tiến trình còn tồn tại hoặc thuộc máy chủ khác.
    """
    if not owner:
        return False
    if ":" not in owner:
        return True
    host, pid_str = owner.split(":", 1)
    if host != socket.gethostname():
        return True
    try:
        pid = int(pid_str)
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _lock_is_stale(ts_iso: str, stale_seconds: int) -> bool:
    """Kiểm tra mốc thời gian khóa đã hết hạn hiệu lực hay chưa.

    Args:
        ts_iso: Chuỗi thời gian khóa định dạng ISO.
        stale_seconds: Thời gian hết hạn tính bằng giây.

    Returns:
        True nếu khóa đã quá thời hạn cho phép.
    """
    try:
        age = (datetime.now(VN_TZ) - datetime.fromisoformat(ts_iso)).total_seconds()
    except (ValueError, TypeError):
        return True
    return age > stale_seconds

_COLUMNS = (
    "url",
    "url_title_hash",
    "title",
    "summary",
    "content_html",
    "content_text",
    "published_at",
    "author",
    "source_domain",
    "symbols",
    "categories",
    "sentiment",
    "sentiment_score",
    "fetched_at",
    "processed_at",
    "metadata_json",
)

_INSERT_SQL = (
    f"INSERT OR IGNORE INTO articles ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join(':' + c for c in _COLUMNS)})"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url TEXT NOT NULL UNIQUE,
  url_title_hash TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  summary TEXT,
  content_html TEXT,
  content_text TEXT,
  published_at TEXT,
  author TEXT,
  source_domain TEXT NOT NULL,
  symbols TEXT,
  categories TEXT,
  sentiment TEXT,
  sentiment_score REAL,
  fetched_at TEXT NOT NULL,
  processed_at TEXT,
  metadata_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_source ON articles(source_domain, fetched_at);
CREATE TABLE IF NOT EXISTS seen_articles (
  hash TEXT PRIMARY KEY,
  title_norm TEXT,
  source_domain TEXT,
  seen_at REAL
);
CREATE INDEX IF NOT EXISTS idx_seen_source ON seen_articles(source_domain, seen_at);
CREATE TABLE IF NOT EXISTS scraper_heartbeat (
  scraper_name TEXT PRIMARY KEY,
  last_run_ts TEXT,
  status TEXT,                  -- running | ok | failed
  error_msg TEXT,
  consecutive_failures INTEGER DEFAULT 0,
  cycle_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scraper_metrics (
  ts TEXT,
  scraper_name TEXT,
  articles_fetched INTEGER,
  articles_new INTEGER,
  errors INTEGER,
  duration_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_metrics_scraper ON scraper_metrics(scraper_name, ts);
-- Change-detection version log (phase-02) — append-only, mỗi hàng = 1 bản capture.
CREATE TABLE IF NOT EXISTS article_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  url_title_hash TEXT NOT NULL,
  source_domain TEXT,
  captured_at TEXT,
  content_sha256 TEXT,
  simhash64 TEXT,
  dom_path_sig TEXT,
  capture_status TEXT,
  prev_version_id INTEGER,
  hamming_content INTEGER,
  dom_changed INTEGER,
  selector_drift INTEGER,
  state TEXT,
  recommendation TEXT
);
CREATE INDEX IF NOT EXISTS idx_versions_hash ON article_versions(url_title_hash, captured_at);
CREATE INDEX IF NOT EXISTS idx_versions_state ON article_versions(state, captured_at);
-- Handoff catalog (phase-03) — hàng đợi việc cho agent, exactly-once.
CREATE TABLE IF NOT EXISTS work_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  article_id TEXT NOT NULL,
  raw_sha256 TEXT NOT NULL,
  domain TEXT,
  package_path TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending|claimed|done|failed|held
  claimed_by TEXT,
  claimed_at TEXT,
  done_at TEXT,
  error TEXT,
  change_state TEXT,
  enqueued_at TEXT,
  UNIQUE(article_id, raw_sha256)
);
CREATE INDEX IF NOT EXISTS idx_work_items_status ON work_items(status, enqueued_at);
-- Agent output store (Vòng 3 infra) — 1 output chuẩn / bản raw (idempotency key).
-- KHÔNG có LLM ở producer; hàng ghi vào đây do agent NGOÀI (do người dùng điều khiển)
-- nộp qua ingest → validate(agent-output-v1) + DoD trước khi lưu. dod_pass=1 ⇒ đạt.
CREATE TABLE IF NOT EXISTS agent_outputs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  article_id TEXT NOT NULL,
  raw_sha256 TEXT NOT NULL,
  work_item_id INTEGER,
  output_json TEXT NOT NULL,     -- toàn bộ agent-output-v1 (nguyên bản agent nộp)
  agent_provider TEXT,           -- rút từ processing_metadata (audit)
  model_used TEXT,
  confidence REAL,
  dod_pass INTEGER DEFAULT 0,    -- 1 = qua Definition-of-Done; 0 = chưa đạt
  dod_reasons TEXT,              -- JSON list lý do fail (rỗng nếu pass)
  created_at TEXT,
  UNIQUE(article_id, raw_sha256)
);
CREATE INDEX IF NOT EXISTS idx_agent_outputs_dod ON agent_outputs(dod_pass, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_outputs_article_dod ON agent_outputs(article_id, dod_pass);
-- Pipeline state (morninger) — key/value bền vững qua restart (watermark/checkpoint).
CREATE TABLE IF NOT EXISTS pipeline_state (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at TEXT
);
-- Sổ lỗi derive Bronze→Silver (ADR 0007). Watermark KHÔNG được vượt qua hàng còn
-- dead_letter=0; đủ ngưỡng lần thử thì chuyển dead_letter=1 để thôi chặn, tránh một
-- file hỏng vĩnh viễn làm nghẽn toàn bộ Silver.
CREATE TABLE IF NOT EXISTS silver_failures (
  meta_path TEXT PRIMARY KEY,
  url_title_hash TEXT,
  fetch_ts TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  last_at TEXT,
  dead_letter INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_silver_failures_blocking
  ON silver_failures(dead_letter, fetch_ts);
-- L1 entity-recognition (lớp 1 handoff) — code-first + trạng thái audit của agent.
-- 1 hàng / article. status = trạng thái tra soát của agent (pending → done/failed).
CREATE TABLE IF NOT EXISTS l1_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  article_id TEXT NOT NULL UNIQUE,
  domain TEXT,
  title TEXT,
  code_first_json TEXT,          -- kết quả code-first (entities/industries/relevance)
  route TEXT,                    -- resolved | needs_agent
  packet_path TEXT,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending|done|failed
  enqueued_at TEXT,
  done_at TEXT,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_l1_tasks_status ON l1_tasks(status, enqueued_at);
-- Output tra soát của agent L1 (l1-entity-output-v1) sau khi qua DoD.
CREATE TABLE IF NOT EXISTS l1_outputs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  article_id TEXT NOT NULL UNIQUE,
  output_json TEXT NOT NULL,
  recognized INTEGER,
  agent_provider TEXT,
  model_used TEXT,
  confidence REAL,
  dod_pass INTEGER DEFAULT 0,
  dod_reasons TEXT,
  created_at TEXT,
  -- Nguon cua ban ghi: 'agent' (subagent LLM nop) hoac 'code_first' (tra danh muc tat dinh).
  -- Xem docs/decisions/0003-code-first-l1-delivery.md. Ban 'agent' duoc ghi de 'code_first',
  -- KHONG duoc nguoc lai.
  l1_source TEXT NOT NULL DEFAULT 'agent'
);
CREATE INDEX IF NOT EXISTS idx_l1_outputs_dod ON l1_outputs(dod_pass, created_at);
CREATE INDEX IF NOT EXISTS idx_l1_outputs_article_dod ON l1_outputs(article_id, dod_pass);
CREATE INDEX IF NOT EXISTS idx_l1_outputs_source ON l1_outputs(l1_source, dod_pass);

-- Báo cáo định kỳ (NSO/Cục Thống kê) — design 16.
-- KHÔNG dùng bảng articles: khoá nghiệp vụ là (report_type, period), KHÔNG phải
-- url_title_hash. Cùng một báo cáo được NSO mirror ở nhiều path với slug khác nhau
-- (đã gặp slug sai năm + hậu tố -2), nên dedup theo URL là sai về bản chất.
CREATE TABLE IF NOT EXISTS periodic_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,              -- 'nso'
  report_type TEXT NOT NULL,         -- monthly | quarterly | annual
  period TEXT NOT NULL,              -- 2026-08 | 2026-Q2 | 2026
  title TEXT NOT NULL,
  source_url TEXT NOT NULL,
  remote_id TEXT,                    -- wp post id
  published_at TEXT,                 -- ISO +07:00
  modified_at TEXT,                  -- ISO +07:00 — đổi = bản hiệu đính
  html_path TEXT,                    -- Bronze HTML
  attachments_json TEXT,             -- [{url, path, sha256, bytes, content_type}]
  capture_status TEXT,
  revision INTEGER DEFAULT 1,        -- tăng khi modified_at đổi
  created_at TEXT,
  updated_at TEXT,
  UNIQUE(source, report_type, period, revision)
);
CREATE INDEX IF NOT EXISTS idx_periodic_period
  ON periodic_reports(source, report_type, period);

-- Sổ phát hiện URL (ADR 0013, rule 10): ghi TRƯỚC mọi bước lọc. Không có trạng thái "đã bỏ".
CREATE TABLE IF NOT EXISTS discovered_urls (
  url_canonical TEXT PRIMARY KEY,    -- mã bài của nguồn hoặc URL chuẩn hoá
  source_domain TEXT NOT NULL,
  first_url TEXT NOT NULL,
  first_seen_via TEXT NOT NULL,      -- listing | rss | api | sitemap | reconcile
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  n_seen INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL DEFAULT 'discovered',   -- discovered | captured | gone | dead_letter
  article_hash TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_disc_state ON discovered_urls(state, source_domain);
CREATE TABLE IF NOT EXISTS url_aliases (
  url TEXT PRIMARY KEY,
  url_canonical TEXT NOT NULL,
  seen_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alias_key ON url_aliases(url_canonical);
-- Độ phủ thu thập: số bài kênh đối chiếu độc lập báo so với số bài đã có trong kho.
CREATE TABLE IF NOT EXISTS capture_coverage (
  day TEXT NOT NULL,
  source_domain TEXT NOT NULL,
  ref_n INTEGER NOT NULL,
  in_db_n INTEGER NOT NULL,
  missing_n INTEGER NOT NULL,
  backfilled_n INTEGER NOT NULL DEFAULT 0,
  checked_at TEXT,
  PRIMARY KEY (day, source_domain)
);

-- Cụm câu chuyện (ADR 0016). Bảng phái sinh: dựng lại được từ articles và Silver.
CREATE TABLE IF NOT EXISTS story_clusters (
  cluster_id TEXT PRIMARY KEY,
  canonical_id TEXT NOT NULL,
  first_seen_at TEXT,
  last_seen_at TEXT,
  n_members INTEGER,
  n_sources INTEGER,
  built_at TEXT
);
CREATE TABLE IF NOT EXISTS cluster_members (
  article_id TEXT PRIMARY KEY,
  cluster_id TEXT NOT NULL,
  role TEXT NOT NULL,                -- canonical | copy | candidate | series
  method TEXT NOT NULL,              -- sha | shingle | series | single
  score REAL,
  evidence TEXT,                     -- JSON: số liệu chung, mã CP chung, containment
  decided_by TEXT,
  decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_cm_cluster ON cluster_members(cluster_id, role);

-- Tín hiệu insight (ADR 0016). Bảng phái sinh: xoá được, dựng lại bằng signal_build.py.
CREATE TABLE IF NOT EXISTS signal_daily (
  entity_id TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  n_articles INTEGER,
  n_sources INTEGER,
  n_stories INTEGER,
  share REAL,
  ama_z REAL,
  stale_ratio REAL,
  cascade_minutes REAL,
  n_updates INTEGER,
  net_sent_story REAL,
  net_sent_volume REAL,
  net_sent_norm REAL,
  dispersion REAL,
  sent_shift REAL,
  first_source TEXT,
  coverage_pct REAL,
  built_at TEXT,
  PRIMARY KEY (entity_id, trade_date)
);
CREATE TABLE IF NOT EXISTS entity_links (
  entity_a TEXT NOT NULL,
  entity_b TEXT NOT NULL,
  window_end TEXT NOT NULL,
  n_co INTEGER,
  pmi REAL,
  PRIMARY KEY (entity_a, entity_b, window_end)
);
CREATE TABLE IF NOT EXISTS source_profile (
  source_domain TEXT NOT NULL,
  window_end TEXT NOT NULL,
  n INTEGER,
  pos_rate REAL,
  neg_rate REAL,
  lead_rate REAL,
  original_rate REAL,
  PRIMARY KEY (source_domain, window_end)
);
CREATE TABLE IF NOT EXISTS delivery_events (
  seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
  article_id TEXT NOT NULL,
  raw_sha256 TEXT,
  event_type TEXT NOT NULL DEFAULT 'gold_ready',
  published_at TEXT,
  ingested_at TEXT NOT NULL,
  sentiment TEXT,
  time_sensitivity TEXT,
  entity_ids_json TEXT,
  payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_delivery_events_article ON delivery_events(article_id);
CREATE INDEX IF NOT EXISTS idx_delivery_events_ts ON delivery_events(time_sensitivity, seq_id);
CREATE INDEX IF NOT EXISTS idx_delivery_events_dedup ON delivery_events(article_id, raw_sha256, event_type);
CREATE INDEX IF NOT EXISTS idx_delivery_events_type_seq ON delivery_events(event_type, seq_id);
"""


class ArticleStore:
    """Lớp quản lý tương tác và thao tác cơ sở dữ liệu SQLite tập trung.

    Attributes:
        db_path: Đường dẫn tệp cơ sở dữ liệu SQLite.
    """

    def __init__(self, db_path: str | Path | None = None, init_schema: bool = True):
        if db_path is None:
            self.db_path = str(resolve_db_path())
        else:
            p = Path(db_path)
            if not p.is_absolute() and not str(p).startswith("file:"):
                self.db_path = str((PROJECT_ROOT / p).resolve())
            else:
                self.db_path = str(p)
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        if init_schema:
            self.init_schema()

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        """Khởi tạo kết nối SQLite với cấu hình WAL và timeout an toàn.

        Args:
            readonly: Cờ mở kết nối ở chế độ chỉ đọc.

        Returns:
            Đối tượng sqlite3.Connection đã sẵn sàng thực thi truy vấn.
        """
        resolved = Path(self.db_path).resolve()
        if readonly and resolved.exists():
            uri_path = f"file:{resolved.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri_path, uri=True, timeout=30.0, check_same_thread=False)
            conn.execute("PRAGMA busy_timeout=30000")
            conn.row_factory = sqlite3.Row
            return conn

        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.row_factory = sqlite3.Row
        return conn

    def _connect_ro(self) -> sqlite3.Connection:
        """Mở connection chỉ đọc (URI mode=ro) để tránh tranh chấp lock."""
        return self._connect(readonly=True)

    def init_schema(self) -> None:
        conn = self._connect()
        try:
            # _migrate TRUOC executescript: DDL co index tham chieu cot moi, chay trong khi
            # bang cu chua co cot do se loi 'no such column'. Voi DB moi tinh, _migrate khong
            # lam gi (bang chua ton tai) va _SCHEMA tao san du cot.
            self._migrate(conn)
            conn.executescript(_SCHEMA)
            registry.backfill_from_articles(conn)
            conn.commit()
        finally:
            conn.close()

    # DDL dung CREATE TABLE IF NOT EXISTS nen KHONG bao gio nang cap duoc DB da ton tai.
    # Moi cot them sau phai co mot buoc ALTER idempotent o day.
    _MIGRATIONS = (
        ("l1_outputs", "l1_source", "ALTER TABLE l1_outputs ADD COLUMN l1_source TEXT NOT NULL DEFAULT 'agent'"),
    )

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Them cot con thieu vao DB da ton tai. An toan khi chay lai nhieu lan."""
        for table, column, ddl in self._MIGRATIONS:
            try:
                have = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            except sqlite3.Error:
                continue                      # bang chua ton tai -> _SCHEMA da tao dung roi
            if have and column not in have:
                conn.execute(ddl)
                conn.commit()

    def connect(self) -> sqlite3.Connection:
        """Public connection (đủ pragmas). Caller tự đóng. Dùng bởi handoff.Catalog."""
        return self._connect()

    def get_by_hash(self, url_title_hash: str) -> Article | None:
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT * FROM articles WHERE url_title_hash=?", (url_title_hash,)
            ).fetchone()
            return Article.from_row(row) if row else None
        finally:
            conn.close()

    # -- change-detection version log (phase-02) ------------------------------
    def last_version(self, url_title_hash: str) -> dict | None:
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT * FROM article_versions WHERE url_title_hash=? "
                "ORDER BY id DESC LIMIT 1",
                (url_title_hash,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def insert_version(self, row: dict) -> int:
        cols = (
            "url_title_hash",
            "source_domain",
            "captured_at",
            "content_sha256",
            "simhash64",
            "dom_path_sig",
            "capture_status",
            "prev_version_id",
            "hamming_content",
            "dom_changed",
            "selector_drift",
            "state",
            "recommendation",
        )
        conn = self._connect()
        try:
            # Kiểm tra tránh insert trùng lặp cùng content_sha256 khi re-derive lặp lại
            existing = conn.execute(
                "SELECT id FROM article_versions WHERE url_title_hash = ? AND content_sha256 = ? "
                "ORDER BY id DESC LIMIT 1",
                (row.get("url_title_hash"), row.get("content_sha256"))
            ).fetchone()
            if existing:
                return existing["id"]

            cur = conn.execute(
                f"INSERT INTO article_versions ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' for _ in cols)})",
                tuple(row.get(c) for c in cols),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def changed_since(self, watermark_iso: str = "") -> list[str]:
        """url_title_hash có bản version state ∈ {NEW,CONTENT_CHANGED} sau watermark."""
        conn = self._connect_ro()
        try:
            rows = conn.execute(
                "SELECT DISTINCT url_title_hash FROM article_versions "
                "WHERE state IN ('NEW','CONTENT_CHANGED') AND captured_at >= ?",
                (watermark_iso,),
            ).fetchall()
            return [r["url_title_hash"] for r in rows]
        finally:
            conn.close()

    # -- agent output store (Vòng 3 infra) ------------------------------------
    def get_agent_output(self, article_id: str, raw_sha256: str) -> dict | None:
        """Output đã lưu cho (article_id, raw_sha256) — idempotent replay."""
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT * FROM agent_outputs WHERE article_id=? AND raw_sha256=?",
                (article_id, raw_sha256),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def set_agent_dod(self, row_id: int, dod_pass: int, dod_reasons: str) -> None:
        """Cập nhật trạng thái kiểm định Definition-of-Done cho bản ghi kết quả agent.

        Args:
            row_id: Khóa chính của bản ghi trong bảng agent_outputs.
            dod_pass: Cờ trạng thái đạt chuẩn DoD (1 là đạt, 0 là không đạt).
            dod_reasons: Chuỗi lý do hoặc kết quả kiểm định chi tiết.
        """
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE agent_outputs SET dod_pass = ?, dod_reasons = ? WHERE id = ?",
                (int(dod_pass), dod_reasons, int(row_id)),
            )
            conn.commit()
        finally:
            conn.close()

    def insert_agent_output(self, row: dict) -> int:
        """Upsert 1 output theo UNIQUE(article_id, raw_sha256). Trả row id."""
        cols = (
            "article_id",
            "raw_sha256",
            "work_item_id",
            "output_json",
            "agent_provider",
            "model_used",
            "confidence",
            "dod_pass",
            "dod_reasons",
            "created_at",
        )
        conn = self._connect()
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO agent_outputs ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' for _ in cols)})",
                tuple(row.get(c) for c in cols),
            )
            self._emit_delivery_event_on_conn(conn, row)
            conn.commit()
            r = conn.execute(
                "SELECT id FROM agent_outputs WHERE article_id=? AND raw_sha256=?",
                (row.get("article_id"), row.get("raw_sha256")),
            ).fetchone()
            return r["id"] if r else -1
        finally:
            conn.close()

    def _emit_delivery_event_on_conn(self, conn: sqlite3.Connection, row: dict) -> int | None:
        """Phát bản ghi sự kiện giao hàng CDC vào bảng delivery_events khi bài đạt chuẩn DoD.

        Args:
            conn: Kết nối cơ sở dữ liệu đang mở trong transaction của insert_agent_output.
            row: Bản ghi kết quả phân tích của agent.

        Returns:
            Mã seq_id vừa chèn, hoặc None nếu bỏ qua do chưa đạt DoD hoặc trùng payload.
        """
        return self.emit_delivery_event_on_conn(conn, row, event_type="gold_ready")

    @staticmethod
    def emit_delivery_event_on_conn(
        conn: sqlite3.Connection,
        row: dict,
        *,
        event_type: str = "gold_ready",
    ) -> int | None:
        """Phát bản ghi sự kiện CDC làm giàu vào bảng delivery_events trên transaction đang mở.

        Hỗ trợ cả kết nối có `row_factory = sqlite3.Row` lẫn tuple (`None`), tự động làm giàu
        siêu dữ liệu bài viết, thực thể L1, cụm câu chuyện, điểm catalyst và mốc PIT, đồng thời
        bỏ qua phát trùng nếu payload ngữ nghĩa không đổi.

        Args:
            conn: Kết nối cơ sở dữ liệu đang mở trong transaction của caller.
            row: Bản ghi kết quả phân tích của agent hoặc bản kế thừa.
            event_type: Loại sự kiện CDC (ví dụ `gold_ready` hoặc `gold_inherited`).

        Returns:
            Mã `seq_id` vừa chèn, hoặc None nếu bỏ qua hoặc trùng lặp.
        """
        if int(row.get("dod_pass") or 0) != 1:
            return None
        try:
            aid = str(row.get("article_id") or "")
            if not aid:
                return None
            raw_sha = str(row.get("raw_sha256") or "")
            out_raw = row.get("output_json")
            out = json.loads(out_raw) if isinstance(out_raw, str) and out_raw else (
                out_raw if isinstance(out_raw, dict) else {}
            )
            if not isinstance(out, dict):
                out = {}

            art = conn.execute(
                "SELECT title, url, source_domain, published_at, fetched_at "
                "FROM articles WHERE url_title_hash = ?",
                (aid,),
            ).fetchone()
            title = art[0] if art else None
            url = art[1] if art else None
            source_domain = art[2] if art else None
            pub_at = art[3] if art else None
            fetched_at = art[4] if art else None

            story_id = None
            story_n_sources = 1
            cm_inherit = None
            try:
                cm = conn.execute(
                    "SELECT cm.cluster_id, sc.n_sources, json_extract(cm.evidence, '$.inherit_from') "
                    "FROM cluster_members cm "
                    "LEFT JOIN story_clusters sc ON sc.cluster_id = cm.cluster_id "
                    "WHERE cm.article_id = ? LIMIT 1",
                    (aid,),
                ).fetchone()
                if cm is not None:
                    story_id = cm[0]
                    if cm[1] is not None:
                        story_n_sources = max(1, int(cm[1]))
                    cm_inherit = cm[2]
            except sqlite3.Error:
                pass

            l1 = conn.execute(
                "SELECT output_json, l1_source FROM l1_outputs "
                "WHERE article_id = ? AND dod_pass = 1 "
                "AND COALESCE(l1_source, 'agent') <> 'code_first'",
                (aid,),
            ).fetchone()
            entity_ids: list[str] = []
            entities: list[dict] = []
            l1_source_val: str | None = None
            if l1 and l1[0]:
                l1_source_val = str(l1[1] or "agent")
                try:
                    l1_obj = json.loads(l1[0])
                except Exception:
                    l1_obj = {}
                if isinstance(l1_obj, dict):
                    meta = l1_obj.get("processing_metadata")
                    intent_source = (
                        meta.get("intent_source") if isinstance(meta, dict) else None
                    ) or {}
                    if not isinstance(intent_source, dict):
                        intent_source = {}
                    seen_eids: set[str] = set()
                    for e in l1_obj.get("entities") or []:
                        if not isinstance(e, dict) or not e.get("entity_id"):
                            continue
                        eid = str(e["entity_id"])
                        in_list_bool = bool(e.get("in_list")) if "in_list" in e else True
                        if in_list_bool and eid not in seen_eids:
                            seen_eids.add(eid)
                            entity_ids.append(eid)
                        prov = (
                            e.get("provenance")
                            or intent_source.get(eid)
                            or ("CODE_ONLY" if l1_source_val == "code_first" else "LLM_ONLY")
                        )
                        ent_item: dict = {
                            "entity_id": eid,
                            "role": e.get("role") or "primary",
                            "provenance": prov,
                            "in_list": in_list_bool,
                            "l1_source": l1_source_val,
                            "ent_sentiment": e.get("ent_sentiment"),
                        }
                        for opt_k in ("surface", "type", "source"):
                            if e.get(opt_k) is not None:
                                ent_item[opt_k] = e[opt_k]
                        entities.append(ent_item)

            from src.agent.article_contract import (
                compute_catalyst_score,
                safe_catalyst_score,
                unwrap_sentiment,
            )

            ingested_at = str(row.get("created_at") or now_vn_iso())
            sent_raw = unwrap_sentiment(out.get("sentiment")) or unwrap_sentiment(out.get("sn"))
            sentiment = sent_raw or None
            ts = out.get("time_sensitivity") or out.get("ts")

            summ_raw = out.get("summary") or out.get("s")
            summary = summ_raw.get("abstractive") if isinstance(summ_raw, dict) else summ_raw
            kp_raw = out.get("key_points") or out.get("k")
            if kp_raw is None and isinstance(summ_raw, dict):
                kp_raw = summ_raw.get("key_points")
            key_points = list(kp_raw) if isinstance(kp_raw, list) else []

            impl_raw = out.get("implication") or out.get("im")
            implication = impl_raw.get("text") if isinstance(impl_raw, dict) else impl_raw

            ek_raw = out.get("event_kind") or out.get("ek")
            event_kind = str(ek_raw).strip().upper() if ek_raw else None
            horizon = out.get("horizon") or out.get("hz")
            qf_raw = out.get("quant_facts") or out.get("qf")
            quant_facts = list(qf_raw) if isinstance(qf_raw, list) else []
            inherited_from = out.get("inherited_from") or cm_inherit

            cs_val = safe_catalyst_score(out.get("catalyst_score"))
            if cs_val is not None:
                catalyst_score = round(cs_val, 3)
            else:
                has_prim = any(
                    x.get("role") == "primary" and x.get("in_list") is not False
                    for x in entities
                ) if entities else True
                catalyst_score = compute_catalyst_score(
                    {"ek": event_kind, "ts": ts, "qf": quant_facts},
                    n_sources=story_n_sources,
                    has_primary_entity=has_prim,
                )

            from src.analytics.pit_features import pit_three_timestamps

            pit_available_at = pit_three_timestamps(
                pub_at, fetched_at, ingested_at
            ).get("pit_available_at")

            payload = {
                "article_id": aid,
                "raw_sha256": raw_sha,
                "event_type": event_type,
                "title": title,
                "url": url,
                "source_domain": source_domain,
                "published_at": pub_at,
                "fetched_at": fetched_at,
                "ingested_at": ingested_at,
                "pit_available_at": pit_available_at,
                "sentiment": sentiment,
                "time_sensitivity": ts,
                "event_kind": event_kind,
                "horizon": horizon,
                "catalyst_score": catalyst_score,
                "quant_facts": quant_facts,
                "l1_source": l1_source_val,
                "entities": entities,
                "entity_ids": entity_ids,
                "story_id": story_id,
                "story_n_sources": story_n_sources,
                "inherited_from": inherited_from,
                "summary": summary,
                "key_points": key_points,
                "implication": implication,
            }

            existing = conn.execute(
                "SELECT seq_id, payload_json FROM delivery_events "
                "WHERE article_id = ? AND COALESCE(raw_sha256, '') = ? AND event_type = ? "
                "ORDER BY seq_id DESC LIMIT 1",
                (aid, raw_sha, event_type),
            ).fetchone()
            if existing is not None:
                try:
                    prev_payload = json.loads(existing[1] or "{}")
                    if isinstance(prev_payload, dict):
                        volatile = {"ingested_at", "pit_available_at"}
                        cur_cmp = {k: v for k, v in payload.items() if k not in volatile}
                        prev_cmp = {k: v for k, v in prev_payload.items() if k not in volatile}
                        if cur_cmp == prev_cmp:
                            return None
                except Exception:
                    pass

            cur = conn.execute(
                "INSERT INTO delivery_events "
                "(article_id, raw_sha256, event_type, published_at, ingested_at, "
                "sentiment, time_sensitivity, entity_ids_json, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    aid,
                    row.get("raw_sha256"),
                    event_type,
                    pub_at,
                    ingested_at,
                    sentiment,
                    ts,
                    json.dumps(entity_ids, ensure_ascii=False),
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid) if cur.lastrowid is not None else None
        except Exception as exc:
            logger.warning("delivery_events outbox skip: {}", exc)
            return None

    def list_delivery_events(
        self,
        since_seq: int = 0,
        limit: int = 500,
        *,
        time_sensitivity: str | None = None,
        event_kind: str | None = None,
        min_catalyst: float | None = None,
        entity_id: str | None = None,
        ticker: str | None = None,
        exclude_pr_csr: bool = False,
        event_type: str | None = None,
    ) -> list[dict]:
        """Truy vấn luồng sự kiện CDC từ bảng delivery_events theo thứ tự tăng dần seq_id.

        Args:
            since_seq: Chỉ lấy các sự kiện có seq_id lớn hơn giá trị này.
            limit: Số lượng sự kiện tối đa trả về trong một lần gọi.
            time_sensitivity: Bộ lọc độ nhạy thời gian (chuẩn hóa bí danh urg/urgent, week/this_week...).
            event_kind: Lọc loại sự kiện (hỗ trợ danh sách phân tách dấu phẩy).
            min_catalyst: Điểm chất xúc tác tối thiểu.
            entity_id: Lọc theo mã thực thể đầy đủ hoặc rút gọn.
            ticker: Lọc theo mã cổ phiếu (khớp cả `X` và `TICKER:X`).
            exclude_pr_csr: Loại bỏ sự kiện loại `PR_CSR`.
            event_type: Lọc theo loại sự kiện CDC (ví dụ `gold_ready`, `gold_inherited`).

        Returns:
            Danh sách từ điển sự kiện giao hàng đã giải mã danh sách thực thể và payload.
        """
        lim = max(1, min(int(limit), 1000))
        ts_aliases: dict[str, tuple[str, ...]] = {
            "urg": ("urg", "urgent"),
            "urgent": ("urg", "urgent"),
            "today": ("today",),
            "week": ("week", "this_week"),
            "this_week": ("week", "this_week"),
            "month": ("month", "this_month"),
            "this_month": ("month", "this_month"),
            "arch": ("arch", "archive"),
            "archive": ("arch", "archive"),
        }
        where: list[str] = ["seq_id > ?"]
        params: list = [int(since_seq)]

        if time_sensitivity:
            ts_cands: list[str] = []
            for raw_tok in str(time_sensitivity).split(","):
                tok = raw_tok.strip().lower()
                if not tok:
                    continue
                for alias in ts_aliases.get(tok, (tok,)):
                    if alias not in ts_cands:
                        ts_cands.append(alias)
            if ts_cands:
                marks = ",".join("?" * len(ts_cands))
                where.append(f"LOWER(COALESCE(time_sensitivity, '')) IN ({marks})")
                params.extend(ts_cands)

        if event_type:
            et_cands = [t.strip() for t in str(event_type).split(",") if t.strip()]
            if et_cands:
                marks = ",".join("?" * len(et_cands))
                where.append(f"event_type IN ({marks})")
                params.extend(et_cands)

        valid_payload = "CASE WHEN json_valid(payload_json) THEN payload_json ELSE '{}' END"
        if event_kind:
            ek_cands = [t.strip().upper() for t in str(event_kind).split(",") if t.strip()]
            if ek_cands:
                marks = ",".join("?" * len(ek_cands))
                where.append(
                    f"UPPER(COALESCE(json_extract({valid_payload}, '$.event_kind'), '')) IN ({marks})"
                )
                params.extend(ek_cands)

        if exclude_pr_csr:
            from src.agent.article_contract import PR_NOISE_EVENT_KINDS

            pr_kinds = sorted(PR_NOISE_EVENT_KINDS)
            marks = ",".join("?" * len(pr_kinds))
            where.append(
                f"UPPER(COALESCE(json_extract({valid_payload}, '$.event_kind'), '')) NOT IN ({marks})"
            )
            params.extend(pr_kinds)

        if min_catalyst is not None:
            where.append(
                f"COALESCE(CAST(json_extract({valid_payload}, '$.catalyst_score') AS REAL), 0.0) >= ?"
            )
            params.append(float(min_catalyst))

        valid_eids = (
            "CASE WHEN json_valid(delivery_events.entity_ids_json) "
            "THEN delivery_events.entity_ids_json ELSE '[]' END"
        )
        if ticker:
            tk = str(ticker).strip().upper()
            if tk.startswith("TICKER:"):
                tk = tk.split(":", 1)[1]
            if tk:
                where.append(
                    f"EXISTS (SELECT 1 FROM json_each({valid_eids}) "
                    "WHERE UPPER(CAST(json_each.value AS TEXT)) IN (?, ?))"
                )
                params.extend([tk, f"TICKER:{tk}"])

        if entity_id:
            eid = str(entity_id).strip()
            if eid:
                e_upper = eid.upper()
                cands = [e_upper]
                if e_upper.startswith("TICKER:"):
                    cands.append(e_upper.split(":", 1)[1])
                elif ":" not in e_upper:
                    cands.append(f"TICKER:{e_upper}")
                cands = list(dict.fromkeys(cands))
                marks = ",".join("?" * len(cands))
                where.append(
                    f"EXISTS (SELECT 1 FROM json_each({valid_eids}) "
                    f"WHERE UPPER(CAST(json_each.value AS TEXT)) IN ({marks}))"
                )
                params.extend(cands)

        sql = (
            "SELECT seq_id, article_id, raw_sha256, event_type, published_at, "
            "ingested_at, sentiment, time_sensitivity, entity_ids_json, payload_json "
            f"FROM delivery_events WHERE {' AND '.join(where)} "
            "ORDER BY seq_id ASC LIMIT ?"
        )
        params.append(lim)

        conn = self._connect_ro()
        try:
            rows = conn.execute(sql, params).fetchall()
            result: list[dict] = []
            for r in rows:
                d = dict(r)
                try:
                    d["entity_ids"] = json.loads(d.pop("entity_ids_json") or "[]")
                except Exception:
                    d["entity_ids"] = []
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except Exception:
                    d["payload"] = {}
                result.append(d)
            return result
        except sqlite3.Error:
            return []
        finally:
            conn.close()

    # -- L1 entity-recognition store (lớp 1 handoff) --------------------------
    def upsert_l1_task(self, row: dict) -> None:
        """Ghi/nhật kết quả code-first cho 1 article; GIỮ nguyên status nếu đã có."""
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO l1_tasks (article_id, domain, title, code_first_json, "
                "route, packet_path, status, enqueued_at) "
                "VALUES (:article_id,:domain,:title,:code_first_json,:route,:packet_path,"
                "'pending',:enqueued_at) "
                "ON CONFLICT(article_id) DO UPDATE SET "
                "domain=excluded.domain, title=excluded.title, "
                "code_first_json=excluded.code_first_json, route=excluded.route, "
                "packet_path=excluded.packet_path",
                {k: row.get(k) for k in
                 ("article_id", "domain", "title", "code_first_json", "route",
                  "packet_path", "enqueued_at")},
            )
            conn.commit()
        finally:
            conn.close()

    def get_l1_task(self, article_id: str) -> dict | None:
        conn = self._connect_ro()
        try:
            r = conn.execute("SELECT * FROM l1_tasks WHERE article_id=?", (article_id,)).fetchone()
            return dict(r) if r else None
        finally:
            conn.close()

    def set_l1_status(self, article_id: str, status: str, *, done_at: str | None = None,
                      error: str | None = None) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE l1_tasks SET status=?, done_at=?, error=? WHERE article_id=?",
                (status, done_at, error, article_id))
            conn.commit()
        finally:
            conn.close()

    def insert_l1_output(self, row: dict) -> None:
        """Upsert output tra soát agent L1 theo UNIQUE(article_id)."""
        cols = ("article_id", "output_json", "recognized", "agent_provider",
                "model_used", "confidence", "dod_pass", "dod_reasons", "created_at",
                "l1_source")
        row = {**row, "l1_source": row.get("l1_source") or "agent"}
        conn = self._connect()
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO l1_outputs ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' for _ in cols)})",
                tuple(row.get(c) for c in cols))
            conn.commit()
        finally:
            conn.close()

    def get_l1_output(self, article_id: str) -> dict | None:
        conn = self._connect_ro()
        try:
            r = conn.execute("SELECT * FROM l1_outputs WHERE article_id=?", (article_id,)).fetchone()
            return dict(r) if r else None
        finally:
            conn.close()

    def insert(self, article: Article, conn: sqlite3.Connection | None = None) -> bool:
        """Insert 1 article. True nếu row mới, False nếu đã tồn tại (URL/hash trùng)."""
        own = conn is None
        if own:
            conn = self._connect()
        try:
            cur = conn.execute(_INSERT_SQL, article.to_row())
            registry.mark_captured(conn, article.url, article.source_domain,
                                   article.url_title_hash)
            if own:
                conn.commit()
            return cur.rowcount > 0
        except sqlite3.Error as e:
            logger.error("DB insert failed for {}: {}", article.url, e)
            return False
        finally:
            if own:
                conn.close()

    def insert_batch(
        self, articles: list[Article], conn: sqlite3.Connection | None = None
    ) -> int:
        """Insert batch trong 1 transaction (BEGIN IMMEDIATE). Trả về số row mới."""
        if not articles:
            return 0
        own = conn is None
        if own:
            conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            before = conn.total_changes
            conn.executemany(_INSERT_SQL, [a.to_row() for a in articles])
            inserted = conn.total_changes - before      # dem TRUOC khi ghi seen_articles,
                                                        # neu khong se dem ca row cua bang do
            # Danh dau `seen` TRONG CUNG transaction voi articles.
            # Truoc day base_scraper goi dedup.mark_seen() ngay LUC CAO, con dong `articles`
            # lai duoc ghi bat dong bo sau do qua DBWriter. Bat ky gian doan nao o giua
            # (thoat tien trinh, writer chet, queue chua xa) khien bai bi danh dau 'da thay'
            # VINH VIEN nhung khong co dong articles -> moi chu ky sau deu bo qua, trong khi
            # Bronze/Silver/work_items/L1/Gold van chay tiep tu ban raw da cao.
            # Do tren monocle.db 2026-09-07: 429 bai mo coi, 429/429 co mat trong seen_articles.
            conn.executemany(
                "INSERT OR IGNORE INTO seen_articles (hash, title_norm, source_domain, seen_at) "
                "VALUES (?, ?, ?, ?)",
                [(a.url_title_hash, normalize_title(a.title), a.source_domain, time.time())
                 for a in articles])
            for a in articles:
                registry.mark_captured(conn, a.url, a.source_domain, a.url_title_hash)
            conn.commit()
            return inserted
        except sqlite3.Error as e:
            conn.rollback()
            logger.error("DB batch insert failed ({} articles): {}", len(articles), e)
            return 0
        except BaseException:
            # KeyboardInterrupt/MemoryError...: không để transaction treo trên
            # connection dài hạn của DBWriter
            conn.rollback()
            raise
        finally:
            if own:
                conn.close()

    def get_recent(
        self, limit: int = 20, source_domain: str | None = None
    ) -> list[Article]:
        conn = self._connect_ro()
        try:
            if source_domain:
                rows = conn.execute(
                    "SELECT * FROM articles WHERE source_domain=? "
                    "ORDER BY fetched_at DESC LIMIT ?",
                    (source_domain, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM articles ORDER BY fetched_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [Article.from_row(r) for r in rows]
        finally:
            conn.close()

    def count_by_domain(self, since_iso: str = "") -> dict[str, int]:
        """Số article mỗi domain (fetched_at >= since_iso) — cho metrics/monitoring."""
        conn = self._connect_ro()
        try:
            rows = conn.execute(
                "SELECT source_domain, COUNT(*) AS n FROM articles "
                "WHERE fetched_at >= ? GROUP BY source_domain",
                (since_iso,),
            ).fetchall()
            return {r["source_domain"]: r["n"] for r in rows}
        finally:
            conn.close()

    def count(self) -> int:
        conn = self._connect_ro()
        try:
            return conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        finally:
            conn.close()

    # -- pipeline state (morninger watermark/checkpoint) ----------------------
    def get_state(self, key: str) -> str | None:
        """Đọc giá trị key từ pipeline_state. None nếu chưa có."""
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT value FROM pipeline_state WHERE key=?", (key,)
            ).fetchone()
            return row["value"] if row else None
        finally:
            conn.close()

    def set_state(self, key: str, value: str) -> None:
        """Ghi/ghi đè 1 key trong pipeline_state (upsert)."""
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO pipeline_state (key, value, updated_at) "
                "VALUES (?, ?, ?)",
                (key, value, now_vn_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    # -- sổ lỗi derive Bronze→Silver (ADR 0007) --------------------------------
    @staticmethod
    def canonical_meta_key(meta_path: str) -> str:
        """Chuẩn hoá khoá của `silver_failures` về dạng tương đối so với gốc dự án.

        Cùng một tệp Bronze có thể được gọi bằng đường dẫn tuyệt đối hoặc tương đối,
        dấu gạch chéo xuôi hoặc ngược. Khoá không chuẩn làm dòng lỗi cũ không bao giờ
        được xoá hay tăng số lần thử, và ghim watermark mãi.

        Args:
            meta_path: Đường dẫn tệp `.meta.json`.

        Returns:
            Đường dẫn dùng dấu gạch chéo xuôi, tương đối khi tệp nằm trong gốc dự án.
        """
        p = Path(meta_path)
        if p.is_absolute():
            try:
                p = p.relative_to(PROJECT_ROOT)
            except ValueError:
                pass
        return str(p).replace("\\", "/")

    def normalize_silver_failure_keys(self) -> int:
        """Đưa mọi khoá trong `silver_failures` về dạng chuẩn, gộp các dòng trùng.

        Dòng trùng giữ số lần thử lớn nhất và cờ dead-letter lớn nhất.

        Returns:
            Số dòng đã đổi khoá hoặc đã gộp.
        """
        conn = self._connect()
        changed = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT meta_path FROM silver_failures").fetchall()
            for (key,) in [(r[0],) for r in rows]:
                canon = self.canonical_meta_key(key)
                if canon == key:
                    continue
                old = conn.execute("SELECT * FROM silver_failures WHERE meta_path=?",
                                   (key,)).fetchone()
                dup = conn.execute("SELECT attempts, dead_letter FROM silver_failures "
                                   "WHERE meta_path=?", (canon,)).fetchone()
                if dup:
                    conn.execute(
                        "UPDATE silver_failures SET attempts=?, dead_letter=? WHERE meta_path=?",
                        (max(old["attempts"], dup[0]), max(old["dead_letter"], dup[1]), canon))
                    conn.execute("DELETE FROM silver_failures WHERE meta_path=?", (key,))
                else:
                    conn.execute("UPDATE silver_failures SET meta_path=? WHERE meta_path=?",
                                 (canon, key))
                changed += 1
            conn.commit()
            return changed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def record_silver_failure(self, meta_path: str, fetch_ts: str, error: str,
                              max_attempts: int,
                              url_title_hash: str = "") -> int:
        """Ghi nhận một lần derive THẤT BẠI cho tệp Bronze, tăng số lần đã thử.

        Args:
            meta_path: Đường dẫn tệp `.meta.json` (khoá chính).
            fetch_ts: Mốc thời gian dùng để chặn watermark.
            error: Thông điệp lỗi gần nhất.
            max_attempts: Đủ số lần này thì chuyển dead-letter, thôi chặn watermark.
            url_title_hash: Mã băm bài viết nếu xác định được.

        Returns:
            Số lần đã thử sau khi tăng.
        """
        meta_path = self.canonical_meta_key(meta_path)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT attempts FROM silver_failures WHERE meta_path=?",
                (meta_path,)).fetchone()
            attempts = (row["attempts"] if row else 0) + 1
            conn.execute(
                "INSERT OR REPLACE INTO silver_failures "
                "(meta_path, url_title_hash, fetch_ts, attempts, last_error, "
                " last_at, dead_letter) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (meta_path, url_title_hash, fetch_ts, attempts, error[:500],
                 now_vn_iso(), 1 if attempts >= max_attempts else 0))
            conn.commit()
            return attempts
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def clear_silver_failure(self, meta_path: str) -> None:
        """Xoá tệp khỏi sổ lỗi khi derive thành công, tránh tích tụ rác."""
        conn = self._connect()
        try:
            conn.execute("DELETE FROM silver_failures WHERE meta_path IN (?, ?)",
                         (meta_path, self.canonical_meta_key(meta_path)))
            conn.commit()
        finally:
            conn.close()

    def blocking_silver_failure_ts(self) -> str:
        """Lấy `fetch_ts` nhỏ nhất trong các lỗi CHƯA dead-letter.

        Returns:
            Mốc thời gian chặn watermark, hoặc chuỗi rỗng nếu không còn lỗi nào chặn.
        """
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT min(fetch_ts) AS ts FROM silver_failures "
                "WHERE dead_letter=0 AND fetch_ts <> ''").fetchone()
            return (row["ts"] or "") if row else ""
        finally:
            conn.close()

    def count_silver_failures(self) -> tuple[int, int]:
        """Đếm số lỗi derive đang tồn.

        Returns:
            Cặp (số đang chặn watermark, số đã dead-letter).
        """
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT sum(CASE WHEN dead_letter=0 THEN 1 ELSE 0 END) AS blocking, "
                "       sum(CASE WHEN dead_letter=1 THEN 1 ELSE 0 END) AS dead "
                "FROM silver_failures").fetchone()
            return (int(row["blocking"] or 0), int(row["dead"] or 0))
        finally:
            conn.close()

    # -- advisory scheduler lock (Fix F: chống chạy 2 scheduler cùng lúc) -------
    def try_acquire_lock(self, name: str, owner: str, stale_seconds: int) -> bool:
        """Chiếm lock qua pipeline_state (atomic BEGIN IMMEDIATE). True nếu lock trống /
        của chính owner / đã cũ (stale) / tiến trình cũ đã chết. False nếu owner khác đang giữ lock còn tươi."""
        key = f"lock:{name}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value, updated_at FROM pipeline_state WHERE key=?", (key,)
            ).fetchone()
            if row is not None and (row["value"] or "") != owner:
                owner_alive = _is_owner_alive(row["value"] or "")
                if owner_alive and not _lock_is_stale(row["updated_at"] or "", stale_seconds):
                    conn.rollback()
                    return False
            conn.execute(
                "INSERT OR REPLACE INTO pipeline_state (key, value, updated_at) "
                "VALUES (?, ?, ?)", (key, owner, now_vn_iso()))
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def release_lock(self, name: str, owner: str) -> bool:
        """Giải phóng lock nếu chính owner đang giữ (atomic)."""
        key = f"lock:{name}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value FROM pipeline_state WHERE key=?", (key,)
            ).fetchone()
            if row is not None and (row["value"] or "") == owner:
                conn.execute("DELETE FROM pipeline_state WHERE key=?", (key,))
                conn.commit()
                return True
            conn.commit()
            return False
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def refresh_lock(self, name: str, owner: str) -> None:
        """Nhịp tim giữ lock còn tươi (gọi mỗi cycle của chủ sở hữu lock)."""
        self.set_state(f"lock:{name}", owner)
