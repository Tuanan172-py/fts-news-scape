---
name: news-what-is-hot
description: Phát hiện mã cổ phiếu, ngành hoặc chủ đề đang có lượng tin đột biến trong phiên (buzz radar) và đo đà tăng tốc hay hạ nhiệt của các câu chuyện đầu tư 7/30/90 ngày.
---

# Radar Đột Biến Tin & Đà Câu Chuyện Đầu Tư (News What Is Hot)

Kỹ năng kết hợp hai tầm nhìn tần suất trên tập bài đã qua LLM (`is_enriched`): đột biến lượng tin trong phiên so với nền 20 phiên (`buzz`) và vòng đời nóng/nguội 7–30–90 ngày của các câu chuyện đầu tư (`themes`).

## 1. Khi nào kích hoạt
- *"Hôm nay mã nào đang nóng tin bất thường?"*, *"Top cổ phiếu VN30 đột biến tin tức"*
- *"Ngành nào đang được truyền thông nhắc nhiều bất thường?"*
- *"Câu chuyện đầu tư nào đang nóng lên hay hạ nhiệt tuần này?"*, *"Chủ đề nâng hạng, KRX, thuế quan đang ở pha nào?"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH status
python $LH buzz --top 10 --basis trade_date
python $LH buzz --universe vn30 --top 10 --basis trade_date
python $LH buzz --kind IND_GICS3 --top 10 --basis trade_date
python $LH themes
python $LH themes --themes nang_hang,krx,dau_tu_cong,thue_quan_my
python $LH themes --kind IND_GICS3 --top 15
python $LH timeline --target HPG --days 7 --grain day
```
- `buzz`: trả `z` (Poisson làm trơn), `n_today`, `mean_n`, `share_today`, `mean_share`, `share_ratio` (tỷ trọng tiếng nói để khử nhiễu biến động tổng bài toàn kho), `urgent_share` (chỉ tin `urgent`), `hot_share`, `net_sent`, `sent_delta`, `n_sources`, `n_stories`, `top_titles`, `flag`.
- `themes`: trả `n7`, `n30`, `n90`, `m7_30`, `m30_90`, kèm `share_m7_30` và `share_m30_90` (đà tỷ trọng đã chuẩn hoá theo khối lượng thu thập của từng cửa sổ), `state` và `top_titles_7d`.

## 3. Phân tích
1. **Phân loại mã có `flag = true` trong `buzz`**:
   - *Sự kiện đa nguồn*: `n_sources >= 3`, `share_ratio > 1.5`, có sự kiện cụ thể (KQKD, M&A, pháp lý, chính sách).
   - *Tin đơn nguồn / nghi PR*: ít nguồn, tiêu đề quảng bá/giải thưởng, thiếu cơ chế tài chính cụ thể.
   - *Đi kèm sóng ngành/vĩ mô*: mã xuất hiện cùng nhiều mã cùng ngành.
   - *Cảnh báo rủi ro*: `sent_delta < 0` kèm `urgent_share > 0`.
2. **Đọc vòng đời chủ đề trong `themes`**:
   - Đối chiếu cả `m7_30` (tốc độ tuyệt đối) lẫn `share_m7_30` (tốc độ tỷ trọng). Nếu `m30_90 > 1.5` nhưng `share_m30_90 <= 1.1`, ghi rõ sự gia tăng số bài đến từ quy mô thu thập chung của kho chứ không phải chủ đề chiếm thêm thị phần chú ý.

## 4. Khuôn đầu ra
**[Đo lường — Đột biến trong phiên (`buzz`)]**

| Thực thể | Tin phiên / TB nền | Tỷ trọng (`share_today` / nền) | z | Tỷ lệ `urgent` | Net sent (Δ) | Số nguồn |
|---|---|---|---|---|---|---|

**[Đo lường — Đà câu chuyện 7/30/90 ngày (`themes`)]**

| Chủ đề | Tin 7N / 30N / 90N | `m7_30` (`share_m7_30`) | `m30_90` (`share_m30_90`) | Net sent 7N | Trạng thái |
|---|---|---|---|---|---|

**[Diễn giải]** Phân loại thực chất các điểm nóng, trích dẫn tiêu đề sự kiện gốc từ `top_titles` / `top_titles_7d` và nêu rõ cảnh báo mức nền (nếu có). Đây là chỉ báo mức độ chú ý truyền thông, không phải khuyến nghị giao dịch.

## 5. Lưu ý
- Khi `baseline.warnings` khác rỗng, `baseline.sufficient = false`, `coverage.sufficient_for_90d = false` hoặc `state = "Chưa đủ lịch sử"`, bắt buộc ghi nguyên cảnh báo và không kết luận đột biến hay vòng đời 90 ngày.
