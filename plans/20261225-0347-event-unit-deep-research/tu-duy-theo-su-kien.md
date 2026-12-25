# Tư Duy Thiết Kế Quản Trị Tin Theo Sự Kiện (`news-scape`)

## Kết luận (5 dòng)
1. Chuyển từ quản trị theo Bài sang quản trị theo **Sự kiện nguyên tử (`Atomic Event`, mã bền `EV-YYYYMMDD-NNNNNN`)** đặt một lớp chỉ mục và đối chiếu lên trên Article Lane mà **không xóa hay sửa bất kỳ bài gốc nào** (`ADR-0013`), đồng thời tách rạch ròi **`Sự kiện` (gộp `C/R/E`)** khỏi **`Mạch diễn biến` (nối có hướng `U`)** và liên kết Nhiều–Nhiều (`N:M`) qua `event_mentions` để bài điểm tin đa mã không nối bắc cầu nhiều công ty làm một.
2. Quy tắc gộp **Hai Khóa đã hiệu chỉnh sau phản biện** chỉ gộp khi bài là bản chép nguyên văn vượt đủ 5 chốt an toàn (`P1-fixed`, miễn trừ chứng từ pháp lý ngắn lệch số/động từ), hoặc khi **cả** bộ đề xuất tất định đa vùng (`P2`) **và** trọng tài LLM 4 trường đối số đóng có bộ kiểm Python cưỡng chế (`P3`) cùng đồng thuận; trên mẫu 231 cặp tuần `14–20/12/2026`, nguyên mẫu hai khóa đạt `Precision = 0,986` (`72/73`), `Recall mẫu = 0,735` (`Recall hiệu chỉnh trọng số phân tầng = 0,624`, chưa kiểm trên runner `agy`).
3. Tính đúng theo thời điểm (**Lưỡng thời gian — *Bitemporal Point-in-Time***) được khóa bằng sổ nhật ký chỉ-ghi-thêm `event_log` lưu đồng bộ mã giao dịch `tx_id`, hai trục thời gian (`valid_info_from` và `decided_at`), tái phát lịch sử trung gian ở chế độ `0-token` khi bài tồn đọng đến ngược thứ tự, giữ bất biến `parquet/articles/` (0 lần ghi đè 948 phân vùng cũ trên OneDrive) và truy vấn bằng `ORDER BY TRY_CAST(valid_info_from AS TIMESTAMPTZ) DESC, log_seq DESC`.
4. Ranh giới tự động hóa giữ bước `article_run.py --finish` thuần tất định `0-token`: khoảng `80%` bài không có ứng viên `P2` nhận mã sự kiện tức thì ở `0 ms`, còn `~20%` bài có ứng viên vẫn lên kệ Bài ngay lập tức và được vòng lặp bất đồng bộ `event_tick` gom chấm theo lô tại 5 cửa sổ vét trước khung xuất bản để không gây nghẽn hạn mức `429` trên máy trạm đơn lẻ.
5. Phân tích 6 công việc thực tế của 5 người dùng nội bộ cùng hai sự kiện thật (`DIG` giải ngân vốn và `Vietravel Airlines` đổi tên thành `Hàng không Phượng Hoàng Việt`) chứng minh đơn vị Sự kiện khử lặp đọc và lộ diện điểm mới/giật tít, nhưng đơn vị Bài **bắt buộc giữ song song** cho độ trễ bài đầu tiên, văn bản công bố thông tin pháp lý, pháp y thời gian trong phiên và trích dẫn chân trang báo cáo công ty chứng khoán.

---

## 1. Nhu Cầu Người Dùng Thực Tế Và So Sánh Hai Mô Hình Tư Duy

### 1.1. Bức tranh 5 người dùng thực và 6 công việc phân tích: Khi nào Sự kiện thắng, khi nào Bài vẫn tốt hơn?
*Giải thích thuật ngữ lần đầu*: **Watchlist (Danh mục theo dõi)** là tập mã cổ phiếu, quỹ hoán đổi danh mục (*ETF*), ngành chuẩn *GICS* và chủ đề vĩ mô mà từng chuyên viên đăng ký trong `users/subscriptions/manifest.yaml:7-14`; **CBTT (Công bố thông tin)** là văn bản pháp lý doanh nghiệp nộp lên Sở Giao dịch Chứng khoán (`HOSE/HNX`) hoặc Ủy ban Chứng khoán Nhà nước (`UBCKNN`); **ATO / ATC** là phiên khớp lệnh định kỳ mở cửa (`09:00–09:15`) và đóng cửa (`14:30–14:45`).

Kiểm đếm trực tiếp `project/config/entities/users/*.yaml` ngày `25/12/2026` xác nhận hệ thống phục vụ đúng **5 người dùng thực**: `AnPT` (người vận hành, 27 mã lớn đa ngành & 14 ngành), `VyPTT` (chuyên viên Ngân hàng – Tài chính, 28 mã gồm 27 ngân hàng + `F88`), `ThanhTD` (chuyên viên Thép – Vật liệu xây dựng, 8 mã), `UyenNNT` (chuyên viên Xây dựng – Hạ tầng – Bất động sản, 6 mã), và `PhoHG` (bao phủ rộng 28 quỹ ETF & 75 mã ngành GICS).

| Công việc thực tế của người dùng | Đơn vị Bài hiện phục vụ tới đâu | Đơn vị Sự kiện thêm được giá trị gì | Khi nào Đơn vị Bài VẪN TỐT HƠN (bắt buộc giữ song song) |
| :--- | :--- | :--- | :--- |
| **1. Đọc bản tin sáng & quét trước giờ ATO** (`Watchlist News`, `news-daily-brief`) | Mỗi bài đã có `Summary, Key Points, Implication` đạt DoD, không phải mở báo đọc 1.500 chữ. Nhưng Excel không gộp cụm (1 tin 7 báo thành 7 dòng làm ngập danh mục rộng của `VyPTT`, `PhoHG`), còn bảng `spread` của plugin rớt `60,2%` cặp viết khác lời. | Gom các bài chép/viết lại/bổ sung (`C/R/E`) về **1 mục đọc duy nhất**; đếm đúng số tòa soạn độc lập; gắn nhãn *"sáng nay có gì mới so với hôm qua"*. | **Độ trễ bài đầu tiên (`0 giây`)** trước mốc đẩy `08:45`; bảo vệ **tin khẩn đơn nguồn (`n_sources = 1`)** không bị chìm dưới tin hội nghị đông báo đăng; chống mù tin nếu bộ gộp lỡ nhét diễn biến mới sáng nay vào sự kiện hôm qua. |
| **2. Theo dõi mã cổ phiếu phụ trách** (KQKD, tăng vốn, giao dịch nội bộ) | Minh bạch nguồn nhận diện nhờ 3 cột `Intent — LLM / Code / Source`, lọc phẳng `AutoFilter` nhanh trên Excel. Đang dính lỗi kế thừa sai trên 6 bài CBTT ngắn (`MBB: 3, TCB: 2, CTG: 1`) và ~25% bài nhắc $\ge 5$ mã bị quy sai sắc thái chung. | Gom gọn 5–6 bài báo viết về cùng một đợt chào bán riêng lẻ (như `NCB` tăng vốn `33.000 tỷ`); tách rõ *"cùng mã khác việc (`T`)"* và nối vòng đời *"nghị quyết -> duyệt -> gia hạn (`U`)"*. | **Văn bản CBTT pháp lý (`MÃ: ...`)** và **báo cáo định giá riêng của từng CTCK**: mỗi thông báo pháp lý là một chứng từ độc lập có tổn thất bất đối xứng (`gộp nhầm 2 CBTT = mất 1 hành động doanh nghiệp`); bảng phẳng 15 cột vẫn tốt hơn khi copy vào sổ Excel cá nhân. |
| **3. Giải thích biến động giá cổ phiếu** (`news-price-explainer` / `window`) | Dấu thời gian cấp phút (`published_at, first_seen_at`) giúp biết tin ra trước hay sau phiên ATC `14:45`. Nhưng chất xúc tác 4 báo viết khác tít bị xé thành 4 dòng `1 nguồn` làm tụt hạng giải thích. | Xếp đúng chất xúc tác chủ đạo lên đầu bảng nhờ đếm chuẩn nguồn độc lập; kéo được *"mồi lửa"* từ tuần trước qua cạnh nối mạch `U`. | **Pháp y vi cấu trúc thời gian trong phiên**: cần nhìn từng bài rời (`09:35` tin đồn trang lẻ -> `11:10` báo hỏi doanh nghiệp -> `15:05` CBTT chính thức) để biết giá chạy trước tin hay tin kéo giá, và nhận diện mật độ chiến dịch bơm bài PR. |
| **4. Theo dõi chính sách vĩ mô, tỷ giá, lãi suất** (`news-macro-timeline`, `themes`) | Đo nhiệt độ truyền thông theo tuần/tháng từ mốc dữ liệu dày `01/11/2026` (`regimes.json:4-5`). Nhưng trần `max_stories = 80` bị các bài viết lại cùng 1 quyết định ăn hết suất. | Nén hàng chục bài tường thuật cùng một quyết định điều hành hay hiệp định thương mại thành **1 mốc chính sách có ID bền**, đo được độ trễ phản ứng giữa các mốc nối tiếp. | **Bài bình luận chuyên sâu của chuyên gia (*Op-Ed*, cặp `25-3`)** chứa lập luận cơ chế truyền dẫn cần giữ riêng để tham khảo viết báo cáo; **bản tin giá hàng hóa định kỳ hằng ngày** (vàng, thép, tỷ giá) là chuỗi quan sát thời gian, không gộp làm biến cố. |
| **5. Viết báo cáo phân tích phát hành chính thức** (kiểm chứng trích dẫn) | Trích dẫn cắt cơ học từ chỉ số đoạn `c[]` khớp nguyên văn 100% kèm băm `raw_sha256` về HTML gốc — chuẩn kiểm toán nguồn rất vững. Nhưng chuyên viên phải tự mở 5 bài để dò số làm tròn/vênh nhau. | Tự gom mảnh dữ kiện bổ sung (`E`) và đặt cạnh nhau chỗ hai báo vênh con số hay mã hiệu (như `18.313 tỷ` vs `18.300 tỷ` ở Thủ Thiêm, `DIC12301` vs `DIG12301` ở DIG). | **Tuân thủ pháp lý báo cáo CTCK**: chú thích chân trang báo cáo phát hành ra công chúng cấm dẫn đoạn văn do AI viết gộp từ nhiều báo; bắt buộc dẫn đích danh **1 bài báo/văn bản cụ thể** kèm `url` và `citations` nguyên văn cấp Bài (`04-adr-nhap.md:35-37`). |
| **6. Truy vấn định lượng & Kiểm định sự kiện (*Event Study*)** (`ADR-0033`) | Chuẩn PIT cấp bài bất biến tuyệt đối, giữ trọn biến đo cường độ phủ sóng (`n_articles, stale_ratio, cascade_minutes`). Nhưng `story_id` sót 60,2% cặp làm nhân bội giả tạo cỡ mẫu $N$ (*pseudo-replication*). | Mỗi biến cố kinh tế chỉ tính 1 quan sát tại `first_available_at` của bài mở màn, chuẩn hóa trọng số `ln(1 + n_independent_sources)`. | Nếu thiếu sổ nhật ký lưỡng thời gian `event_log`, thực thể Sự kiện khả biến sẽ gây rò rỉ quyết định gộp/tách buổi chiều ngược về truy vấn `--cutoff` buổi sáng; các biến đo mật độ truyền thông vẫn chỉ tồn tại ở cấp Bài. |

*(Độ chắc chắn toàn bảng: `cao` · Loại: `đo được` trên mã nguồn/bộ mẫu 231 cặp kết hợp `suy luận` nghiệp vụ phân tích chứng khoán).*

### 1.2. So sánh hai mô hình tư duy trên 8 chiều kiến trúc cốt lõi

| Chiều kiến trúc | Tư duy Theo Bài (*Article-Centric* — Hiện tại @ `5c1ff9f`) | Tư duy Theo Sự Kiện (*Event-Centric* — Lớp phủ đề xuất) | Phần bắt buộc giữ song song ở Tầng Bài |
| :--- | :--- | :--- | :--- |
| **1. Đơn vị dữ liệu** | **1 Bài viết = 1 URL cào được**. Bảy báo viết về cùng một giấy đăng ký doanh nghiệp sinh 7 dòng Excel và 7 dòng Parquet. | **1 Sự kiện nguyên tử = 1 biến cố thực tế** xác định bởi `<Chủ thể chính, Hành động & Giai đoạn, Con số/Kỳ cốt lõi, Mốc xảy ra>`, quy tụ $1..K$ bài và nối vào Mạch `U`. | Giữ nguyên `articles`, Bronze HTML và `parquet/articles/` làm kho chứng cứ vật lý bất biến (`store.py:86-104`). |
| **2. Danh tính (`ID`)** | `article_id = url_title_hash` cố định; nhưng `story_id = "S" + sha1(canonical.id)[:12]` bị đổi khi bài gốc trượt khỏi 3 ngày (`742` cụm Parquet lệch số nguồn). | `event_id` dạng **`EV-YYYYMMDD-NNNNNN`** cấp tuần tự độc lập một lần lúc mở, không băm từ bài thành viên; hỗ trợ chuyển hướng `redirect_to_event_id` và phả hệ tách `parent_event_id`. | `article_id` và `raw_sha256` giữ nguyên làm khóa ngoại chứng cứ không bao giờ thay đổi. |
| **3. Thời gian** | Ba mốc tĩnh của một văn bản: `published_at`, `first_seen_at`, `analyzed_at`, suy ra `available_at`. | **Khoảng sống Lưỡng thời gian (*Bitemporal*)**: Trục thông tin khả dụng (`valid_info_from`) tách rời trục phán quyết hệ thống (`decided_at`), kèm giờ báo đăng gốc (`first_published_at`). | Giữ dấu thời gian từng bài tới từng giây để phân tích trình tự tin đồn – xác nhận trong phiên. |
| **4. Trạng thái** | Ống dẫn một chiều hầu như tĩnh sau DoD: `discovered -> captured -> silver -> analyzed -> published`. | Máy trạng thái **7 chuyển đổi**: `Mở (OPEN)`, `Bổ sung (ENRICH)`, `Đính chính (CORRECT)`, `Tách (SPLIT)`, `Gộp (MERGE)`, `Đóng (CLOSE)`, `Mở lại (REOPEN)`. | Bài viết phải đạt `dod_pass = 1` ở tầng Bài trước khi được đóng góp tóm tắt vào Sự kiện. |
| **5. Tính đúng (*Grounding*)** | Đúng chuỗi con nội tại 1 bài từ chỉ số đoạn `c[]`, nhưng mù mâu thuẫn số liệu liên bài và dễ bị 1 tít giật gân dẫn dắt. | **Quy kết liên nguồn `[article_id, đoạn c]`**: tách đồng thuận, dữ kiện mới và chỗ vênh số liệu, khóa sau cổng kiểm tập con số học Python `0-token`. | Báo cáo xuất bản ra công chúng vẫn trích dẫn trực tiếp `url` và `citations` nguyên văn cấp Bài. |
| **6. Cập nhật** | Thêm bài rời; `STORY_COLUMNS` (`lakehouse_client.py:310-323`) dùng `arg_min(..., published_at)` nên vứt bỏ mọi dữ kiện mới của bài đến sau. | **Ghi phiên bản nối tiếp chỉ-ghi-thêm (`revision_no + 1`)** vào `event_log` và `parquet/event_log/`; không bao giờ ghi đè tệp Parquet ngày cũ trên OneDrive. | Bảng `article_versions` phát hiện tòa soạn sửa HTML bài đã đăng (`simhash64` đổi) để kích hoạt `CORRECT`. |
| **7. Cách đo chất lượng** | Tỷ lệ bài qua DoD 6 tiêu chí (`dod_pass_rate`), độ phủ đợt `>= 90%`, thiếu cào sitemap `<= 2%`. | **Bộ đo Tam Giác 3 Tầng** trên Bộ Vàng đủ công suất thống kê do người duyệt: `Pairwise P/R`, `Non-Singleton B³ & CEAF-e`, `Độ tinh khiết cụm >= 4 bài` + `0%` số bịa. | Giữ nguyên 100% cổng DoD cấp bài và `probe_coverage` làm chốt chặn đầu vào. |
| **8. Cách trình bày** | Bảng phẳng lặp dòng trên Excel, hoặc cụm `story_id` bỏ sót 60,2% cặp viết khác lời. | **Hồ sơ Sự kiện 6 vế**: *Chuyện gì · Nguồn độc lập · Có gì mới · Giống/Khác & So tít · Mạch trước đó · Thực thể & Hàm ý*, bấm mở xuống từng bài gốc. | Giữ sheet bài phẳng trên Excel (`xlsx_delivery.py:17-38`) để chuyên viên tiếp tục lọc `AutoFilter` theo thói quen. |

### 1.3. Đối chiếu các bất biến hiện hữu cản trở hướng Sự kiện và đề xuất sửa đổi tường minh
Bốn bất biến trong kho hiện hành cần được mở rộng chính thức qua một **ADR Cấp 3 (`lane: high-risk`, dừng chờ Chủ dự án phê duyệt theo `AGENTS.md §0`)** nếu bước sang giai đoạn dùng LLM cho Sự kiện:
1. **`ADR-0010.D1` ("Article Lane là bước mô hình duy nhất")**: Bài đầu tiên được phân tích trước khi các bài cùng sự kiện của báo khác xuất hiện nên một lượt cấp bài cô lập không thể chấm đồng tham chiếu liên bài. *Đề xuất*: Giữ nguyên Article Lane là đường duy nhất ở tầng Bài, cho phép vòng `event_tick` bất đồng bộ chạy phía trên đầu ra DoD ở các mốc vét cố định.
2. **`ADR-0017.D1–D4` & `ADR-0032` (`article-compact-v2.schema.json:12, 59-62` đặt `additionalProperties: false` và 6 mã `ek`)**: Không nhét trường liên kết cụm vào hợp đồng cấp bài để bảo vệ bộ đệm tiền tố; đăng ký hợp đồng JSON đóng riêng cho trọng tài sự kiện (`event-adjudication-v1.schema.json`) chạy qua bộ kiểm chung. Nhãn `ek` chỉ dùng làm điểm cộng mềm ở `P2` vì dữ liệu thật (`SEED "13"` DIG) chứng minh hai bài cùng sự kiện vẫn có thể mang hai mã `ek` khác nhau (`EARNINGS_FINANCE` vs `CORP_ACTION_MA`).
3. **`ADR-0016.D2–D3, D7` (`story_clusters` kiêm nhiệm khử bản chép và đếm câu chuyện)**: Vá ngay lỗi thiếu chốt ở `story_cluster.py:300-309` (không cần chờ ADR mới vì chính `ADR-0016.D3` đã yêu cầu kiểm số liệu và mã CP), thu hẹp bảng này về vai trò nhóm bản chép `copy_group_id`.
4. **`ADR-0033.D2–D3` (ghi đè `story_n_sources` trên phân vùng Parquet ngày cũ)**: Chấm dứt việc thêm cột cụm khả biến lên `parquet/articles/` (tránh ghi lại 948 phân vùng OneDrive và tránh lỗi khóa tệp DuckDB `WinError 5` ghi nhận tại `ADR-0030:21`); tách lịch sử gộp/tách sang phân vùng chỉ-ghi-thêm `parquet/event_log/` và nối trong view DuckDB.

---

## 2. Mô Hình Khái Niệm 6 Thực Thể Và Quan Hệ

*Giải thích thuật ngữ lần đầu*: **Đồ thị có hướng không chu trình (*DAG — Directed Acyclic Graph*)** là mạng các nút nối với nhau bằng mũi tên một chiều theo thời gian, không bao giờ quay vòng lặp lại nút cũ.

1. **`Bài` (`Article`)**: Một tài liệu báo chí hoặc văn bản CBTT gắn với `article_id = url_title_hash`, có HTML Bronze bất biến (`raw_sha256`) và mảng đoạn Silver `p[]`.
2. **`Phát biểu / Dữ kiện` (`Claim / Fact`)**: Một con số gắn đơn vị/kỳ hạn hoặc mệnh đề cụ thể rút ra từ đoạn `p[c]` của **đúng 1 `Bài` nguồn** (`Bài -> Dữ kiện` là `1:N`). Ở thiết kế tinh gọn thực chiến, hệ thống chỉ chuẩn hóa token số học/mã hiệu bằng Python `0-token` thay vì tách mệnh đề tự do toàn kho.
3. **`Sự kiện` (`Atomic Event`)**: Một biến cố thực tế đơn lẻ thỏa phép thử câu tít hạt nhân `<Chủ thể chính – Hành động ở đúng bước thủ tục đó – Quy mô/Con số cốt lõi – Mốc xảy ra>`.
   - **Quan hệ `Bài <-> Sự kiện` là `N:M` có ràng buộc vai trò qua `event_mentions`** (học từ `GDELT 2.0`): Một `Bài` chỉ được làm thành viên hạt nhân (`is_core_member = 1`, vai trò `lead | copy | rewrite | enrichment | correction`) cho **tối đa `1` `Sự kiện`**. Bài điểm tin đa mã hoặc bài bình luận chuyên gia mang `is_core_member = 0` (`roundup_related | commentary | historical_lookback`), liên kết tham chiếu tới `0..M` sự kiện mà không gộp bắc cầu các công ty lại.
4. **`Mạch diễn biến` (`Event Chain`)**: Chuỗi `DAG` (`event_links`: `from_event_id -> to_event_id`) nối các `Sự kiện` riêng biệt nhưng kế tiếp nhau (`U`) theo 5 kiểu cạnh: `UPDATES_STAGE` (bước pháp lý/kỳ báo cáo kế tiếp), `CAUSES` (nhân quả), `RETRACTS_OR_DENIES` (bác bỏ tin đồn), `CONFIRMS_RUMOR` (xác nhận tin đồn), và `SAME_SESSION_FACET` (hai lát cắt cùng phiên giao dịch hoặc cùng hội nghị).
5. **`Chủ đề` (`Theme / Topic`)**: 24 chủ đề đầu tư trong `config/themes.json` và 6 mã `ek`. Hai sự kiện chỉ chung chủ đề hoặc chung mã CP nhưng khác vụ việc mang quan hệ `T` (cấm gộp, cấm nối mạch).
6. **`Thực thể` (`Entity`)**: Đối tượng chuẩn hóa thuộc 11 nhóm danh mục (`TIC, COM, PER, FND, IDX, EXC, IND, GEO, THM, AST, INS`). Thực thể đưa lên cấp Sự kiện phải qua chốt **`Core-Consensus Entity Guard`**: chỉ nhận thực thể `primary` (`BOTH/LLM_ONLY`) nếu khớp tiêu đề bài mở màn hoặc được **$\ge 2$ nguồn độc lập** cùng xác nhận (chặn đứng lỗi 1 bài nhận diện nhầm `NCB -> TICKER:CTG` làm nhiễm bẩn cả sự kiện như cụm `SEED "06"`).

```mermaid
erDiagram
    ARTICLE {
        string article_id PK "url_title_hash"
        string source_domain "Ten mien toa soan"
        string published_at "Gio dang bao"
        string first_seen_at "Gio thu thap"
        string raw_sha256 "Bam Bronze bat bien"
        string copy_group_id "Nhom ban chep P1-fixed"
    }
    CLAIM_FACT {
        string claim_id PK "Token so hoc hoac ma hieu"
        string article_id FK "Thuoc dung 1 bai nguon"
        string event_id FK "Quy ket su kien"
        string metric_norm "Gia tri va don vi chuan hoa"
        string consensus_bucket "corroborated_novel_delta_conflicting"
    }
    EVENT_MENTION {
        string event_id PK,FK "Ma su kien"
        string article_id PK,FK "Ma bai bao"
        string mention_role "lead_copy_rewrite_enrichment_correction_roundup_commentary"
        int is_core_member "1 neu thuoc hat nhan C_R_E (toi da 1 su kien/bai)"
        int is_independent_rep "1 neu la dai dien dau tien cua copy_group"
        string valid_info_from "Moc kha dung nhan qua"
    }
    ATOMIC_EVENT {
        string event_id PK "EV-YYYYMMDD-NNNNNN"
        string primary_chain_id FK "Mach dien bien (0..1)"
        string lifecycle_state "ACTIVE_CORRECTED_MERGED_REDIRECT_CLOSED"
        string redirect_to_event_id FK "Con tro khi MERGED_REDIRECT"
        string parent_event_id FK "Pha he khi SPLIT"
        string canonical_title "Cau tit hat nhan"
        string event_kind "6 ma ek ADR-0032"
        int n_articles "Tong bai hat nhan"
        int n_total_sources "Tong toa soan"
        int n_independent_sources "So toa soan doc lap"
    }
    EVENT_LINK {
        string from_event_id PK,FK "Su kien truoc"
        string to_event_id PK,FK "Su kien sau"
        string link_type "UPDATES_STAGE_CAUSES_RETRACTS_CONFIRMS_SAME_SESSION_FACET"
    }
    EVENT_CHAIN {
        string chain_id PK "CH-YYYYMMDD-NNNNNN"
        string chain_title "Ten mach vu viec"
    }
    THEME_TOPIC {
        string theme_id PK "24 chu de va 6 ma ek"
    }
    CATALOG_ENTITY {
        string entity_id PK "11 nhom thuc the"
    }

    ARTICLE ||--o{ CLAIM_FACT : "1:N trich so va ma hieu"
    ATOMIC_EVENT ||--o{ CLAIM_FACT : "1:N doi chieu so lieu"
    ARTICLE ||--o{ EVENT_MENTION : "1:N de cap"
    ATOMIC_EVENT ||--|{ EVENT_MENTION : "1:N quy tu thanh vien"
    EVENT_CHAIN |o--o{ ATOMIC_EVENT : "0..1 : 0..N bao chua"
    ATOMIC_EVENT ||--o{ EVENT_LINK : "Noi co huong DAG"
    EVENT_LINK }o--|| ATOMIC_EVENT : "Sang dien bien U"
    ATOMIC_EVENT }o--o{ CATALOG_ENTITY : "N:M qua Core-Consensus Guard"
    ATOMIC_EVENT }o--o{ THEME_TOPIC : "N:M phan loai chu de T"
```

---

## 3. Vòng Đời 7 Chuyển Đổi, Định Danh Bền Và Sổ Nhật Ký `event_log`

1. **Quy tắc cấp mã bền `EV-YYYYMMDD-NNNNNN`**: Cấp tuần tự từ bảng đếm `event_id_seq(open_day, last_seq)` trong giao dịch `BEGIN IMMEDIATE` theo ngày mở sự kiện; không chứa mã băm của `article_id` nên không bao giờ tự đổi mã khi trượt cửa sổ thời gian.
2. **Bảy chuyển đổi vòng đời**:
   - **`1. Mở` (`OPEN`)**: Bài mới đạt DoD không thuộc nhóm `copy` của sự kiện đang sống và không gộp vào ứng viên hiện hữu $\implies$ mở `EV-...` ở trạng thái `ACTIVE`, `revision_no = 1` (`0 token` tổng hợp).
   - **`2. Bổ sung` (`ENRICH`)**: Bài mới khớp sự kiện đang mở (cách bài gần nhất $\le 72\text{ giờ}$ **và** cách bài đầu tiên $\le 7\text{ ngày}$) qua `P1-fixed` (`copy`) hoặc Hai Khóa `P2 AND P3` (`SAME_R / SAME_E`) $\implies$ tăng `revision_no + 1`, cập nhật số nguồn độc lập và phần dữ kiện mới.
   - **`3. Đính chính` (`CORRECT`)**: Chứng từ chính thức sửa số liệu của chính biến cố đó hoặc `article_versions` báo tòa soạn sửa con số trong bài đã đăng $\implies$ chuyển sang `ACTIVE_CORRECTED`, nâng `revision_no + 1`, lưu vết số cũ không xóa.
   - **`4. Tách` (`SPLIT`)**: Khi cầu chì phát cờ `SPLIT_REQUIRED` hoặc người vận hành chạy lệnh `unmerge` $\implies$ nhánh gốc giữ nguyên `event_id` cũ, nhánh tách ra nhận `event_id` mới có `parent_event_id = <ID gốc>` và ghi khóa âm **`must_not_link(article_id, event_id, human_lock=1)`** để không bao giờ tự gộp lại.
   - **`5. Gộp` (`MERGE`)**: Khi hai sự kiện đã mở độc lập được xác nhận là cùng một biến cố nguyên tử $\implies$ giữ `event_id` có `first_available_at` sớm hơn làm `survivor_id`; sự kiện muộn hơn chuyển sang `MERGED_REDIRECT` trỏ `redirect_to_event_id = survivor_id` (kèm nén đường đi $E_3 \to E_2 \to E_1$ về $E_3 \to E_1$ để tra cứu 1 bước).
   - **`6. Đóng` (`CLOSE`)**: Khi quá `72 giờ` không có bài mới hoặc chạm trần `168 giờ` (`7 ngày`) tính từ bài đầu tiên $\implies$ chuyển sang `CLOSED` với mốc hiệu lực đóng `valid_info_from = min(max_avail + 72h, min_avail + 168h)` (tuyệt đối không gán lùi về giờ mở sự kiện), rút khỏi bể ứng viên gộp để chống trôi tâm cụm.
   - **`7. Mở lại` (`REOPEN`)**: Chỉ mở lại khi có văn bản đính chính trực tiếp số liệu của chính sự kiện đó, hoặc bài cào bù có cả giờ đăng `published_at` nằm trong cửa sổ `[min_pub_ts, min_pub_ts + 7d]`. Mọi bước pháp lý mới hay kỳ báo cáo mới bắt buộc mở `EV-mới` nối mạch `U`.
3. **Sổ nhật ký chỉ-ghi-thêm (`event_log`)**: Khóa cứng bằng 2 SQLite Trigger `BEFORE UPDATE` và `BEFORE DELETE` gọi `RAISE(ABORT)` để bảo vệ tính bất biến của lịch sử kiểm toán.

---

## 4. Dữ Liệu Đúng Thời Điểm (*Bitemporal PIT*) Đã Hiệu Chỉnh Sau Phản Biện Định Lượng

Để trả lời chính xác câu hỏi *"Lúc `10:15` sáng ngày `T`, ta biết gì về sự kiện này?"* mà không rò rỉ thông tin buổi chiều, không làm mất sự kiện và không làm sập hiệu năng OneDrive/DuckDB, hệ thống áp dụng **4 quy tắc toán học đã vá đủ 5 kẽ hở do Hội đồng phản biện chỉ ra**:

1. **Hàm khả dụng cấp bài toàn ánh $t_{\text{avail}}(a)$ và phân biệt 3 đồng hồ**:
   Xử lý đủ cả 3 giá trị của `published_at_precision` (`'datetime' | 'date' | 'missing'` hoặc `NULL` ở phân vùng cũ):
   $$t_{\text{avail}}(a) = \begin{cases} \max\big(t_{\text{pub}}(a),\, t_{\text{seen}}(a)\big) & \text{nếu } \text{precision}(a) = \text{'datetime'} \\ \max\big(t_{\text{pub\_day\_start}}(a),\, t_{\text{seen}}(a)\big) & \text{nếu } \text{precision}(a) = \text{'date'} \\ t_{\text{seen}}(a) & \text{nếu } \text{precision}(a) \in \{\text{'missing'},\, \text{NULL}\} \end{cases}$$
   Hệ thống lưu rõ 3 mốc trên mỗi dòng nhật ký: `first_published_at` (giờ báo ghi, phục vụ kiểm tra phản ứng giá sàn HOSE khi máy cào bù muộn), `valid_info_from` (mốc thông tin khả dụng nhân quả $t_{\text{avail}}$), và `decided_at` (giờ đồng hồ hệ thống ghi phán quyết vào `event_log`).
2. **Tiên đề Bảo toàn Phân hoạch Nguyên tử (`tx_id` đồng bộ trên `MERGE / SPLIT`)**:
   Mọi giao dịch chạm 2 sự kiện (`MERGE_INTO` + `MERGE_ABSORB`, hoặc `SPLIT_OUT` + `SPLIT_IN`) bắt buộc mang cùng `tx_id` và được gán **cùng một giá trị `valid_info_from` $= t_{\text{trigger}}$ bằng nhau tuyệt đối trên cả hai dòng** (bằng $t_{\text{avail}}$ của bài cầu nối/kích hoạt tách, hoặc bằng `decided_at` nếu là thao tác gộp/tách hậu kiểm không có bài mới). Nhờ tiên đề này, tại mọi mốc cắt $\tau$ bất kỳ (ví dụ `10:15` trước khi gộp/tách lúc `14:30`), tập bài thành viên hạt nhân của các sự kiện đang sống luôn tạo thành một phân hoạch toán học kín: **0 sự kiện bị biến mất vô hình, 0 bài bị nhân đôi ở hai sự kiện**.
3. **Xử lý bài đến ngược thứ tự giữa Làn Nóng và Làn Tồn Đọng mà không tốn thêm LLM**:
   Khi Làn Nóng xử lý bài chiều (`14:00`, `log_seq = 100`) trước rồi Làn Tồn Đọng mới xử lý bài sáng (`08:30`, `log_seq = 101`) vào buổi tối: (i) Bộ đề xuất `P2` tìm ứng viên trong cửa sổ đối xứng `[t_avail - 7d, t_avail + 7d]` để bài sáng nhìn thấy và nhập đúng vào sự kiện đã mở buổi chiều (không đẻ sự kiện trùng); (ii) `event_store.py` ghi nguyên tử bản chụp mốc `08:30` và phát lại chuỗi hậu tố mốc `14:00` **ở chế độ lắp ráp tất định `2A` (`0-token`)** để cập nhật đúng số đếm nguồn mà không gọi lại LLM cho các phiên bản lịch sử trung gian.
4. **Truy vấn DuckDB ép kiểu `TIMESTAMPTZ` và Cache nền không phụ thuộc `--cutoff`**:
   - Giữ `parquet/articles/` hoàn toàn bất biến (`0` cột cụm khả biến thêm vào 948 phân vùng cũ). Xuất `parquet/event_log/` chỉ-ghi-thêm (gộp theo tháng `part-YYYYMM.parquet` cho dữ liệu lịch sử kèm thống kê `min/max valid_info_from` trong `_manifest/latest.json`).
   - Trên `lakehouse_client.py`: bật `cache=True`, tính khóa cache từ `_manifest/latest.json` (bỏ vòng lặp `stat()` trên hàng nghìn tệp OneDrive) và lưu bảng nền không gắn cứng `cutoff` để truy vấn tại mọi mốc $\tau$ lọc trực tiếp trong bộ nhớ:
   ```sql
   -- Chế độ 1: MARKET_INFO_PIT (thông tin đã khả dụng tính tới mốc cutoff)
   SELECT event_id, revision_no, valid_info_from, decided_at, snapshot_payload_json
   FROM event_log_cached
   WHERE TRY_CAST(valid_info_from AS TIMESTAMPTZ) <= TRY_CAST(:cutoff AS TIMESTAMPTZ)
   QUALIFY ROW_NUMBER() OVER (
       PARTITION BY event_id
       ORDER BY TRY_CAST(valid_info_from AS TIMESTAMPTZ) DESC, log_seq DESC
   ) = 1
   AND lifecycle_state <> 'MERGED_REDIRECT';

   -- Chế độ 2: SYSTEM_STRICT_PIT (kiểm toán giao dịch trực tuyến: cả bài lẫn phán quyết hệ thống đều xong <= cutoff)
   SELECT event_id, revision_no, valid_info_from, decided_at, snapshot_payload_json
   FROM event_log_cached
   WHERE TRY_CAST(decided_at AS TIMESTAMPTZ) <= TRY_CAST(:cutoff AS TIMESTAMPTZ)
     AND TRY_CAST(valid_info_from AS TIMESTAMPTZ) <= TRY_CAST(:cutoff AS TIMESTAMPTZ)
   QUALIFY ROW_NUMBER() OVER (
       PARTITION BY event_id
       ORDER BY TRY_CAST(valid_info_from AS TIMESTAMPTZ) DESC, log_seq DESC
   ) = 1
   AND lifecycle_state <> 'MERGED_REDIRECT';
   ```

---

## 5. Nguồn Độc Lập, Xử Lý Lệch Số Liệu Và Chống Chôn Tin Mới

1. **Ba chỉ số đếm nguồn rạch ròi (`n_articles >= n_total_sources >= n_independent_sources`)**:
   - `n_articles`: Tổng bài thành viên hạt nhân (`is_core_member = 1`, không cộng bài điểm tin hay bình luận).
   - `n_total_sources`: Số tên miền tòa soạn khác nhau đưa tin.
   - `n_independent_sources`: Mỗi nhóm bản chép nguyên văn `copy_group_id` chỉ cử **1 bài sớm nhất** làm đại diện độc lập (6 báo chép chung thông cáo tăng vốn NCB ở `SEED "06"` chỉ tính `1 nguồn độc lập`), và một tòa soạn tự xào 4 bài khác tít (như `cafef.vn` ở `SEED "35"`) cũng chỉ tính **`1 nguồn độc lập`**.
2. **Phân 3 tầng thẩm quyền nguồn (`S1 / S2 / S3`)**: `S1` là báo cáo NSO, cổng CBTT Sở GDCK/UBCKNN/NHNN hoặc bài trích trực tiếp Số hiệu Nghị quyết / Giấy ĐKDN / Mã lô trái phiếu; `S2` là bài tường thuật độc lập của 7 báo kinh tế chủ lực; `S3` là bản chép `copy` hoặc tin dẫn lại thứ cấp. Từ đó gắn cờ 0-token *Xúc tác kín tiếng* (`S1` nhưng chỉ 1 báo đưa sau 4h) hoặc *Ồn ào chưa kiểm chứng* ($\ge 3$ báo nhưng `0` nguồn `S1`).
3. **Chuẩn hóa số học phân nhánh theo miền báo (`Domain-Aware Numeric Parser`) & Chống chôn tin khi hạ cấp**:
   - Kiểm tra dữ liệu thật phát hiện **`vietstock.vn` dùng dấu phẩy phân cách hàng nghìn kiểu Mỹ** (`62,280 tỷ đồng`, `4,250 tỷ đồng`, `3.3 lần`), ngược hẳn với **`cafef.vn` và `tinnhanhchungkhoan.vn` dùng dấu chấm kiểu Việt** (`62.280 tỷ đồng`, `4.250 tỷ đồng`, `1.084,47 tỷ đồng`, `3,3 lần`). Bộ chuẩn hóa số `num_norm.py` bắt buộc phân nhánh theo `source_domain` và số chữ số sau dấu phân cách để không đọc nhầm `4,250 tỷ` thành `4,25 tỷ`.
   - **Cấm gọi LLM tổng hợp trên `~90–95%` sự kiện chỉ có 1 nguồn độc lập**. Với sự kiện đa nguồn (nếu bật bước tổng hợp), phân 3 mức lệch số (*làm tròn $\le 1\%$*, *khác kỳ chốt*, *mâu thuẫn thật*), cấm LLM tự cộng/trừ/lấy trung bình (phép trừ chênh lệch liên kỳ giao cho Python 0-token). Nếu trượt cổng kiểm số học hoặc chạy ở chế độ `2A` 0-token (`FALLBACK_LIST`), giao diện bắt buộc **ghim đồng thời bài đầy đủ nhất VÀ bài mới nhất (`latest arrival`)** lên đầu hồ sơ kèm bảng so tít song song, triệt tiêu rủi ro chôn tin bước ngoặt ở bài thứ 5 như sự cố thay Chủ tịch LPBank trên Wealbee.

---

## 6. Ranh Giới Script 0-Token – Mô Hình LLM – Con Người Duyệt

1. **Giữ `article_run.py --finish` 100% tất định 0-token & Giải cứu an toàn đợt `PARKED`**:
   - Để kéo độ trễ phân tích từ `6,19h` xuống `< 30 phút` mà không làm nổ hạn mức `429` của `agy` (vốn đang tạo profile cô lập mỗi lô có `cache_read_tokens = 0` theo `improve.py:56-68`): (i) tái sử dụng thư mục worker profile theo `(agent_name, prefix_hash)`; (ii) tách **Làn Nóng (`<= 6h`, lô 25 bài)** khỏi **Làn Tồn Đọng (`> 6h`, lô 50–100 bài)**; (iii) khi đợt bị `PARKED` quá hạn do lỗi nhà cung cấp, dùng giao dịch nguyên tử **`cancel_and_salvage_parked_wave`** thu hồi các bài đã xong, đổi trạng thái đợt sang `CANCELLED` (`resume_on_breaker = 0` để DBOS không tự chạy lặp ở phút 60) và **hoàn trả `attempts - 1`** cho các bài chưa chạy để không biến bài lành thành `poison_articles` giả (`ops/store.py:480-564`).
   - **Không đặt bất kỳ cuộc gọi LLM Sự kiện nào bên trong `--finish`** (tránh làm hỏng đợt bài và tránh kích hoạt hạ cấp tự động `L1 -> L0` sau 2 lần lỗi theo `ops.yaml:37`). Thay vào đó, vòng lặp bất đồng bộ **`event_tick`** đọc theo con trỏ watermark `agent_outputs.id`: cấp ngay `EV-...` 0-token cho ~80% bài không có ứng viên `P2` (và cấp `EV-...` tạm thời cho 20% bài còn lại để không có khoảng trống khóa ngoại), rồi gom các cặp ứng viên đủ lô **`>= 25` cặp** hoặc vét tại **5 cửa sổ cố định** (`07:45, 08:40, 12:45, 15:45, 17:45` ngay trước 5 khung `research_publish`), chỉ tốn **`5–8` lượt gọi lô/ngày**.
2. **Hợp đồng Trọng tài 4 Đối số Đóng (`event-adjudicator`) & Chốt chặn `P1-fixed`**:
   - Sửa lỗi toán tử `OR` trong script thử nghiệm `ev2.py:24, 39` (nơi `p1` gộp nhầm cả `25/40` cặp có `story_role == 'candidate'`, đẩy lọt lỗi `25-5`): nhánh `P1-fixed` 0-token **chỉ áp dụng cho `role == 'copy'`** đã vượt đủ 5 chốt: `containment >= 0,95` (hoặc trùng `body_sha` với thân bài phi khuôn mẫu $\ge 600$ ký tự), cùng tập `tickers`, cùng tập `nums`, khớp tiêu đề $\ge 0,90$, và **không chứa cặp động từ pháp lý đối nghịch** (*mua/bán, nhận/chuyển nhượng, thông qua/tạm dừng – hủy bỏ, lần 1/lần 2*).
   - Với cặp ứng viên do `P2` đề xuất, `event-adjudicator` bắt buộc điền 4 trường enum đóng trước khi ra `verdict`: `arg_subject_match`, `arg_action_stage_match`, `arg_core_metric_period_match`, `arg_event_date_match`. Bộ kiểm Python 0-token tự động chặn mọi lệnh gộp `SAME_R / SAME_E` nếu bất kỳ đối số nào mang giá trị khác chủ thể, khác bước pháp lý, khác kỳ báo cáo hoặc khác ngày xảy ra; nhãn `UNSURE` luôn giữ tách riêng.
3. **Vai trò Con người (*HITL*) & 10 Câu Hỏi Phỏng Vấn Người Dùng Bắt Buộc**:
   Con người không duyệt từng sự kiện hằng ngày mà nắm 3 chốt: (i) quyết định chính sách 4 ca biên nghiệp vụ và duyệt Bộ Vàng; (ii) duyệt ADR Cấp 3 trước khi bật tầng LLM Sự kiện; (iii) bấm nút tách cụm ngoại lệ (`unmerge` gắn `human_lock = 1`) khi có thẻ cảnh báo cụm lớn $\ge 6$ nguồn hoặc `SPLIT_REQUIRED`.
   **Mười câu hỏi phỏng vấn không dẫn dắt dành cho 5 người dùng thực** (cần hỏi trong 1 giờ ở Chốt 1 vì dữ liệu trong kho không tự trả lời được):
   1. *Tần suất mở Excel*: Hai tuần qua bạn mở tệp `<ngày>.xlsx` vào khung giờ nào, và khi tệp dừng sau `16/12/2026` bạn thay thế bằng nguồn nào?
   2. *Ngưỡng chịu trễ (SLA)*: Giữa nhận tin lẻ trong `15–30 phút` còn dòng trùng với nhận bản gộp sạch sự kiện nhưng trễ vài giờ, bàn của bạn chọn bên nào?
   3. *Tổn thất bất đối xứng*: Đọc lướt 3–5 dòng báo viết lại tốn của bạn bao nhiêu phút mỗi ngày, và hậu quả sẽ ra sao nếu hệ thống gộp nhầm 2 văn bản CBTT khác nhau của cùng một mã?
   4. *Thao tác trên danh mục rộng*: Trong 3 phút đầu mở bảng tin, bạn đọc tuần tự từ trên xuống, dùng `AutoFilter` theo mã/ngành, hay xem sheet `Radar chú ý` trước?
   5. *Quy ước 4 ca biên*: Trong báo cáo của bàn bạn, 4 trường hợp sau tách mục riêng hay gộp chung: (a) giá vàng các thương hiệu cùng ngày; (b) điểm số VN-Index và giao dịch khối ngoại cùng phiên; (c) nhiều chỉ đạo khác chủ đề tại một hội nghị; (d) bài điểm tin nhiều mã mà một mã chiếm phần lớn?
   6. *Độ sâu tổng hợp đa nguồn*: Khi có 5–10 báo cùng đưa một tin lớn, bảng gom link + đặt tít song song là đủ, hay bạn cần đoạn văn AI tổng hợp sẵn điểm mới và chỗ vênh số liệu?
   7. *Tầm nhìn tra ngược quá khứ*: Khi có diễn biến mới về dự án/tăng vốn/lãi suất, bạn thường tra ngược các mốc trước đó trong 2 tuần, 1 quý hay 1 năm, bằng công cụ gì?
   8. *Quy chuẩn trích dẫn phát hành*: Bộ phận kiểm duyệt báo cáo phân tích của công ty yêu cầu kiểm tra tới trích dẫn nguyên văn trong hệ thống là đủ, hay bắt buộc mở URL bài báo/văn bản gốc?
   9. *Cảnh báo đẩy trong phiên*: Bạn muốn nhận thông báo đẩy tức thời qua Telegram lọc riêng theo danh mục mã phụ trách, hay chỉ tra cứu khi thấy giá/thanh khoản biến động?
   10. *Yêu cầu PIT định lượng*: Các mô hình trong `fpa-toolkit` / `news-watch` đang dùng `story_id` vào phép tính nào, và truy vấn `--cutoff` có bắt buộc tái lập đúng trạng thái gộp/tách tại phút quá khứ đó không?

---

## 7. Quy Tắc Xử Lý 6 Ca Khó Thực Chiến

1. **Chuyên mục định kỳ (giá vàng, giá thép, danh sách phạt nguội)**: Gắn chữ ký `(loại_chuyên_mục, thương_hiệu/địa_phương, ngày, buổi)` ở bước Python 0-token. Khác ngày/buổi/số kỳ (`15/12` vs `16/12`, cặp `22-5`) bị khóa điểm `P2 = -∞` (`TOPIC_T`, cấm gộp và cấm nối mạch nhân quả `U`). Cùng ngày nhưng là bảng giá riêng hai thương hiệu (`PNJ` vs `Bảo Tín Mạnh Hải`, cặp `26-4`) giữ tách riêng để tra cứu chính xác bảng giá từng hãng.
2. **Phiên giao dịch (`VN-Index` vs `Khối ngoại` cùng phiên)**: Các bài cùng tổng kết điểm số/thanh khoản chung của `INDEX:VNINDEX` trong phiên (`17-3`) được gộp làm một; bài lấy giao dịch **Khối ngoại** hoặc **Tự doanh** làm chủ thể chính (`17-5`) khác chủ thể hành động nên tách thành Sự kiện riêng và nối ngang bằng cạnh `SAME_SESSION_FACET`.
3. **Công bố thông tin pháp lý ngắn (`^MÃ: ...`, Giao dịch nội bộ, Vi phạm trái phiếu)**: Áp chế độ *Bảo hiểm Chứng từ Pháp lý* do tổn thất gộp nhầm gấp `50–100 lần` gộp sót: (i) cấm kế thừa `body_sha` cho thân bài `< 600` ký tự nếu không khớp tiêu đề $\ge 0,90$ + mã CP + số liệu; (ii) **miễn trừ gộp ngữ nghĩa `P2+P3`** đối với văn bản CBTT gốc `^MÃ:`, giao dịch người nội bộ/người liên quan (do danh mục `PER` hiện trống `100%`) và thông báo chậm trả gốc/lãi trái phiếu nếu không khớp chính xác tên cá nhân hoặc mã lô trái phiếu.
4. **Một hội nghị / lễ trao giải nhiều nội dung phát biểu**: Coi tên hội nghị là bối cảnh nơi chốn; mỗi chỉ đạo chính sách khác đối tượng điều chỉnh (cặp `29-3`, `36-4`) là 1 `Atomic Event` độc lập; bài doanh nghiệp tự PR nhận giải tại buổi lễ đó (`36-1`, `PR_BRANDING`) tách riêng (`TOPIC_T`).
5. **Bài tổng hợp / điểm tin nhiều doanh nghiệp (như bài `05-1` nhắc `SMC, BID, VSC, BSI`)**: Tinh chỉnh cờ `is_roundup = 1` để **không bắt nhầm liên danh trúng thầu hạ tầng (`VCG + HHV + LCG`) hay hợp vốn ngân hàng**: chỉ gắn `is_roundup = 1` khi tiêu đề mang mẫu điểm tin khái quát (*"Nhiều doanh nghiệp..."*, *"Điểm tin..."*, *"Cổ phiếu cần quan tâm..."*) hoặc chứa $\ge 3$ mã `TICKER` chính phân bổ ở các đoạn độc lập không chung động từ hợp tác/liên danh/M&A. Bài `is_roundup = 1` nhận `is_core_member = 0` và chỉ gắn `mention_role = 'roundup_related'` vào các sự kiện liên quan.
6. **Tin đồn và văn bản bác bỏ / xác nhận sau đó**: Không gộp tin đồn buổi sáng (`S2/S3`) với văn bản CBTT bác bỏ buổi chiều (`S1`) vào chung 1 sự kiện vì ngược bản chất pháp lý và thời điểm tác động giá; mở 2 sự kiện riêng (`UNCONFIRMED` và `OFFICIAL_DENIAL / CONFIRMED`) nối bằng cạnh `RETRACTS_OR_DENIES` hoặc `CONFIRMS_RUMOR` (truy vấn PIT buổi sáng vẫn thấy đúng trạng thái chưa xác nhận).

---

## 8. Phát Triển Phần Mềm Và Vận Hành Kỹ Thuật Thay Đổi Thế Nào

1. **Bộ Vàng đủ lực thống kê & Bộ đo Tam Giác 3 Tầng**:
   - Kiểm toán định lượng chỉ ra bộ 231 cặp hiện tại có tương quan nội cụm $\text{ICC} = 0,2539$ ($\text{DEFF} = 2,075$, cỡ mẫu hiệu dụng chỉ còn $N_{\text{eff}} = 111,3$) nên quan sát `72/73` cho $p\text{-value} = 0,3526$ khi kiểm định $H_0: P \le 0,97$ (chưa đủ ý nghĩa thống kê, kể cả mẫu 400 cặp ngẫu nhiên cũng chưa đủ lực).
   - *Cách làm mới tiết kiệm sức người vận hành*: Dùng **Lấy mẫu chủ động vùng biên (*Active Boundary Sampling*)** chọn `150–200` cặp khó nằm trong dải điểm `P2 in [0.35, 0.65]` trải trên **4 tuần khác chế độ tin tức** (mọi bài mồi hoàn toàn rời nhau, khử trùng cặp đối xứng `{u, v}`) để đo khắt khe tỷ lệ lỗi vùng biên, kết hợp `30–50` cụm lớn $\ge 4$ bài do người thật duyệt và chấm trực tiếp trên runner sản xuất `agy` / `opencode` bằng cả **trọng số phân tầng Horvitz-Thompson** lẫn **Tam Giác 3 Tầng** (`Pairwise P/R`, `Non-Singleton B³ / CEAF-e`, `Độ tinh khiết cụm >= 4 bài <= 5% bẩn`).
2. **Chạy song song (*Shadow Mode*), Giám sát & Sửa lỗi gộp nhầm**:
   - Tầng Sự kiện ghi vào `C:\data\news-scape\events.db` (ngoài OneDrive, đọc `monocle.db` ở `mode=ro`), bật cờ `events.mode: shadow` tối thiểu 14 ngày không chạm đầu ra người dùng; quay lui về `off` trong `< 10 giây`.
   - Thêm `probe_analysis_lag` (báo đỏ khi bài Làn Nóng chờ `> 45 phút` hoặc `6 giờ` có tin cào mới mà `0` bài qua DoD) và `probe_event_anomaly` vào `ops/probes.py`, hiển thị 1 dòng trên `pipeline_radar.py status`. Lệnh `event_cli.py unmerge` tách cụm sai trong 1 giao dịch và ghi khóa `must_not_link(human_lock=1)` chống tái phát vĩnh viễn.
3. **Chạy lại lịch sử (*Backfill `80.355` bài*) theo 3 kỷ nguyên bảo toàn `ADR-0027`**:
   - *Bước B0*: Vá chốt `body_sha`, tháo cụm bẩn 30 bài CafeF `S7abff5f7ddad` & cặp `Sd0b73eaff039`, đưa 6 bài CBTT `MBB/TCB/CTG` vào `request_reanalysis.py`.
   - *Kỷ nguyên 1 (`01/11/2026 -> nay`, ~28.000 bài, phủ thực thể `80–89%`)*: Phát lại nhân quả theo thứ tự `available_at` tăng dần (~120–175 lô LLM chạy nền ngoài giờ).
   - *Kỷ nguyên 2 (`01/07/2026 -> 31/10/2026`, ~35.000 bài, phủ thực thể `25–33%`, gồm 16.103 bài tháng 8–9 chưa phân cụm)*: Bù thực thể phụ trợ 0-token trong bộ nhớ tạm của `events.db` (không sửa cột `entities` gốc trên Parquet theo `ADR-0027`).
   - *Kỷ nguyên 3 (`2017-05-04 -> 30/06/2026`, ~17.355 bài thưa `< 5 bài/ngày`)*: Chỉ chạy `P1-fixed` 0-token và ghi `event_regime_from = "2026-07-01"` vào `config/regimes.json`.

---

## 9. Hai Sự Kiện THẬT Trình Bày Trọn Vẹn Theo Cả Hai Cách (Bài vs. Sự Kiện)

Toàn bộ mã `article_id`, dấu thời gian, `story_id`, thực thể, tiêu đề, tóm tắt, luận điểm, hàm ý và các câu trích dẫn nguyên văn (`citations`) ở Cách 1 dưới đây được trích **đúng nguyên bản 100%** từ kệ Production Parquet `FRA - Data\news` (đo kiểm ngày `25/12/2026`).

### 9.1. Sự kiện thật 1: Chuỗi báo cáo tiến độ sử dụng vốn đợt chào bán 1.800 tỷ đồng năm 2025 của DIC Corp (`DIG` — Cụm mồi `13`)

#### A. Cách 1 — Trình bày Theo Bài (Hiện trạng thực tế trên Production Parquet `obt/2`: Bị xé thành 4 `story_id` rời rạc, tất cả đều ghi `story_n_sources = 1`)

**Bài 1 (`13-1` — Báo cáo số liệu kỳ cũ chốt `12/06/2026`, quan hệ thật với bài mồi là diễn biến trước `U`)**
- `article_id`: `7ea2a464fe1ad090d4a7a5a9de32619ee43214ac94c9a2c40e25f5ee6a214820` · `source_domain`: `tinnhanhchungkhoan.vn`
- `published_at`: `2026-12-15T07:00:50+07:00` · `first_seen_at`: `2026-12-15T07:06:16+07:00` · `analyzed_at`: `2026-12-15T07:16:20+07:00`
- `story_id`: `S8e85f3bec7c5` (`canonical`, `story_n_sources = 1`) · `sentiment`: `negative` · `time_sensitivity`: `today` · `ek`: `EARNINGS_FINANCE`
- `entities`: `TICKER:DIG [primary|BOTH]`, `IND_GICS2:QUAN_LY_VA_PHAT_TRIEN_BAT_DONG_SAN [primary|LLM_ONLY]`, `ASSET_CLASS:TRAI_PHIEU [primary|BOTH]` *(nhiễu `intent_code` `CODE_ONLY`: `TICKER:AAH`)*
- `title`: **DIC Corp (DIG): Còn 1.084,47 tỷ đồng huy động từ cổ đông hiện hữu năm 2025 chưa giải ngân**
- `summary`: DIC Corp (DIG) báo cáo vẫn còn 1.084,47 tỷ đồng vốn huy động từ đợt chào bán cổ phiếu năm 2025 chưa giải ngân hết, chủ yếu tại hai dự án Cap Saint Jacques Giai đoạn 3 và khu dân cư thương mại Vị Thanh. Về kinh doanh, kết thúc 9 tháng đầu năm 2026, doanh nghiệp mới hoàn thành 40,3% kế hoạch lợi nhuận cả năm.
- `key_points`: (1) Hơn 1.084 tỷ đồng trong tổng số 1.800 tỷ đồng huy động cuối năm 2025 vẫn chưa được giải ngân; (2) Lợi nhuận sau thuế quý III/2026 giảm mạnh 64,2% so với cùng kỳ do doanh thu sụt giảm; (3) Cổ phiếu DIG giảm nhẹ về mức 9.050 đồng/cổ phiếu trong phiên giao dịch ngày 14/12.
- `implication`: Tiến độ giải ngân vốn chậm và kết quả kinh doanh suy giảm tạo áp lực lên khả năng hoàn thành kế hoạch năm và thị giá DIG.
- `citations` *(nguyên văn Parquet)*:
  1. `"Ngày 14/12/2026, DIC Corp báo cáo tiến độ sử dụng vốn đợt chào bán cổ phiếu năm 2025. Theo đó, tính tới ngày 12/6/2026, Công ty đã giải ngân được 715,09 tỷ đồng, còn lại 1.084,47 tỷ đồng chưa giải ngân hết."`
  2. `"Ngoài mục đích thanh toán mua lại trái phiếu mã DIG12301, DIC Corp vẫn còn 550,08 tỷ đồng chưa giải ngân bổ sung vốn đầu tư dự án khu phức hợp Cap Saint Jacques – Giai đoạn 3 và còn 534,39 tỷ đồng chưa giải ngân bổ sung vốn đầu tư dự án khu dân cư thương mại Vị Thanh."`
  3. `"Về hoạt động kinh doanh, trong quý III/2026, DIC Corp ghi nhận doanh thu đạt 761,36 tỷ đồng, giảm 43,2% so với cùng kỳ; lợi nhuận sau thuế đạt 69,16 tỷ đồng, giảm 64,2% so với cùng kỳ. Trong đó, biên lợi nhuận gộp giảm từ 24,4%, về 21%."`
  4. `"Như vậy, kết thúc 9 tháng đầu năm 2026 với lãi trước thuế đạt 241,85 tỷ đồng, DIC Corp mới hoàn thành 40,3% kế hoạch năm."`

**Bài 2 (`13-seed` — Báo cáo số liệu kỳ mới chốt `11/12/2026`)**
- `article_id`: `9b7f9691d67de89fc707c912a4e8c07ed7e117a545839673dc1d9d3b1a8148a1` · `source_domain`: `cafef.vn`
- `published_at`: `2026-12-15T20:34:00+07:00` · `first_seen_at`: `2026-12-16T09:30:49+07:00` · `analyzed_at`: `2026-12-16T10:38:57+07:00`
- `story_id`: `S0383439c844c` (`canonical`, `story_n_sources = 1`) · `sentiment`: `neutral` · `time_sensitivity`: `today` · `ek`: `EARNINGS_FINANCE`
- `entities`: `TICKER:DIG [primary|BOTH]`, `IND_GICS2:QUAN_LY_VA_PHAT_TRIEN_BAT_DONG_SAN [primary|BOTH]`, `ASSET_CLASS:CO_PHIEU [primary|BOTH]`, `ASSET_CLASS:TRAI_PHIEU [primary|BOTH]`
- `title`: **DIC Group (DIG) chưa giải ngân gần 939 tỷ đồng từ đợt phát hành cổ phiếu 1.800 tỷ đồng**
- `summary`: DIC Group (DIG) báo cáo mới giải ngân hơn 860,7 tỷ đồng trong tổng số gần 1.800 tỷ đồng thu được từ đợt chào bán cổ phiếu năm 2025, còn gần 939 tỷ đồng chưa sử dụng. Doanh nghiệp đã hoàn tất việc thanh toán 600 tỷ đồng mua lại trái phiếu, nhưng tiến độ giải ngân cho hai dự án bất động sản tại Vũng Tàu và Hậu Giang vẫn còn chậm.
- `key_points`: (1) Hơn 52% số vốn huy động từ đợt phát hành cuối năm 2025 vẫn chưa được DIC Group đưa vào sử dụng; (2) Hai dự án bất động sản trọng điểm mới giải ngân được tỷ lệ thấp so với kế hoạch phân bổ ban đầu.
- `implication`: Việc hoàn tất xử lý nợ trái phiếu giúp giảm áp lực tài chính, nhưng tiến độ giải ngân dự án chậm có thể làm chậm thời điểm ghi nhận doanh thu và dòng tiền tương lai.
- `citations` *(nguyên văn Parquet)*:
  1. `"Tổng Công ty cổ phần Đầu tư Phát triển Xây dựng (DIC Group, mã chứng khoán: DIG) vừa công bố báo cáo tiến độ sử dụng vốn thu được từ đợt phát hành cổ phiếu cho cổ đông hiện hữu năm 2025. Theo đó, doanh nghiệp đã giải ngân hơn 860,7 tỷ đồng, trong khi vẫn còn gần 939 tỷ đồng chưa được sử dụng."`
  2. `"Theo báo cáo tiến độ cập nhật đến ngày 11/12/2026, tổng số tiền DIC Group đã giải ngân đạt hơn 860,75 tỷ đồng. Như vậy, doanh nghiệp vẫn còn khoảng 938,81 tỷ đồng chưa sử dụng, tương ứng hơn 52% tổng số vốn thu ròng từ đợt phát hành."`
  3. `"Khoản 600 tỷ đồng dự kiến dành để thanh toán mua lại trái phiếu DIC12301 đã được sử dụng toàn bộ. Số tiền thực tế chi trả đạt hơn 599,56 tỷ đồng, tương ứng với giá trị vốn được phân bổ cho mục đích này sau khi trừ chi phí phát hành."` *(lược bỏ 3 chữ chuyển câu đầu đoạn)*
  4. `"Trong khi đó, tiến độ giải ngân tại hai dự án bất động sản còn lại tương đối thấp. Đối với dự án Khu phức hợp Cap Saint Jacques - Giai đoạn 3 (Khối C4), DIC Group mới sử dụng hơn 143,62 tỷ đồng trên tổng số 600 tỷ đồng được phân bổ. Số vốn chưa giải ngân còn hơn 456,37 tỷ đồng."`

**Bài 3 (`13-3` — Cùng báo cáo kỳ `11/12/2026`, bổ sung giao dịch Chủ tịch HĐQT `E`)**
- `article_id`: `3523ed6721275d024cbe2cd2d9fe2335d86030666ca77f8f18a52fa67d12bfa3` · `source_domain`: `cafef.vn`
- `published_at`: `2026-12-16T13:54:00+07:00` · `first_seen_at`: `2026-12-16T14:08:34+07:00` · `analyzed_at`: `2026-12-16T14:18:30+07:00`
- `story_id`: `Sf2236ba747d8` (`canonical`, `story_n_sources = 1`) · `sentiment`: `neutral` · `time_sensitivity`: `today` · `ek`: `CORP_ACTION_MA`
- `entities`: `TICKER:DIG [primary|BOTH]`, `EXCHANGE:HOSE [primary|BOTH]`, `IND_GICS2:QUAN_LY_VA_PHAT_TRIEN_BAT_DONG_SAN [primary|LLM_ONLY]`
- `title`: **DIC Corp còn gần 939 tỷ đồng chưa giải ngân từ đợt chào bán cổ phiếu năm 2025**
- `summary`: DIC Corp báo cáo đã giải ngân gần 860,8 tỷ đồng trong tổng số 1.800 tỷ đồng thu được từ đợt chào bán cổ phiếu năm 2025, còn lại hơn 938,8 tỷ đồng chưa sử dụng. Song song đó, Chủ tịch HĐQT Nguyễn Hùng Cường đăng ký mua thêm 5 triệu cổ phiếu DIG để nâng tỷ lệ sở hữu lên 4,59%.
- `key_points`: (1) Phần vốn đã giải ngân chủ yếu dùng để tất toán trái phiếu DIG12301 và cấp vốn bước đầu cho hai dự án trọng điểm; (2) Chủ tịch Nguyễn Hùng Cường liên tục mua vào cổ phiếu DIG trong quý IV/2026 nhằm gia tăng tỷ lệ nắm giữ; (3) Người thân lãnh đạo cấp cao cũng thực hiện giao dịch mua vào cổ phiếu trong bối cảnh thị giá điều chỉnh.
- `implication`: Động thái mua ròng liên tiếp của ban lãnh đạo phần nào củng cố tâm lý nhà đầu tư trước áp lực từ tiến độ giải ngân vốn chậm.
- `citations` *(nguyên văn Parquet)*:
  1. `"Tổng Công ty CP Đầu tư Phát triển Xây dựng (DIC Corp, MCK: DIG, sàn HoSE) vừa báo cáo tiến độ sử dụng vốn thu được từ đợt phát hành cổ phiếu cho cổ đông hiện hữu năm 2025."`
  2. `"Cụ thể, ngày 12/12/2025, DIC Corp đã chào bán thành công 150 triệu cổ phiếu cho cổ đông hiện hữu với giá 12.000 đồng/cổ phiếu. Sau khi trừ đi chi phí, doanh nghiệp thu ròng gần 1.800 tỷ đồng từ đợt chào bán."`
  3. `"Trong một diễn biến khác, ông Nguyễn Hùng Cường- Chủ tịch HĐQT của DIC Corp đã đăng ký mua vào 5 triệu cổ phiếu DIG nhằm mục đích nâng tỷ lệ sở hữu. Giao dịch dự kiến diễn ra bằng phương thức khớp lệnh hoặc thỏa thuận từ ngày 2/12/2026 đến 31/12/2026."`

**Bài 4 (`13-2` — Cùng báo cáo kỳ `11/12/2026`, bổ sung đáy giá 250 phiên `E`)**
- `article_id`: `ce0bfff77e978f3b1d0244bba4635fab0d0d8f10b75b052c9aa77df19b7a2b9c` · `source_domain`: `tinnhanhchungkhoan.vn`
- `published_at`: `2026-12-16T14:02:06+07:00` · `first_seen_at`: `2026-12-16T14:10:52+07:00` · `analyzed_at`: `2026-12-16T14:18:30+07:00`
- `story_id`: `Sf2ff0c579def` (`canonical`, `story_n_sources = 1`) · `sentiment`: `negative` · `time_sensitivity`: `today` · `ek`: `EARNINGS_FINANCE`
- `entities`: `TICKER:DIG [primary|BOTH]`, `IND_GICS2:QUAN_LY_VA_PHAT_TRIEN_BAT_DONG_SAN [primary|BOTH]`, `ASSET_CLASS:CO_PHIEU [primary|BOTH]` *(nhiễu `intent_code` `CODE_ONLY`: `TICKER:AAH`)*
- `title`: **DIC Corp (DIG) còn gần 939 tỷ đồng chưa giải ngân từ đợt phát hành cổ phiếu**
- `summary`: Tính đến ngày 11/12/2026, DIC Corp vẫn còn gần 939 tỷ đồng chưa giải ngân từ đợt phát hành cổ phiếu, toàn bộ phân bổ cho hai dự án bất động sản. Về kinh doanh, lợi nhuận sau thuế quý III/2026 của doanh nghiệp giảm 64,2% so với cùng kỳ và cổ phiếu DIG lùi về mức thấp nhất 250 phiên.
- `key_points`: (1) DIG đã dùng gần 600 tỷ đồng mua lại trái phiếu nhưng mới giải ngân phần nhỏ cho dự án Cap Saint Jacques và Vị Thanh; (2) Sau 9 tháng năm 2026, doanh nghiệp mới hoàn thành 50,6% kế hoạch doanh thu và 40,3% mục tiêu lợi nhuận trước thuế; (3) Cổ phiếu DIG giảm xuống 8.830 đồng/cổ phiếu, thiết lập vùng đáy mới trong vòng một năm qua.
- `implication`: Tiến độ giải ngân vốn chậm kết hợp với kết quả kinh doanh quý III suy giảm mạnh tiếp tục gây áp lực lên thị giá cổ phiếu DIG.
- `citations` *(nguyên văn Parquet)*:
  1. `"Theo đó, tính đến ngày 11/12/2026, doanh nghiệp vẫn còn 938,81 tỷ đồng chưa giải ngân, toàn bộ số tiền này được phân bổ cho hai dự án bất động sản."`
  2. `"Cụ thể, theo báo cáo tiến độ sử dụng vốn công bố ngày 15/12, DIG đã hoàn tất việc sử dụng 599,56 tỷ đồng để thanh toán mua lại trái phiếu mã DIG12301."`
  3. `"Riêng quý III/2026, doanh thu đạt 761,36 tỷ đồng, giảm 43,2% so với cùng kỳ; lợi nhuận sau thuế đạt 69,16 tỷ đồng, giảm 64,2%. Biên lợi nhuận gộp trong quý giảm từ 24,4% xuống còn 21%."`
  4. `"Trên thị trường chứng khoán, cổ phiếu DIG đóng cửa phiên 15/12 tại mức 8.830 đồng/cổ phiếu, giảm 2,43% so với phiên trước. Đây cũng là mức giá thấp nhất trong khoảng 250 phiên gần nhất theo dữ liệu giá điều chỉnh."`

#### B. Cách 2 — Trình bày Theo Sự Kiện (2 Sự kiện nguyên tử nối cạnh `UPDATES_STAGE` trong Mạch `CH-20261215-000018`)
- **Tách mốc đúng kỳ báo cáo**: Bài `13-1` báo cáo kỳ chốt `12/06/2026` nên trọng tài điền `arg_core_metric_period_match = "different_reporting_period"`, giữ làm sự kiện tiền nhiệm **`EV-20261215-000041`** (`1 nguồn`, còn `1.084,47 tỷ`). Ba bài `13-seed, 13-3, 13-2` cùng báo cáo kỳ chốt `11/12/2026` gộp vào **`EV-20261216-000089`** (nối sau `EV-20261215-000041`):
  1. **Chuyện gì xảy ra**: Báo cáo tiến độ sử dụng vốn công bố ngày `15/12/2026` (chốt đến `11/12/2026`) ghi nhận `DIC Corp` (`DIG`) đã giải ngân `860,75 tỷ đồng` trên gần `1.800 tỷ đồng` thu ròng từ đợt chào bán `150 triệu cổ phiếu` giá `12.000 đồng/cp` (`12/12/2025`), còn **`938,81 tỷ đồng` (làm tròn trên tít: gần `939 tỷ đồng`, hơn `52%`)** chưa giải ngân `[9b7f9691, 3523ed67, ce0bfff7]`. Khoản mua lại trái phiếu đã chi hết `599,56 / 600 tỷ đồng`; vốn tồn nằm tại dự án Cap Saint Jacques GĐ3 — Khối C4 (mới chi `143,62 / 600 tỷ`, còn `456,37 tỷ`) và KDC Vị Thanh `[9b7f9691, ce0bfff7]`.
  2. **Nguồn nào đưa**: **`3` bài** · **`2` tòa soạn** (`cafef.vn`: 2 bài, `tinnhanhchungkhoan.vn`: 1 bài) · **`2` nguồn độc lập** (khử đếm trùng 2 bài của CafeF; nguồn đầu tiên `cafef.vn` đăng `15/12 20:34`, thu thập `16/12 09:30:49`).
  3. **Có gì mới & Kiểm chứng PIT**: Lúc `10:15` sáng `16/12`, `MARKET_INFO_PIT(10:15)` chỉ trả về `rev = 1` (`1 nguồn` CafeF, chưa lộ 2 bài chiều; còn `SYSTEM_STRICT_PIT(10:15)` trả rỗng vì `analyzed_at = 10:38:57 > 10:15`). Tới `rev = 2` chiều `16/12` (`valid_info_from = 14:10:52`), bổ sung thông số gốc đợt chào bán `12/12/2025` + bối cảnh Chủ tịch Nguyễn Hùng Cường đăng ký mua `5 triệu cp DIG` nâng sở hữu lên `4,59%` `[3523ed67]` và thị giá `DIG` đóng cửa `15/12` ở `8.830 đồng/cp` (đáy `250 phiên`, 9T hoàn thành `40,3%` kế hoạch lãi) `[ce0bfff7]`.
  4. **Các nguồn giống và khác ở đâu**: Khớp số dư `938,81 tỷ` và thực chi trái phiếu `599,56 tỷ`; **lộ điểm vênh ký hiệu** giữa `cafef.vn` (`9b7f9691` ghi mã trái phiếu **`DIC12301`**) và `tinnhanhchungkhoan.vn` (`ce0bfff7` ghi **`DIG12301`**); lệch góc khung sắc thái (`cafef.vn` chấm `neutral` khi đặt cạnh tin Chủ tịch mua vào, `tinnhanhchungkhoan.vn` chấm `negative` khi đặt cạnh LNST quý III `-64,2%` và giá đáy 1 năm).
  5. **Trước đó ra sao (Phép trừ Python 0-token từ `EV-20261215-000041`)**: So với kỳ chốt `12/06/2026` (đã chi `715,09 tỷ`, còn `1.084,47 tỷ` `[7ea2a464]`), trong 6 tháng `DIG` giải ngân thêm **`145,66 tỷ đồng`** (`860,75 - 715,09`).
  6. **Ảnh hưởng mã hay ngành nào**: Thực thể đồng thuận sạch `TICKER:DIG` (`EXCHANGE:HOSE`), ngành `IND_GICS2:QUAN_LY_VA_PHAT_TRIEN_BAT_DONG_SAN`, `CO_PHIEU`, `TRAI_PHIEU` (loại sạch nhiễu `CODE_ONLY` `TICKER:AAH`).

---

### 9.2. Sự kiện thật 2: Vietravel Airlines đổi tên pháp nhân thành Hàng không Phượng Hoàng Việt / Viet Phoenix Air (Cụm mồi `35` — 7 bài báo)

#### A. Cách 1 — Trình bày Theo Bài (Hiện trạng thực tế trên Production Parquet `obt/2`: 7 bài bị xé nát thành 7 `story_id` đơn lẻ, rớt khỏi bảng Tin lan tỏa!)

1. **Bài 1 (`35-seed` — `f5a6458b...`, `vietnambiz.vn`, đăng `18/12 07:58:34`, cào `08:02:08`, phân tích `21/12 16:00:35` — trễ ~80 giờ!)**: `story_id = S16a88195e6b2` (`1 nguồn`), `positive`, `today`, `ek:CORP_ACTION_MA`, thực thể `[UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Vietravel Airlines đổi tên thành Hàng không Phượng Hoàng Việt**
   - `summary`: Vietravel Airlines chính thức đổi tên thành CTCP Hàng không Phượng Hoàng Việt từ ngày 17/12/2026, trong quá trình tái cấu trúc sau khi T&T trở thành cổ đông chiến lược. Doanh nghiệp cũng tăng vốn điều lệ từ 2.250 lên 4.250 tỷ đồng và bổ sung đại diện pháp lý thứ hai. Hãng đặt mục tiêu đội bay khoảng 30 chiếc năm 2027 và mở rộng mạng quốc tế lên 17 đường bay.
   - `citations`: (1) `"Theo thông tin từ Cổng thông tin quốc gia về đăng ký doanh nghiệp, ngày 17/12, CTCP Hàng không Lữ hành Việt Nam (Vietravel Airlines) đã chính thức đổi tên thành CTCP Hàng không Phượng Hoàng Việt, tên viết tắt bằng tiếng Anh là Viet Phoenix Air JSC."`; (2) `"Cùng với thay đổi về tên gọi, hãng hàng không cũng điều chỉnh thông tin người đại diện theo pháp luật. Thay vì một người như trước đây, doanh nghiệp hiện có hai đại diện là ông Đỗ Vinh Quang, Chủ tịch HĐQT và ông Nguyễn Tuấn Anh, Tổng Giám đốc."`; (3) `"Động thái đổi tên đã được doanh nghiệp đề cập từ đầu năm nay, trong bối cảnh Vietravel Airlines triển khai tái cấu trúc..."`.
2. **Bài 2 (`35-3` — `f92c8c9a...`, `cafef.vn`, đăng `18/12 10:03`, cào `10:13:07`, phân tích `21/12 15:47:37`)**: `story_id = Se6ac692f4b6c` (`1 nguồn`), `positive`, `today`, thực thể `[TICKER:VTR, UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Bầu Hiển cho ra đời hãng Hàng không Phượng Hoàng Việt** *(tít giật dễ hiểu lầm là lập hãng bay mới!)*
   - `summary`: Hãng hàng không của gia đình bầu Hiển đổi tên thành Hàng không Phượng Hoàng Việt và tăng vốn điều lệ thêm 2.000 tỷ đồng trước đó hai tuần. Đây là bước tiếp theo sau khi CTCP Du lịch Vietravel thoái vốn và chấm dứt dùng thương hiệu Vietravel.
   - `key_points`: Bổ sung TGĐ làm đại diện pháp luật thứ hai; vốn tăng gần `89%` lên `4.250 tỷ` (gấp `~3,3 lần` cuối 2024); thỏa thuận 50 tàu Airbus ký tháng `9/2026` giao từ `2029`; mục tiêu 30 tàu và 17 đường bay quốc tế cuối `2027`.
   - `citations`: Hai dòng đầu dính link tin liên quan rác của DOM CafeF (`"- 18-12-2026Việt Nam đẩy công trình 4.000 tấn..."`, `"- 18-12-2026Nam A Bank..."`); đoạn 3–4 trích Cổng thông tin quốc gia về ĐKDN ngày `17/12` và 2 người đại diện pháp luật.
3. **Bài 3 (`35-4` — `0d592dee...`, `cafef.vn`, đăng `18/12 10:13`, cào `11:08:22`, phân tích `21/12 15:47:37`)**: `story_id = S7ee1da7c2d96` (`1 nguồn`), `positive`, `today`, thực thể `[UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Hãng hàng không của con trai bầu Hiển chính thức đổi tên**
   - `summary & key_points`: Đổi tên pháp lý thành Hàng không Phượng Hoàng Việt (`Viet Phoenix Air Joint Stock Company`), mạng quốc tế dự kiến 17 đường với `~120 chuyến khứ hồi/tuần`.
   - `citations`: Bổ sung hai mốc lịch sử cụ thể: `"ngày 21/11/2025, Công ty Cổ phần Du lịch Vietravel ban hành nghị quyết thông qua chủ trương chuyển nhượng toàn bộ hơn 18,4 triệu cổ phần..."` và `"ngày 3/12, Vietravel Airlines chính thức nâng vốn điều lệ từ 2.250 tỷ đồng lên 4.250 tỷ đồng. So với mức 1.300 tỷ đồng vào thời điểm cuối năm 2024..."`.
4. **Bài 4 (`35-0` — `a2f7cfc8...`, `vietstock.vn`, đăng `18/12 11:03:59`, cào `11:21:39`, phân tích `21/12 15:42:18`)**: `story_id = S6608ad6d14cd` (`1 nguồn`), `positive`, `this_week`, thực thể `[UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Hãng hàng không của Bầu Hiển chính thức đổi tên**
   - `citations`: Nêu thêm `"website hoạt động của hãng hàng không vẫn chưa thay đổi"`, năm sinh `"Chủ tịch HĐQT Đỗ Vinh Quang (sinh năm 1995), Tổng giám đốc Nguyễn Tuấn Anh (sinh năm 1973)"`, và viết số kiểu Mỹ `"4,250 tỷ đồng"`, `"3.3 lần"`.
5. **Bài 5 (`35-2` — `f3675144...`, `cafef.vn`, đăng `18/12 12:00`, cào `13:49:12`, phân tích `21/12 15:42:17`)**: `story_id = S92f1b9b6f964` (`1 nguồn`), `neutral`, `today`, thực thể `[UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Hãng hàng không của Bầu Hiển đổi tên**
   - `citations`: Dòng 1 dính rác DOM Sun Group; dòng 4 bổ sung dữ kiện riêng: `"Vietravel Airlines đồng thời thu gọn danh mục ngành nghề kinh doanh từ 45 xuống còn 41 ngành, trong đó vận tải hành khách hàng không vẫn là lĩnh vực kinh doanh chính."`.
6. **Bài 6 (`35-1` — `06c93543...`, `cafef.vn`, đăng `18/12 12:27`, cào `12:38:32`, phân tích `21/12 15:42:16`)**: `story_id = S1db0b1be64cd` (`1 nguồn`), `positive`, `this_week`, thực thể `[UNLISTED_ORG:T_AND_T, IND_GICS3:VAN_TAI_HANG_KHONG]`.
   - `title`: **Vietravel Airlines của Chủ tịch Đỗ Vinh Quang đổi tên thành Hàng không Phượng Hoàng Việt, vốn điều lệ 4.250 tỷ đồng**
   - `key_points & citations`: Bổ sung cơ cấu cổ đông chiến lược từ cuối 2024 (`T&T Airlines, T&T SuperPort và Quỹ BVIM`), mốc `24/09/2026` ông Đỗ Quang Vinh rời HĐQT, và cơ cấu 50 tàu Airbus gồm **`20 A220 và 30 A321`**.
7. **Bài 7 (`35-5` — `ae39be21...`, `tinnhanhchungkhoan.vn`, đăng `19/12 19:34:32`, cào `21/12 09:49:42`, phân tích `22/12 00:06:03`)**: `story_id = Sa42b10f2fa40` (`1 nguồn`), `positive`, `this_week`, thực thể chỉ có `[MACRO_GEO:TRUNG_QUOC, MACRO_GEO:DONG_NAM_A]` *(làm rớt hoàn toàn cả `UNLISTED_ORG:T_AND_T` lẫn `IND_GICS3:VAN_TAI_HANG_KHONG`!)*.
   - `title`: **Vietravel Airlines đổi tên thành Viet Phoenix Air**
   - `summary & citations`: Bổ sung lộ trình chuyển tên miền email sang **`flyvpa.vn` từ `31/12/2026`**, hoàn tất đồng bộ nhận diện trong năm `2027`, mở rộng mạng bay Đông Bắc Á (Trung Quốc) và Đông Nam Á.

#### B. Cách 2 — Trình bày Theo Sự Kiện (Gom trọn 7 bài về 1 Hồ sơ Sự kiện duy nhất `EV-20261218-000114`)
1. **Chuyện gì xảy ra**: Theo Giấy chứng nhận đăng ký doanh nghiệp cấp ngày `17/12/2026` trên Cổng thông tin quốc gia về ĐKDN (nguồn chuẩn `S1`), **CTCP Hàng không Lữ hành Việt Nam (`Vietravel Airlines`) chính thức đổi tên pháp nhân thành CTCP Hàng không Phượng Hoàng Việt** (*Viet Phoenix Air Joint Stock Company*, viết tắt **`Viet Phoenix Air JSC`**) — là bước đổi tên pháp nhân hiện hữu sau chuyển giao sở hữu sang nhóm `T&T Group`, **không phải thành lập hãng bay mới** `[f5a6458b, f92c8c9a, 0d592dee, ae39be21]`. Hãng tăng người đại diện theo pháp luật từ `1` lên `2` (Chủ tịch HĐQT Đỗ Vinh Quang, sinh 1995; TGĐ Nguyễn Tuấn Anh, sinh 1973) và thu gọn ngành nghề đăng ký từ `45` xuống `41` ngành `[a2f7cfc8, f3675144]`.
2. **Nguồn nào đưa**: **`7` bài** · **`4` tòa soạn** (`vietnambiz.vn`: 1, `cafef.vn`: 4, `vietstock.vn`: 1, `tinnhanhchungkhoan.vn`: 1) · **`4` nguồn độc lập** (khử 4 bài tự nhân bản của CafeF về đúng 1 phiếu tòa soạn; nguồn mở màn `vietnambiz.vn` lúc `18/12 07:58:34`).
3. **Có gì mới qua các nhịp bổ sung**: Mở màn sáng `18/12` xác nhận đổi tên, 2 đại diện pháp luật và vốn `4.250 tỷ` `[f5a6458b]`; loạt bài trưa `18/12` làm rõ gói 50 tàu Airbus ký `09/2026` gồm **`20 A220 + 30 A321`**, tần suất mục tiêu **`~120 chuyến khứ hồi quốc tế/tuần`**, thu gọn `45 -> 41` ngành và website chưa đổi tên miền `[0d592dee, a2f7cfc8, f3675144, 06c93543]`; cập nhật tối `19/12` bổ sung mốc **đổi tên miền email sang `flyvpa.vn` từ `31/12/2026`** và hoàn tất đồng bộ nhận diện trong năm `2027` `[ae39be21]`.
4. **Các nguồn giống và khác ở đâu**: 4/4 tòa soạn đồng thuận tuyệt đối mọi con số cốt lõi (bộ parser phân nhánh miền báo tự khớp `4,250 tỷ` / `3.3 lần` của Vietstock với `4.250 tỷ` / `3,3 lần` của 3 báo kia); bảng **So tít song song** phơi bày ngay 4 bài giật tít gắn cá nhân (*"Bầu Hiển cho ra đời hãng Hàng không Phượng Hoàng Việt"*) cạnh 3 bài đặt tít chuẩn pháp nhân; 6/7 bài chấm `positive`, riêng `35-2` chấm `neutral` khi nhấn mạnh gánh nặng vốn mua 50 tàu bay.
5. **Trước đó ra sao**: Cuối `2024`, nhóm `T&T Airlines, T&T SuperPort, Quỹ BVIM` trở thành cổ đông chiến lược khi vốn ở mức `1.300 tỷ đồng` `[06c93543]`; ngày `21/11/2025`, `CTCP Du lịch Vietravel` (`TICKER:VTR`) thông qua chuyển nhượng hết `> 18,4 triệu cổ phần` và ngừng cấp thương hiệu `[0d592dee]`; tháng `09/2026` ký thỏa thuận 50 tàu Airbus và ngày `03/12/2026` nâng vốn từ `2.250 tỷ` lên `4.250 tỷ đồng` `[0d592dee, 06c93543]`.
6. **Ảnh hưởng mã hay ngành nào**: Chốt `Core-Consensus Entity Guard` giữ chuẩn `UNLISTED_ORG:T_AND_T` và ngành `IND_GICS3:VAN_TAI_HANG_KHONG` (cứu bài cập nhật `35-5` vốn bị rớt nhãn ngành, đồng thời loại sạch 19 mã `CODE_ONLY` bắt nhầm và chỉ giữ `TICKER:VTR` ở vai trò cổ đông cũ đã thoái hết vốn).
