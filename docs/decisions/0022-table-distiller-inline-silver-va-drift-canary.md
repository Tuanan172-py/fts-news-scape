# ADR 0022 — Bảo toàn bảng số liệu `TableDistiller`, tinh chế Silver tức thì và phát hiện trượt cấu trúc DOM

- **Loại tài liệu:** giải thích (explanation), ghi lại một quyết định.
- **Ngày:** 2026-11-27
- **Trạng thái:** accepted
- **Lane:** high-risk (nâng cấp `SilverBuilder`, `distill.py`, `BaseScraper`, `CaptureMixin`, `Orchestrator`, `change_detect.py`)
- **Story:** US-039
- **Kế thừa:** ADR 0007, ADR 0013, ADR 0018, ADR 0019.

## 1. Bối cảnh

Kiểm toán tầng thu thập và tinh chế Silver phát hiện năm lỗ hổng làm mất dữ liệu định lượng:

| Lỗ hổng | Hiện trạng và tác hại |
|---|---|
| Mất bảng số liệu tài chính | `SilverBuilder` trích xuất `structure["tables"]` nhưng bỏ qua khi tạo `cleaned_text`. `trafilatura` làm phẳng bảng thành dòng ngắn nên `split_paragraphs()` xoá mất các dòng thiếu đơn vị. |
| Trễ 30 phút giữa cào và Silver | Job `capture` chạy mỗi 10 phút nhưng job `derive` chạy mỗi 30 phút. Bài mới chỉ có tóm tắt RSS ngắn nên bị `is_thin_row()` chặn tới 30 phút. |
| Lọc trước khi ghi sổ phát hiện | `RSSScraper.parse_item()` lọc từ khoá trước khi `BaseScraper.run()` gọi `self.dedup.discover()`. Các URL bị loại không có dấu vết trong bảng `discovered_urls`. |
| Tải hai lần và mất ngày ở `backfill_url` | `article_from_url()` và `enrich()` tải cùng một URL hai lần liên tiếp. Bài cào bù của `cafef`, `vneconomy`, `tnck` bị rỗng `published_at` nên trượt khỏi đợt theo ngày. |
| `TEMPLATE_DRIFT` mù trên bài mới | `change_detect.classify()` chỉ so sánh hai lần chụp của cùng một URL. Khi trang nguồn đổi giao diện trên luồng bài mới, trạng thái luôn là `NEW`. |

## 2. Quyết định

1. **Tuần tự hoá bảng dữ liệu qua `TableDistiller`:** chuyển mọi bảng dữ liệu có mật độ số từ 20% trở lên thành đoạn `[BẢNG: ...]`. Mỗi đoạn dài tối đa 1.600 ký tự và tự lặp lại tiêu đề cột khi ngắt dòng. Nối trực tiếp các đoạn bảng vào `silver["cleaned_text"]` để bảo toàn bất biến chuỗi con nguyên văn.
2. **Tinh chế Silver tức thì ngay khi cào:** gọi `derive_inline_for_article()` ngay sau khi `Orchestrator.run_cycle()` ghi xong bài mới. Giữ job `rederive_incremental` 30 phút làm lưới vét dự phòng cho tệp lỗi.
3. **Ghi sổ phát hiện trước khi lọc và tối ưu `backfill_url()`:** ghi mọi URL vào `discovered_urls` trước khi xét cờ `_filtered_out`. Dùng lại phản hồi HTTP giữa `article_from_url()` và `CaptureMixin` để chỉ tải một lần. Khôi phục `published_at` từ thẻ meta, JSON-LD hoặc bộ chọn ngày trên trang chi tiết.
4. **Nhận diện mã bài `vneconomy.vn` và phát hiện trượt DOM theo miền:** thêm biểu thức chính quy rút mã bài số của `vneconomy.vn` vào `_SOURCE_ID_PATTERNS`. Bổ sung `detect_domain_drift()` so sánh chữ ký `dom_path_sig` của 10 bài mới nhất với 40 bài nền.
5. **Trích xuất bảng đính kèm `.xlsx` và `.pdf`:** bổ sung `SheetExtractor` và `extract_pdf_paragraphs` trong `periodic_reports.py`.

## 3. Phương án đã loại

- **Lưu bảng ở trường JSON riêng ngoài `cleaned_text`:** phá vỡ cơ chế trích dẫn nguyên văn theo chỉ số đoạn `c: [0, 2]`.
- **Bỏ hẳn job `rederive_incremental` 30 phút:** mất cơ chế tự phục hồi khi tệp Bronze gặp lỗi tạm thời lúc vừa cào.

## 4. Hệ quả

- Bảng số liệu báo cáo tài chính được giữ nguyên cấu trúc hàng cột và trích dẫn được bằng chỉ số đoạn.
- Bài mới có ngay bản ghi Silver và Work Package trong cùng chu kỳ cào.
- Toàn bộ 19 bài kiểm thử trong `test_periodic_reports.py` và 8 bài kiểm thử mới đạt 100%.

## 5. Quay lui

Tắt nhánh gọi `_derive_captured_inline()` trong `Orchestrator.run_cycle()` nếu cần quay về chế độ tinh chế định kỳ 30 phút.
