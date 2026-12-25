---
name: news-timeline
description: Dựng dòng sự kiện theo story cho một hoặc nhiều mã cổ phiếu, theo dõi tiến độ dự án và cam kết (catalyst), soi tin mới nhất hoặc lập biên niên chủ đề vĩ mô và địa chính trị.
---

# Dòng Sự Kiện & Theo Dõi Luận Điểm (News Timeline)

Kỹ năng hợp nhất phục vụ cả bốn tình huống: dòng sự kiện cổ phiếu để viết báo cáo cập nhật, so sánh nhiều mã cùng ngành, sổ mốc tiến độ dự án/pháp lý (`--keywords`), và biên niên biến số vĩ mô/địa chính trị.

## 1. Khi nào kích hoạt
- *"Tổng hợp dòng sự kiện của HPG trong 3 tháng qua"*, *"Dạo này VCB có tin gì mới?"*, *"Lọc tin tiêu cực của MWG"*
- *"So sánh dòng tin của HPG, HSG, NKG trong quý này"*
- *"Tiến độ dự án Dung Quất 2 của HPG đến đâu rồi?"*, *"Lộ trình nâng hạng thị trường 12 tháng qua"*
- *"Diễn biến tỷ giá và điều hành NHNN 6 tháng qua"*, *"Biên niên thuế quan Mỹ 180 ngày"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH check-env
python $LH status
python $LH timeline --target HPG --days 90 --grain week --max-stories 60
python $LH timeline --target HPG,HSG,NKG --days 60 --grain week
python $LH timeline --target HPG --keywords "Dung Quất" --days 365 --grain month
python $LH timeline --target ty_gia --days 180 --grain week
python $LH ticker --symbol HPG --limit 15 --json
python $LH themes-list
python $LH lookup --text "ngan hang"
```
- Nếu `check-env` báo trình thông dịch mặc định thiếu `duckdb`, gọi bằng trình thông dịch gợi ý trong `fallback_interpreters` (ví dụ `py -3.13`).
- Mỗi `story` đã gộp theo cụm `story_id` (hoặc tiêu đề chuẩn hoá theo tuần), giữ `summary` và `implication` từ bài phân tích giàu thông tin nhất (không lấy bản `copy` ngắn), đồng thời cung cấp `latest_title` / `latest_summary` (*có gì mới*), `n_independent_sources` (*số nguồn độc lập không tính đăng lại*) và mảng `headlines` để đối chiếu góc nhìn giữa các báo.

## 3. Phân tích theo tình huống
1. **Báo cáo mã / So sánh cùng ngành**: Nhóm các story theo chủ đề (*Kết quả kinh doanh, Dự án/Đầu tư, Cổ tức/Vốn, Quản trị, Pháp lý/Rủi ro, Ngành/Vĩ mô*), chỉ ra tuần cao điểm (`peak_period`) và bước ngoặt sắc thái.
2. **Theo dõi tiến độ cam kết (`--keywords`)**: Lập sổ mốc (*Kế hoạch, Pháp lý, Triển khai, Hoàn thành, Vướng mắc*), trích phát ngôn kèm ngày đăng và đối chiếu với bằng chứng ở các story sau (*Đúng hạn / Chậm / Chưa có bằng chứng*).
3. **Biên niên vĩ mô**: Dựng bảng nhiệt theo tuần (*Nguội / Ấm / Nóng / Cao điểm* so với trung vị chuỗi) và đặt các mốc phản ứng chính sách cạnh từng pha.

## 4. Khuôn đầu ra
**[Đo lường]** Bảng theo kỳ từ `periods`: `Kỳ · Số bài · Số story · Tích cực · Tiêu cực · Net sentiment`.

**Các sự kiện trọng tâm**

| Thời gian | Chủ đề / Pha | Sự kiện chính & Có gì mới (`latest_title`) | Hàm ý (`implication`) | Sắc thái | Nguồn độc lập / Tổng nguồn |
|---|---|---|---|---|---|

*(Khi có nhiều báo đưa góc nhìn khác nhau trong `headlines`, nêu thêm dòng đối chiếu giống/khác giữa các nguồn).*

**[Diễn giải]**
- Mạch diễn biến cốt lõi trong kỳ và điểm mới nhất vừa xuất hiện.
- Đối chiếu cam kết hoặc độ trễ chính sách (nếu có).
- Mốc cần theo dõi tiếp (không đưa khuyến nghị mua/bán hay dự báo giá).

## 5. Lưu ý
- Kiểm tra `coverage.window_starts_before_data` và `coverage.window_starts_before_dense`; nếu cửa sổ lùi qua mốc dữ liệu thưa `dense_data_from`, bắt buộc ghi rõ giới hạn ngay dưới bảng đo lường.
- Sentiment gắn với toàn bài; bài nhắc nhiều mã cần chú thích rõ trước khi quy cho một mã đơn lẻ.
