# Các Câu Hỏi Và Quyết Định Chỉ Chủ Dự Án Mới Quyết Được

## Kết luận (5 dòng)
1. Nghiên cứu đã giải quyết xong các tranh luận kỹ thuật bằng dữ liệu thực chứng, còn lại **6 quyết định chiến lược và quy ước nghiệp vụ** thuộc thẩm quyền độc quyền của Chủ dự án trước khi cho phép viết bất kỳ kế hoạch triển khai hay dòng mã nào.
2. Quyết định trọng tâm số 1 là chọn **mức độ đi tiếp**: đề xuất chọn **Chiến lược 2 Chốt** (duyệt làm ngay Chốt 1 `0-token` trong 5–7 ngày để thu hồi ~75–85% giá trị và đóng nợ nền, sau 14 ngày chạy xanh mới xét mở Chốt 2 dùng LLM).
3. Hai quyết định về **ngân sách vận hành và khẩu vị rủi ro pháp lý** (Quyết định 2 và 3) định đoạt trực tiếp kiến trúc: giữ ngân sách API `0 USD/tháng` buộc ưu tiên tuyệt đối hạn mức cho độ trễ cấp Bài, còn miễn trừ gộp ngữ nghĩa cho công bố thông tin pháp lý bảo vệ chuyên viên khỏi rủi ro mất hành động doanh nghiệp.
4. Quyết định 4 chốt dứt điểm **4 ca biên nghiệp vụ** đang bỏ ngỏ từ tài liệu mục 3 (giá vàng theo thương hiệu, điểm số VN-Index vs khối ngoại, hội nghị đa chủ đề, bài điểm tin nhiều mã) để làm quy tắc chuẩn cho mọi bộ lọc và Bộ Vàng về sau.
5. Quyết định 5 và 6 chốt **bề mặt giao hàng cho 5 người dùng** (cấu trúc sheet Excel, thu gọn 12 kỹ năng plugin còn 6, mở Telegram theo danh mục) và **quỹ thời gian người vận hành dành cho Bộ Vàng & lịch sử PIT**.

---

## Giải Thích Thuật Ngữ Ngắn Gọn Trước Khi Chọn
- **Chốt 1 (`Gói 0-Token`)**: Bản nâng cấp không thêm bất kỳ lượt gọi mô hình ngôn ngữ lớn (*LLM*) nào cho sự kiện, gồm gộp 3 nhánh Git, mở Làn Nóng kéo độ trễ bài mới từ `6,19 giờ` xuống `< 30 phút`, khôi phục Excel, vá lỗi gộp sai công bố thông tin ngắn, cấp mã cụm bền, xếp các bài gần nhau nằm liền kề (*Visual Grouping*), đặt tiêu đề các báo song song và đẩy Telegram theo danh mục.
- **Chốt 2 (`Tầng Sự kiện Hai Khóa LLM`)**: Bổ sung cơ sở dữ liệu `events.db`, sổ nhật ký thời điểm `parquet/event_log/` và bước trọng tài LLM 4 đối số chạy tại 5 cửa sổ vét trong ngày (cần duyệt một quyết định kiến trúc Cấp 3 — `ADR-0035`).
- **CBTT (Công bố thông tin)** & **PIT (*Point-in-Time*)**: *CBTT* là văn bản pháp lý doanh nghiệp công bố trên sàn chứng khoán (`^MÃ: ...`); *PIT* là khả năng truy vấn ngược quá khứ đúng những gì đã biết tại một phút cụ thể mà không bị lộ thông tin đến muộn hơn.

---

## Quyết Định 1. Chọn Hướng Đi Tổng Thể Của Dự Án (Đi Tiếp, Đi Một Phần Hay Dừng?)

| Lựa chọn | Nội dung thực thi | Hệ quả về Giá trị, Chi phí & Rủi ro |
| :--- | :--- | :--- |
| **1A. Đi một phần có cổng kiểm chứng — Chiến lược 2 Chốt** *(ĐỀ XUẤT)* | Làm ngay **Chốt 1 (`0-Token`)** + phỏng vấn 4 người dùng (1 giờ) + gán nhãn 30 bài `CON-1`. Vận hành 14 ngày. Chỉ mở **Chốt 2 (`Bậc 1B` LLM tinh gọn)** nếu `>= 3/5` người dùng xác nhận còn cần gộp sâu hơn và Làn Nóng giữ vững độ trễ `<= 30 phút`. Dừng cứng `Bậc 3B, 4, 5B`. | **Cân bằng tốt nhất**: Khôi phục dòng tin tươi `< 30 phút` và lấy ~75–85% lợi ích trong 1 tuần với `0` rủi ro vỡ hạn mức hay bịa số; không xây thừa 5 bảng DB và hợp đồng LLM mới nếu người dùng thực tế chưa cần. |
| **1B. Chỉ giữ Đơn vị Bài + Chốt 1 `0-Token` (Dừng hẳn hướng LLM Sự kiện)** | Thực hiện trọn Chốt 1 để chữa sạch lỗi hiện tại và cải thiện hiển thị, đóng đề tài Sự kiện dùng LLM vô thời hạn. | **Chi phí bảo trì thấp nhất (`< 1 giờ/tháng`)**, `0%` rủi ro gộp mất chứng từ pháp lý. Chấp nhận để ~25–30% cặp bài báo viết lại hoàn toàn khác từ ngữ vẫn đứng thành các dòng riêng lẻ. |
| **1C. Đi thẳng lên Kiến trúc Sự kiện LLM đầy đủ (`Bậc 0 -> 1B -> 2B -> 3A`)** | Phê duyệt lộ trình xây nối tiếp cả trọng tài gộp sự kiện, tổng hợp văn xuôi đa nguồn (`2B`) và đồ thị mạch diễn biến 90 ngày (`3A`). | Trải nghiệm đọc hồ sơ đa nguồn giàu nhất cho ~5–10% sự kiện lớn, nhưng mất **6–8 tuần kỹ thuật**, tăng ~15–20% tải gọi LLM, phải duy trì bộ chuẩn hóa số tiếng Việt và gánh nặng kiểm định cao trên vai 1 người vận hành. |
| **1D. Tạm dừng mọi thay đổi sản phẩm, chỉ gộp nhánh Git và bật lại xuất Excel** | Không làm Làn Nóng hay nâng cấp hiển thị `2A/5A`; chỉ hợp nhất nhánh `dev/us038` về `main` và sửa lỗi xuất tệp `.xlsx`. | Tốn ít công nhất (1–2 ngày), nhưng **giữ nguyên độ trễ `6,19h–49,33h`**, giữ nguyên lỗi `arg_min` vứt dữ kiện mới và lỗi 6 bài CBTT ngắn kế thừa sai nếu không vá kèm `story_cluster.py`. |

---

## Quyết Định 2. Chính Sách Ngân Sách Hạn Mức LLM So Với Cam Kết Độ Trễ Trong Phiên

*Bối cảnh số đo*: Từ `22/12` đến `25/12/2026` không có bài mới hoàn tất phân tích, độ trễ `p75 = 49,33 giờ` trên chuỗi runner miễn phí hiện tại (`agy -> opencode -> openrouter`).

- **Lựa chọn 2A (Giữ chặt chi phí API = `0 USD/tháng` — *ĐỀ XUẤT nếu ưu tiên tiết kiệm*)**:
  - *Hệ quả*: Phải tái sử dụng profile `agy` và dồn **100% hạn mức miễn phí cho Làn Nóng cấp Bài** trước. Nếu vào những ngày tin dồn (`2.000+` bài/ngày) hạn mức miễn phí chỉ vừa đủ giữ độ trễ bài mới `< 45 phút`, hệ thống tự động **khóa ở Chốt 1 (`0-token`)**, không bật bước LLM Sự kiện để tránh làm nghẽn ngược tầng Bài.
- **Lựa chọn 2B (Cấp ngân sách dự phòng API trả phí nhỏ cho pha tràn hạn mức trong giờ giao dịch)**:
  - *Hệ quả*: Khi cả `agy` và `opencode` chạm trần `429` trong khung `07:30–16:00`, cho phép `openrouter` gọi sang mô hình trả phí giá rẻ chỉ cho bài thuộc Làn Nóng Watchlist và 5 lô vét `event_tick`. Đảm bảo cứng SLA `< 15–30 phút` kể cả ngày cao điểm và đủ dư địa mở Chốt 2, đổi lại cần quản lý khóa thanh toán và đặt trần chi tiêu tháng trong `ops.yaml`.

---

## Quyết Định 3. Chính Sách An Toàn Đối Với Chứng Từ Pháp Lý (`^MÃ:`, Giao Dịch Nội Bộ, Trái Phiếu)

- **Lựa chọn 3A (Chế độ Bảo hiểm Pháp lý — Miễn trừ khỏi gộp ngữ nghĩa LLM — *ĐỀ XUẤT*)**:
  - *Quy tắc*: Mọi thông báo có tiền tố pháp lý `^MÃ: ...`, thông báo giao dịch cổ đông nội bộ/người liên quan và thông báo chậm trả gốc/lãi trái phiếu không có mã lô trùng khớp **chỉ được khử bản chép khi trùng tiêu đề $\ge 0,90$ + cùng mã CP + cùng tập số**, tuyệt đối không giao cho `P2 + P3` gộp ngữ nghĩa.
  - *Hệ quả*: Xác suất gộp mất một hành động doanh nghiệp hoặc một đợt vỡ nợ trái phiếu thứ hai bằng **`0,0%`**. Đổi lại, nếu một báo viết bài diễn giải dài và một báo đăng nguyên văn thông báo ngắn `MÃ: ...` về cùng việc đó, hai dòng sẽ đứng liền kề nhau chứ không chập làm một.
- **Lựa chọn 3B (Cho phép Hai Khóa LLM gộp cả thông báo pháp lý vào bài báo tường thuật)**:
  - *Hệ quả*: Bảng tin gọn hơn thêm vài dòng mỗi tuần, nhưng chấp nhận rủi ro khác không (~1–2%) khi hai lô trái phiếu cùng mệnh giá `500 tỷ` hoặc hai người thân lãnh đạo bán lượng cổ phiếu xấp xỉ nhau trong cùng tuần bị mô hình gộp nhầm làm một.

---

## Quyết Định 4. Chốt Quy Ước Nghiệp Vụ Trên 4 Ca Biên Đang Treo Từ Mục 3

Chủ dự án cần chốt quy ước chuẩn (`Gộp làm 1 sự kiện` hay `Tách riêng`) cho 4 trường hợp biên tại `02-dinh-nghia-su-kien.md:68-75` (vốn chiếm phần lớn trong 10 cặp lệch nhãn hiện tại):

| Ca biên cần chốt | Đề xuất của nhóm nghiên cứu | Hệ quả nếu chọn Đề xuất | Hệ quả nếu chọn Ngược lại |
| :--- | :--- | :--- | :--- |
| **4a. Bảng giá vàng các thương hiệu khác nhau (`PNJ, SJC, BTMC`) trong cùng một ngày** | **TÁCH RIÊNG** bảng giá từng thương hiệu; chỉ gộp các bài cùng điểm tin mặt bằng giá vàng chung toàn thị trường cùng buổi. | Tra cứu đúng giá niêm yết từng hãng vàng mà không bị trộn số; đưa toàn bộ vào ngăn *Chuyên mục định kỳ* để không làm ngập bảng Tin lan tỏa. | Gộp chung giúp gọn 1 dòng *"Giá vàng ngày D"*, nhưng làm lẫn giá mua/bán chênh nhau giữa các thương hiệu trong tóm tắt. |
| **4b. Bài tổng kết điểm số `VN-Index` và bài giao dịch `Khối ngoại` cùng phiên** | **TÁCH THÀNH 2 SỰ KIỆN** nối ngang bằng cạnh *Cùng phiên (`SAME_SESSION_FACET`)*. | Bản tin sáng tách sạch mục *Điểm số thị trường* và mục *Dòng vốn ngoại*; định lượng đo riêng được chuỗi sắc thái khối ngoại. | Gộp chung thành 1 hồ sơ *"Phiên giao dịch ngày D"* gọn hơn cho người đọc lướt, nhưng làm mất sắc thái riêng của khối ngoại (VD: VN-Index xanh nhưng khối ngoại xả mạnh). |
| **4c. Nhiều phát biểu khác chủ đề của lãnh đạo tại cùng một Hội nghị / Lễ trao giải** | **TÁCH THEO NỘI DUNG CHỈ ĐẠO** (coi tên hội nghị chỉ là bối cảnh nơi chốn; bài doanh nghiệp PR nhận giải tách riêng). | Chuyên viên ngành/vĩ mô nào nhận đúng quyết sách chạm ngành đó, không bị chôn tin chính sách thuế dưới tin lễ vinh danh. | Gộp theo tên hội nghị dễ gom 5–10 chính sách khác hẳn lĩnh vực vào 1 cụm lớn không thể viết câu tóm tắt chung. |
| **4d. Bài điểm tin/tổng hợp nhiều mã CP mà 1 mã chiếm phần lớn dung lượng** (như bài `05-1` nhắc `SMC, BID, VSC, BSI`) | **KHÔNG GỘP LÀM HẠT NHÂN**, chỉ gắn làm *Bài liên quan (`roundup_related`)* dưới các sự kiện đơn mã và không cộng số nguồn độc lập. | Chặn tuyệt đối nguy cơ bài điểm tin nối bắc cầu 4 doanh nghiệp thành 1 cụm và không làm lây mã CP lạ sang sự kiện của `SMC`. | Nếu gộp vào sự kiện của mã chiếm phần lớn (`SMC`), phần thông tin về `BID` và `VSC` trong bài đó bị chìm hoặc kéo nhầm thẻ thực thể vào `SMC`. |

---

## Quyết Định 5. Bề Mặt Giao Hàng Cho 5 Người Dùng (Excel, Plugin 12->6 Kỹ Năng & Telegram)

1. **Cấu trúc tệp Excel hằng sáng (`users/output/<user>/<date>.xlsx`)**:
   - *Lựa chọn 5A (ĐỀ XUẤT)*: **Giữ nguyên sheet `Watchlist News` phẳng 15 cột** (chỉ ẩn các dòng `copy` trùng chữ nguyên văn và xếp liền kề các bài cùng nhóm `P2`), đồng thời **thêm sheet đầu tiên `Sự kiện Watchlist`** (mỗi sự kiện/cụm 1 dòng) sau khi xác nhận với 4 chuyên viên qua Câu hỏi phỏng vấn 1 & 4. *Hệ quả*: Không phá vỡ bất kỳ công thức hay thói quen `AutoFilter` nào hiện có, lại có ngay mặt tiền đọc nhanh một lần.
   - *Lựa chọn 5B*: Thay hẳn sheet `Watchlist News` bằng bảng gộp theo Sự kiện. *Hệ quả*: File nhẹ hơn nhưng phá vỡ thao tác lọc phẳng cấp bài và làm khó việc lấy link từng chứng từ lẻ.
2. **Đề xuất thu gọn Plugin `fpts-market-intel` (`PRP-20261022` đang treo `draft`) và Cảnh báo Telegram cá nhân hóa (`Bậc 5A`)**:
   - *Đề xuất*: Phê duyệt gộp 12 kỹ năng chồng chéo xuống **6 kỹ năng cốt lõi** (`timeline, explain-session, what-is-hot, sentiment, who-is-affected, morning-brief`) kèm vá lỗi cắt phiên `14:45` trên `window/buzz`, và cho phép mở **1 bot Telegram chỉ-đọc riêng** đẩy cảnh báo khẩn theo Watchlist cho 4 chuyên viên (tách hoàn toàn khỏi bot điều khiển `ops_daemon` của `AnPT`).

---

## Quyết Định 6. Quỹ Thời Gian Duyệt Bộ Vàng Và Phạm Vi Dữ Liệu Lịch Sử (`PIT` & `Backfill`)

1. **Cỡ mẫu Bộ Vàng do người duyệt (nếu Chủ dự án muốn mở cánh cửa lên Chốt 2)**:
   - *Lựa chọn 6A (Thực dụng — ĐỀ XUẤT)*: Duyệt trước **30 bài vàng cấp Bài (`CON-1`, ~1,5 giờ)** ở Chốt 1; nếu cần xét mở Chốt 2 thì duyệt bộ mẫu **Lấy mẫu chủ động vùng biên `150–200` cặp trên các bài mồi rời nhau + `30` cụm lớn $\ge 4$ bài (~4–6 giờ công)**. *Hệ quả*: Vừa sức 1 người vận hành, tập trung tối đa vào vùng dễ sai nhất, dù khoảng tin cậy thống kê toàn quần thể rộng hơn mẫu lớn.
   - *Lựa chọn 6B (Chuẩn xác thống kê nghiêm ngặt)*: Phân công nhóm chuyên viên gán nhãn đủ **`>= 800` cặp trên `>= 160` bài mồi rời nhau + `50` cụm lớn (~20–25 giờ công)** để chứng minh cận dưới khoảng tin cậy 95% hiệu chỉnh cụm đạt `>= 0,95–0,97`. *Hệ quả*: Độ tin cậy khoa học cao nhất, nhưng nếu chỉ giao cho một mình `AnPT` sẽ gây nghẽn tiến độ nhiều tuần.
2. **Độ sâu lịch sử và sổ nhật ký `parquet/event_log/`**:
   - *Lựa chọn 6C (ĐỀ XUẤT)*: Chưa xuất cây `parquet/event_log/` và chưa đốt token LLM chạy lại `63.000+` bài trước mốc `01/11/2026` ở Chốt 1; chỉ kích hoạt `event_log` lưỡng thời gian và backfill bằng LLM cho giai đoạn dữ liệu dày từ **`01/11/2026` trở đi** (~120–175 lô LLM) khi bước sang Chốt 2 hoặc khi nhóm định lượng đóng xong nguồn giá `OHLCV` hợp pháp (`I3`).
