"""Bộ thu thập dữ liệu công bố thông tin Sở Giao dịch Chứng khoán Hà Nội (HNX)."""

from __future__ import annotations

import html
import json

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from src.agent.distill import split_paragraphs
from src.core.base_scraper import extract_published_at
from src.core.models import Article
from src.processor.extractor import extract_content, extract_text
from src.scrapers import register
from src.scrapers.rss_capture import RssCaptureScraper, _meta_content

_BLOCK_TAGS = frozenset({
    "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "section", "article", "header", "footer",
    "ul", "ol", "table", "thead", "tbody", "tfoot",
})
_SKIP_TAGS = frozenset({"script", "style", "noscript"})
_EMPTY_MARKERS = (
    "vui lòng bật javascript",
    "please enable javascript",
    "checking your browser",
    "access denied",
    "captcha",
)


class _InlineJsonResponse:
    """Bản ghi phản hồi nhẹ dùng để lưu dữ liệu JSON chi tiết HNX sang tầng Bronze."""

    def __init__(self, payload: str, status_code: int = 200):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.text = payload
        self.content = payload.encode("utf-8")
        self.encoding = "utf-8"
        self.headers = {"content-type": "application/json; charset=utf-8"}


class _InlineHtmlResponse:
    """Bản ghi phản hồi nhẹ bọc chuỗi HTML thô khi client chỉ cung cấp phương thức get."""

    def __init__(self, payload: str, status_code: int = 200):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.text = payload
        self.content = payload.encode("utf-8")
        self.encoding = "utf-8"
        self.headers = {"content-type": "text/html; charset=utf-8"}


def _inline_text(node: Tag | None) -> str:
    """Nối văn bản các thẻ nội tuyến liên tiếp mà không chèn dấu xuống dòng giữa từ.

    Args:
        node: Thẻ BeautifulSoup chứa văn bản và thẻ nội tuyến.

    Returns:
        Chuỗi văn bản đã chuẩn hóa khoảng trắng.
    """
    if node is None:
        return ""
    parts: list[str] = []
    for child in node.descendants:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            parent_name = (getattr(child.parent, "name", "") or "").lower()
            if parent_name in _SKIP_TAGS:
                continue
            parts.append(str(child))
        elif isinstance(child, Tag) and (child.name or "").lower() == "br":
            parts.append(" ")
    return " ".join("".join(parts).split())


def _extract_blocks(root: Tag | None) -> list[str]:
    """Trích xuất các đoạn văn bản từ vùng nội dung HNX theo ranh giới thẻ khối.

    Args:
        root: Thẻ BeautifulSoup gốc của vùng nội dung cần trích xuất.

    Returns:
        Danh sách các đoạn văn bản sạch đã loại bỏ trùng lặp theo thứ tự xuất hiện.
    """
    if root is None:
        return []
    blocks: list[str] = []
    inline_buf: list[str] = []

    def _flush() -> None:
        if not inline_buf:
            return
        text = " ".join("".join(inline_buf).split())
        inline_buf.clear()
        if text:
            blocks.append(text)

    def _walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                inline_buf.append(str(child))
            elif isinstance(child, Tag):
                name = (child.name or "").lower()
                if name in _SKIP_TAGS:
                    continue
                if name == "br":
                    _flush()
                elif name == "tr":
                    _flush()
                    cells = [
                        _inline_text(cell)
                        for cell in child.find_all(["th", "td"], recursive=False)
                    ]
                    if not cells:
                        cells = [
                            _inline_text(cell)
                            for cell in child.find_all(["th", "td"])
                        ]
                    row_txt = " | ".join(c for c in cells if c)
                    if row_txt:
                        blocks.append(row_txt)
                elif name in _BLOCK_TAGS:
                    _flush()
                    _walk(child)
                    _flush()
                else:
                    _walk(child)

    _walk(root)
    _flush()
    return list(dict.fromkeys(blocks))


@register("hnx")
class HnxScraper(RssCaptureScraper):
    """Lớp thu thập công bố thông tin HNX kế thừa RSS Bronze capture và chuẩn hóa phần tin ngắn."""

    def _fetch_detail_response(self, url: str, domain: str, referer: str):
        """Tải phản hồi HTTP trang chi tiết HNX kèm kiểm soát crawl-delay và backoff."""
        if getattr(self, "robots", None) is not None and hasattr(self.http, "rate_limiter"):
            cd = self.robots.crawl_delay(domain)
            if cd and cd > 0:
                self.http.rate_limiter.wait(url, cd)

        timeout = self.config.get("timeout", 30)
        prefetched = getattr(self, "_prefetched_response", None)
        if prefetched is not None and prefetched[0] == url:
            self._prefetched_response = None
            resp = prefetched[1]
        elif hasattr(self.http, "get_response"):
            if getattr(self, "backoff", None) is not None:
                self.backoff.before_fetch(domain)
            resp = self.http.get_response(url, referer=referer, timeout=timeout)
        else:
            if getattr(self, "backoff", None) is not None:
                self.backoff.before_fetch(domain)
            raw_txt = self.http.get(url, referer=referer, timeout=timeout)
            resp = _InlineHtmlResponse(raw_txt) if raw_txt else None

        status = getattr(resp, "status_code", None) if resp is not None else None
        if getattr(self, "backoff", None) is not None:
            self.backoff.observe(domain, status if status is not None else 503)
        if (
            resp is not None
            and status in (429, 503)
            and getattr(self, "proxy_rotation", False)
            and hasattr(self.http, "rotate_proxy")
        ):
            self.http.rotate_proxy()
        return resp

    def enrich(self, article: Article) -> None:
        """Tải trang chi tiết HNX, chuẩn hóa đoạn văn bản công bố và lưu Bronze JSON sạch.

        Args:
            article: Đối tượng Article cần bổ sung nội dung chi tiết.
        """
        inline = article.metadata.pop("_inline_html", "")
        if not self.extract_full:
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            return

        if self._details_fetched >= self.max_details:
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            article.metadata["detail_deferred"] = True
            return

        url = article.url
        domain = article.source_domain or "hnx.vn"
        referer = self.base_url or f"https://{domain}/"

        if (
            getattr(self, "respect_robots", False)
            and getattr(self, "robots", None) is not None
            and not self.robots.allowed(url)
        ):
            cap = article.metadata.setdefault("capture", {})
            cap["capture_status"] = "skipped_robots"
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            self.errors.append(f"robots disallow: {url}")
            return

        resp = self._fetch_detail_response(url, domain, referer)
        if resp is None or not getattr(resp, "ok", False):
            if getattr(self, "raw_store", None) is not None:
                cap = self.raw_store.save(
                    domain,
                    url,
                    article.url_title_hash,
                    resp,
                    fetched_at=article.fetched_at,
                )
                article.metadata["capture"] = cap
                if cap.get("capture_status") == "deleted_at_source":
                    article.metadata["source_deleted"] = True
            if inline:
                article.content_html = inline
                article.content_text = extract_text(inline) or article.summary
            else:
                article.content_text = article.summary
            self.errors.append(f"detail fetch failed: {url}")
            return

        raw_html = getattr(resp, "text", None) or ""
        if not raw_html and getattr(resp, "content", None):
            enc = getattr(resp, "encoding", None) or "utf-8"
            raw_html = resp.content.decode(enc, errors="replace")

        if not raw_html or not raw_html.strip():
            if getattr(self, "raw_store", None) is not None:
                cap = self.raw_store.save(
                    domain,
                    url,
                    article.url_title_hash,
                    resp,
                    fetched_at=article.fetched_at,
                    missing=["empty_response"],
                )
                article.metadata["capture"] = cap
            else:
                article.metadata.setdefault("capture", {})["capture_status"] = "failed"
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            self.errors.append(f"empty detail response: {url}")
            return

        if not getattr(article, "published_at", "") and (
            getattr(article, "metadata", None) or {}
        ).get("backfill"):
            recovered_dt = extract_published_at(raw_html, getattr(self, "date_scope", ""))
            if recovered_dt:
                article.published_at = recovered_dt

        soup = BeautifulSoup(raw_html, "lxml")
        selector = getattr(self, "content_selector", "div.divContentArticlesDetail")
        detail_root = soup.select_one(selector) if selector else None
        scope = detail_root or soup

        title_node = scope.select_one("div.Box-TieuDe") or soup.select_one("div.Box-TieuDe")
        time_node = scope.select_one("div.Box-Thoigian") or soup.select_one("div.Box-Thoigian")
        body_node = scope.select_one("div.Box-Noidung") or soup.select_one("div.Box-Noidung")
        attach_node = scope.select_one("div.divLstFileAttach") or soup.select_one("div.divLstFileAttach")

        title_txt = _inline_text(title_node) or " ".join((article.title or "").split())
        time_txt = _inline_text(time_node)
        body_blocks = _extract_blocks(body_node)
        attach_names = list(
            dict.fromkeys(
                txt
                for txt in (
                    _inline_text(p)
                    for p in (attach_node.find_all(["p", "a"]) if attach_node else [])
                )
                if txt
            )
        )

        header_parts = [title_txt] if title_txt else []
        if time_txt:
            header_parts.append(f"Thời gian công bố: {time_txt}")
        header_parts.append("Sở Giao dịch Chứng khoán Hà Nội (HNX)")
        p_header = " — ".join(header_parts) + "."

        paragraphs: list[str] = []
        if title_node is None and body_node is None and attach_node is None:
            fallback_blocks = _extract_blocks(detail_root) if detail_root is not None else []
            if not fallback_blocks:
                density_html = self._density_extract(raw_html) if hasattr(self, "_density_extract") else None
                fallback_txt = extract_text(density_html) if density_html else (
                    extract_content(url, html=raw_html).get("content") or ""
                )
                fallback_blocks = split_paragraphs(fallback_txt)
            if p_header:
                paragraphs.append(p_header)
            paragraphs.extend(fallback_blocks)
        elif len(body_blocks) >= 2:
            joined_lower = " ".join(body_blocks).lower()
            if title_txt and title_txt.lower() not in joined_lower:
                paragraphs.append(p_header)
            paragraphs.extend(body_blocks)
            if attach_names:
                paragraphs.append(
                    "Tài liệu đính kèm công bố trên HNX: " + "; ".join(attach_names[:15]) + "."
                )
        else:
            paragraphs.append(p_header)
            body_joined = " ".join(body_blocks).strip()
            if body_joined and len(body_joined) >= 40:
                paragraphs.append(body_joined)
            if attach_names:
                paragraphs.append(
                    "Tài liệu công bố thông tin chính thức trên HNX: "
                    + "; ".join(attach_names[:15])
                    + "."
                )
            elif len(paragraphs) < 2:
                paragraphs.append(
                    "Thông báo công bố thông tin chính thức được phát hành trên cổng Sở Giao dịch Chứng khoán Hà Nội (HNX)."
                )

        paragraphs = [p for p in dict.fromkeys(paragraphs) if p]
        escaped_title = html.escape(title_txt or article.title or "")
        body_html_parts = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
        content_html = f"<article><h1>{escaped_title}</h1>{body_html_parts}</article>"

        missing: list[str] = []
        low_head = raw_html[:4000].lower()
        if any(marker in low_head for marker in _EMPTY_MARKERS) or not paragraphs:
            missing.append("incomplete_render")

        if getattr(self, "raw_store", None) is not None:
            bronze_payload = json.dumps(
                {
                    "title": title_txt or article.title or "",
                    "content": content_html,
                    "attachments": attach_names,
                    "raw_html": raw_html,
                },
                ensure_ascii=False,
            )
            cap = self.raw_store.save(
                domain,
                url,
                article.url_title_hash,
                _InlineJsonResponse(bronze_payload),
                fetched_at=article.fetched_at,
                missing=missing,
            )
            article.metadata["capture"] = cap

        article.content_html = content_html
        article.content_text = "\n".join(paragraphs)
        self._details_fetched += 1
        if getattr(self, "category_meta", ""):
            section = _meta_content(raw_html, self.category_meta)
            if section and section not in article.categories:
                article.categories.insert(0, section)
