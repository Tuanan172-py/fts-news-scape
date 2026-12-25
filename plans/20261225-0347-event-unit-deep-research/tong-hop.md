# Tổng Hợp Nghiên Cứu Quản Trị Tin Theo Sự Kiện (`news-scape`)

## Kết luận (5 dòng)
1. **Hiện trạng (`fpa/main` @ `5c1ff9f`, kiểm `25/12/2026`)**: Kệ Parquet nghiên cứu đã có `80.355` bài kiểm định, nhưng bộ gom cụm chỉ bắt `39,8%` cặp mẫu cùng sự kiện (`27,5%` sau trọng số phân tầng), làm sai 6 công bố thông tin ngắn cùng cụm 30 bài CafeF, trong khi hàng đợi mô hình ngôn ngữ lớn (*LLM*) trễ trung vị `6,19h` (`p75 = 49,33h`), đứng yên 3 ngày và ngưng Excel 9 ngày.
2. **Tư duy mới**: Đặt lớp **Sự kiện nguyên tử** (`EV-YYYYMMDD-NNNNNN`) lên trên chứng cứ Bài bất biến; tách **`Sự kiện` (gộp)** khỏi **`Mạch diễn biến` (nối có hướng)**; nối Nhiều–Nhiều (`N:M`) chặn bài điểm tin bắc cầu; gộp bằng **Hai Khóa** (miễn trừ chứng từ pháp lý ngắn); lưu **Lưỡng thời gian (*Bitemporal PIT*)** trên `parquet/event_log/` với `0` lần ghi đè 948 phân vùng bài cũ.
3. **Đi đến cùng & Biển dừng**: Trạng thái đích trả lời trọn 6 vế đọc một lần qua `Bậc 0 -> 1A/2A/5A -> 1B -> 2B/3A`; **DỪNG CỨNG** tại `Bậc 3B` (sổ cam kết lãnh đạo, `0%` danh mục nhân vật `PER`), `Bậc 4` (tác động định lượng/tiền lệ giá, hợp đồng `v3` mới đạt `kappa = 0,47`, thiếu giá `OHLCV`, kho dày `< 2 tháng`) và `Bậc 5B` (trích lịch chốt quyền từ báo & Web Chatbot riêng).
4. **Khuyến nghị**: Chọn **"Đi một phần theo Chiến lược 2 Chốt"** — làm ngay **Chốt 1 (`0-Token`, 5–7 ngày, `0` ADR Cấp 3)** để thu `~75–85%` giá trị thực tế và trả 3 nợ nền; **mặc định dừng ở Chốt 1**, chỉ mở **Chốt 2 (`Bậc 1B` LLM tinh gọn)** sau 14 ngày xanh nếu `>= 3/5` người dùng còn cần và runner `agy` vượt cổng kiểm định.
5. **Điều kiện khiến khuyến nghị sai**: Nếu phỏng vấn 1 giờ cho thấy 4 chuyên viên ngoài `AnPT` không đọc bảng tin hàng ngày thì thu hẹp ngay về kho lưu trữ; ngược lại, nếu nhóm định lượng có nguồn giá `OHLCV` hợp pháp ngay và cần kiểm định sự kiện xuyên ngày thì phải mở sớm `event_log` của Chốt 2.

---

## 1. HIỆN CÓ: Nền Tảng Theo Bài Gồm Gì, Đâu Hiệu Quả, Đâu Tắc Nghẽn?

*Giải thích thuật ngữ*: **DoD (*Definition of Done*)** là cổng Python (0 token) kiểm lược đồ JSON và trích dẫn nguyên văn; **Parquet / Lakehouse** là kệ tệp cột nén trên SharePoint để động cơ `DuckDB` đọc trực tiếp; **PIT (*Point-in-Time*)** là quy tắc lọc theo mốc khả dụng `available_at` chống nhìn trước tương lai.

- **Thành phần có số đo hiệu quả (kiểm `25/12/2026`)**: Thu thập 8 nguồn có đối soát kênh độc lập (`capture_reconcile.py`, báo đỏ khi thiếu `> 2%/ngày/nguồn`); lưu nguyên bản HTML kèm băm `raw_sha256` (Bronze) và mảng đoạn `p[]` (Silver); Article Lane một lượt 0 công cụ cắt trích dẫn cơ học từ chỉ số đoạn `c[]` đã xuất **`80.355` bài** trên **`948` phân vùng** tại `FRA - Data\news` (`2017-05-04 -> 2026-12-19`, cập nhật `22/12/2026`; số `86.446` bài trong `monocle.db` kế thừa từ mục 3, chưa kiểm trực tiếp vì máy khảo sát không có `monocle.db`).
- **Đầu ra có vết dùng vs. Chưa có bằng chứng**: Đang có vết chạy thật ở kệ Parquet `FRA - Data\news` (nối `fpa-toolkit`), kệ Sandbox (`21/12/2026`), cảnh báo Telegram người vận hành (`ops_alerts`, `urgent_digest` đợt `W11171840`), và `553` tệp Excel của **5 người dùng thực** (`AnPT, PhoHG, VyPTT, ThanhTD, UyenNNT`, `16/07–16/12/2026`). **Chưa có bằng chứng sử dụng**: tần suất mở Excel của 4 người ngoài `AnPT`; **12 kỹ năng & 15 lệnh CLI** của plugin `fpts-market-intel` (`position_6_toi-gian.md:60`); bản tin `daily-brief-synthesizer` (`0` tệp `.md`); hợp đồng `v3` (`0` bài trên kệ).
- **Ba điểm nghẽn thực chiến**:
  1. *Trễ hàng đợi & Đứt giao hàng*: Trên `5.881` bài ngày `10–20/12/2026`, độ trễ từ thu thập tới qua DoD có **trung vị `6,19h`, `p75 = 49,33h`, `p90 = 70,65h`**; `0` bài mới qua LLM từ `22–25/12` (`1.705` bài chờ 48h); Excel dừng ở `16/12/2026` (lỗi zip `PUB-2`); 3 nhánh Git lệch giữa `main` (`obt/3`) và nhánh chạy thật `dev/us038` (`obt/2`, mang bản vá `US-060..062`).
  2. *Gom cụm `story_cluster.py` sót 60,2% cặp viết lại*: Đạt `Precision = 0,975` (`39/40`) nhưng **`Recall = 0,398` (`39/98`, hiệu chỉnh trọng số phân tầng Horvitz-Thompson còn `0,275`)** — xé 7 bài *Vietravel Airlines đổi tên* thành 7 dòng `1 nguồn`; đổi mã cụm sau 3 ngày (`742` cụm Parquet lệch `story_n_sources`; `1.085` cụm lệch `n_members` trong `monocle.db` theo mục 3).
  3. *Gộp bẩn `body_sha` & Vứt dữ kiện mới `arg_min`*: `story_cluster.py:300-309` thiếu chốt số liệu/mã cổ phiếu làm 6 công bố thông tin (CBTT) ngắn (`MBB: 3, TCB: 2, CTG: 1`) kế thừa sai tóm tắt và sinh cụm rác `S7abff5f7ddad` (30 bài CafeF); `lakehouse_client.py:310-323` dùng `arg_min(..., published_at)` vứt bỏ mọi số liệu của bài bổ sung đến sau.

---

## 2. TƯ DUY MỚI: Thiết Kế Và Phát Triển Thay Đổi Thế Nào?

1. **Hai tầng dữ liệu & Liên kết `N:M`**: Giữ nguyên 100% tầng Bài làm chứng cứ pháp lý; tầng **Sự kiện nguyên tử** (`EV-YYYYMMDD-NNNNNN` cấp tuần tự, không băm thành viên) chỉ gộp bản chép/viết lại/bổ sung (`C/R/E`) trong trần `72h / 7 ngày`, tách khỏi **Mạch diễn biến (`U`)** nối cạnh có hướng (*đăng ký mua $\neq$ đã mua; kỳ tháng 6 $\neq$ kỳ tháng 12*). Bảng trung gian `event_mentions` (`N:M`) đặt bài điểm tin đa mã ở vai trò tham chiếu phụ (`is_core_member = 0`), chặn gộp bắc cầu nhiều công ty.
2. **Hai Khóa kèm Bảo hiểm Chứng từ Pháp lý**: Chỉ gộp khi là bản chép vượt đủ 5 chốt có kiểm động từ đối nghịch (`P1-fixed`), hoặc khi lọc đa vùng `P2` và trọng tài LLM 4 đối số đóng (`P3`) cùng đồng thuận. **Miễn trừ gộp ngữ nghĩa `P2+P3`** cho CBTT gốc `^MÃ:`, giao dịch nội bộ và vỡ nợ trái phiếu thiếu mã lô (do biên độ `±7%` và thanh toán `T+2.5`, thiệt hại gộp mất 1 CBTT lớn gấp `50–100 lần` đọc lướt 2 dòng trùng).
3. **Bitemporal PIT không ghi đè OneDrive & Tách khỏi `--finish`**: Cấm thêm cột cụm khả biến vào `parquet/articles/` (tránh ghi lại 948 phân vùng OneDrive và khóa tệp `WinError 5`); ghi nối tiếp `parquet/event_log/` có khóa giao dịch `tx_id` và truy vấn bằng `ORDER BY TRY_CAST(valid_info_from AS TIMESTAMPTZ) DESC, log_seq DESC`. Giữ `article_run.py --finish` thuần `0-token`; chạy `event_tick` bất đồng bộ tại **5 cửa sổ vét** (`07:45, 08:40, 12:45, 15:45, 17:45`), chỉ tốn `5–8` lô LLM/ngày.
4. **Kỷ luật kiểm định mới**: Bộ mẫu 231 cặp hiện tại chưa đủ lực xác nhận ($N_{\text{eff}} = 111,3$, $p = 0,3526$ cho $P > 0,97$, `HT Recall = 62,4%`, chọn sau `64` phép thử trên nhãn Claude, `0` phép đo trên `agy`). Bắt buộc chạy *Shadow Mode* 14 ngày trên `events.db` (quay lui `< 10s`) và nghiệm thu trên `agy / opencode` bằng **Tam Giác 3 Tầng** (`Pairwise` có trọng số + `Non-Singleton CEAF-e` + `Cụm >= 4 bài <= 5% bẩn`).

---

## 3. ĐI ĐẾN CÙNG, KHUYẾN NGHỊ 2 CHỐT VÀ ĐIỀU KIỆN SAI

| Chặng / Bậc | Nội dung cốt lõi | Chi phí thêm | Phán quyết | Cổng mở / Tiêu chí DỪNG cứng |
| :--- | :--- | :--- | :---: | :--- |
| **Chốt 1 (`Bậc 0 + 1A + 2A + 5A`)** | Gộp 3 nhánh Git; Làn Nóng `< 30p` + giải cứu `PARKED` an toàn + `probe_analysis_lag`; khôi phục Excel; vá `P1-fixed` + ID cụm bền + `P2` xếp nhóm liền kề; sửa `arg_min` ghim bài giàu nhất & mới nhất + so tít + `Core-Consensus Entity`; đẩy Telegram Watchlist; đóng 30 bài `CON-1`, gộp 12->6 skill & hỏi 4 user. | **`+0` token** · `5–7 ngày` · `0` ADR Cấp 3 | **LÀM NGAY (~75–85% giá trị)** | **DỪNG không lên Chốt 2** nếu runner miễn phí không kéo nổi `p75` trễ bài `< 4h`, hoặc 4 người dùng xác nhận Chốt 1 đã đủ. |
| **Chốt 2 — `Bậc 1B`** *(Hai Khóa LLM)* | Duyệt `ADR-0035`; mở `events.db` (5 bảng gọn) + `event-adjudicator` tại 5 cửa sổ vét + `parquet/event_log/` chuẩn PIT. | `+5–8` lô/ngày (`+3–5%` token) · `~2 tuần` | **CÓ ĐIỀU KIỆN** | Chỉ mở sau 14 ngày Chốt 1 xanh + `>= 3/5` user cần + `agy` đạt `P >= 0,97` (`0` lỗi CBTT, cụm $\ge 4$ bài bẩn `<= 5%`). |
| **Chốt 2 — `Bậc 2B & 3A`** | `2B`: `event-synthesizer` đa nguồn + cổng số học phân nhánh miền báo; `3A`: nối mạch `U` cho Watchlist từ `01/11/2026`. | `+10–20` lô (`2B`) & `+6–10` lô (`3A`)/ngày | **TÙY CHỌN HẸP** | **Tắt `2B`** nếu trượt cổng số học `> 35%` hoặc lọt 1 số bịa; thu `3A` về 3 cạnh tất định nếu `Link Precision < 0,85`. |
| **`Bậc 3B, 4, 5B`** | `3B`: Sổ cam kết lãnh đạo; `4`: Tác động định lượng `v3`, *Surprise*, *Analogs*; `5B`: Trích lịch chốt quyền từ báo & Web RAG. | `+2–13h` máy/ngày + phí mua giá + biên tập tay | **DỪNG CỨNG** | Chặn bởi `0%` danh mục `PER`, `v3 kappa = 0,47`, thiếu `OHLCV` hợp pháp (`I3`), kho dày `< 2 tháng`, rủi ro sai ngày quyền. |

**Ba điều kiện thực chứng sẽ làm khuyến nghị trên SAI**:
1. *Sai ở Chốt 1*: Nếu phỏng vấn cho thấy cả 4 chuyên viên đã bỏ đọc bảng tin hàng ngày $\implies$ bỏ luôn `Visual Grouping` và Telegram `5A`, chỉ giữ kệ Parquet sạch.
2. *Sai ở việc trì hoãn Chốt 2*: Nếu chuyên viên danh mục rộng (`VyPTT, PhoHG`) vẫn mất `> 20 phút/sáng` vì tin viết lại khác từ ngữ, **hoặc** `fpa-toolkit` có ngay dữ liệu giá `OHLCV` (`I3`) cần khử nhân bội mẫu *Event Study* $\implies$ mở sớm `Bậc 1B` và `parquet/event_log/`.
3. *Sai ở việc bác bỏ lưu trữ cấp Dữ kiện*: Nếu trọng tâm chuyển sang bóc chuỗi chỉ tiêu vĩ mô từ tệp `.xlsx/.pdf` của Cục Thống kê (`periodic_reports.py`) $\implies$ riêng nhánh biểu mẫu cố định đó phải lưu ở đơn vị chỉ tiêu/dữ kiện.

*(Chi tiết: [nen-tang-theo-bai.md](nen-tang-theo-bai.md) · [tu-duy-theo-su-kien.md](tu-duy-theo-su-kien.md) · [dinh-huong-den-cung.md](dinh-huong-den-cung.md) · [tham-chieu.md](tham-chieu.md) · [phan-bien.md](phan-bien.md) · [cau-hoi-can-quyet.md](cau-hoi-can-quyet.md)).*
