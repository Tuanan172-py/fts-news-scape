# ADR 0021 — Luồng T0 Express, tách lỗi bản ghi lẻ khỏi huỷ đợt và hộp thư sự kiện CDC

- **Loại tài liệu:** giải thích (explanation), ghi lại một quyết định.
- **Ngày:** 2026-11-27
- **Trạng thái:** accepted
- **Lane:** high-risk (cập nhật `ops_daemon`, cổng nạp `--finish`, lược đồ `monocle.db` và biến `MONOCLE_DATA_DIR`)
- **Story:** US-038
- **Kế thừa:** ADR 0010, ADR 0012, ADR 0014, ADR 0017.

## 1. Bối cảnh

Kiểm toán vận hành phát hiện năm điểm nghẽn về độ trễ và độ bền hệ thống:

| Điểm nghẽn | Hiện trạng và tác hại |
|---|---|
| Huỷ đợt vì bản ghi lẻ | `l1_ingest.py` và `agent_ingest.py` trả mã lỗi `1` ngay khi có một bài trượt DoD. Bước `--finish` dừng trước khi `verify_wave` kiểm ngưỡng độ phủ 90%. |
| Điểm mù giờ giao dịch | Sensor chỉ có bốn khung giờ vét T3 ngoài phiên giao dịch liên tục. Bài thuộc danh mục theo dõi phải chờ đủ 100 bài hoặc 90 phút. |
| Đói tin mới do ngày cũ | `SensorReading.target_date` luôn lấy ngày cũ nhất còn bài chờ. Vài bài lẻ của ngày hôm qua làm trễ toàn bộ tin nóng hôm nay. |
| Cắt cụt lô 50 và mất cache | Lô 50 bài thường chạm trần token đầu ra của OpenRouter hoặc gây lỗi rỗng trên `agy`. `AgyRunner` tạo thư mục profile mới cho mỗi lô nên mất bộ nhớ đệm tiền tố. |
| Khoá bài và khoá tệp im lặng | Đợt `FAILED` hoặc `PARKED` giữ chỗ bài vô thời hạn trong `ops_wave_articles`. Tệp Excel đang mở bị ghi sang bản sao mà không phát cảnh báo. |

## 2. Quyết định

1. **Tách thư mục dữ liệu theo `MONOCLE_DATA_DIR`:** bổ sung hàm `resolve_data_dir()` trong `project/src/core/config.py`. Mặc định quay về `PROJECT_ROOT / "data"` khi chưa đặt biến môi trường.
2. **Tách lỗi bản ghi lẻ khỏi lỗi tệp hỏng:** thêm cờ `--allow-partial` và biến `OPS_ALLOW_PARTIAL_INGEST=1` cho hai script nạp. Script nạp thoát mã `0` khi không có lỗi đọc tệp và có bản ghi đạt. Cổng `verify_wave` giữ quyền quyết định độ phủ 90% của đợt.
3. **Thêm luật `T0` Express và chống đói ngày mới:** mở đợt ngay trong giờ giao dịch khi có bài chờ thuộc tầng ưu tiên số một. `target_date` ưu tiên ngày mới có bài ưu tiên hoặc đủ từ 25 bài trở lên.
4. **Hạ cỡ lô xuống 25 và dùng bể profile cố định:** đặt `batch: 25` và `concurrency: 4` trong `ops.yaml`. `AgyRunner` xoay vòng tám thư mục `worker_slot_00..07` và chỉ ghi tệp khi nội dung đổi.
5. **Tự nhả đợt quá hạn và mở hộp thư CDC `delivery_events`:** tự chuyển đợt `FAILED` hoặc `PARKED` quá 60 phút sang `CANCELLED` để nhả bài. Ghi sự kiện tăng đơn điệu vào bảng `delivery_events` và phục vụ qua `GET /api/v1/events`. Phát sự kiện `wave.deliver_locked` khi tệp Excel của người dùng bị khoá.

## 3. Phương án đã loại

- **Bỏ qua kiểm tra DoD khi nạp:** làm bẩn cơ sở dữ liệu bằng các bản ghi sai lược đồ hoặc thiếu trích dẫn.
- **Giữ cỡ lô 50 và tăng số vòng vá:** vẫn tốn thêm thời gian và chi phí token cho các vòng vá lặp lại.

## 4. Hệ quả

- Đợt đạt độ phủ từ 90% trở lên hoàn tất tự động mà không bị chặn bởi một bài lỗi lẻ.
- Tin quan trọng trong giờ giao dịch được kích hoạt ngay theo luật `T0`.
- Hạ nguồn `fpa-toolkit` đọc được luồng sự kiện thời gian thực qua con trỏ `seq_id`.

## 5. Quay lui

Bỏ biến `OPS_ALLOW_PARTIAL_INGEST` và đặt lại `batch: 50` trong `project/config/ops.yaml`. Bảng `delivery_events` chỉ thêm mới nên không ảnh hưởng các bảng hiện có.
