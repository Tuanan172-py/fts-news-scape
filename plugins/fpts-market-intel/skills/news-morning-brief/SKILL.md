---
name: news-morning-brief
description: Lập Bản Tin Sáng (Morning Brief) trước giờ mở cửa theo mốc cắt point-in-time, gồm sự kiện danh mục theo dõi, vĩ mô và quốc tế qua đêm, dòng vốn ngoại/ETF, tin lan toả đa nguồn và mã đột biến tin.
---

# Bản Tin Sáng Đa Nguồn (News Morning Brief)

Bàn Morning, Tư vấn và Quản lý danh mục dùng trước giờ mở cửa (ví dụ `--cutoff YYYY-MM-DDT08:30`) để nắm trọn trong một lần đọc: chuyện gì xảy ra với danh mục, có gì mới cập nhật, các báo đưa giống/khác ở đâu và biến số vĩ mô/dòng vốn qua đêm.

## 1. Khi nào kích hoạt
- *"Lập Morning Brief hôm nay cho danh mục HPG, VCB, FPT, MWG"*
- *"Điểm tin sáng trước phiên lúc 08:30 hôm nay"*
- *"Tổng hợp bản tin đầu tuần sau kỳ nghỉ cho rổ theo dõi"*

## 2. Thu thập dữ liệu (0 token)
```powershell
$LH = "$env:USERPROFILE\.gemini\config\plugins\fpts-market-intel\tools\lakehouse_client.py"
if (-not (Test-Path $LH)) { $LH = "plugins\fpts-market-intel\tools\lakehouse_client.py" }
python $LH status
python $LH brief --watchlist HPG,VCB,FPT,MWG
python $LH --cutoff 2026-10-19T08:30 brief --date 2026-10-19 --watchlist HPG,VCB,FPT --lookback-days 2
python $LH timeline --target khoi_ngoai_etf --days 2 --grain day --max-stories 10
```
- `watchlist`, `macro`, `spread`: mỗi story đã chọn `summary` và `implication` từ bài phân tích giàu nhất (bỏ bản `copy` ngắn), kèm `latest_title` / `latest_summary` (*cập nhật mới nhất*), `n_independent_sources` (*số nguồn độc lập*) và `headlines` (*danh sách tiêu đề từng báo*).
- `buzz`: các mã bật cờ đột biến lượng tin (`flag = true`) trên nền phiên giao dịch.
- Dùng `timeline --target khoi_ngoai_etf --days 2` khi cần tách riêng diễn biến khối ngoại và ETF phiên liền trước.

## 3. Phân tích
1. Mở đầu bằng kiểm tra độ tươi từ `status` (`latest_day`, `freshness.newest_analyzed_at`, `freshness.unpublished_captured`, `is_stale`).
2. Ở tầng **Danh mục** và **Vĩ mô qua đêm**, ưu tiên story có `is_urgent = true` hoặc `n_independent_sources >= 2`; khi `latest_title` bổ sung tình tiết mới so với bài mở đầu hoặc `headlines` cho thấy khác biệt sắc thái giữa các báo, ghi rõ phần *Có gì mới / Đối chiếu nguồn*.
3. Loại bỏ các bài PR thương hiệu, giải thưởng, tài trợ hình ảnh khỏi phần hàm ý tác động phiên.

## 4. Khuôn đầu ra
```markdown
# FPTS MORNING BRIEF — <YYYY-MM-DD> (Mốc dữ liệu: <cutoff hoặc newest_available_at>)
*Nguồn: FPTS News Lakehouse · Cửa sổ <from> → <to> · Bài chờ xuất bản: <unpublished_captured>*

## I. Sự kiện Danh mục Theo dõi
| Mã | Sự kiện & Cập nhật mới (`latest_title`) | Hàm ý (`implication`) | Sắc thái | Nguồn độc lập |
|---|---|---|---|---|

## II. Vĩ mô, Chính sách & Quốc tế Qua đêm
- **<Sự kiện>** — <hàm ý> *(Số nguồn độc lập: N; nguồn đầu: ..., cập nhật mới: ...)*

## III. Dòng vốn Khối ngoại / ETF & Tin Lan toả Nhất
| Sự kiện | Nguồn độc lập / Tổng báo | Góc nhìn các nguồn (`headlines`) | Sắc thái |
|---|---|---|---|

## IV. Radar Mã Đột biến Tin (`buzz`)
| Mã | Tin phiên / TB nền | Tỷ trọng (`share_today`) | z | Sự kiện chính |
|---|---|---|---|---|

## Lưu ý Rủi ro Trọng yếu
- <Chỉ liệt kê tin pháp lý, BCTC thua lỗ, vi phạm, chính sách khẩn có căn cứ trực tiếp trong dữ liệu>
```

## 5. Lưu ý
- Khi `status.is_stale = true` hoặc `unpublished_captured > 0`, đặt dòng lưu ý độ trễ ở ngay đầu bản tin.
- Không đưa khuyến nghị mua/bán hay dự phóng điểm số chỉ số.
