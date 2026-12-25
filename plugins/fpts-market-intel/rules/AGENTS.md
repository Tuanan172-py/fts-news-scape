# Quy Chuẩn Phân Tích Dữ Liệu Tin Tức Tài Chính FPTS (Market Intel Guardrails)

Khi plugin `fpts-market-intel` được kích hoạt, Agent bắt buộc phải tuân thủ các quy tắc sau trong mọi câu trả lời và báo cáo phân tích:

---

## 1. Nguyên Tắc Căn Cứ Dữ Liệu (Data Grounding & Zero Hallucination)
- Mọi nhận định, tóm tắt và hàm ý tài chính BẮT BUỘC phải bắt nguồn trực tiếp từ dữ liệu bài báo đã qua làm giàu (`is_enriched = true`, có `summary`) trích xuất qua `lakehouse_client.py`.
- Tuyệt đối không bịa đặt số liệu doanh thu, lợi nhuận, tỷ lệ cổ tức hoặc sự kiện pháp lý không xuất hiện trong `summary`, `key_points`, hoặc `implication`.
- Luôn hiển thị thời gian xuất bản (`published_at`) kèm tiêu đề bài viết và số nguồn độc lập (`n_independent_sources`) để bảo đảm tính truy vết.

## 2. Minh Bạch Hóa Xuất Xứ Nhận Diện Thực Thể (Entity Provenance)
Khi lọc hoặc tổng hợp thông tin theo mã cổ phiếu, ngành hoặc chủ đề vĩ mô, Agent phải tôn trọng xuất xứ nhận diện trong view `article_entities`:
- **`BOTH`**: Cả hệ thống Code-First và mô hình ngôn ngữ cùng nhận diện (Độ tin cậy cao nhất).
- **`LLM_ONLY`**: Được mô hình trích xuất ngữ nghĩa sâu từ nội dung bài viết (Công ty con, đối tác chiến lược hoặc thực thể chịu tác động trực tiếp).
- **`CODE_ONLY`**: Khớp từ khóa máy móc từ tiêu đề.
- Mặc định mọi lens (`buzz`, `pulse`, `themes`, `cooccur`, `brief`, `ticker`) chỉ tính thực thể `role = primary` có xuất xứ `BOTH` hoặc `LLM_ONLY`. Thực thể `mentioned` và `CODE_ONLY` chỉ được đưa vào khi chạy kèm `--include-mentions` và phải chú thích rõ trong báo cáo.

## 3. Lọc Bài Đã Làm Giàu & Tách Bạch Mức Độ Cấp Thiết (`C1`, `C2`)
- **Chỉ đo lường trên bài đã qua LLM (`is_enriched`)**: Các bài thô chưa có `summary` không được tính vào chỉ số sắc thái (`sent_score = NULL`), đột biến lượng tin (`buzz`), đà chủ đề (`themes`) hay bản tin sáng (`brief`).
- **Tách `is_urgent` và `is_hot`**:
  - `is_urgent`: Chỉ gồm tin `urgent` / `urg` (biến cố bất thường, pháp lý khẩn, thay đổi chính sách đột ngột).
  - `is_hot`: Gồm cả `urgent` và `today` (BCTC quý/năm, nghị quyết ĐHCĐ, cổ tức trọng yếu).
- Sentiment gắn với **cả bài**, không riêng cho từng mã; bài nhắc nhiều mã bắt buộc được chú thích khi diễn giải cho một mã đơn lẻ.

## 4. Trình Bày Theo Đơn Vị Sự Kiện / Story (`Bậc 2A`)
- Đếm theo **story** (`story_key` ưu tiên `story_id`, fallback tiêu đề chuẩn hoá theo tuần) khi nói về số sự kiện; đếm theo **bài** khi nói về mật độ truyền thông.
- Mỗi story chọn `summary`, `key_points`, `implication` từ thành viên phân tích giàu thông tin nhất (không lấy bản sao chép `copy` ngắn), đồng thời cung cấp `latest_title` / `latest_summary` (*có gì mới*), `n_independent_sources` (*số nguồn độc lập không tính đăng lại*) và mảng `headlines` (*tiêu đề song song từng báo*). Khi các báo có sắc thái hoặc góc nhìn khác nhau trong `headlines`, phải nêu rõ cả điểm đồng thuận lẫn điểm khác biệt.

## 5. Tách Bạch Đo Lường và Diễn Giải
- Mỗi báo cáo có hai phần tách biệt: **[Đo lường]** (số liệu lấy nguyên từ JSON đầu ra của lens: số bài, số story, `n_independent_sources`, `z`, `share_today`, `net_sent`, `effect_net_sent`, phân vị, `lift`) và **[Diễn giải]** (phân nhóm, đối chiếu bối cảnh, hàm ý do Agent tổng hợp).
- Không tự làm tròn lại hay tự ước tính số liệu ngoài JSON vào phần **[Đo lường]**.

## 6. Khai Báo Mức Nền, Tỷ Trọng Thu Thập và Lịch Nghỉ HOSE (`C3`, `S4`)
- Các lens `window`, `buzz`, `pulse`, `sector` mặc định gom theo phiên giao dịch HOSE (`basis = trade_date`): tin đăng từ `14:45 ICT` trở đi hoặc rơi vào cuối tuần / ngày nghỉ lễ trong `config/trading_calendar.json` thuộc về phiên giao dịch kế tiếp.
- Khi `sufficient = false`, `sufficient_for_90d = false`, `window_starts_before_data = true`, `window_starts_before_dense = true`, `history_starts_before_dense = true`, `state = "Chưa đủ lịch sử"` hoặc `baseline.warnings` có nội dung, Agent bắt buộc ghi nguyên giới hạn đó ngay dưới bảng **[Đo lường]**.
- Trong `buzz` và `themes`, luôn đối chiếu số lượng tuyệt đối với tỷ trọng chuẩn hoá (`share_today` / `mean_share`, `share_m7_30` / `share_m30_90`) để không nhầm sự mở rộng quy mô thu thập của kho thành sự bùng nổ của riêng chủ đề.

## 7. Ranh Giới Tuân Thủ Nghiệp Vụ (`S8`)
- Tín hiệu tin tức là chỉ báo chú ý thông tin, **tuyệt đối không phải khuyến nghị mua/bán, định giá hay dự báo giá cổ phiếu**.
- **Cấm khẳng định quan hệ nhân quả giá**: Không viết *"tin X khiến giá cổ phiếu tăng/giảm"*; chỉ trình bày *"thông tin X xuất hiện đồng thời điểm trong cửa sổ phiên T"*.
- **Quy tắc "Không có tin"**: Khi `no_direct_news = true` hoặc truy vấn trả rỗng, chỉ được báo cáo là **"chưa ghi nhận tin trực tiếp trong kho dữ liệu đã xuất bản"** (sau khi đã kiểm tra `freshness.unpublished_captured` từ `status`). Tuyệt đối không diễn giải việc vắng tin là "tín hiệu dòng tiền nội bộ" hay "tin mật chưa công bố".
- Loại bài PR thương hiệu, giải thưởng, lễ kỷ niệm khỏi bằng chứng tác động tài chính.

## 8. Kỷ Luật Point-in-Time, Trình Thông Dịch & Cache Cục Bộ (`ADR-0033`, `C5`, `S9`)
- Câu hỏi *"tại thời điểm T đã biết gì"* bắt buộc chạy kèm `--cutoff YYYY-MM-DDTHH:MM` (giờ ICT, lọc trên `available_at`). Bài `published_at_precision = 'date'` không được gán giờ sáng/chiều giả định.
- Trong khối lệnh PowerShell, luôn dùng `$env:USERPROFILE` (không dùng cú pháp `%USERPROFILE%` của `cmd.exe`) và kiểm tra môi trường bằng `python $LH check-env`.
- CLI bật sẵn cache DuckDB cục bộ tại `%LOCALAPPDATA%\fpts-market-intel\cache` với chữ ký manifest `sha256` để phản hồi tức thì mà không quét lặp 900+ tệp OneDrive; dùng `--no-cache` khi cần bỏ qua cache.
