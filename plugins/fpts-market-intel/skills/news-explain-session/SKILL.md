---
name: news-explain-session
description: Đối chiếu toàn bộ thông tin đồng thời điểm của mã cổ phiếu, ngành và vĩ mô quanh một phiên giao dịch biến động mạnh theo mốc phiên HOSE (14:45 ICT và lịch nghỉ lễ).
---

# Đối Chiếu Tin Tức Theo Phiên Biến Động (News Explain Session)

Team Thị trường, Kỹ thuật và Tư vấn dùng khi cần kiểm tra quanh phiên giao dịch `T` của một mã (hoặc nhóm mã) có xuất hiện thông tin gì trong kho dữ liệu: *"Quanh phiên 06/10 của HPG có tin gì của doanh nghiệp, ngành hay vĩ mô?"*.

## 1. Khi nào kích hoạt
- *"Đối chiếu tin tức quanh phiên biến động ngày 06/10 của HPG"*
- *"Phiên hôm qua MWG giao dịch đột biến, kiểm tra kho tin từ T-3 đến T+1 có sự kiện gì?"*
- *"Kiểm tra tin doanh nghiệp, ngành và vĩ mô quanh phiên của VCB, BID"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH status
python $LH window --target HPG --date 2026-10-06 --basis trade_date
python $LH window --target HPG --date 2026-10-06 --before 5 --after 1 --basis trade_date
```
- Mặc định `--basis trade_date`: bài đăng từ `14:45 ICT` trở đi hoặc rơi vào cuối tuần / ngày nghỉ lễ HOSE (`config/trading_calendar.json`) được ánh xạ sang phiên giao dịch kế tiếp (`session_date`, `offset_days`).
- `direct`: story trực tiếp của mã; `sector`: story ngành đồng xuất hiện nhiều nhất trong 365 ngày; `macro`: story vĩ mô cấp thiết trong `T-1..T`.
- Mỗi story giữ tóm tắt giàu nhất (`summary`), diễn biến mới nhất (`latest_title`), `n_independent_sources` và danh sách `headlines`.

## 3. Phân tích & Ranh giới Tuân thủ
1. **Xếp hạng bằng chứng đồng thời điểm**: Đặt story trực tiếp của mã ở `offset_days` trong `[-1, 0]` và có `n_independent_sources` cao lên trước; tiếp theo là tin ngành và vĩ mô.
2. **Phân biệt trước và sau phiên**: Story có `offset_days > 0` chỉ được trình bày là thông tin công bố hoặc giải trình xuất hiện sau phiên `T`, tuyệt đối không đặt làm thông tin đã biết trước phiên `T`.
3. **Không khẳng định nhân quả hay khuyến nghị**: Chỉ mô tả *thông tin xuất hiện đồng thời điểm và chiều sắc thái truyền thông* kèm mức độ khớp bối cảnh (*Rõ ràng / Gián tiếp / Yếu*). Tuyệt đối không viết *"tin X khiến giá tăng/giảm"*, không dự báo giá và không khuyến nghị mua/bán.
4. **Quy tắc khi `no_direct_news = true`**:
   - Đối chiếu `status` trước (`freshness.unpublished_captured`, `is_stale`).
   - Chỉ kết luận: **"Chưa ghi nhận tin trực tiếp của mã trong kho dữ liệu đã xuất bản trong cửa sổ xét"**. Tuyệt đối không suy diễn việc thiếu tin trong kho là "tín hiệu dòng tiền nội bộ" hay "tin đồn chưa công bố".

## 4. Khuôn đầu ra
**Tóm lược nhanh (1–2 câu)**: Thông tin đồng thời điểm đáng chú ý nhất trong kho tin và mức độ liên hệ (*Rõ ràng / Gián tiếp / Chưa ghi nhận tin trực tiếp*).

**[Đo lường] Bằng chứng theo phiên (`basis = trade_date`)**

| Phiên lệch (`T±`) | Phiên hiệu lực | Nhóm (Mã / Ngành / Vĩ mô) | Sự kiện & Cập nhật mới nhất | Sắc thái | Nguồn độc lập |
|---|---|---|---|---|---|

**[Diễn giải]** Đối chiếu nội dung `implication`, sự khác biệt góc nhìn giữa các nguồn trong `headlines` (nếu có), giới hạn độ trễ thu thập từ `status`, và các thông tin công bố chính thức cần kiểm chứng thêm trên cổng CBTT của Sở.

## 5. Lưu ý
- Bài có `published_at_precision = 'date'` (thiếu giờ xuất bản) không được dùng để kết luận tin ra trước hay sau giờ đóng cửa ATC.
- Loại bài PR thương hiệu, giải thưởng, lễ kỷ niệm khỏi nhóm thông tin trọng yếu.
