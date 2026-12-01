"""Bộ thu thập dữ liệu công bố thông tin Sở Giao dịch Chứng khoán TP.HCM (HOSE)."""

from __future__ import annotations

import html
import json
import re

from src.core.models import Article
from src.processor.extractor import extract_text
from src.scrapers import register
from src.scrapers.capture_mixin import CaptureMixin
from src.scrapers.rss_generic import RSSScraper

_NEWS_ID_RE = re.compile(r"/(\d+)(?:\?|$|/)")


class _InlineJsonResponse:
    """Bản ghi phản hồi nhẹ dùng để lưu dữ liệu JSON chi tiết HOSE sang tầng Bronze."""

    def __init__(self, payload: str, status_code: int = 200):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.text = payload
        self.content = payload.encode("utf-8")
        self.encoding = "utf-8"
        self.headers = {"content-type": "application/json; charset=utf-8"}


@register("hose")
class HoseScraper(CaptureMixin, RSSScraper):
    """Lớp thu thập công bố thông tin HOSE kết hợp RSS và API chi tiết chính thức.

    Attributes:
        detail_api_template: Mẫu URL API JSON lấy nội dung chi tiết bản tin HOSE.
        media_api_template: Mẫu URL API JSON lấy danh sách tệp đính kèm bản tin.
        base_url: Đường dẫn gốc trang web HOSE dùng làm Referer.
    """

    DETAIL_API_TEMPLATE = "https://api.hsx.vn/n/api/v1/1/news/{news_id}"
    MEDIA_API_TEMPLATE = "https://api.hsx.vn/m/api/v1/1/mediafiles/1/{news_id}?pageIndex=1&pageSize=20"

    def __init__(self, config, http, dedup):
        super().__init__(config, http, dedup)
        detail = config.get("detail", {})
        self.detail_api_template = detail.get("detail_api_template", self.DETAIL_API_TEMPLATE)
        self.media_api_template = detail.get("media_api_template", self.MEDIA_API_TEMPLATE)
        self.base_url = config.get("base_url", "https://www.hsx.vn/")
        self._init_capture()

    def _fetch_json(self, url: str) -> tuple[dict | None, object | None]:
        """Tải dữ liệu JSON từ API HOSE và ghi nhận trạng thái backoff khi có phản hồi HTTP."""
        timeout = self.config.get("timeout", 30)
        if hasattr(self.http, "get_response"):
            if self.backoff is not None:
                self.backoff.before_fetch("hsx.vn")
            resp = self.http.get_response(url, referer=self.base_url, timeout=timeout)
            status = getattr(resp, "status_code", None) if resp is not None else None
            if self.backoff is not None:
                self.backoff.observe("hsx.vn", status if status is not None else 503)
            if resp is None or not getattr(resp, "ok", False):
                return None, resp
            try:
                return resp.json(), resp
            except ValueError:
                return None, resp
        data = self.http.get_json(url, referer=self.base_url, timeout=timeout)
        return (data if isinstance(data, dict) else None), None

    def enrich(self, article: Article) -> None:
        """Lấy chi tiết công bố thông tin và tệp đính kèm từ API HOSE rồi lưu Bronze.

        Args:
            article: Đối tượng Article cần bổ sung nội dung và lưu trữ Bronze.
        """
        inline = article.metadata.pop("_inline_html", "")
        if not self.extract_full:
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            return

        if self._details_fetched >= self.max_details:
            article.content_text = (extract_text(inline) if inline else article.summary) or article.summary
            article.metadata["detail_deferred"] = True
            return

        match = _NEWS_ID_RE.search(article.url or "")
        if not match:
            article.content_text = article.summary
            return

        news_id = match.group(1)
        detail_url = self.detail_api_template.format(news_id=news_id)
        detail_json, raw_resp = self._fetch_json(detail_url)
        data = (detail_json or {}).get("data") if isinstance(detail_json, dict) else None
        if not isinstance(data, dict) or not data:
            if raw_resp is not None:
                cap = self.raw_store.save(
                    article.source_domain or "hsx.vn",
                    detail_url,
                    article.url_title_hash,
                    raw_resp,
                    fetched_at=article.fetched_at,
                )
                article.metadata["capture"] = cap
            article.content_text = article.summary
            self.errors.append(f"hose detail fetch failed: {detail_url}")
            return

        media_url = self.media_api_template.format(news_id=news_id)
        media_json, _ = self._fetch_json(media_url)
        media_list = ((media_json or {}).get("data") or {}).get("list") or []
        if not isinstance(media_list, list):
            media_list = []

        title_txt = str(data.get("title") or article.title or "").strip()
        summary_txt = extract_text(str(data.get("summary") or "")) or article.summary or title_txt
        if len(summary_txt) < 40 and title_txt and title_txt.lower() not in summary_txt.lower():
            p1 = f"{title_txt} — {summary_txt}"
        else:
            p1 = summary_txt

        code = str(data.get("code") or "").strip().upper()
        if code and code not in article.symbols:
            article.symbols.append(code)
        cat_name = str(data.get("catName") or "").strip()
        related_name = str(data.get("relatedName") or "").strip()
        files = [
            str(item.get("fileName") or "").strip()
            for item in media_list
            if isinstance(item, dict) and str(item.get("fileName") or "").strip()
        ]

        meta_parts = ["Công bố thông tin trên Sở Giao dịch Chứng khoán TP.HCM (HOSE)"]
        if cat_name:
            meta_parts.append(f"Chuyên mục: {cat_name}")
        if code:
            meta_parts.append(f"Mã chứng khoán: {code}")
        if related_name:
            meta_parts.append(f"Tổ chức liên quan: {related_name}")
        if files:
            meta_parts.append("Tài liệu đính kèm: " + "; ".join(files[:5]))
        p2 = ". ".join(meta_parts) + "."

        content_html = (
            f"<article><h1>{html.escape(title_txt)}</h1>"
            f"<p>{html.escape(p1)}</p>"
            f"<p>{html.escape(p2)}</p></article>"
        )
        bronze_payload = json.dumps(
            {
                "title": title_txt,
                "content": content_html,
                "news": data,
                "media": media_list,
            },
            ensure_ascii=False,
        )
        cap = self.raw_store.save(
            article.source_domain or "hsx.vn",
            detail_url,
            article.url_title_hash,
            _InlineJsonResponse(bronze_payload),
            fetched_at=article.fetched_at,
        )
        article.metadata["capture"] = cap
        article.content_html = content_html
        article.content_text = extract_text(content_html) or p1
        self._details_fetched += 1
