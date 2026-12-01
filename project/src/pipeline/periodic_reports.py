"""Bộ thu thập và xử lý báo cáo định kỳ kinh tế - xã hội của Tổng cục Thống kê (NSO).

Driver xử lý chuyên biệt cho các báo cáo định kỳ theo tháng, quý, năm; bóc tách kỳ
báo cáo từ tiêu đề, lưu trữ nội dung HTML và tải tệp đính kèm nhị phân (.xlsx, .docx, .pdf).
"""

from __future__ import annotations

import io
import json
import os
import re
import unicodedata
import zlib
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from loguru import logger

from src.core.config import resolve_data_path
from src.core.models import now_vn_iso
from src.crawler.raw_store import RawStore
from src.crawler.robots import RobotsGate
from src.pipeline.silver_builder import TableDistiller

BASE_URL = "https://www.nso.gov.vn"
API_POSTS = f"{BASE_URL}/wp-json/wp/v2/posts"
SOURCE = "nso"
SOURCE_DOMAIN = "nso.gov.vn"
KTXH_TAG = 727

_ATTACH_EXT = (".xlsx", ".xls", ".docx", ".doc", ".pdf")
RAW_REPORTS_DIR = "data/raw_reports"

_MONTH_WORDS = {
    "một": 1, "mot": 1, "giêng": 1, "gieng": 1,
    "hai": 2, "ba": 3, "tư": 4, "tu": 4, "bốn": 4, "bon": 4,
    "năm": 5, "nam": 5, "sáu": 6, "sau": 6, "bảy": 7, "bay": 7,
    "tám": 8, "tam": 8, "chín": 9, "chin": 9, "mười": 10, "muoi": 10,
    "mười một": 11, "muoi mot": 11, "mười hai": 12, "muoi hai": 12,
}
_QUARTER_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4}


def _strip_accents(text: str) -> str:
    """Loại bỏ dấu tiếng Việt khỏi chuỗi văn bản."""
    return "".join(c for c in unicodedata.normalize("NFD", text)
                   if unicodedata.category(c) != "Mn")


def parse_period(title: str) -> tuple[str, str] | None:
    """Phân tích tiêu đề báo cáo tiếng Việt để xác định loại báo cáo và kỳ thời gian.

    Args:
        title: Tiêu đề bài viết thông báo báo cáo.

    Returns:
        Tuple gồm loại báo cáo ('monthly', 'quarterly', 'annual') và kỳ báo cáo (ví dụ: '2026-08', '2026-Q2'),
        hoặc None nếu không nhận diện chắc chắn được kỳ.
    """
    if not title:
        return None
    raw = " ".join(title.split())
    low = _strip_accents(raw).lower()

    m_year = re.search(r"\bnam\s+(\d{4})\b", low) or re.search(r"\b(20\d{2})\b", low)
    if not m_year:
        return None
    year = int(m_year.group(1))

    m_q = re.search(r"\bquy\s+(i{1,3}v?|iv)\b", low)
    if m_q:
        q = _QUARTER_ROMAN.get(m_q.group(1))
        if q:
            return "quarterly", f"{year}-Q{q}"

    m_num = re.search(r"\bthang\s+(\d{1,2})\b", low)
    if m_num:
        mo = int(m_num.group(1))
        if 1 <= mo <= 12:
            return "monthly", f"{year}-{mo:02d}"

    m_word = re.search(r"\bthang\s+(muoi hai|muoi mot|muoi|mot|hai|ba|tu|bon|nam|"
                       r"sau|bay|tam|chin|gieng)\b", low)
    if m_word:
        mo = _MONTH_WORDS.get(m_word.group(1))
        if mo:
            return "monthly", f"{year}-{mo:02d}"

    if re.search(r"\bca\s+nam\b|\bnam\s+\d{4}\b", low) and "thang" not in low:
        return "annual", str(year)
    return None


def extract_attachments(html: str, page_url: str) -> list[dict]:
    """Trích xuất danh sách liên kết tệp đính kèm (.xlsx, .docx, .pdf) từ mã nguồn HTML.

    Args:
        html: Mã nguồn HTML chi tiết bài viết.
        page_url: Đường dẫn URL trang bài viết gốc.

    Returns:
        Danh sách đối tượng từ điển chứa URL, tên tệp và nhãn của tệp đính kèm.
    """
    out: list[dict] = []
    seen: set[str] = set()
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("[nso] attachment parse failed: {}", e)
        return out
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        absolute = urljoin(page_url, href)
        path = urlparse(absolute).path
        # chỉ hạ chữ để SO KHỚP đuôi — tên file giữ nguyên case gốc cho Bronze
        if not path.lower().endswith(_ATTACH_EXT):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        out.append({"url": absolute,
                    "filename": path.rsplit("/", 1)[-1],
                    "label": a.get_text(" ", strip=True)[:200]})
    return out


def _safe_key(period: str, filename: str) -> str:
    """`save_binary` tự gắn đuôi theo Content-Type → bỏ đuôi ở đây, tránh `.xlsx.xlsx`."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-")[:80]
    return f"{period}__{stem}"


class PeriodicReportSource:
    """Driver báo cáo định kỳ NSO. Không raise ra ngoài — lỗi gom vào self.errors."""

    def __init__(
        self,
        http,
        store,
        *,
        raw_dir: str = RAW_REPORTS_DIR,
        silver_dir: str | Path | None = None,
        tag: int = KTXH_TAG,
        respect_robots: bool = True,
        timeout: int = 30,
        fetch_attachments: bool = True,
        extract_attachments: bool = True,
    ):
        """Khởi tạo bộ thu thập báo cáo định kỳ NSO kèm tầng chắt lọc Silver.

        Args:
            http: Đối tượng HTTPClient thực hiện các yêu cầu mạng.
            store: Kho dữ liệu SQLite ArticleStore.
            raw_dir: Thư mục lưu tệp thô Bronze.
            silver_dir: Thư mục lưu tệp trích xuất Silver (mặc định nằm cạnh raw_reports).
            tag: Mã chuyên mục trên WordPress API của NSO.
            respect_robots: Bật kiểm tra robots.txt trước khi tải.
            timeout: Thời gian chờ tối đa mỗi yêu cầu HTTP.
            fetch_attachments: Tải tệp đính kèm nhị phân (.xlsx, .docx, .pdf).
            extract_attachments: Tự động trích xuất tệp đính kèm sang tầng Silver.
        """
        self.http = http
        self.store = store
        self.raw_store = RawStore(raw_dir)
        if silver_dir is not None:
            s_path = Path(silver_dir)
            if not s_path.is_absolute() and str(silver_dir).startswith("data/"):
                self.silver_dir = resolve_data_path(str(silver_dir))
            else:
                self.silver_dir = s_path
        else:
            self.silver_dir = Path(self.raw_store.base_dir).parent / "silver_reports"
        self.tag = tag
        self.timeout = timeout
        self.fetch_attachments = fetch_attachments
        self.extract_attachments = bool(extract_attachments)
        self.robots = RobotsGate(http) if respect_robots else None
        self.errors: list[str] = []
        self.last_silver_summary: dict[str, int] = {"silver_reports": 0, "extracted_chunks": 0}

    # -- 1. DISCOVER ---------------------------------------------------------
    def discover(self, *, after: str = "", per_page: int = 20,
                 pages: int = 1) -> list[dict]:
        """Danh sách post theo tag KTXH. `after` = ISO date để sync tăng dần."""
        found: list[dict] = []
        for page in range(1, pages + 1):
            params = {"tags": self.tag, "per_page": per_page, "page": page,
                      "orderby": "date", "order": "desc"}
            if after:
                params["after"] = after
            resp = self.http.get_response(API_POSTS, params=params,
                                          headers={"Accept": "application/json"},
                                          timeout=self.timeout)
            if resp is None or getattr(resp, "status_code", None) != 200:
                self.errors.append(
                    f"discover failed page {page}: "
                    f"HTTP {getattr(resp, 'status_code', None)}")
                break
            try:
                posts = json.loads(resp.content.decode(
                    getattr(resp, "encoding", None) or "utf-8", errors="replace"))
            except (ValueError, AttributeError):
                self.errors.append(f"discover invalid JSON page {page}")
                break
            if not isinstance(posts, list) or not posts:
                break
            found.extend(posts)
            if len(posts) < per_page:
                break
        return found

    # -- 2/3. IDENTIFY + DEDUP ----------------------------------------------
    @staticmethod
    def identify(post: dict) -> tuple[str, str] | None:
        title = ((post.get("title") or {}).get("rendered") or "").strip()
        # WordPress trả HTML entity trong title (&#8211;) → unescape trước khi parse
        try:
            title = BeautifulSoup(title, "lxml").get_text(" ", strip=True)
        except Exception:  # pragma: no cover - defensive
            pass
        return parse_period(title)

    def _existing(self, report_type: str, period: str) -> dict | None:
        conn = self.store.connect()
        try:
            row = conn.execute(
                "SELECT * FROM periodic_reports WHERE source=? AND report_type=? "
                "AND period=? ORDER BY revision DESC LIMIT 1",
                (SOURCE, report_type, period)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    # -- 4. CAPTURE ----------------------------------------------------------
    def _capture_report(self, post: dict, report_type: str, period: str,
                        revision: int) -> dict:
        link = (post.get("link") or "").strip()
        fetched_at = now_vn_iso()
        result = {"capture_status": "failed", "html_path": "", "attachments": []}

        if self.robots is not None and not self.robots.allowed(link):
            result["capture_status"] = "skipped_robots"
            self.errors.append(f"robots disallow: {link}")
            return result

        key = f"{report_type}-{period}-r{revision}"
        resp = self.http.get_response(link, timeout=self.timeout)
        cap = self.raw_store.save(SOURCE_DOMAIN, link, key, resp,
                                  fetched_at=fetched_at)
        result["capture_status"] = cap.get("capture_status", "failed")
        result["html_path"] = cap.get("html_path", "")
        if cap.get("capture_status") != "ok" or resp is None:
            self.errors.append(f"report capture failed: {link}")
            return result

        html = resp.content.decode(getattr(resp, "encoding", None) or "utf-8",
                                   errors="replace")
        attach = extract_attachments(html, link)
        if not attach:
            logger.info("[nso] no attachment found for {} {}", report_type, period)
        if not self.fetch_attachments:
            result["attachments"] = [dict(a, path="", sha256="") for a in attach]
            return result

        saved: list[dict] = []
        for item in attach:
            if self.robots is not None and not self.robots.allowed(item["url"]):
                self.errors.append(f"robots disallow attachment: {item['url']}")
                continue
            aresp = self.http.get_response(item["url"], timeout=self.timeout)
            acap = self.raw_store.save_binary(
                SOURCE_DOMAIN, item["url"], _safe_key(key, item["filename"]),
                aresp, fetched_at=fetched_at)
            if acap.get("capture_status") != "ok":
                self.errors.append(f"attachment failed: {item['url']}")
            saved.append({**item,
                          "path": acap.get("binary_path", ""),
                          "sha256": acap.get("content_sha256"),
                          "bytes": acap.get("content_length_bytes", 0),
                          "content_type": acap.get("content_type", ""),
                          "capture_status": acap.get("capture_status")})
        result["attachments"] = saved
        return result

    @staticmethod
    def _write_atomic_json(path: Path, payload: dict) -> None:
        """Ghi từ điển JSON xuống đĩa theo cơ chế ghi tạm và đổi tên nguyên tử."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _resolve_attachment_path(self, raw_path: str) -> Path:
        """Giải đường dẫn tệp đính kèm tương đối hoặc tuyệt đối về Path thực trên đĩa."""
        p = Path(raw_path)
        if p.is_file():
            return p
        if not p.is_absolute():
            cand = Path(self.raw_store.base_dir).parent.parent / p
            if cand.is_file():
                return cand
            cand2 = resolve_data_path(raw_path)
            if cand2.is_file():
                return cand2
        return p

    def distill_report_attachments(
        self,
        *,
        source: str = SOURCE,
        report_type: str,
        period: str,
        revision: int,
        title: str,
        source_url: str,
        published_at: str,
        modified_at: str,
        html_path: str,
        attachments: list[dict],
    ) -> dict:
        """Trích xuất nội dung bảng Excel và PDF từ tệp đính kèm sang định dạng Silver JSON.

        Args:
            source: Mã nguồn báo cáo.
            report_type: Loại báo cáo (`monthly`, `quarterly`, `annual`).
            period: Kỳ báo cáo chuẩn hóa.
            revision: Số phiên bản hiệu đính.
            title: Tiêu đề báo cáo.
            source_url: URL trang gốc.
            published_at: Thời gian xuất bản ISO.
            modified_at: Thời gian cập nhật ISO.
            html_path: Đường dẫn tạo tác HTML Bronze.
            attachments: Danh sách siêu dữ liệu tệp đính kèm.

        Returns:
            Từ điển chứa `silver_path`, danh sách `attachments` đã làm giàu, `paragraphs` và `chunk_count`.
        """
        silver_file = self.silver_dir / source / f"{report_type}-{period}-r{revision}.json"
        enriched: list[dict] = []
        all_chunks: list[str] = []

        for att in attachments:
            item = dict(att)
            raw_p = str(item.get("path") or "").strip()
            att_path = self._resolve_attachment_path(raw_p) if raw_p else Path("")
            if item.get("capture_status") != "ok" or not raw_p or not att_path.is_file():
                item["extract_status"] = "skipped"
                item["chunk_count"] = 0
                enriched.append(item)
                continue

            ext = (att_path.suffix or Path(str(item.get("filename") or "")).suffix).lower()
            chunks: list[str] = []
            if ext == ".xlsx":
                chunks = SheetExtractor.extract_xlsx_file(att_path)
                item["extract_status"] = "ok" if chunks else "empty"
            elif ext == ".pdf":
                try:
                    chunks = extract_pdf_paragraphs(att_path.read_bytes())
                    item["extract_status"] = "ok" if chunks else "empty"
                except OSError:
                    chunks = []
                    item["extract_status"] = "failed"
            else:
                item["extract_status"] = "unsupported"

            item["chunk_count"] = len(chunks)
            if item["extract_status"] in ("ok", "empty"):
                item["silver_path"] = str(silver_file)
            all_chunks.extend(chunks)
            enriched.append(item)

        payload = {
            "silver_schema_version": "1.0",
            "source": source,
            "report_type": report_type,
            "period": period,
            "revision": revision,
            "title": title,
            "source_url": source_url,
            "published_at": published_at,
            "modified_at": modified_at,
            "html_path": html_path,
            "attachments": enriched,
            "paragraphs": all_chunks,
            "cleaned_text": "\n".join(all_chunks),
            "extracted_at": now_vn_iso(),
        }
        self._write_atomic_json(silver_file, payload)
        return {
            "silver_path": str(silver_file),
            "attachments": enriched,
            "paragraphs": all_chunks,
            "chunk_count": len(all_chunks),
        }

    def backfill_silver(self, *, force: bool = False) -> dict[str, int]:
        """Trích xuất bù tầng Silver cho các bản ghi periodic_reports đã lưu trước đó.

        Args:
            force: Ép trích xuất lại dù tệp Silver JSON đã tồn tại.

        Returns:
            Từ điển thống kê `processed`, `skipped`, `silver_reports` và `extracted_chunks`.
        """
        stats = {"processed": 0, "skipped": 0, "silver_reports": 0, "extracted_chunks": 0}
        conn = self.store.connect()
        try:
            rows = conn.execute(
                "SELECT id, source, report_type, period, title, source_url, "
                "published_at, modified_at, html_path, attachments_json, revision "
                "FROM periodic_reports WHERE source=? ORDER BY period DESC, revision DESC",
                (SOURCE,),
            ).fetchall()
            for r in rows:
                stats["processed"] += 1
                silver_file = (
                    self.silver_dir
                    / str(r["source"] or SOURCE)
                    / f"{r['report_type']}-{r['period']}-r{r['revision']}.json"
                )
                if not force and silver_file.exists():
                    stats["skipped"] += 1
                    continue
                atts = json.loads(r["attachments_json"] or "[]")
                res = self.distill_report_attachments(
                    source=str(r["source"] or SOURCE),
                    report_type=r["report_type"],
                    period=r["period"],
                    revision=int(r["revision"] or 1),
                    title=r["title"] or "",
                    source_url=r["source_url"] or "",
                    published_at=r["published_at"] or "",
                    modified_at=r["modified_at"] or "",
                    html_path=r["html_path"] or "",
                    attachments=atts,
                )
                conn.execute(
                    "UPDATE periodic_reports SET attachments_json=?, updated_at=? WHERE id=?",
                    (json.dumps(res["attachments"], ensure_ascii=False), now_vn_iso(), r["id"]),
                )
                stats["silver_reports"] += 1
                stats["extracted_chunks"] += int(res["chunk_count"])
            conn.commit()
        finally:
            conn.close()
        return stats

    # -- orchestration -------------------------------------------------------
    def run(self, *, after: str = "", per_page: int = 20, pages: int = 1,
            limit: int = 0) -> dict:
        """Discover → identify → dedup → capture. Trả summary dict."""
        self.errors = []
        self.last_silver_summary = {"silver_reports": 0, "extracted_chunks": 0}
        summary = {"discovered": 0, "captured": 0, "revised": 0,
                   "skipped_unchanged": 0, "held_unparsed": 0, "failed": 0,
                   "attachments": 0}
        posts = self.discover(after=after, per_page=per_page, pages=pages)
        summary["discovered"] = len(posts)
        if limit:
            posts = posts[:limit]

        for post in posts:
            ident = self.identify(post)
            if ident is None:
                # KHÔNG đoán bừa kỳ báo cáo — held + cảnh báo để người xem lại
                title = ((post.get("title") or {}).get("rendered") or "")[:120]
                summary["held_unparsed"] += 1
                self.errors.append(f"cannot parse period from title: {title!r}")
                logger.warning("[nso] HELD — không parse được kỳ: {!r}", title)
                continue
            report_type, period = ident
            modified = (post.get("modified") or "").strip()
            prev = self._existing(report_type, period)

            if prev and (prev.get("modified_at") or "") == modified:
                summary["skipped_unchanged"] += 1
                continue

            revision = (prev.get("revision", 1) + 1) if prev else 1
            cap = self._capture_report(post, report_type, period, revision)
            if cap["capture_status"] not in ("ok", "partial"):
                summary["failed"] += 1
                continue

            if self.extract_attachments and cap["attachments"]:
                title_raw = ((post.get("title") or {}).get("rendered") or "").strip()
                distilled = self.distill_report_attachments(
                    source=SOURCE,
                    report_type=report_type,
                    period=period,
                    revision=revision,
                    title=title_raw,
                    source_url=(post.get("link") or ""),
                    published_at=(post.get("date") or ""),
                    modified_at=(post.get("modified") or ""),
                    html_path=cap.get("html_path", ""),
                    attachments=cap["attachments"],
                )
                cap["attachments"] = distilled["attachments"]
                self.last_silver_summary["silver_reports"] += 1
                self.last_silver_summary["extracted_chunks"] += int(distilled["chunk_count"])

            self._upsert(post, report_type, period, revision, cap)
            summary["attachments"] += len(cap["attachments"])
            if prev:
                summary["revised"] += 1
                logger.info("[nso] BẢN HIỆU ĐÍNH {} {} → revision {}",
                            report_type, period, revision)
            else:
                summary["captured"] += 1
        return summary

    def _upsert(self, post: dict, report_type: str, period: str, revision: int,
                cap: dict) -> None:
        title = ((post.get("title") or {}).get("rendered") or "").strip()
        now = now_vn_iso()
        conn = self.store.connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO periodic_reports "
                "(source, report_type, period, title, source_url, remote_id, "
                " published_at, modified_at, html_path, attachments_json, "
                " capture_status, revision, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (SOURCE, report_type, period, title, (post.get("link") or ""),
                 str(post.get("id") or ""), (post.get("date") or ""),
                 (post.get("modified") or ""), cap["html_path"],
                 json.dumps(cap["attachments"], ensure_ascii=False),
                 cap["capture_status"], revision, now, now))
            conn.commit()
        finally:
            conn.close()


class SheetExtractor:
    """Bộ trích xuất bảng số liệu từ tệp đính kèm Excel (.xlsx) thành các đoạn văn tự mô tả."""

    @classmethod
    def extract_xlsx_bytes(
        cls,
        xlsx_bytes: bytes,
        *,
        max_chars: int = TableDistiller.MAX_CHUNK_CHARS,
    ) -> list[str]:
        """Đọc các trang tính từ mảng byte .xlsx, xử lý ô gộp và xuất các đoạn `[BẢNG XLSX: ...]`.

        Args:
            xlsx_bytes: Nội dung nhị phân của tệp .xlsx.
            max_chars: Giới hạn ký tự tối đa cho mỗi đoạn bảng đầu ra.

        Returns:
            Danh sách các đoạn văn bản `[BẢNG XLSX: ...]`, hoặc danh sách rỗng nếu tệp không hợp lệ.
        """
        if not xlsx_bytes:
            return []
        try:
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
        except Exception as e:
            logger.debug("[xlsx] không đọc được workbook: {}", e)
            return []

        out: list[str] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            max_r = min(ws.max_row or 0, 200)
            max_c = min(ws.max_column or 0, 30)
            if max_r < 2 or max_c < 2:
                continue

            grid: list[list[str]] = [
                ["" for _ in range(max_c)] for _ in range(max_r)
            ]
            for r_idx in range(1, max_r + 1):
                for c_idx in range(1, max_c + 1):
                    val = ws.cell(row=r_idx, column=c_idx).value
                    if val is not None:
                        grid[r_idx - 1][c_idx - 1] = " ".join(str(val).split())

            for m_range in ws.merged_cells.ranges:
                if m_range.min_row > max_r or m_range.min_col > max_c:
                    continue
                top_val = grid[m_range.min_row - 1][m_range.min_col - 1]
                if not top_val:
                    continue
                for r_idx in range(m_range.min_row, min(m_range.max_row, max_r) + 1):
                    for c_idx in range(m_range.min_col, min(m_range.max_col, max_c) + 1):
                        if not grid[r_idx - 1][c_idx - 1]:
                            grid[r_idx - 1][c_idx - 1] = top_val

            non_empty_rows = [row for row in grid if any(row)]
            if len(non_empty_rows) < 2:
                continue

            if (
                len(non_empty_rows) >= 3
                and not any(re.search(r"\d", c) for c in non_empty_rows[1] if c)
                and len(set(c for c in non_empty_rows[0] if c)) < len([c for c in non_empty_rows[1] if c])
            ):
                merged_header: list[str] = []
                for h1, h2 in zip(non_empty_rows[0], non_empty_rows[1]):
                    if h1 and h2 and h1 != h2:
                        merged_header.append(f"{h1} - {h2}")
                    else:
                        merged_header.append(h2 or h1)
                non_empty_rows = [merged_header] + non_empty_rows[2:]

            chunks = TableDistiller.serialize_table(
                non_empty_rows,
                caption=sheet_name,
                tag_label="BẢNG XLSX",
                max_chars=max_chars,
            )
            out.extend(chunks)
        return out

    @classmethod
    def extract_xlsx_file(
        cls,
        path: str | Path,
        *,
        max_chars: int = TableDistiller.MAX_CHUNK_CHARS,
    ) -> list[str]:
        """Đọc tệp .xlsx trên đĩa và trả về danh sách các đoạn `[BẢNG XLSX: ...]`.

        Args:
            path: Đường dẫn tới tệp .xlsx trên đĩa.
            max_chars: Giới hạn ký tự tối đa cho mỗi đoạn bảng đầu ra.

        Returns:
            Danh sách các đoạn văn bản `[BẢNG XLSX: ...]`.
        """
        try:
            data = Path(path).read_bytes()
        except OSError:
            return []
        return cls.extract_xlsx_bytes(data, max_chars=max_chars)


_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_TEXT_PAREN_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)")
_PDF_HEX_UTF16_RE = re.compile(rb"<(FEFF[0-9A-Fa-f]+)>")


def _unescape_pdf_literal(raw: bytes) -> str:
    """Giải mã chuỗi ký tự literal trong toán tử văn bản PDF."""
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == 92 and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in (110, 114, 116):
                out.append(32)
                i += 2
                continue
            out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return bytes(out).decode("utf-8", errors="replace").strip()


def extract_pdf_paragraphs(
    pdf_bytes: bytes,
    *,
    max_chars: int = TableDistiller.MAX_CHUNK_CHARS,
) -> list[str]:
    """Trích xuất văn bản từ tệp PDF số thành các đoạn `[TRÍCH ĐÍNH KÈM PDF - Trang N] ...`.

    Args:
        pdf_bytes: Nội dung nhị phân của tệp PDF.
        max_chars: Giới hạn ký tự tối đa cho mỗi đoạn văn đầu ra.

    Returns:
        Danh sách các đoạn văn trích xuất từ tệp PDF, mỗi đoạn không vượt quá max_chars.
    """
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        return []

    pages_text: list[str] = []

    for mod_name in ("fitz", "pypdf", "pdfplumber"):
        try:
            if mod_name == "fitz":
                import fitz  # type: ignore[import-not-found]

                doc = fitz.open(stream=pdf_bytes, filetype="pdf")
                pages_text = [page.get_text("text").strip() for page in doc]
                break
            if mod_name == "pypdf":
                import pypdf  # type: ignore[import-not-found]

                reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
                pages_text = [(p.extract_text() or "").strip() for p in reader.pages]
                break
            if mod_name == "pdfplumber":
                import pdfplumber  # type: ignore[import-not-found]

                with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
                    pages_text = [(p.extract_text() or "").strip() for p in pdf.pages]
                break
        except Exception:
            continue

    if not any(pages_text):
        for idx, m in enumerate(_PDF_STREAM_RE.finditer(pdf_bytes), start=1):
            stream_data = m.group(1)
            for candidate in (stream_data,):
                try:
                    decompressed = zlib.decompress(candidate)
                except Exception:
                    decompressed = candidate
                fragments: list[str] = []
                for pm in _PDF_TEXT_PAREN_RE.finditer(decompressed):
                    txt = _unescape_pdf_literal(pm.group(1))
                    if txt:
                        fragments.append(txt)
                for hm in _PDF_HEX_UTF16_RE.finditer(decompressed):
                    try:
                        raw_hex = bytes.fromhex(hm.group(1).decode("ascii"))
                        txt = raw_hex.decode("utf-16-be", errors="replace").strip()
                        if txt:
                            fragments.append(txt)
                    except Exception:
                        continue
                if fragments:
                    pages_text.append(" ".join(fragments))

    out: list[str] = []
    for page_no, raw_page in enumerate(pages_text, start=1):
        cleaned = " ".join(raw_page.split()).strip()
        if not cleaned:
            continue
        prefix = f"[TRÍCH ĐÍNH KÈM PDF - Trang {page_no}] "
        budget = max(80, max_chars - len(prefix))
        start = 0
        while start < len(cleaned):
            window = cleaned[start : start + budget]
            if start + budget < len(cleaned):
                cut = max(window.rfind(". "), window.rfind("; "), window.rfind(" "))
                cut = cut + 1 if cut > budget // 3 else len(window)
            else:
                cut = len(window)
            piece = cleaned[start : start + cut].strip()
            if piece:
                out.append(f"{prefix}{piece}")
            start += cut
    return out
