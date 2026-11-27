"""Kiểm định toàn diện nâng cấp Spearhead Wave B (ADR 0022):
- TableDistiller bảo toàn bảng số liệu tài chính, lặp tiêu đề khi tách đoạn (<= 1600 ký tự),
  giữ nguyên bất biến chuỗi con nguyên văn (para in cleaned_text) và vượt cổng DoD.
- Tinh chế Silver tức thì ngay trong chu kỳ capture của Orchestrator (derive_inline_for_article).
- Ghi nhận URL vào sổ phát hiện discovered_urls TRƯỚC bộ lọc nội dung (Rule 10 §2.2).
- backfill_url() chỉ gọi 1 lượt HTTP GET duy nhất và khôi phục đúng published_at từ trang chi tiết.
- Nhận diện mã bài vneconomy.vn trong url_key() mà không bắt nhầm hậu tố tháng/năm.
- Phát hiện trượt cấu trúc DOM trên luồng bài mới theo từng tên miền (detect_domain_drift).
- Trích xuất bảng số liệu Excel (.xlsx, có ô gộp) qua SheetExtractor và văn bản PDF số qua extract_pdf_paragraphs.
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
import zlib
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.orchestrator as orch_mod
from scripts.article_expand import build_gold_output
from src.agent.distill import MAX_PARAGRAPH_CHARS, TableDistiller, distill, split_paragraphs
from src.agent.dod import check_dod
from src.agent.pruner import clean_article_paragraphs, is_boilerplate_paragraph
from src.core.base_scraper import BaseScraper
from src.core.urlnorm import url_key
from src.db.dedup import DedupCache
from src.db.store import ArticleStore
from src.orchestrator import Orchestrator
from src.pipeline.change_detect import check_store_domain_drift, detect_domain_drift
from src.pipeline.periodic_reports import SheetExtractor, extract_pdf_paragraphs
from src.pipeline.reconcile import sitemap_urls
from src.pipeline.silver_builder import SilverBuilder
from src.scrapers import REGISTRY
from src.scrapers.capture_mixin import CaptureMixin
from src.scrapers.rss_generic import RSSScraper


def test_table_distiller_preserves_financial_tables_and_repeats_headers_on_split():
    """Bảng BCTC HTML được tuần tự hóa thành các đoạn [BẢNG: ...] <= 1600 ký tự,
    lặp lại tiêu đề cột khi tách, giữ nguyên văn trong cleaned_text và vượt cổng DoD.
    """
    rows_html = ["<tr><th>Chỉ tiêu tài chính</th><th>Quý 3/2026 (Tỷ đồng)</th><th>Quý 3/2025 (Tỷ đồng)</th><th>Tăng trưởng YoY (%)</th></tr>"]
    for idx in range(1, 35):
        rows_html.append(
            f"<tr><td>Khoản mục doanh thu và lợi nhuận bộ phận số {idx:02d} của tập đoàn</td>"
            f"<td>{1000 + idx * 50}</td><td>{900 + idx * 40}</td><td>+{11 + (idx % 9)},5%</td></tr>"
        )
    html = (
        "<html><head><title>HPG công bố BCTC Quý 3/2026</title></head><body>"
        "<article><p>Tập đoàn Hòa Phát (HPG) vừa công bố báo cáo tài chính hợp nhất quý 3 năm 2026 "
        "với kết quả tăng trưởng vượt dự báo nhờ sản lượng thép xây dựng và HRC phục hồi mạnh.</p>"
        f"<table>{''.join(rows_html)}</table>"
        "</article></body></html>"
    )
    meta = {
        "source_url": "https://cafef.vn/hpg-bctc-q3-188261005123456789.chn",
        "url_title_hash": "hpg_table_hash_001",
        "content_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "html_path": "data/raw_html/cafef.vn/20261005/hpg_table_hash_001.html",
        "fetch_ts": "2026-10-05T09:00:00+07:00",
        "encoding": "utf-8",
        "capture_status": "ok",
    }
    silver = SilverBuilder().build(meta, html.encode("utf-8"))
    cleaned_text = silver["cleaned_text"]

    paragraphs = distill(cleaned_text)
    table_paras = [p for p in paragraphs if p.startswith("[BẢNG:")]

    # Bảng 34 hàng dài > 1600 ký tự nên phải được chia thành >= 2 đoạn, mỗi đoạn đều mang đầu đề
    assert len(table_paras) >= 2
    for tp in table_paras:
        assert len(tp) <= MAX_PARAGRAPH_CHARS
        assert tp.startswith("[BẢNG: Chỉ tiêu tài chính | Quý 3/2026 (Tỷ đồng) | Quý 3/2025 (Tỷ đồng) | Tăng trưởng YoY (%)] ; ")
        # Bất biến sống còn: mỗi đoạn chắt lọc là chuỗi con nguyên văn của cleaned_text
        assert tp in cleaned_text
        assert not is_boilerplate_paragraph(tp)

    # Kiểm định trích dẫn bằng chỉ số đoạn c: [0, 1] qua build_gold_output và check_dod
    table_idx = paragraphs.index(table_paras[0])
    rec = {
        "i": 0,
        "s": "Hòa Phát công bố BCTC quý 3/2026 với doanh thu và lợi nhuận bộ phận tăng trưởng tích cực.",
        "k": ["Sản lượng thép xây dựng và HRC phục hồi mạnh trong quý 3/2026"],
        "im": "Kết quả kinh doanh quý 3 vượt kỳ vọng củng cố biên lợi nhuận và hỗ trợ định giá cổ phiếu HPG.",
        "sn": "pos",
        "ts": "today",
        "c": [0, table_idx],
    }
    gold_out, err = build_gold_output("hpg_table_hash_001", rec, paragraphs)
    assert gold_out is not None, err
    assert table_paras[0] in gold_out["citations"]

    ok, reasons = check_dod(gold_out, {"cleaned_text": cleaned_text})
    assert ok, reasons


def test_table_distiller_ignores_non_numeric_layout_tables():
    """Bảng dàn trang hoặc bảng điều hướng không chứa số liệu (< 20% mật độ số) phải bị bỏ qua."""
    layout_rows = [
        ["Chuyên mục", "Liên kết nhanh", "Ghi chú"],
        ["Chứng khoán", "Cổ phiếu niêm yết", "Xem chi tiết"],
        ["Bất động sản", "Quy hoạch đô thị", "Xem chi tiết"],
    ]
    assert TableDistiller.is_data_table(layout_rows) is False
    assert TableDistiller.serialize_table(layout_rows) == []

    # Bảng chỉ có 1 cột cũng bị loại
    single_col = [["Chỉ tiêu"], ["1.200 tỷ đồng"], ["3.400 tỷ đồng"]]
    assert TableDistiller.is_data_table(single_col) is False


def test_inline_silver_derivation_on_orchestrator_capture(tmp_path, monkeypatch):
    """Khi scraper thu thập bài mới có tạo tác Bronze trong Orchestrator.run_cycle(),
    Silver JSON, Work Package JSON và hàng đợi work_items phải được tạo tức thì trong cùng chu kỳ.
    """
    monkeypatch.setattr(
        "src.crawler.raw_store.resolve_project_path",
        lambda p: Path(p) if Path(p).is_absolute() else tmp_path / p,
    )
    monkeypatch.setattr(
        "src.pipeline.run.resolve_project_path",
        lambda p: Path(p) if Path(p).is_absolute() else tmp_path / p,
    )

    detail_html = (
        "<html><head><meta property='og:title' content='FPT ký hợp đồng AI trị giá 100 triệu USD'/>"
        "<meta property='article:published_time' content='2026-10-05T10:15:00+07:00'/></head>"
        "<body><div id='mainContent'><p>"
        + ("Tập đoàn FPT công bố ký kết hợp đồng cung cấp hạ tầng trí tuệ nhân tạo tại thị trường Nhật Bản. " * 6)
        + "</p></div></body></html>"
    )

    class _FakeResp:
        status_code = 200
        ok = True
        content = detail_html.encode("utf-8")
        text = detail_html
        encoding = "utf-8"
        headers = {"content-type": "text/html; charset=utf-8"}

    class _FakeInlineScraper(CaptureMixin, BaseScraper):
        def __init__(self, config, http, dedup):
            super().__init__(config, http, dedup)
            self._init_capture()
            self.robots = None
            self.backoff = None

        def fetch_list(self):
            return [{"url": "https://cafef.vn/fpt-hop-dong-ai-188261005000001.chn",
                     "title": "FPT ký hợp đồng AI trị giá 100 triệu USD"}]

        def parse_item(self, raw):
            from src.core.models import Article
            return Article(
                url=raw["url"],
                title=raw["title"],
                source_domain="cafef.vn",
                summary="Tóm tắt FPT",
                published_at="2026-10-05T10:15:00+07:00",
            )

        def enrich(self, article):
            self._capture_and_extract(article, "cafef.vn", "https://cafef.vn/", "div#mainContent")
            article.content_text = "Tập đoàn FPT công bố ký kết hợp đồng cung cấp hạ tầng trí tuệ nhân tạo."

    monkeypatch.setattr(orch_mod, "load_settings", lambda: {
        "database": {"path": str(tmp_path / "monocle.db")},
        "logging": {"level": "INFO", "dir": str(tmp_path / "logs")},
        "scheduler": {"interval_minutes": 15},
        "http": {"rate_limit": 0.0, "timeout": 5, "max_retries": 1},
        "notifications": {"dir": str(tmp_path / "notif")},
        "export": {"enabled": False, "dir": str(tmp_path / "exports")},
    })
    cfg = {
        "name": "inlinedomain",
        "method": "api",
        "enabled": True,
        "capture": {"raw_dir": str(tmp_path / "data" / "raw_html"), "min_body_bytes": 100},
        "compliance": {"respect_robots": False},
    }
    monkeypatch.setattr(orch_mod, "list_domains", lambda enabled_only=True: ["inlinedomain"])
    monkeypatch.setattr(orch_mod, "load_domain_config", lambda n: cfg)
    monkeypatch.setitem(REGISTRY, "inlinedomain", _FakeInlineScraper)

    orch = Orchestrator()
    monkeypatch.setattr(orch.http, "get_response", lambda *a, **k: _FakeResp())
    try:
        n = orch.run_cycle()
        assert n == 1

        silver_files = list((tmp_path / "data" / "silver").rglob("*.json"))
        pkg_files = list((tmp_path / "data" / "work_packages").rglob("*.json"))
        assert len(silver_files) == 1
        assert len(pkg_files) == 1

        conn = orch.store._connect()
        wi_count = conn.execute("SELECT COUNT(*) FROM work_items WHERE status='pending'").fetchone()[0]
        conn.close()
        assert wi_count == 1
    finally:
        orch.shutdown()


def test_base_scraper_discovers_url_before_content_filter_rule10(tmp_path):
    """Mọi URL xuất hiện trong RSS feed phải được ghi vào discovered_urls TRƯỚC khi
    filter.any hoặc filter.none loại bài (Rule 10 §2.2), đồng thời giữ nguyên kết quả lọc.
    """
    feed_xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>Feed</title>
    <item><title>Cổ phiếu VCB tăng mạnh</title><link>https://vietnamnet.vn/vcb-tang-100001.html</link>
    <description>Tin chứng khoán</description></item>
    <item><title>Mẹo nấu ăn cuối tuần</title><link>https://vietnamnet.vn/nau-an-100002.html</link>
    <description>Tin đời sống</description></item>
    </channel></rss>"""

    class _Http:
        def get_bytes(self, url, **kw):
            return feed_xml.encode("utf-8")

        def get(self, url, **kw):
            return "<html><body><p>Nội dung bài viết.</p></body></html>"

    store = ArticleStore(db_path=str(tmp_path / "rule10.db"))
    dedup = DedupCache(store, legacy_json_path="")
    try:
        cfg = {
            "name": "vietnamnet",
            "enabled": True,
            "rss": {"feeds": [{"url": "https://vietnamnet.vn/rss/kinh-doanh.rss", "name": "KD"}]},
            "detail": {"extract_full": False},
            "filter": {"any": ["cổ phiếu", "chứng khoán"], "drop_unmatched": True},
            "watchlist": ["VCB"],
        }
        scraper = RSSScraper(cfg, _Http(), dedup)
        res = scraper.run()

        # Chỉ bài VCB vượt qua bộ lọc vào res.new
        assert len(res.new) == 1
        assert res.new[0].url == "https://vietnamnet.vn/vcb-tang-100001.html"
        assert scraper._filtered == 1

        # NHƯNG cả 2 URL (kể cả bài bị filter loại) đều phải có dấu vết trong discovered_urls
        conn = store._connect()
        discovered = {
            r[0] for r in conn.execute("SELECT first_url FROM discovered_urls").fetchall()
        }
        conn.close()
        assert discovered == {
            "https://vietnamnet.vn/vcb-tang-100001.html",
            "https://vietnamnet.vn/nau-an-100002.html",
        }
    finally:
        dedup.close()


def test_backfill_url_single_get_and_recovers_published_at(tmp_path):
    """backfill_url() trên scraper có CaptureMixin chỉ gọi HTTP GET đúng 1 lần (không gọi đôi)
    và khôi phục được published_at từ trang chi tiết.
    """
    html = (
        "<html><head><meta property='og:title' content='MWG: Nghị quyết HĐQT thông qua chia cổ tức'/>"
        "<meta property='article:published_time' content='2026-10-05T14:20:00+07:00'/></head>"
        "<body><div id='mainContent'><p>"
        + ("Nội dung chi tiết nghị quyết Hội đồng quản trị CTCP Đầu tư Thế Giới Di Động. " * 30)
        + "</p></div></body></html>"
    )

    class _Resp:
        status_code = 200
        ok = True
        content = html.encode("utf-8")
        text = html
        encoding = "utf-8"
        headers = {"content-type": "text/html; charset=utf-8"}

    class _CountingHttp:
        def __init__(self):
            self.get_response_calls = 0
            self.get_calls = 0

        def get_response(self, url, **kw):
            self.get_response_calls += 1
            return _Resp()

        def get(self, url, **kw):
            self.get_calls += 1
            return html

    class _CaptureScraper(CaptureMixin, BaseScraper):
        def __init__(self, config, http, dedup):
            super().__init__(config, http, dedup)
            self._init_capture()
            self.robots = None
            self.backoff = None

        def fetch_list(self):
            return []

        def parse_item(self, raw):
            return None

        def enrich(self, article):
            self._capture_and_extract(article, "cafef.vn", "https://cafef.vn/", "div#mainContent")
            article.content_text = "Nội dung chi tiết nghị quyết MWG"

    store = ArticleStore(db_path=str(tmp_path / "bf.db"))
    dedup = DedupCache(store, legacy_json_path="")
    http = _CountingHttp()
    try:
        cfg = {
            "name": "cafef",
            "enabled": True,
            "capture": {"raw_dir": str(tmp_path / "raw_html"), "min_body_bytes": 200},
            "compliance": {"respect_robots": False},
        }
        scraper = _CaptureScraper(cfg, http, dedup)
        url = "https://cafef.vn/mwg-nghi-quyet-188261005142000123.chn"
        art = scraper.backfill_url(url)

        assert art is not None
        assert art.title == "MWG: Nghị quyết HĐQT thông qua chia cổ tức"
        assert art.published_at == "2026-10-05T14:20:00+07:00"
        assert art.metadata["capture"]["capture_status"] == "ok"
        # Chỉ gọi HTTP get_response đúng 1 lần duy nhất cho cả article_from_url() và enrich()
        assert http.get_response_calls == 1
        assert http.get_calls == 0
    finally:
        dedup.close()


def test_vneconomy_url_key_extracts_article_id_without_false_month_match():
    """url_key() rút mã bài số của vneconomy.vn (6-18 chữ số) kể cả khi đổi slug,
    nhưng không gộp nhầm các URL chỉ kết thúc bằng số tháng/năm ngắn.
    """
    u1 = "https://vneconomy.vn/chung-khoan-tang-diem-20261005091522.htm?utm_source=rss"
    u2 = "https://vneconomy.vn/vn-index-but-pha-manh-20261005091522.htm"
    assert url_key(u1) == url_key(u2) == "vneconomy.vn#20261005091522"

    # Slug kết thúc bằng '-trong-thang-7.htm' hoặc '-nam-2026.htm' không phải mã bài
    u_month = "https://vneconomy.vn/khong-ghi-nhan-mua-lai-trai-phieu-trong-thang-7.htm"
    u_year = "https://vneconomy.vn/trien-vong-kinh-te-viet-nam-2026.htm"
    assert url_key(u_month) == u_month
    assert url_key(u_year) == u_year

    # Sitemap mở rộng hỗ trợ cả vietstock, vietnambiz, thoibaotaichinhvietnam
    assert sitemap_urls("vietstock.vn", date(2026, 10, 1), date(2026, 10, 5), lambda u: None) == [
        "https://vietstock.vn/sitemap.xml"
    ]


def test_detect_domain_drift_flags_template_change_on_new_articles(tmp_path):
    """detect_domain_drift() và check_store_domain_drift() phát hiện khi luồng bài NEW
    của một tên miền đổi chữ ký DOM (template drift) hoặc tăng tỷ lệ lỗi selector.
    """
    baseline = [
        {"dom_path_sig": "sig_v1_abc12", "capture_status": "ok", "selector_drift": 0, "state": "NEW"}
        for _ in range(40)
    ]
    stable_recent = [
        {"dom_path_sig": "sig_v1_abc12", "capture_status": "ok", "selector_drift": 0, "state": "NEW"}
        for _ in range(10)
    ]
    res_stable = detect_domain_drift(baseline + stable_recent, window_size=50, recent_slice=10)
    assert res_stable["drifted"] is False
    assert res_stable["reason"] == "stable"
    assert res_stable["divergence_rate"] == 0.0

    # 8/10 bài mới nhất chuyển sang chữ ký DOM hoàn toàn mới -> cảnh báo dom_signature_divergence
    drifted_recent = [
        {"dom_path_sig": "sig_v2_new99", "capture_status": "ok", "selector_drift": 0, "state": "NEW"}
        for _ in range(8)
    ] + stable_recent[:2]
    res_drift = detect_domain_drift(baseline + drifted_recent, window_size=50, recent_slice=10)
    assert res_drift["drifted"] is True
    assert res_drift["reason"] == "dom_signature_divergence"
    assert res_drift["divergence_rate"] == 0.8

    # Kiểm tra tích hợp qua ArticleStore.insert_version + check_store_domain_drift
    store = ArticleStore(db_path=str(tmp_path / "drift.db"))
    for i, item in enumerate(baseline + drifted_recent):
        store.insert_version({
            "url_title_hash": f"h_{i}",
            "source_domain": "baodautu.vn",
            "captured_at": f"2026-10-05T10:{i:02d}:00+07:00",
            "content_sha256": f"sha_{i}",
            "simhash64": "0",
            "dom_path_sig": item["dom_path_sig"],
            "capture_status": item["capture_status"],
            "prev_version_id": None,
            "hamming_content": None,
            "dom_changed": 0,
            "selector_drift": item["selector_drift"],
            "state": item["state"],
            "recommendation": "re_extract",
        })
    db_drift = check_store_domain_drift(store, "baodautu.vn", window_size=50, recent_slice=10)
    assert db_drift["drifted"] is True
    assert db_drift["reason"] == "dom_signature_divergence"


def test_sheet_extractor_and_digital_pdf_extractor():
    """SheetExtractor trích xuất bảng .xlsx (kể cả ô gộp) thành các đoạn [BẢNG XLSX: ...] <= 1600 ký tự,
    và extract_pdf_paragraphs trích xuất văn bản từ luồng PDF số thành các đoạn [TRÍCH ĐÍNH KÈM PDF ...].
    """
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CPI_T10"
    ws.merge_cells("A1:A2")
    ws["A1"] = "Nhóm hàng hóa và dịch vụ"
    ws.merge_cells("B1:C1")
    ws["B1"] = "Tốc độ tăng (%)"
    ws["B2"] = "So tháng trước"
    ws["C2"] = "So cùng kỳ"
    ws.append(["Hàng ăn và dịch vụ ăn uống", "0,45%", "3,82%"])
    ws.append(["Nhà ở, điện, nước, chất đốt và VLXD", "0,62%", "5,14%"])
    ws.append(["Giao thông", "-0,31%", "1,25%"])

    buf = io.BytesIO()
    wb.save(buf)
    xlsx_paras = SheetExtractor.extract_xlsx_bytes(buf.getvalue())

    assert len(xlsx_paras) == 1
    p_xlsx = xlsx_paras[0]
    assert p_xlsx.startswith("[BẢNG XLSX: CPI_T10 | ")
    assert "Tốc độ tăng (%) - So tháng trước" in p_xlsx
    assert "Hàng ăn và dịch vụ ăn uống | 0,45% | 3,82%" in p_xlsx
    assert len(p_xlsx) <= MAX_PARAGRAPH_CHARS
    assert split_paragraphs(p_xlsx) == [p_xlsx]

    # Tạo một luồng PDF số tối giản có nén FlateDecode
    content_stream = (
        b"BT /F1 12 Tf 72 720 Td "
        b"(Nghi quyet HDQT thong qua phuong an phat hanh 50 trieu co phieu ESOP nam 2026.) Tj "
        b"0 -20 Td (Ty le phat hanh dat 2,5% tren tong so co phieu dang luu hanh.) Tj ET"
    )
    compressed_stream = zlib.compress(content_stream)
    minimal_pdf = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Length " + str(len(compressed_stream)).encode("ascii") + b" /Filter /FlateDecode >>\n"
        b"stream\n" + compressed_stream + b"\nendstream\nendobj\n%%EOF"
    )
    pdf_paras = extract_pdf_paragraphs(minimal_pdf)
    assert len(pdf_paras) == 1
    assert pdf_paras[0].startswith("[TRÍCH ĐÍNH KÈM PDF - Trang 1] ")
    assert "phat hanh 50 trieu co phieu ESOP" in pdf_paras[0]
    assert len(pdf_paras[0]) <= MAX_PARAGRAPH_CHARS
    assert split_paragraphs(pdf_paras[0]) == [pdf_paras[0]]
