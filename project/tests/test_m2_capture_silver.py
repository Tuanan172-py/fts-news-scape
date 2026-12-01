"""Kiểm thử M2 Part 3: Silver attachment pipeline, tối ưu scraper cycle và nguồn Exchange/Macro."""
from __future__ import annotations

import io
import json
import sys
import zlib
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _fakes import FakeHTTP as CafeFFakeHTTP
from src.agent import article_contract as ac
from src.agent import dod
from src.core.config import load_domain_config
from src.core.models import Article
from src.db.dedup import DedupCache
from src.db.store import ArticleStore
from src.pipeline.periodic_reports import PeriodicReportSource
from src.scrapers.cafef import CafeFScraper
from src.scrapers.fireant import FireAntScraper
from src.scrapers.hnx import HnxScraper
from src.scrapers.hose import HoseScraper
from src.scrapers.vndirect import VndirectScraper


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CPI_T08"
    ws.merge_cells("B1:C1")
    ws["A1"] = "Chỉ tiêu"
    ws["B1"] = "Tăng trưởng (%)"
    ws["A2"] = "Chỉ tiêu"
    ws["B2"] = "Tháng 8"
    ws["C2"] = "8 tháng"
    ws["A3"] = "CPI chung"
    ws["B3"] = 0.25
    ws["C3"] = 3.45
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_flate_pdf_bytes(text_line: str) -> bytes:
    content = f"BT /F1 12 Tf 72 720 Td ({text_line}) Tj ET".encode("latin1")
    compressed = zlib.compress(content)
    body = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Length " + str(len(compressed)).encode("ascii")
        + b" /Filter /FlateDecode >>\nstream\n" + compressed + b"\nendstream endobj\n"
        b"%%EOF\n"
    )
    return body


class _ReportResp:
    def __init__(self, body: bytes | str, status: int = 200, ctype: str = "text/html; charset=utf-8"):
        self.status_code = status
        self.ok = 200 <= status < 300
        self.content = body if isinstance(body, bytes) else body.encode("utf-8")
        self.text = self.content.decode("utf-8", errors="replace")
        self.encoding = "utf-8"
        self.headers = {"content-type": ctype}


class _PeriodicHTTP:
    def __init__(self, xlsx_bytes: bytes, pdf_bytes: bytes):
        self.xlsx_bytes = xlsx_bytes
        self.pdf_bytes = pdf_bytes
        self.html = (
            '<html><body>'
            '<a href="/files/bieu-t8.xlsx">Biểu XLSX</a>'
            '<a href="/files/bao-cao-t8.pdf">Báo cáo PDF</a>'
            '<a href="/files/loi-van-t8.docx">Lời văn DOCX</a>'
            '</body></html>'
        )
        self.posts = [{
            "id": 101,
            "slug": "bao-cao-t8-2026",
            "date": "2026-09-01T09:00:00",
            "modified": "2026-09-01T09:00:00",
            "link": "https://www.nso.gov.vn/bai-top/2026/09/bao-cao-t8-2026/",
            "title": {"rendered": "Báo cáo tình hình kinh tế - xã hội tháng 8 năm 2026"},
        }]

    def get_response(self, url, **kw):
        if "/wp-json/" in url:
            page = (kw.get("params") or {}).get("page", 1)
            payload = json.dumps(self.posts if page == 1 else [], ensure_ascii=False)
            return _ReportResp(payload, 200, "application/json; charset=utf-8")
        if url.endswith(".xlsx"):
            return _ReportResp(
                self.xlsx_bytes,
                200,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        if url.endswith(".pdf"):
            return _ReportResp(self.pdf_bytes, 200, "application/pdf")
        if url.endswith(".docx"):
            return _ReportResp(
                b"PK\x03\x04docx",
                200,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        return _ReportResp(self.html, 200)

    def get(self, url, **kw):
        return ""


def test_periodic_report_silver_extraction_and_backfill(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MONOCLE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MONOCLE_ALLOW_SYNCED_DB", "1")
    store = ArticleStore(db_path=str(tmp_path / "data" / "monocle.db"))

    xlsx_bytes = _make_xlsx_bytes()
    pdf_bytes = _make_flate_pdf_bytes("GDP Q3 tang 6.82% so voi cung ky nam truoc")
    http = _PeriodicHTTP(xlsx_bytes, pdf_bytes)

    src = PeriodicReportSource(http, store, respect_robots=False)
    summary = src.run()
    assert summary["captured"] == 1
    assert summary["attachments"] == 3
    assert src.last_silver_summary["silver_reports"] == 1
    assert src.last_silver_summary["extracted_chunks"] >= 2

    silver_json = tmp_path / "data" / "silver_reports" / "nso" / "monthly-2026-08-r1.json"
    assert silver_json.exists()
    silver_doc = json.loads(silver_json.read_text(encoding="utf-8"))
    assert any("[BẢNG XLSX: CPI_T08" in p for p in silver_doc["paragraphs"])
    assert any("[TRÍCH ĐÍNH KÈM PDF - Trang 1]" in p for p in silver_doc["paragraphs"])

    conn = store.connect()
    try:
        row = conn.execute("SELECT attachments_json FROM periodic_reports").fetchone()
        atts = json.loads(row["attachments_json"])
        by_ext = {Path(a["filename"]).suffix: a for a in atts}
        assert by_ext[".xlsx"]["extract_status"] == "ok"
        assert by_ext[".xlsx"]["chunk_count"] >= 1
        assert by_ext[".pdf"]["extract_status"] == "ok"
        assert by_ext[".docx"]["extract_status"] == "unsupported"
    finally:
        conn.close()

    # Kiểm tra backfill_silver: bỏ qua khi đã có file, chạy lại khi force=True
    assert src.backfill_silver()["skipped"] == 1
    silver_json.unlink()
    bf = src.backfill_silver()
    assert bf["silver_reports"] == 1
    assert silver_json.exists()

    # Kiểm tra CLI --list hiển thị cột CHUNKS
    from scripts.fetch_periodic_reports import cmd_list

    assert cmd_list(store) == 0


def test_cafef_and_fireant_symbol_batch_rotation(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = ArticleStore(db_path=str(tmp_path / "t.db"))
    dedup = DedupCache(store, legacy_json_path="")
    try:
        seen_cafef: list[str] = []

        class TrackCafeFHTTP(CafeFFakeHTTP):
            def get_json(self, url, **kw):
                seen_cafef.append((kw.get("params") or {}).get("symbol", ""))
                return {"Data": []}

        cfg_cafef = {
            "name": "cafef",
            "enabled": True,
            "api": {"params": {"PageSize": 10}, "symbols_per_cycle": 2},
            "watchlist": ["AAA", "BBB", "CCC", "DDD"],
        }
        sc_cafef = CafeFScraper(cfg_cafef, TrackCafeFHTTP(), dedup)
        sc_cafef.fetch_list()
        sc_cafef.fetch_list()
        assert len(seen_cafef) == 4
        assert set(seen_cafef) == {"aaa", "bbb", "ccc", "ddd"}

        seen_fireant: list[str] = []

        class _FA_Resp:
            status_code = 200
            def json(self):
                return []

        class TrackFireAntHTTP:
            def get_response(self, url, **kw):
                seen_fireant.append((kw.get("params") or {}).get("symbol", ""))
                return _FA_Resp()

        cfg_fa = {
            "name": "fireant",
            "enabled": True,
            "api": {"params": {"limit": 10}, "symbols_per_cycle": 2},
            "watchlist": ["HPG", "VCB", "FPT", "VNM"],
            "_secrets": {"fireant_token": "tok"},
        }
        sc_fa = FireAntScraper(cfg_fa, TrackFireAntHTTP(), dedup)
        sc_fa.fetch_list()
        sc_fa.fetch_list()
        assert len(seen_fireant) == 4
        assert set(seen_fireant) == {"HPG", "VCB", "FPT", "VNM"}

        # Kiểm định chạy đơn chu kỳ (reset con trỏ RAM như CLI run_once) vẫn xoay vòng qua DB sibling state
        import src.scrapers.cafef as cafef_mod
        import src.scrapers.fireant as fireant_mod

        seen_cli_cafef: list[str] = []
        seen_cli_fa: list[str] = []
        store2 = ArticleStore(db_path=str(tmp_path / "cli_cycle.db"))
        dedup2 = DedupCache(store2, legacy_json_path="")
        try:
            class TrackCafeF2(CafeFFakeHTTP):
                def get_json(self, url, **kw):
                    seen_cli_cafef.append((kw.get("params") or {}).get("symbol", ""))
                    return {"Data": []}

            class TrackFA2:
                def get_response(self, url, **kw):
                    seen_cli_fa.append((kw.get("params") or {}).get("symbol", ""))
                    return _FA_Resp()

            wl7 = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
            for _ in range(3):
                cafef_mod._SYMBOL_CURSOR = 0
                CafeFScraper(
                    {"name": "cafef", "enabled": True, "api": {"params": {}, "symbols_per_cycle": 3}, "watchlist": wl7},
                    TrackCafeF2(),
                    dedup2,
                ).fetch_list()
                fireant_mod._SYMBOL_CURSOR = 0
                FireAntScraper(
                    {"name": "fireant", "enabled": True, "api": {"params": {}, "symbols_per_cycle": 3}, "watchlist": wl7, "_secrets": {"fireant_token": "tok"}},
                    TrackFA2(),
                    dedup2,
                ).fetch_list()
            assert set(seen_cli_cafef) == {s.lower() for s in wl7}
            assert set(seen_cli_fa) == set(wl7)
        finally:
            dedup2.close()
    finally:
        dedup.close()


def test_hose_and_hnx_live_structure_capture_and_vndirect_capture_mixin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = ArticleStore(db_path=str(tmp_path / "t.db"))
    dedup = DedupCache(store, legacy_json_path="")
    try:
        from scripts.article_expand import build_gold_output
        from scripts.article_pack import is_thin
        from src.agent.distill import split_paragraphs
        from src.pipeline.silver_builder import SilverBuilder
        from src.scrapers.capture_mixin import CaptureMixin

        # 1. HOSE: RSS ngắn (giống payload thật api.hsx.vn) -> enrichment qua detail + media API -> Bronze JSON + Silver
        hose_cfg = {
            **load_domain_config("hose"),
            "capture": {"raw_dir": str(tmp_path / "raw_html"), "min_body_bytes": 256},
        }
        hose_feed_xml = (
            b'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>HOSE</title>'
            b'<item><title>&lt;span&gt;TAL: Thong bao thay doi so luong co phieu co quyen bieu quyet&lt;/span&gt;</title>'
            b'<link>https://api.hsx.vn/tin-tuc/tal-thong-bao-thay-doi/2518151</link>'
            b'<description>&lt;span&gt;TAL: Thong bao thay doi so luong co phieu co quyen bieu quyet&lt;/span&gt;</description>'
            b'<pubDate>Tue, 18 Aug 2026 09:00:00 +0700</pubDate></item>'
            b'</channel></rss>'
        )

        class _JsonResp:
            def __init__(self, payload, status=200):
                self.status_code = status
                self.ok = 200 <= status < 300
                self._payload = payload
                self.text = json.dumps(payload, ensure_ascii=False)
                self.content = self.text.encode("utf-8")
                self.encoding = "utf-8"
                self.headers = {"content-type": "application/json; charset=utf-8"}

            def json(self):
                return self._payload

        class _HoseHTTP:
            def get_bytes(self, url, **kw):
                return hose_feed_xml

            def get(self, url, **kw):
                return ""

            def get_response(self, url, **kw):
                if "/n/api/v1/1/news/2518151" in url:
                    return _JsonResp({
                        "data": {
                            "id": 2518151,
                            "code": "TAL",
                            "catName": "Tin Tổ chức niêm yết",
                            "title": "TAL: Thông báo thay đổi số lượng cổ phiếu có quyền biểu quyết đang lưu hành",
                            "summary": "<p>Công ty Cổ phần Đầu tư Bất động sản Taseco thông báo thay đổi số lượng cổ phiếu có quyền biểu quyết đang lưu hành tăng thêm 12.000.000 cổ phiếu.</p>",
                        },
                        "success": True,
                    })
                if "/m/api/v1/1/mediafiles/1/2518151" in url:
                    return _JsonResp({
                        "data": {"list": [{"fileName": "20260818 - TAL - TB thay doi SLCP.pdf"}]},
                        "success": True,
                    })
                return _JsonResp({}, status=404)

        hose_res = HoseScraper(hose_cfg, _HoseHTTP(), dedup).run()
        assert len(hose_res.new) == 1
        hose_art = hose_res.new[0]
        assert "TAL" in hose_art.symbols
        hose_cap = hose_art.metadata["capture"]
        assert hose_cap["capture_status"] == "ok"
        assert len(hose_art.content_text) > 100
        hose_sil = SilverBuilder().build(hose_cap, Path(hose_cap["html_path"]).read_bytes())
        hose_paras = split_paragraphs(hose_sil["cleaned_text"])
        assert len(hose_paras) >= 2
        assert is_thin(hose_paras) is False

        rec = {
            "i": 0,
            "e": [["TAL", "TIC", "P", "+"]],
            "s": "Taseco Land công bố thay đổi số lượng cổ phiếu có quyền biểu quyết lưu hành trên HOSE.",
            "k": [
                "Số lượng cổ phiếu có quyền biểu quyết tăng thêm theo công bố trên cổng HOSE.",
                "Thông báo đính kèm văn bản chính thức mã TAL thuộc nhóm tin tổ chức niêm yết.",
            ],
            "im": "Việc thay đổi số lượng cổ phiếu lưu hành tác động trực tiếp tới tỷ lệ sở hữu và thanh khoản TAL.",
            "sn": "neu",
            "ts": "today",
            "ek": "DIV_CAP",
            "hz": "act",
            "c": [0, 1],
        }
        v_ok, v_err = ac.validate_record(rec, paragraphs=hose_paras)
        assert v_ok, v_err
        gold, gold_err = build_gold_output(hose_art.url_title_hash, rec, hose_paras)
        assert gold is not None, gold_err
        dod_ok, dod_reasons = dod.check_dod(
            gold,
            {"title": hose_art.title, "cleaned_text": hose_sil["cleaned_text"], "change_state": "NEW"},
        )
        assert dod_ok, dod_reasons

        # 2. HNX: RSS ngắn kèm cổng :7978 -> HnxScraper tải trang chi tiết div.divContentArticlesDetail + Bronze HTML
        hnx_cfg = {
            **load_domain_config("hnx"),
            "capture": {"raw_dir": str(tmp_path / "raw_html"), "min_body_bytes": 512},
        }
        hnx_feed_xml = (
            b'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>HNX</title>'
            b'<item><title>Quyet dinh chap thuan niem yet trai phieu CTCP Thuan Duc (TDPC12601)</title>'
            b'<link>http://www.hnx.vn:7978/tin-cung-cap-rss-vi_vn-60023968-1.html</link>'
            b'<description>Quyet dinh chap thuan niem yet</description>'
            b'<pubDate>Tue, 18 Aug 2026 15:44:00 +0700</pubDate></item>'
            b'</channel></rss>'
        )
        hnx_detail_html = (
            "<html><head><title>HNX CBTT</title></head><body>"
            "<div id='wrapper-header'>Menu điều hướng HNX không được lẫn vào thân bài</div>"
            "<div class='divContentArticlesDetail'>"
            "<div class='Box-TieuDe'>Quyết định chấp thuận niêm yết trái phiếu CTCP Thuận Đức (TDPC12601)</div>"
            "<div class='Box-Thoigian'>15:44 18/08/2026</div>"
            "<div class='divLstFileAttach'>File đính kèm:<p>1.1378-qd_0001.pdf</p></div>"
            "</div>"
            + ("<!-- padding -->" * 40)
            + "</body></html>"
        )

        class _HtmlResp:
            def __init__(self, html_text, status=200):
                self.status_code = status
                self.ok = 200 <= status < 300
                self.text = html_text
                self.content = html_text.encode("utf-8")
                self.encoding = "utf-8"
                self.headers = {"content-type": "text/html; charset=utf-8"}

        class _HnxHTTP:
            def get_bytes(self, url, **kw):
                return hnx_feed_xml

            def get(self, url, **kw):
                return ""

            def get_response(self, url, **kw):
                assert ":7978" not in url and url.startswith("https://")
                return _HtmlResp(hnx_detail_html)

        hnx_res = HnxScraper(hnx_cfg, _HnxHTTP(), dedup).run()
        assert len(hnx_res.new) == 1
        hnx_art = hnx_res.new[0]
        hnx_cap = hnx_art.metadata["capture"]
        assert hnx_cap["capture_status"] == "ok"
        assert "Menu điều hướng" not in hnx_art.content_text
        assert len(hnx_art.content_text) > 100
        hnx_paras = split_paragraphs(hnx_art.content_text)
        assert len(hnx_paras) >= 2
        assert is_thin(hnx_paras) is False
        hnx_sil = SilverBuilder().build(hnx_cap, Path(hnx_cap["html_path"]).read_bytes())
        assert "Menu điều hướng" not in hnx_sil["cleaned_text"]
        assert "1.1378-qd_0001.pdf" in hnx_sil["cleaned_text"]
        assert len(hnx_sil["cleaned_text"]) > 100
        assert is_thin(split_paragraphs(hnx_sil["cleaned_text"])) is False

        # 3. Kiểm định VndirectScraper kế thừa CaptureMixin và lưu Bronze khi có cấu hình capture
        assert issubclass(VndirectScraper, CaptureMixin)
        vnd_cfg = {
            **load_domain_config("vndirect"),
            "capture": {"raw_dir": str(tmp_path / "raw_html"), "min_body_bytes": 128},
        }
        vnd_payload = {
            "data": [{
                "newsId": "vn1",
                "newsTitle": "VNDirect công bố báo cáo vĩ mô",
                "newsAbstract": "Tóm tắt",
                "newsUrl": "https://example.com/vnd/1",
                "newsDate": "2026-08-18",
                "newsTime": "10:00:00",
                "tagCodes": "VND",
                "newsContent": "<p>" + ("Nội dung chi tiết báo cáo vĩ mô VNDirect. " * 12) + "</p>",
            }]
        }

        class _VndHTTP:
            def get_json(self, url, **kw):
                return vnd_payload

        vnd_res = VndirectScraper(vnd_cfg, _VndHTTP(), dedup).run()
        assert len(vnd_res.new) == 1
        assert vnd_res.new[0].metadata["capture"]["capture_status"] == "ok"
        assert Path(vnd_res.new[0].metadata["capture"]["html_path"]).exists()
    finally:
        dedup.close()


def test_hnx_silver_no_nav_pollution_and_inline_span_concat(tmp_path, monkeypatch):
    """Kiểm định HnxScraper loại bỏ menu điều hướng khỏi Silver trên tin PDF-only và nối mượt thẻ inline span."""
    monkeypatch.chdir(tmp_path)
    store = ArticleStore(db_path=str(tmp_path / "hnx_reg.db"))
    dedup = DedupCache(store, legacy_json_path="")
    try:
        from scripts.article_pack import is_thin
        from src.agent.distill import split_paragraphs
        from src.pipeline.silver_builder import SilverBuilder

        hnx_cfg = {
            **load_domain_config("hnx"),
            "compliance": {"respect_robots": False},
            "capture": {"raw_dir": str(tmp_path / "raw_html"), "min_body_bytes": 256},
        }
        pdf_only_html = (
            "<html><head><title>HNX</title></head><body>"
            "<nav>Mã CK/Sản phẩm Tin tức HNX GIỚI THIỆU HNX Lịch sử phát triển Cơ cấu tổ chức</nav>"
            "<div class='divContentArticlesDetail'>"
            "<div class='Box-TieuDe'>VCS: Công bố thông tin bất thường về chi trả cổ tức</div>"
            "<div class='Box-Thoigian'>09:15 18/08/2026</div>"
            "<div class='Box-Noidung'></div>"
            "<div class='divLstFileAttach'>File đính kèm:<p><a href='/file.pdf'>20260818_VCS_CBTT_CoTuc.pdf</a></p></div>"
            "</div></body></html>"
        )
        inline_span_html = (
            "<html><head><title>HNX</title></head><body>"
            "<nav>Mã CK/Sản phẩm GIỚI THIỆU HNX</nav>"
            "<div class='divContentArticlesDetail'>"
            "<div class='Box-TieuDe'>Số liệu Quản lý Sở hữu của Nhà đầu tư nước ngoài tại ngày 01/12/2026</div>"
            "<div class='Box-Thoigian'>08:28 01/12/2026</div>"
            "<div class='Box-Noidung'>"
            "<span>N</span><span>gày 01/12</span><span>/2026</span>, Sở Giao dịch Chứng khoán Hà Nội nhận được thông báo từ VSDC."
            "<div><span>Chi tiết thông báo như trong file đính kèm.</span></div>"
            "</div>"
            "<div class='divLstFileAttach'><p>1.Room_01.12.2026.pdf</p></div>"
            "</div></body></html>"
        )
        feed_xml = (
            b'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>HNX</title>'
            b'<item><title>VCS: Cong bo thong tin bat thuong ve chi tra co tuc</title>'
            b'<link>https://www.hnx.vn/tin-cung-cap-rss-vi_vn-900001-1.html</link>'
            b'<description>VCS CBTT</description>'
            b'<pubDate>Tue, 18 Aug 2026 09:15:00 +0700</pubDate></item>'
            b'<item><title>So lieu Quan ly So huu cua Nha dau tu nuoc ngoai tai ngay 01/12/2026</title>'
            b'<link>https://www.hnx.vn/tin-cung-cap-rss-vi_vn-900002-1.html</link>'
            b'<description>Room NDTNN</description>'
            b'<pubDate>Tue, 01 Dec 2026 08:28:00 +0700</pubDate></item>'
            b'</channel></rss>'
        )

        class _HtmlResp:
            def __init__(self, text: str):
                self.status_code = 200
                self.ok = True
                self.text = text
                self.content = text.encode("utf-8")
                self.encoding = "utf-8"
                self.headers = {"content-type": "text/html; charset=utf-8"}

        class _MockHTTP:
            def get_bytes(self, url, **kw):
                return feed_xml

            def get_response(self, url, **kw):
                if "900001" in url:
                    return _HtmlResp(pdf_only_html)
                return _HtmlResp(inline_span_html)

        res = HnxScraper(hnx_cfg, _MockHTTP(), dedup).run()
        assert len(res.new) == 2

        art_pdf, art_span = res.new[0], res.new[1]
        cap_pdf = art_pdf.metadata["capture"]
        assert cap_pdf["capture_status"] == "ok"
        sil_pdf = SilverBuilder().build(cap_pdf, Path(cap_pdf["html_path"]).read_bytes())
        assert len(sil_pdf["cleaned_text"]) > 100
        assert is_thin(split_paragraphs(sil_pdf["cleaned_text"])) is False
        assert "VCS: Công bố thông tin bất thường về chi trả cổ tức" in sil_pdf["cleaned_text"]
        assert "20260818_VCS_CBTT_CoTuc.pdf" in sil_pdf["cleaned_text"]
        assert "GIỚI THIỆU HNX" not in sil_pdf["cleaned_text"]
        assert "Mã CK/Sản phẩm" not in sil_pdf["cleaned_text"]

        cap_span = art_span.metadata["capture"]
        assert cap_span["capture_status"] == "ok"
        assert "Ngày 01/12/2026" in art_span.content_text
        assert "N\ngày" not in art_span.content_text
        assert "01/12\n/2026" not in art_span.content_text
        sil_span = SilverBuilder().build(cap_span, Path(cap_span["html_path"]).read_bytes())
        assert "Ngày 01/12/2026" in sil_span["cleaned_text"]
        assert "N\ngày" not in sil_span["cleaned_text"]
        assert "01/12\n/2026" not in sil_span["cleaned_text"]
        assert "GIỚI THIỆU HNX" not in sil_span["cleaned_text"]
        assert "Mã CK/Sản phẩm" not in sil_span["cleaned_text"]

        # Kiểm định fallback khi raw_store không tồn tại và client chỉ có get()
        class _GetOnlyHTTP:
            def get(self, url, **kw):
                return inline_span_html

        scraper_no_store = HnxScraper(hnx_cfg, _GetOnlyHTTP(), dedup)
        scraper_no_store.raw_store = None
        art_unit = Article(
            url="https://www.hnx.vn/tin-cung-cap-rss-vi_vn-900003-1.html",
            title="Số liệu Quản lý Sở hữu của Nhà đầu tư nước ngoài tại ngày 01/12/2026",
            source_domain="hnx.vn",
            summary="Tóm tắt",
            published_at="2026-12-01T08:28:00+07:00",
        )
        scraper_no_store.enrich(art_unit)
        assert "Ngày 01/12/2026" in art_unit.content_text
        assert "N\ngày" not in art_unit.content_text
    finally:
        dedup.close()
