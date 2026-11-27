# ADR 0024 — Sắc thái gắn theo thực thể, phân loại chất xúc tác định lượng và tính toàn vẹn Point-in-Time

- **Loại tài liệu:** giải thích (explanation), ghi lại một quyết định.
- **Ngày:** 2026-11-27
- **Trạng thái:** accepted
- **Lane:** high-risk (nâng cấp lược đồ đầu ra, `article_contract.py`, `article_expand.py`, `article_pack.py`, `l1_router.py`, `signals.py`, `pit_features.py`)
- **Story:** US-041
- **Kế thừa:** ADR 0010, ADR 0016, ADR 0017, ADR 0018, ADR 0019.

## 1. Bối cảnh

Đối chiếu dữ liệu đầu ra với yêu cầu mô hình định lượng của `fpa-toolkit` phát hiện bốn khoảng trống:

| Khoảng trống | Hiện trạng và tác hại |
|---|---|
| Ô nhiễm sắc thái chéo giữa các mã | Nhãn `sn` gắn cho toàn bài và được gán giống nhau cho mọi thực thể trong bài. Trong tin chuỗi cung ứng hoặc cạnh tranh, mã hưởng lợi và mã chịu thiệt bị gán cùng một dấu cảm xúc. |
| Bỏ rơi thực thể thân bài và tin nhanh 1 đoạn | `build_l1_output()` loại bỏ mọi thực thể không nằm trong tiêu đề, kể cả ngành `IND` suy luận từ ngữ cảnh. Đồng thời `is_thin()` chặn mọi bài chỉ có một đoạn văn, mâu thuẫn với ADR 0018. |
| Thiếu nhãn phân loại sự kiện và số liệu | Sau khi bỏ `event_type` và `materiality_score`, hệ thống hạ nguồn không thể lọc tin PR/từ thiện bằng truy vấn SQL. Các con số tài chính nằm lẫn trong văn xuôi nên không thể sàng lọc trực tiếp. |
| Bốn lỗi rò rỉ tương lai trong `signals.py` | `signals.py` chưa xét lịch nghỉ lễ HOSE và xếp bài chỉ có ngày (`00:00:00`) vào phiên trong ngày $T$. Mức nền `source_profile` lại tính trên toàn bộ cửa sổ tương lai kết thúc ở ngày `today`. |

## 2. Quyết định

1. **Mở rộng bản ghi gọn.** Giữ nguyên tám khoá bắt buộc `REQUIRED_KEYS`. Mảng `e` chấp nhận cả cặp 2 phần tử `[surface, GROUP]` và bộ 4 phần tử `[surface, GROUP, ROLE, POLARITY]`. Thêm ba khoá tuỳ chọn `ek`, `hz` và `qf`. Bộ `qf` lệch chuỗi con được lược bỏ nhẹ nhàng mà không làm hỏng bài viết. Điểm `catalyst_score` tính tất định 0-token và khoá trần `PR_CSR <= 0.15`.
2. **Hợp nhất thực thể đa phạm vi.** Giữ lại thực thể ở tiêu đề (`source="title"`), thân bài (`source="body"`), ngành suy luận (`source="inferred"`) và đồ thị (`source="kg"`). Giữ nguyên đầu ra 5 khoá cũ khi gọi `build_l1_output()` với `paragraphs=None`.
3. **Tháo gỡ tin nhanh một đoạn.** Trong `is_thin()`, giữ lại bài một đoạn từ 120 ký tự trở lên khi chứa số liệu hoặc thẻ `[BẢNG...]`.
4. **Khắc phục rò rỉ Point-in-Time.** Tích hợp lịch nghỉ lễ HOSE vào `signals.py` và đẩy bài chỉ có ngày sang `23:59:59` (phiên $T+1$). Tính mức nền `source_profile` trượt nhân quả trên cửa sổ `[d-29, d]` và tổng hợp cảm xúc theo từng thực thể. Bổ sung `pit_features.py` và CLI `falsification_audit.py` kiểm định 50 câu hỏi trên 5 cổng.

## 3. Phương án đã loại

- **Sinh lại `materiality_score` bằng mô hình.** Tốn token và tạo ra điểm số không đồng nhất giữa các mô hình.
- **Từ chối bài viết khi `qf` lệch.** Đẩy bài đã có tóm tắt đúng vào vòng vá một cách lãng phí.

## 4. Hệ quả

- Mỗi mã cổ phiếu trong bài tin đa thực thể nhận đúng chiều hướng tác động kinh tế riêng.
- Dữ liệu đặc trưng xuất sang `fpa-toolkit` đạt tính toàn vẹn Point-in-Time tuyệt đối, không rò rỉ tương lai.
- Bộ kiểm định tự động `falsification_audit.py` đạt 50/50 câu hỏi trên 5 cổng.

## 5. Quay lui

Mô hình chỉ phát 8 khoá cơ bản và cặp 2 phần tử `[surface, GROUP]` vẫn đi qua toàn bộ bộ kiểm và bộ bung như cũ.
