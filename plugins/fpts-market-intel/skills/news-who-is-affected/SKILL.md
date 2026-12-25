---
name: news-who-is-affected
description: Xác định các ngành và mã cổ phiếu Việt Nam thường xuất hiện cùng một biến số đầu vào, chính sách ngành hoặc sự kiện địa chính trị kèm chỉ số độ nâng (lift) chuẩn hoá và bằng chứng tin gần nhất.
---

# Bản Đồ Liên Đới Ngành & Cổ Phiếu (News Who Is Affected)

Kỹ năng hợp nhất phân tích lan truyền ngành/hàng hoá và liên kết địa chính trị: từ một cú sốc đầu vào, thuế quan hoặc biến cố quốc tế, lọc ra các ngành (`IND_GICS3`) và mã (`TICKER`) có tần suất đồng xuất hiện vượt trội (`lift > 1`, `n_co >= 3`) trên tập bài đã gắn thực thể.

## 1. Khi nào kích hoạt
- *"Giá thép hoặc giá cước vận tải biển biến động thì liên quan tới những mã nào?"*
- *"Thuế chống bán phá giá hoặc thuế quan Mỹ thường nhắc cùng ngành và doanh nghiệp nào của Việt Nam?"*
- *"Căng thẳng Trung Đông, giá dầu hoặc biến động Trung Quốc phơi nhiễm tới nhóm ngành nào?"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH status
python $LH lookup --text "thue"
python $LH cooccur --target gia_thep --days 365 --kinds IND_GICS3,TICKER --min-support 3 --top 15
python $LH cooccur --target MACRO_GEO:MY --keywords "thuế" --kinds IND_GICS3,TICKER --min-support 3
python $LH cooccur --target xung_dot --kinds IND_GICS3,TICKER,ASSET_CLASS --min-support 3
python $LH timeline --target MACRO_GEO:MY --keywords "thuế" --days 30 --max-stories 15
```
- `cooccur` tính mẫu số `n_entity_articles` trên các bài đã làm giàu có gắn thực thể (khử độ phóng đại lift giả do bài thiếu thực thể) và lọc ngưỡng `--min-support 3`.
- Chạy kèm `timeline` 30 ngày để lấy nội dung `summary` / `implication` mới nhất trước khi diễn giải vai trò của từng doanh nghiệp.

## 3. Phân tích
1. Chỉ giữ các ngành/mã có `n_co >= 3` và `lift > 1.0`.
2. Đọc `latest_title` và các story từ `timeline` để phân loại **vị trí/kênh truyền dẫn**: *Thượng nguồn (cung ứng)*, *Hạ nguồn (chi phí đầu vào)*, *Xuất khẩu / Thương mại*, *Đối thủ thay thế*, hoặc *Tỷ giá / Tâm lý chung*.
3. Phân nhóm *Thuận lợi / Bất lợi / Hai chiều - Chưa rõ* dựa hoàn toàn trên cơ chế nêu trong bài báo, kèm trích dẫn tiêu đề và ngày đăng.

## 4. Khuôn đầu ra
**[Đo lường] Đồng xuất hiện trên kho tin (`min_support >= 3`)**

| Ngành / Mã | Số bài cùng nhắc (`n_co`) | Số story | Lift chuẩn hoá | Net sentiment | Tin gần nhất (`last_date`) |
|---|---|---|---|---|---|

**[Diễn giải] Bản đồ kênh liên đới**

| Ngành / Mã | Kênh / Vai trò | Chiều ghi nhận trong tin | Căn cứ bài báo (tiêu đề, ngày) |
|---|---|---|---|

## 5. Lưu ý
- Đồng xuất hiện phản ánh **mối liên hệ truyền thông trong kho tin**, không phải tỷ trọng doanh thu xuất khẩu hay cấu trúc giá vốn kiểm toán; bắt buộc nêu rõ lưu ý này và kiểm chứng lại trên BCTC khi lập báo cáo khuyến nghị.
- Khi `n_target_articles < 20`, ghi rõ kích thước mẫu nhỏ ngay dưới bảng đo lường.
