# Định Hướng Đến Cùng: Lộ Trình Trưởng Thành Và Ba Kịch Bản Kiến Trúc

## Kết luận (5 dòng)
1. Nếu đi tới trạng thái trưởng thành nhất, hệ thống xoay quanh **Hồ sơ Sự kiện 6 vế** trên nền chứng cứ Bài bất biến, nhưng đối chiếu ngược về thực trạng ngày `25/12/2026` (trễ phân tích `p50 = 6,19h, p75 = 49,33h`, đứng yên `0` bài mới 3 ngày, Excel dừng từ `16/12`, 3 nhánh Git lệch schema, `0` log sử dụng từ 4 chuyên viên ngoài `AnPT`) bắt buộc phải mở **Bậc 0 (Khôi phục nền & SLA)** trước bất kỳ bậc Sự kiện nào.
2. Để tối đa hóa giá trị trên quỹ thời gian của **1 người vận hành phục vụ 5 người dùng nội bộ**, lộ trình không nhảy thẳng vào kiến trúc nặng mà chia thành **Hai Chốt có cổng kiểm chứng**: **Chốt 1 (`0-Token`, 5–7 ngày, `0` ADR Cấp 3)** thực thi `Bậc 0 + P1-fixed + ID cụm bền + Bậc 1A (gom neo chắc & xếp nhóm liền kề) + Bậc 2A (sửa arg_min & so tít) + Bậc 5A (đẩy Telegram Watchlist)` để lấy ngay `~75–85%` giá trị thực tế.
3. **Chốt 2 (`Bậc 1B` Hai Khóa LLM tinh gọn, kèm `Bậc 2B` tổng hợp đa nguồn và `Bậc 3A` nối mạch Watchlist tùy chọn)** chỉ được mở sau **14 ngày Chốt 1 chạy xanh** nếu `>= 3/5` người dùng xác nhận vẫn còn bị ngập bởi bài viết lại khác lời, Làn Nóng giữ vững độ trễ `<= 30 phút` không nghẽn `429`, và runner thật `agy/opencode` vượt cổng Tam Giác 3 Tầng.
4. Đặt biển **DỪNG CỨNG** đối với ba hạng mục chỉ hấp dẫn trên giấy hoặc chưa chín muồi ở Việt Nam: **`Bậc 3B` (Sổ theo dõi cam kết ban lãnh đạo tự động toàn sàn — `100% PER` ngoài danh mục)**, **`Bậc 4` (Tác động định lượng, *Surprise*, *Analogs* — `v3` phi-cổ-phiếu mới đạt `kappa = 0,47`, thiếu nguồn giá `OHLCV` hợp pháp, kho dày `< 2 tháng`)**, và **`Bậc 5B` (Trích lịch chốt quyền từ báo dễ sai ngày giao dịch không hưởng quyền & Chatbot Web RAG thừa thãi)**.
5. Giữa ba kịch bản kiến trúc, bác bỏ hoàn toàn Kịch bản `(iii)` (*Dữ kiện là đơn vị chính* — đốt gấp `3–5 lần` token trên `~90%` tin đơn nguồn và dễ làm rụng mệnh đề điều kiện pháp lý); dùng Kịch bản `(i)` nâng cấp `0-token` ở Chốt 1, và chỉ chuyển lên Kịch bản `(ii)` tinh gọn (*Sự kiện là đơn vị tiêu thụ trên nền chứng cứ Bài bất biến*) ở Chốt 2 khi vượt đủ 4 điều kiện cầu sản phẩm và hạn mức hạ tầng.

---

## 1. Bức Tranh Trạng Thái Trưởng Thành Nhất (*North Star*) Và Suy Ngược Về Hiện Tại

### 1.1. Bốn trụ cột ở trạng thái trưởng thành hoàn chỉnh (nếu vượt mọi rào cản dữ liệu)
*Giải thích thuật ngữ lần đầu*: **Lợi suất bất thường tích lũy (*CAR — Cumulative Abnormal Return*)** là phần biến động giá cổ phiếu vượt lên trên biến động chung của chỉ số thị trường quanh một sự kiện; **`OHLCV` (*Open–High–Low–Close–Volume*)** là chuỗi giá Mở cửa, Cao nhất, Thấp nhất, Đóng cửa và Khối lượng giao dịch đã điều chỉnh quyền cổ tức/chia tách; **`Cohen's Kappa` ($\kappa$)** là hệ số đo mức đồng thuận giữa máy và người sau khi trừ may rủi ngẫu nhiên (ngưỡng sản xuất của `ADR-0028` yêu cầu $\kappa \ge 0,60$); **`RAG` (*Retrieval-Augmented Generation*)** là trợ lý hỏi đáp truy xuất hồ sơ dữ liệu nội bộ kèm mã trích dẫn.

1. **Sản phẩm người dùng cuối**: Mọi bề mặt tiêu thụ (Excel hai sheet *Sự kiện Watchlist* + *Chứng cứ Bài gốc*, Plugin `fpts-market-intel` thu gọn từ 12 xuống 6 kỹ năng cốt lõi, Cảnh báo đẩy Telegram theo Watchlist không báo lặp, và Giao diện *Event Study* định lượng) đều trả lời trọn 6 vế trong một lần đọc (*Chuyện gì · Nguồn độc lập · Có gì mới · Giống/Khác · Mạch trước đó · Thực thể bị ảnh hưởng*) và mở thẳng xuống trích dẫn nguyên văn cấp bài.
2. **Dữ liệu & Lưỡng thời gian**: Tầng Bài (`Bronze`, `Silver`, `monocle.db`, `parquet/articles/` bất biến) giữ nguyên 100%; bên trên là Sổ cái Sự kiện (`events.db` cục bộ ngoài OneDrive $\to$ `parquet/event_log/` chỉ-ghi-thêm) với mã bền `EV-...`, liên kết `N:M` `event_mentions`, đồ thị mạch `DAG` và truy vấn PIT hai đồng hồ; tầng tham chiếu có đủ nguồn giá `OHLCV` hợp pháp, lịch chốt quyền từ Trung tâm Lưu ký (`VSD/VSDC`), báo cáo NSO trên Parquet và từ điển lãnh đạo `PER`.
3. **Mạng lưới Tác nhân LLM**: Giữ kỷ luật một lượt mỗi lô, không cấp công cụ, schema JSON đóng trên chuỗi runner `agy -> opencode -> openrouter` theo phễu chi phí giảm dần: `article-processor` (100% bài không phải `copy`) $\to$ `event-adjudicator` (~20% bài có ứng viên `P2`) $\to$ `event-synthesizer` (`< 10%` sự kiện $\ge 2$ nguồn độc lập, khóa sau cổng kiểm số học `0-token`).
4. **Vận hành tự chủ**: Điều độ hai làn tốc độ trên `ops_daemon` (Làn Nóng `< 30 phút` tách khỏi Làn Tồn Đọng), cảm biến `probe_analysis_lag` + `probe_event_anomaly` mỗi 60 giây, kiểm định Tam Giác 3 Tầng và duyệt ngoại lệ bằng nút bấm *HITL*.

### 1.2. Sáu vết đứt gãy thực tế ngày `25/12/2026` buộc phải đặt Bậc 0 làm cổng tiền đề
Suy ngược từ trạng thái đích về số đo trực tiếp ngày `25/12/2026` cho thấy nếu xây ngay tầng LLM Sự kiện lúc này sẽ đổ thêm tải lên một đường ống đang nghẽn:
1. **Độ trễ phân tích nghẽn nặng và mù cảnh báo**: Trung vị `6,19 giờ`, `p75 = 49,33 giờ`, `p90 = 70,65 giờ` (`5.881` bài ngày `10–20/12`); `0` bài mới qua DoD từ `22/12` đến `25/12/2026`, `1.705` bài nằm chờ 48h mà 10 probes hiện hữu vẫn xanh. *(Độ chắc chắn: `cao` · Loại: `đo được`)*.
2. **Đứt giao hàng Excel 9 ngày và `0` số đo hành vi người đọc**: Cả 5 thư mục người dùng dừng ở `2026-12-16.xlsx` (tệp mới nhất lỗi zip `PUB-2`), `0` tệp `.md`, plugin chưa có log sử dụng hàng ngày. *(Độ chắc chắn: `cao` · Loại: `đo được`)*.
3. **Ba nhánh Git phân kỳ schema**: Máy chạy thật ở `dev/us038` (`obt/2`, có `US-060..062`), trong khi `main` ở `obt/3` thiếu cả 3 bản vá sống còn đó. *(Độ chắc chắn: `cao` · Loại: `đo được`)*.
4. **Dữ liệu cụm hiện hữu đang nhiễm bẩn**: Cụm rác 30 bài CafeF `S7abff5f7ddad`, cặp `Sd0b73eaff039` (`BID/CTG`), 6 bài CBTT ngắn kế thừa sai và `742` cụm Parquet lệch `story_n_sources`. *(Độ chắc chắn: `cao` · Loại: `đo được`)*.
5. **Quỹ thời gian của 1 người vận hành đang quá tải ở nợ nền**: Bộ vàng 30 bài lẻ (`CON-1`, `docs/OPEN-ITEMS.md:5, 62`) đã chờ gán nhãn **80 ngày** (`06/10 -> 25/12/2026`), và đề xuất gộp 12 kỹ năng plugin còn 6 (`PRP-20261022`) vẫn treo `draft` hơn 2 tháng. *(Độ chắc chắn: `cao` · Loại: `đo được`)*.
6. **Hạ tầng cho Bậc 3B–4–5B bằng 0**: `67,2%` bài trên kệ chưa có `ek`; nhóm `PER` bỏ qua tra danh mục `100%` (`intent_resolve.py:38-43`); hợp đồng `v3` chỉ đạt `kappa = 0,47` trên tập chính sách và `precision ~0,58` trên thực thể phi-cổ-phiếu (`ADR-0028:74, 103`); mục `I3` chưa có nguồn giá `OHLCV` (`OPEN-ITEMS.md:100`). *(Độ chắc chắn: `cao` · Loại: `đo được`)*.

---

## 2. Lộ Trình Các Bậc Trưởng Thành Đã Tinh Chỉnh (Chẻ Nhỏ Để Thu Lợi Sớm Và Cắt Rủi Ro)

```mermaid
flowchart LR
    subgraph CHOT1["CHOT 1: Goi 0-Token (Lam ngay 5-7 ngay, 0 ADR Cap 3)"]
        B0["Bac 0: Gop nhanh Git, Lan Nong <30p,<br/>khoi phuc Excel, hoi 4 user, 30 bai CON-1"]
        B1A["Bac 1A (0-token): Va P1-fixed, ID cum ben,<br/>gom neo chac + Visual Grouping P2"]
        B2A["Bac 2A (0-token): Sua arg_min,<br/>Core-Consensus Entity, So tit da bao"]
        B5A["Bac 5A (0-token): Day Telegram<br/>theo Watchlist khong bao lap"]
        B0 --> B1A --> B2A --> B5A
    end

    subgraph CHOT2["CHOT 2: Tang LLM Tinh Gon (Chi mo sau 14 ngay Chot 1 xanh + >=3/5 user can)"]
        B1B["Bac 1B: Hai Khoa P2 + event-adjudicator<br/>tai 5 cua so vet + parquet/event_log/"]
        B2B["Bac 2B (Tuy chon): event-synthesizer<br/>+ Cong kiem so hoc 0-token"]
        B3A["Bac 3A (Tuy chon hep): Noi mach U<br/>cho Watchlist Tier-1 tu 01/11/2026"]
        B1B --> B2B --> B3A
    end

    subgraph DUNG["BIEN DUNG CUNG (Khong dau tu o quy mo hien tai)"]
        B3B["Bac 3B: So cam ket lanh dao toan san<br/>(DUNG: 0% danh muc PER)"]
        B4["Bac 4: Tac dong dinh luong, Surprise, Analogs<br/>(DUNG: v3 kappa=0.47, thieu OHLCV, <2 thang day)"]
        B5B["Bac 5B: Trich lich GDKHQ tu bao & Web RAG<br/>(DUNG: rui ro sai ngay quyen & thua IDE)"]
    end

    B5A ==>|"Cong 14 ngay"| B1B
    B3A -. "Chan cung" .-> B3B
    B3A -. "Chan cung" .-> B4
    B2B -. "Chan cung" .-> B5B
```

### Bậc 0 — Tiền Đề Vệ Sinh Dữ Liệu, Hợp Nhất Nhánh, SLA Độ Trễ & Xác Thực Người Dùng
- **Giá trị cho người dùng**: Kéo độ trễ tin mới trong phiên từ `6,19h` xuống `< 30 phút`; khôi phục tệp Excel hằng sáng cho 5 người dùng; dứt lỗi kế thừa sai trên 6 bài CBTT ngân hàng (`MBB, TCB, CTG`); chốt rõ nhu cầu thật của 4 chuyên viên ngoài `AnPT`.
- **Dữ liệu & năng lực cần thêm**: Hợp nhất 3 nhánh Git (`main + dev/us038 + m3/v3-readiness`, giữ `contract: v2`); tái sử dụng worker profile `agy` theo `(agent_name, prefix_hash)`; tách Làn Nóng (`<= 6h`, lô 25 bài) + giao dịch giải cứu nguyên tử `cancel_and_salvage_parked_wave` (hoàn trả `attempts - 1` khi lỗi nhà cung cấp) + `probe_analysis_lag`; sửa `PUB-2` cho Excel; tháo cụm rác `S7abff5f7ddad` và chạy lại 6 bài CBTT; hoàn tất gán nhãn 30 bài `CON-1`, gộp 12 skill plugin còn 6 (`PRP-20261022`) và phỏng vấn 4 người dùng (1 giờ).
- **Chi phí**: `3–5 ngày` kỹ thuật + `~2,5 giờ` công người vận hành; **`+0` bước gọi LLM mới**.
- **Rủi ro**: Chạm phân vùng cũ nếu bật cột không tương thích ngược (khắc phục bằng cách giữ nguyên `parquet/articles/`).
- **Tiêu chí lên bậc**: 7 ngày liên tiếp ở mức `L1` đạt độ trễ Làn Nóng trung vị `<= 30 phút` (`p90 <= 90 phút`), Excel mở lành lặn `7/7` ngày, `0` CBTT kế thừa sai, chốt xong phỏng vấn người dùng và 30 bài `CON-1`.
- **Tiêu chí DỪNG**: Nếu sau khi bật Làn Nóng + dự phòng 3 runner mà hạ tầng miễn phí vẫn không kéo nổi `p75` độ trễ trong phiên xuống `< 4 giờ` và chủ dự án giữ ngân sách API `0 USD` $\implies$ **DỪNG toàn bộ các bậc dùng thêm LLM**, chỉ giữ thu thập và phân tích ưu tiên Watchlist.
- **Đánh giá**: **ĐÁNG LÀM NGAY (Bắt buộc 100%)**.

### Bậc 1 — Gom Bài Cùng Sự Kiện (Chia `1A` 0-Token ở Chốt 1 và `1B` Hai Khóa LLM ở Chốt 2)
- **Giá trị cho người dùng**: Khử lặp đọc khi 1 biến cố có 5–8 báo đăng; sửa đúng bộ đếm `n_independent_sources` cho Morning Brief (`spread`), `buzz`, `urgent_digest` và cỡ mẫu *Event Study*.
- **Dữ liệu & năng lực cần thêm**:
  - *Nửa `1A` (`0-token`, làm ngay trong Chốt 1)*: Vá 5 chốt `P1-fixed` cho bản chép `copy` (ẩn dòng `copy` khỏi bảng chính Excel, ghi `(+k báo đăng lại)`); cấp ID cụm bền tuần tự không đổi sau 3 ngày; dùng điểm tất định `P2` để gộp cứng khi có neo số hiệu văn bản/mã trái phiếu/ĐKDN chắc chắn, và **xếp các bài vùng biên `0,40 <= P2 < ngưỡng cao` nằm liền kề nhau (*Visual Grouping*)** trên Excel/Plugin mà không tự gộp mất dòng (`0,0%` rủi ro mất CBTT, không vi phạm `AGENTS.md §7.3`).
  - *Nửa `1B` (Hai Khóa LLM tinh gọn, xét mở ở Chốt 2 sau `ADR-0035`)*: CSDL gọn `events.db` (`events, event_id_seq, event_mentions, event_log, must_not_link`), vòng `event_tick` gọi `event-adjudicator` 4 đối số đóng tại **5 cửa sổ vét** (`07:45, 08:40, 12:45, 15:45, 17:45`), miễn trừ gộp ngữ nghĩa cho CBTT `^MÃ:`/giao dịch nội bộ/vỡ nợ trái phiếu thiếu mã lô, và xuất `parquet/event_log/` chỉ-ghi-thêm chuẩn PIT đã vá `tx_id`.
- **Chi phí**: `1A` tốn `2 ngày`, **`0 token`**; `1B` tốn `~2 tuần` (gồm 14 ngày *Shadow Mode*) và chỉ **`5–8` lượt gọi LLM lô/ngày** (`+3–5%` tổng token, `0 giây` trễ cho kệ Bài).
- **Rủi ro**: Gộp nhầm 2 thông báo pháp lý hoặc 2 bước diễn biến nối tiếp trên cụm lớn $\ge 4$ bài.
- **Tiêu chí lên bậc (từ `1A` lên `1B` và từ `1B` lên Bậc 2B/3A)**: Chỉ mở `1B` khi `>= 3/5` người dùng xác nhận `Visual Grouping` ở `1A` chưa đủ giải quyết ~25% cặp viết khác lời; chỉ xuất `1B` ra Production khi chấm trên runner thật (`agy/opencode`) với Bộ Vàng biên chủ động + cụm lớn người duyệt đạt `Pairwise Precision >= 0,97` (`0` lỗi nhãn `N`, `0` lỗi gộp CBTT), `Non-Singleton CEAF-e >= 0,80`, cụm bẩn $\ge 4$ bài `<= 5%` và vượt 100% test `PIT replay`.
- **Tiêu chí DỪNG**: Nếu người dùng đã hài lòng với `1A` $\implies$ **DỪNG ở `1A` (`0-token`)**; nếu `1B` trên `agy` đạt `Precision < 0,95` hoặc lọt dù chỉ 1 ca gộp mất CBTT pháp lý $\implies$ giữ `events.mode: off`, quay về `1A`.
- **Đánh giá**: **`1A` ĐÁNG LÀM NGAY 100%; `1B` ĐÁNG LÀM CÓ ĐIỀU KIỆN sau cổng 14 ngày**.

### Bậc 2 — Hồ Sơ Sự Kiện: Có Gì Mới, Nguồn Giống Và Khác (Chia `2A` 0-Token và `2B` LLM Tổng Hợp)
- **Giá trị cho người dùng**: Sửa ngay lỗi `arg_min` hiện tại của plugin (đang vứt bỏ toàn bộ dữ kiện mới của bài cập nhật); tiết kiệm 70–80% công mở nhiều tab báo để soi tít giật và số vênh.
- **Dữ liệu & năng lực cần thêm**:
  - *Nửa `2A` (`0-token`, làm ngay trong Chốt 1)*: Đổi `STORY_COLUMNS` sang ghim **bài giàu dữ kiện nhất cạnh bài mới nhất**, lọc thực thể qua `Core-Consensus Entity Guard`, đặt bảng **Tiêu đề + Sắc thái từng báo song song (`Headline Framing`)**, và gắn cờ *Điểm mù Tài chính* `S1/S2/S3`.
  - *Nửa `2B` (LLM `event-synthesizer`, tùy chọn ở Chốt 2)*: Chỉ chạy trên sự kiện có `n_independent_sources >= 2` và phát sinh bài `E/CORRECT` hoặc lệch tập số (`~5%–10%` sự kiện, tức `~3–10` sự kiện khớp Watchlist/người dùng/ngày); đi qua `num_norm.py` phân nhánh theo miền báo (`vietstock` vs `cafef`), cổng kiểm tập con số học `0-token` và cầu chì `SPLIT_REQUIRED`.
- **Chi phí**: `2A` tốn `2–3 ngày`, **`0 token`**; `2B` tốn `~2 tuần` kỹ thuật + **`10–20` lượt LLM lô/ngày** (`+8–12%` token) + công bảo trì bộ chuẩn hóa số tiếng Việt.
- **Rủi ro**: Ở `2B`, nguy cơ làm rơi mệnh đề điều kiện pháp lý (*"nếu được ĐHĐCĐ thông qua"*) dù vẫn khớp con số (`Modality Stripping`), và báo cáo phát hành chính thức của CTCK vẫn không được phép trích dẫn văn tổng hợp AI làm nguồn pháp lý.
- **Tiêu chí lên bậc**: `2A` lên kệ ngay ở Chốt 1; `2B` chỉ bật khi Câu hỏi phỏng vấn số 6 xác nhận chuyên viên thực sự cần đọc văn xuôi tổng hợp (thay vì bảng so tít + `key_points` của `2A`) và kiểm toán mù 100 hồ sơ đa nguồn đạt `0,0%` số bịa, tỷ lệ vượt cổng số học lượt đầu `>= 85%`.
- **Tiêu chí DỪNG**: Nếu tỷ lệ trượt cổng số học phải hạ cấp về `2A` vượt `35%`, hoặc có dù 1 số bịa lọt lên kệ, hoặc 5 người dùng thấy `2A` đã đủ $\implies$ **TẮT `2B`, giữ vĩnh viễn `2A` (`0-token, 0% ảo giác`)**.
- **Đánh giá**: **`2A` ĐÁNG LÀM NGAY 100%; `2B` TÙY CHỌN HẸP (chỉ mở khi có bằng chứng cầu thực tế vượt `2A`)**.

### Bậc 5A (Kéo Lên Sớm Ở Chốt 1) — Cảnh Báo Đẩy Đổi Trạng Thái Theo Watchlist (`0-Token`)
- **Giá trị cho người dùng**: Báo tức thì cho từng chuyên viên trong phiên khi có tin khẩn (`urg` hoặc `today` nguồn `S1`) hoặc đính chính chạm đúng mã phụ trách, chấm dứt việc báo lặp 6 lần khi 6 báo đăng lại.
- **Dữ liệu & năng lực cần thêm**: Bộ định tuyến tất định `event_alert_router.py` lọc theo 5 tệp `config/entities/users/*.yaml`, sổ chống báo lặp `alert_sent_ledger` (luôn mở khóa báo lại nếu có văn bản đính chính hoặc nguồn `S1` mới), phát qua bot Telegram chỉ-đọc tách biệt khỏi bot điều khiển `ops_daemon`.
- **Chi phí & Rủi ro**: `2–3 ngày` kỹ thuật, **`0 token LLM`**; giới hạn tối đa 5 cảnh báo/người/phiên để tránh mỏi mệt thông báo.
- **Tiêu chí lên bậc & DỪNG**: Bật ngay khi Làn Nóng Bậc 0 đạt trung vị `<= 30 phút`; nếu `> 20%` người nhận tắt thông báo hoặc độ trễ bài `> 2 giờ` thì gom về 2 khung cố định (`08:30` và `13:00`).
- **Đánh giá**: **ĐÁNG LÀM SỚM (Tận dụng 95% hạ tầng sẵn có với chi phí `0 token`)**.

### Bậc 3 — Mạch Diễn Biến Dài Hạn (`3A`) Và Sổ Cam Kết Ban Lãnh Đạo (`3B`)
- **Giá trị cho người dùng**: Nối vòng đời đợt tăng vốn/dự án qua nhiều tuần, nối tin đồn với văn bản bác bỏ và tính chênh lệch số học liên kỳ (như `DIG` giải ngân thêm `145,66 tỷ`).
- **Dữ liệu & Chi phí**:
  - *Mô-đun `3A` (Đồ thị Mạch `U` giới hạn cho thực thể Watchlist / Tier-1 từ mốc `01/11/2026`)*: Thêm bảng `event_links` + `6–10` lượt LLM lô/ngày (~2 tuần kỹ thuật). Có thể bắt đầu bằng 3 cạnh bán tất định rẻ nhất (`SAME_SESSION_FACET`, đính chính tin đồn trong 14 ngày, và trùng Số Nghị quyết / Mã trái phiếu / Tên dự án riêng).
  - *Mô-đun `3B` (Sổ cam kết ban lãnh đạo tự động toàn sàn)*: Đòi hỏi xây mới từ điển lãnh đạo `PER` cho hàng trăm công ty (hiện `0%`), chuẩn hóa kế toán công ty mẹ vs hợp nhất và `15–30` lượt lô/ngày + công biên tập người thật hàng tuần.
- **Rủi ro**: Nối nhầm thành *"mạch tạp nham"* trên mã lớn ra tin hằng tuần (`VIC, HPG, VCB`), hoặc chấm oan *"lãnh đạo thất hứa"* do lệch phạm vi kế toán mẹ/hợp nhất.
- **Tiêu chí lên bậc & DỪNG**: Chỉ mở `3A` sau khi `1B` chạy ổn định `>= 30 ngày` và đạt `Link Precision >= 0,90` trên 50 mạch kiểm định (nếu `< 0,85` thì khóa về 3 cạnh tất định). Với `3B`: **DỪNG CỨNG**, giữ ở mức kỹ năng bán tự động `news-catalyst-tracker` khi chuyên viên viết báo cáo mã nào thì gọi riêng cho mã đó.
- **Đánh giá**: **`3A` ĐÁNG LÀM CÓ ĐIỀU KIỆN HẸP; `3B` CHỈ HẤP DẪN TRÊN GIẤY — DỪNG**.

### Bậc 4 — Gắn Tác Động Định Lượng (`v3` Phi-Ticker, Giá `OHLCV`, *Surprise*, *Historical Analogs*)
- **Giá trị kỳ vọng & Năng lực thiếu hụt**: Muốn chấm chiều tác động riêng từng thực thể, đo mức bất ngờ (*Surprise*) và tìm tiền lệ giá lịch sử (*Analogs*). Thực tế đang thiếu cả 4 chân kiềng: chưa có nguồn giá `OHLCV` hợp pháp (`OPEN-ITEMS.md:100`), thị trường Việt Nam không có cơ sở dữ liệu dự báo đồng thuận chuẩn (*Consensus*) cho `> 90%` mã niêm yết, kho dữ liệu dày mới có `< 2 tháng` từ `01/11/2026`, và hợp đồng `v3` đã trượt cổng thực nghiệm trên tập chính sách (`kappa = 0,47 < 0,60`, độ chính xác phi-cổ-phiếu `~0,58`, tốn `2,1–13,2 giờ` chạy máy/ngày trong `ADR-0028:74-79, 103`).
- **Rủi ro**: Sinh tín hiệu định lượng ngụy tạo trên cỡ mẫu nhỏ và ngược dấu do hiện tượng *"giá chạy trước tin, tin ra là bán"* dưới chu kỳ thanh toán `T+2.5`.
- **Tiêu chí mở lại & DỪNG**: **DỪNG CỨNG** toàn bộ *Surprise* và *Analogs* định lượng; chỉ xét lại phần nối giá và `v3` giới hạn riêng cho `TICKER` (`precision 0,95–1,00`) khi đóng xong mục `I3` (`OHLCV` hợp pháp), hết nghẽn `429` và tích lũy đủ `>= 24 tháng` dữ liệu sự kiện dày (`>= 25` sự kiện tiền lệ/nhóm).
- **Đánh giá**: **CHỈ HẤP DẪN TRÊN GIẤY Ở THỜI ĐIỂM HIỆN TẠI — DỪNG**.

### Bậc 5B — Lịch Sự Kiện Tương Lai Tự Trích Từ Báo & Trợ Lý Hỏi Đáp Web RAG Riêng
- **Lý do DỪNG CỨNG**: (1) Báo chí viết ngày chốt quyền rất bất nhất; tự trích lịch từ mặt báo dễ nhầm *Ngày đăng ký cuối cùng* với *Ngày giao dịch không hưởng quyền* gây mất quyền cổ tức thật (chỉ được làm lịch nếu cào trực tiếp nguồn cấu trúc chính thức từ `VSD/HOSE/HNX` đạt độ chính xác `100%`); (2) Chuyên viên dùng plugin `fpts-market-intel` đã làm việc ngay trong môi trường AI IDE gọi trực tiếp DuckDB CLI — xây thêm máy chủ Web Chatbot RAG riêng tốn `50–180` lượt gọi API trực tuyến không đóng lô/ngày, vướng tường lửa nội bộ (`OPEN-ITEMS.md:143`) và lặp lại đúng giao diện hội thoại sẵn có.
- **Đánh giá**: **RỦI RO NGHIỆP VỤ CAO & THỪA KIẾN TRÚC — DỪNG**.

---

## 3. So Sánh Ba Kịch Bản Kiến Trúc Cốt Lõi Trên 10 Tiêu Chí

- **Kịch bản `(i)` — Bài là chính, Sự kiện chỉ là lớp trình bày / gom 0-token lúc đọc (`Article-Primary` — Kiến trúc của Chốt 1)**: Giữ `article_id` làm đơn vị lưu trữ duy nhất; áp dụng `P1-fixed`, ID cụm bền, `P2` gộp neo chắc + xếp nhóm liền kề (*Visual Grouping*) và lắp ráp hiển thị `Bậc 2A`.
- **Kịch bản `(ii)` — Sự kiện là đơn vị tiêu thụ chính, Bài là bằng chứng bất biến bên dưới (`Event-Primary` tinh gọn — Kiến trúc của Chốt 2 nếu vượt cổng cầu)**: Giữ bất biến 100% kệ Bài; bổ sung sổ cái gọn `events.db` + `parquet/event_log/` chỉ-ghi-thêm với Hai Khóa `P2 + event-adjudicator` tại 5 cửa sổ vét.
- **Kịch bản `(iii)` — Dữ kiện là đơn vị nhỏ nhất, Sự kiện dựng từ dữ kiện (`Claim-Primary` toàn kho)**: Bóc mọi bài báo thành 15–30 mệnh đề nguyên tố `<chủ thể, vị từ, giá trị, kỳ>` vào đồ thị mệnh đề rồi mới gom thành Sự kiện.

| # | Tiêu chí đối chiếu | Kịch bản `(i)` Nâng cấp `0-Token` *(Chốt 1)* | Kịch bản `(ii)` Tinh gọn *(Chốt 2 có điều kiện)* | Kịch bản `(iii)` *Claim-Primary* Toàn kho |
| :-: | :--- | :--- | :--- | :--- |
| **1** | **Đáp ứng 6 vế mục tiêu người dùng** | **Khá (~4,5/6 vế)**: Ẩn sạch bản chép `copy`, gom/xếp liền kề `~60–70%` cặp viết lại, có bảng so tít & sửa `arg_min`; yếu ở `~25–30%` cặp viết khác hẳn từ vựng và mạch `U` xa. | **Cao (5,5–6/6 vế)**: Phán quyết chính xác vùng biên giữa `SAME_E` và `CHAIN_U`, đếm chuẩn nguồn độc lập và nối mạch Watchlist sạch. | **Lý thuyết cao, thực tế dễ gãy**: Tốt cho bảng chỉ tiêu cố định (như tệp NSO), nhưng văn xuôi ghép ngược từ bộ ba rời rạc khô cứng và dễ vỡ đồng tham chiếu tiếng Việt. |
| **2** | **Độ trung thực pháp lý & chống bịa số** | **Tuyệt đối (`100%` — `0%` ảo giác liên bài)**: Chỉ hiển thị tóm tắt và `citations` cấp bài đã qua DoD kèm tiêu đề nguyên văn từng báo. | **Rất cao**: Giữ nguyên chân trang cấp bài; cấm LLM tổng hợp trên `~90%` tin 1 nguồn; nếu bật `2B` có cổng kiểm số học `0-token` hạ cấp về `(i)`. | **Rủi ro lệch nghĩa pháp lý cao**: Dễ làm rụng mệnh đề điều kiện (*"dự kiến"*, *"nếu được duyệt"*) khi bóc thành mệnh đề ngắn. |
| **3** | **Tính đúng Point-in-Time (PIT)** | **Đúng tự nhiên ở cấp Bài** khi ngừng ghi đè `story_n_sources` xuyên ngày; biến cụm tính trong cửa sổ nhân quả $\le \text{cutoff}$. | **Đúng cả 2 đồng hồ (`Bitemporal PIT`)** qua `parquet/event_log/` chỉ-ghi-thêm có khóa bảo toàn phân hoạch `tx_id`. | **Rất phức tạp**: Phải dựng lại đồ thị đồng tham chiếu hàng triệu mệnh đề tại từng phút cắt $\tau$. |
| **4** | **Chi phí token & độ trễ** *(1.000–1.400 bài/ngày)* | **Thấp nhất (`+0 token`, `+0 giây`)**: Dồn 100% hạn mức LLM để kéo Làn Nóng xuống `< 30 phút`. | **Rất gọn (`+5–8` lượt lô/ngày ở `1B`, `+3–5%` token)**: Chạy ở 5 cửa sổ vét bất đồng bộ, `0 giây` trễ trên kệ Bài. | **Đắt gấp `3–5 lần` (`120–250` lượt lô/ngày)**: Phình JSON đầu ra, gây cắt cụt lô và đánh sập hạn mức `agy`. |
| **5** | **Tương thích `80.355` bài & các ADR** | **Tương thích `100%`, `0` ADR Cấp 3 mới**: Chạy lại toàn kho bằng Python `0-token` trong vài phút. | **Không phá hủy kệ Bài**: Cần duyệt `1` ADR Cấp 3 (`ADR-0035`) và ~120–175 lô LLM backfill phần dữ liệu dày từ `01/11/2026`. | **Đập đi xây lại**: Xung đột `ADR-0010/0017`; phải chạy lại LLM trên toàn bộ `80.355` bài. |
| **6** | **Độ phức tạp vận hành (1 máy trạm, 1 người)** | **Rất nhẹ**: Không thêm tệp SQLite mới, không thêm hợp đồng prompt mới. | **Vừa sức khi thu gọn**: 1 tệp `events.db` (5 bảng gọn), 1 hợp đồng `event-adjudication-v1` và 2 probes. | **Quá tải**: Hàng triệu dòng mệnh đề, từ điển vị từ tiếng Việt và gỡ lỗi đồ thị hai tầng. |
| **7** | **Rủi ro thất bại chính** | Còn sót ~25–30% bài viết lại khác khung từ vựng nằm tách rời nhau. | Trôi tiêu chuẩn phán quyết giữa `agy` và `opencode` khi chuyển mạch dự phòng nếu chưa đo kỹ Bộ Vàng. | Nổ không gian vị từ (*Ontology Explosion*) làm độ chính xác gom sự kiện thấp hơn gom trực tiếp từ bài. |
| **8** | **Thời gian ra giá trị đầu tiên** | **`5–7 ngày`**. | **`2–3 tuần` sau Chốt 1** (gồm 14 ngày *Shadow Mode*). | **`2–4 tháng`**. |
| **9** | **Khả năng quay lui (*Rollback*)** | **`< 1 phút`** (đổi cấu hình hiển thị, DB gốc không đổi). | **`< 10 giây`** (đặt `events.mode: off` trong `ops.yaml`, kệ Bài nguyên vẹn 100%). | **Rất tốn kém** nếu đã thay hợp đồng đầu ra của Article Lane. |
| **10** | **Trần trưởng thành hỗ trợ được** | Đạt trọn `Bậc 0 + 1A + 2A + 5A` (`~75–85%` giá trị thực dụng). | Đạt tới `Bậc 1B + 2B + 3A + 5A` (và mở lên Bậc 4 khi thị trường đủ dữ liệu). | Chỉ hợp cho trích bảng biểu chuẩn hóa (như tệp đính kèm báo cáo NSO). |

### Bốn điều kiện thực tế khiến Kịch bản `(i)` (Dừng ở Chốt 1) thắng tuyệt đối Kịch bản `(ii)`
Chủ dự án nên **chủ động dừng ở Kịch bản `(i)` (Chốt 1 `0-token`)** mà không lên Chốt 2 nếu sau 14 ngày xảy ra **bất kỳ 1 trong 4 điều kiện**:
1. Phỏng vấn 4 chuyên viên ngoài `AnPT` cho thấy họ chủ yếu lọc mã cổ phiếu để lấy link chứng từ gốc khi viết báo cáo và đã hài lòng với bảng tin sạch bản chép + xếp nhóm liền kề của Chốt 1.
2. Chuỗi runner miễn phí (`agy -> opencode -> openrouter`) chỉ vừa đủ hạn mức để giữ Làn Nóng cấp Bài ở mức `< 30–45 phút` và chủ dự án không cấp thêm ngân sách API trả phí.
3. Khi chấm thật trên `agy / opencode` với Bộ Vàng người duyệt, quy tắc Hai Khóa không vượt nổi `Pairwise Precision >= 0,97` hoặc không hơn đáng kể so với `P2` tất định.
4. Chủ dự án yêu cầu hệ thống chạy tự động đóng hộp với quỹ thời gian bảo trì của người vận hành **dưới 1 giờ mỗi tháng**.
