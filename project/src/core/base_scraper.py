"""Lớp cơ sở trừu tượng định nghĩa quy trình thu thập dữ liệu theo mẫu Template Method."""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from datetime import datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from loguru import logger

from src.core.htmltitle import extract_page_title
from src.core.models import VN_TZ, Article, ScrapeResult, now_vn_iso
from src.crawler.http_client import HTTPClient
from src.db.dedup import DedupCache

_HTML_DATE_TEXT_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s+(\d{1,2}):(\d{2})\b")
_JSONLD_DATE_RE = re.compile(r'"datePublished"\s*:\s*"([^"]+)"')
_FALLBACK_DATE_SELECTORS = (
    "span.post-time",
    "span.pdate",
    "span.date",
    "div.date",
    "div.detail-time",
)


def extract_published_at(html: str, date_scope: str = "") -> str:
    """Trích xuất ngày xuất bản chuẩn ISO 8601 từ mã nguồn HTML trang chi tiết.

    Args:
        html: Chuỗi mã nguồn HTML của trang chi tiết bài viết.
        date_scope: Bộ chọn CSS tùy chọn định vị vùng chứa ngày đăng.

    Returns:
        Chuỗi thời gian chuẩn ISO 8601 hoặc chuỗi rỗng nếu không xác định được.
    """
    if not html:
        return ""
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        return ""

    for attrs in (
        {"property": "article:published_time"},
        {"itemprop": "datePublished"},
        {"name": "pubdate"},
        {"property": "og:published_time"},
    ):
        tag = soup.find("meta", attrs=attrs)
        val = (tag.get("content") or "").strip() if tag else ""
        if val:
            return val

    time_tag = soup.find("time", attrs={"datetime": True})
    if time_tag and (time_tag.get("datetime") or "").strip():
        return time_tag["datetime"].strip()

    m_json = _JSONLD_DATE_RE.search(html)
    if m_json:
        return m_json.group(1).strip()

    selectors = ([date_scope] if date_scope else []) + list(_FALLBACK_DATE_SELECTORS)
    for sel in selectors:
        try:
            node = soup.select_one(sel)
        except Exception:
            node = None
        if node is None:
            continue
        m_dt = _HTML_DATE_TEXT_RE.search(node.get_text(" ", strip=True))
        if m_dt:
            d, mo, y, hh, mm = (int(g) for g in m_dt.groups())
            try:
                return datetime(y, mo, d, hh, mm, tzinfo=VN_TZ).isoformat(timespec="seconds")
            except ValueError:
                continue
    return ""


class BaseScraper(ABC):
    """Lớp cơ sở trừu tượng cho các scraper trong hệ thống.

    Attributes:
        config: Cấu hình hoạt động của scraper.
        name: Tên định danh của scraper.
        http: Client HTTP dùng để gửi yêu cầu mạng.
        dedup: Bộ nhớ đệm kiểm tra chống trùng lặp.
        errors: Danh sách lỗi ghi nhận trong chu kỳ hiện tại.
        disabled: Cờ báo trạng thái tạm dừng thu thập.
    """

    def __init__(self, config: dict, http: HTTPClient, dedup: DedupCache):
        self.config = config
        self.name: str = config["name"]
        self.http = http
        self.dedup = dedup
        self.errors: list[str] = []
        self.disabled: bool = not config.get("enabled", True)

    def run(self) -> ScrapeResult:
        """Thực thi chu kỳ thu thập dữ liệu qua các bước chuẩn hóa.

        Returns:
            Đối tượng ScrapeResult chứa danh sách bài viết mới và thống kê lỗi.
        """
        self.errors = []
        started = time.monotonic()
        if self.disabled:
            logger.info("[{}] disabled, skipping", self.name)
            return ScrapeResult(scraper=self.name)

        try:
            raw_items = self.fetch_list()
        except Exception as e:
            logger.error("[{}] fetch_list failed: {}", self.name, e)
            self.errors.append(f"fetch_list: {e}")
            raw_items = []

        via = self.config.get("discovery_via", "listing")
        articles: list[Article] = []
        for raw in raw_items:
            try:
                a = self.parse_item(raw)
            except Exception as e:
                logger.warning("[{}] parse_item failed: {}", self.name, e)
                self.errors.append(f"parse_item: {e}")
                self._discover_raw_fallback(raw, via)
                continue
            if a:
                articles.append(a)
            else:
                self._discover_raw_fallback(raw, via)

        # Rule 10 (ADR 0013): ghi sổ phát hiện TRƯỚC mọi bước lọc, và chỉ bỏ bản sao kỹ thuật.
        # Trùng ngữ nghĩa là việc của bước cụm hoá sau Bronze, không bao giờ loại bài ở đây.
        new = []
        seen_keys: set[str] = set()
        for a in articles:
            key, _is_new, alias_form = self.dedup.discover(a.url, a.source_domain or self.name, via)
            if a.metadata.pop("_filtered_out", False):
                continue
            # Hash đã thấy chỉ đủ để bỏ qua khi sổ phát hiện xác nhận bài đã vào kho. Bài từng bị
            # đánh dấu đã thấy mà chưa có dòng `articles` (lọc mờ cũ) được lấy lại.
            if self.dedup.is_duplicate(a.url, a.title) and (not key or self.dedup.is_captured(key)):
                continue
            if key and (key in seen_keys or (alias_form and self.dedup.is_captured(key))):
                logger.debug("[{}] url alias skipped: {}", self.name, a.url[:80])
                continue
            if key:
                seen_keys.add(key)
            new.append(a)

        for a in new:
            try:
                self.enrich(a)
            except Exception as e:
                logger.warning("[{}] enrich failed for {}: {}", self.name, a.url, e)
                self.errors.append(f"enrich {a.url}: {e}")
            a.processed_at = now_vn_iso()
            # Đánh dấu đã xem được thực hiện cùng transaction ghi bài viết vào cơ sở dữ liệu.

        duration = time.monotonic() - started
        logger.info("[{}] cycle done: fetched={} new={} errors={} in {:.1f}s",
                    self.name, len(raw_items), len(new), len(self.errors), duration)
        return ScrapeResult(scraper=self.name, fetched=len(raw_items),
                            new=new, errors=list(self.errors), duration_s=duration)

    @abstractmethod
    def fetch_list(self) -> list[dict]:
        """Lấy danh sách các bản ghi thô từ nguồn dữ liệu.

        Returns:
            Danh sách các bản ghi thô dạng dictionary.
        """

    @abstractmethod
    def parse_item(self, raw: dict) -> Article | None:
        """Phân tích một bản ghi thô thành đối tượng Article.

        Args:
            raw: Bản ghi thô thu thập từ nguồn.

        Returns:
            Đối tượng Article đã phân tích hoặc None nếu bản ghi không hợp lệ.
        """

    def enrich(self, article: Article) -> None:
        """Bổ sung nội dung chi tiết cho bài viết từ trang nguồn.

        Args:
            article: Đối tượng Article cần bổ sung nội dung.
        """

    def _discover_raw_fallback(self, raw: object, via: str) -> None:
        """Ghi nhận URL thô vào sổ phát hiện khi bản ghi bị loại hoặc lỗi ở bước phân tích.

        Args:
            raw: Bản ghi thô thu được từ danh sách nguồn.
            via: Kênh phát hiện URL.
        """
        if self.dedup is None:
            return
        cand = ""
        if isinstance(raw, dict):
            cand = str(
                raw.get("url")
                or raw.get("link")
                or raw.get("LinkDetail")
                or raw.get("newsUrl")
                or raw.get("dstockUrl")
                or ""
            ).strip()
        elif isinstance(raw, (tuple, list)) and raw:
            cand = str(raw[0] or "").strip()
        if not cand:
            return
        base = getattr(self, "base_url", "") or getattr(self, "BASE_URL", "")
        if base and not cand.startswith(("http://", "https://")):
            cand = urljoin(str(base).rstrip("/") + "/", cand)
        if not cand.startswith(("http://", "https://")):
            return
        host = urlsplit(cand).netloc.lower().removeprefix("www.") or self.name
        try:
            self.dedup.discover(cand, host, via)
        except Exception:
            pass

    def article_from_url(self, url: str) -> Article | None:
        """Dựng Article tối thiểu từ một URL bằng cách đọc tiêu đề và ngày đăng trang chi tiết.

        Args:
            url: URL bài viết do sổ phát hiện hoặc kênh đối chiếu cung cấp.

        Returns:
            Article có tiêu đề hợp lệ, hoặc None khi không tải được hay không tìm ra tiêu đề.
        """
        host = urlsplit(url).netloc.lower().removeprefix("www.")
        timeout = self.config.get("timeout", 30)
        referer = f"https://{host}/"
        html = None

        if hasattr(self, "_capture_and_extract") and hasattr(self.http, "get_response"):
            if getattr(self, "respect_robots", False) and getattr(self, "robots", None) is not None:
                if not self.robots.allowed(url):
                    return None
            resp = self.http.get_response(url, referer=referer, timeout=timeout)
            self._prefetched_response = (url, resp)
            if resp is not None and getattr(resp, "ok", False):
                html = getattr(resp, "text", "") or ""
        elif self.http is not None:
            html = self.http.get(url, referer=referer, timeout=timeout)

        if not html:
            self._prefetched_response = None
            return None
        title = extract_page_title(html)
        if not title:
            self._prefetched_response = None
            return None
        published_at = extract_published_at(html, getattr(self, "date_scope", ""))
        return Article(
            url=url,
            title=title,
            source_domain=host,
            published_at=published_at,
            metadata={"language": self.config.get("language", "vi"), "backfill": True},
        )

    def backfill_url(self, url: str) -> Article | None:
        """Cào một bài theo URL qua đúng đường enrich và Bronze của scraper này.

        Args:
            url: URL bài viết cần lấy.

        Returns:
            Article đã bổ sung nội dung và `processed_at`, hoặc None khi không dựng được bài.
        """
        self._prefetched_response = None
        article = self.article_from_url(url)
        if article is None:
            return None
        if hasattr(self, "_details_fetched"):
            self._details_fetched = 0
        try:
            self.enrich(article)
        except Exception as e:
            logger.warning("[{}] backfill enrich failed for {}: {}", self.name, url, e)
            self.errors.append(f"backfill enrich {url}: {e}")
        finally:
            self._prefetched_response = None
        article.processed_at = now_vn_iso()
        return article
