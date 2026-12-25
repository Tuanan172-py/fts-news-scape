---
name: news-sentiment
description: Đo nhịp tâm lý tin tức toàn thị trường, rổ VN30, từng ngành hoặc chủ đề theo phiên giao dịch, tách riêng sắc thái tin khẩn cấp và so với phân vị lịch sử đã làm giàu.
---

# Nhịp Tâm Lý Tin Tức & Phân Vị Lịch Sử (News Sentiment)

Team Thị trường, Kỹ thuật và Chiến lược dùng để theo dõi sắc thái tin tức trên tập bài đã qua LLM (`is_enriched`), gom theo phiên giao dịch HOSE (`trade_date`) và đặt kỳ hiện tại vào phân vị lịch sử.

## 1. Khi nào kích hoạt
- *"Tâm lý tin tức thị trường tuần này đang ở vùng nào so với lịch sử?"*
- *"Sắc thái tin tức rổ VN30 hoặc ngành Ngân hàng 30 phiên qua"*
- *"Tâm lý tin tức về tỷ giá và lãi suất đang nghiêng về chiều nào?"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH status
python $LH pulse --days 30 --grain day --basis trade_date
python $LH pulse --days 30 --universe vn30 --basis trade_date
python $LH pulse --days 90 --grain week --target IND_GICS3:NGAN_HANG
python $LH pulse --days 30 --target ty_gia
python $LH lookup --text "ngan hang"
python $LH timeline --target IND_GICS3:NGAN_HANG --days 7 --grain day --max-stories 15
```
- Mỗi kỳ trong `series` chỉ tính bài `is_enriched = true` (loại bỏ hoàn toàn bài thô chưa có tóm tắt mang nhãn mặc định), gồm: `n_articles`, `pos`, `neg`, `neu`, `net_sent`, nhóm khẩn cấp `urgent` / `urgent_net_sent`, nhóm trong ngày `hot` / `hot_net_sent`, và `effect_net_sent` (trọng số cấp thiết nhân `ln(1 + n_sources)` theo story).
- Khi cần lấy bài dẫn chứng cho một phiên cực trị, gọi `timeline` đúng khoảng `--from` / `--to` của phiên đó (không dùng lệnh `urgent` không có cửa sổ thời gian).

## 3. Phân tích
1. **Ưu tiên chỉ số có trọng số & phân kỳ**: Đọc `effect_net_sent`, `urgent_net_sent` và `hot_net_sent` trước `net_sent`. Nếu `net_sent` dương do tin thường nhật nhưng `urgent_net_sent` hoặc `effect_net_sent` âm, phải nêu rõ **phân kỳ âm ở nhóm tin trọng yếu**.
2. **Đọc phân vị có kiểm soát mẫu**: Diễn giải `latest.net_sent_pctile` và `latest.hot_net_sent_pctile` kèm `history.periods_used` và `coverage.dense_data_from`.
3. **Phân rã ngành & vĩ mô**: Chỉ ra 2–3 ngành trong `sectors` đóng góp chính vào sắc thái kỳ hiện tại; khi so bối cảnh quốc tế (Fed, DXY) và trong nước (NHNN, tỷ giá), chạy hai lệnh `pulse --target` riêng.

## 4. Khuôn đầu ra
**[Đo lường]**

| Phiên / Kỳ | Bài đã làm giàu | Tích cực / Tiêu cực | `net_sent` | `effect_net_sent` | Tin `urgent` (+/-) | `hot_net_sent` |
|---|---|---|---|---|---|---|

- Phân vị kỳ mới nhất: `net_sent_pctile` / `hot_net_sent_pctile` (trên `periods_used` kỳ đủ mẫu).
- Phân rã ngành nổi bật: `entity_id · n_articles · pos · neg · net_sent · urgent`.

**[Diễn giải]** Trạng thái sắc thái truyền thông, tín hiệu phân kỳ giữa tin khẩn cấp và tin thường nhật, nhóm ngành dẫn dắt và các sự kiện cụ thể làm bằng chứng (không suy diễn thành tín hiệu dự báo giá).

## 5. Lưu ý
- Khi `history.periods_used < 60` (theo ngày) hoặc `< 12` (theo tuần), hoặc `coverage.history_starts_before_dense = true`, phải ghi rõ giới hạn độ tin cậy của phân vị lịch sử.
