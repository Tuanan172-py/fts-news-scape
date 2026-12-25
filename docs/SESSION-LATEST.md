# Bàn giao Phiên Vận Hành (Session Handoff)

**Thời điểm:** 2026-12-25 15:45 +07:00
**Nhiệm vụ hoàn tất:** Nghiên cứu sâu 7 báo cáo quản trị tin theo sự kiện (`PLN-20261225-0347-event-unit-deep-research`) và triển khai trọn gói Quyết định Chủ dự án `1A, 2A, 3A, 4a–4d, 5A` thành Story `US-063` trên nhánh hợp nhất `feat/chot1-event-foundation` (`0` lời gọi LLM mới, `0` thay đổi `article.contract: v2`).

---

## 1. Kết Quả Triển Khai `US-063` (`implemented`)

- **Hợp nhất 3 tuyến Git:** Hợp nhất sạch `origin/main` + `origin/m3/v3-readiness` (`US-061`) + `origin/dev/us038` (`US-062`) vào nhánh `feat/chot1-event-foundation` trước khi đặt mã Giai đoạn 1.
- **Bậc 0 — Vận hành nền & Hot Lane (`2A`, `0 USD/tháng`):**
  - `project/src/ops/sensors.py`, `daemon.py`, `commands.py`, `project/config/ops.yaml`: Làn nóng trong ngày (`<= 6h`, `hot_batch: 25`, `hot_limit: 50`, `preferred_target_date` ưu tiên tin tươi trước backlog cũ), cảm biến `probe_analysis_lag`, thu hồi an toàn đợt `PARKED` quá hạn (`status='CANCELLED'`, `resume_on_breaker=0`, hoàn `attempt_count` cho bài chưa nạp).
  - `project/src/agent/agy_runner.py`: Tái sử dụng hồ sơ `agy` cố định theo từng khe worker (`agy-worker-slot-<i>`) để tránh nhân bản ~195 MB mỗi batch.
  - `project/scripts/article_tick.py`: Tuân thủ chặt `level == "L0"` và `valid_until` qua `src.ops.order.load_order` (chặn `--analyze` khi `L0`/hết hạn, hoàn tất `--finish` khi `L1`).
  - `project/src/export/publisher.py` & `project/src/core/proclock.py`: Khắc phục `PUB-2` cho phép người dùng chỉnh sửa `.xlsx` trong `subscriptions/` đã qua `vouch`, và thay `os.kill(pid, 0)` trên Windows bằng Win32 `OpenProcess`/`GetExitCodeProcess` chống gửi nhầm `CTRL_C_EVENT`.
- **Bậc 1A — Cụm câu chuyện bền & Bảo hiểm Pháp lý (`3A`, `4a–4d`):**
  - `project/src/pipeline/story_cluster.py`: 5 rào `P1-fixed` trong `is_valid_copy_pair` (loại văn bản pháp lý, từ trái nghĩa pháp lý, mã chứng khoán, số định danh nghị quyết/trái phiếu, số liệu tài chính trọng yếu); quy tắc miền `3A` (miễn gộp mờ CBTT trừ trùng khóa văn bản/trái phiếu cùng tổ chức phát hành & chủ đề thực chất), `4a` (vàng theo thương hiệu/phiên), `4b` (`VN-Index` vs `Khối ngoại`/`Tự doanh`), `4c` (hội nghị đa chủ đề & PR giải thưởng), `4d` (bài tổng hợp đa mã không gộp/bắc cầu); bảo toàn `cluster_id` qua cửa sổ trượt và tính đúng `n_members`.
  - Công cụ bảo trì & bộ mẫu: `project/scripts/maintenance/clean_bad_story_clusters.py` (tách cụm gộp sai và xếp hàng phân tích lại qua `ArticleStore.request_reanalysis`) và `project/scripts/maintenance/prepare_con1_gold_sample.py` (xuất 231 cặp `CON-1` mù nhãn để chuyên viên gán nhãn độc lập).
- **Bậc 2A & 5A — Đầu ra Excel, Cảnh báo Telegram & Plugin `fpts-market-intel v1.2.0` (`5.1`, `5.2`, `5.3`):**
  - `project/src/delivery/user_output.py` & `signals.py`: Thêm sheet đầu tiên `Sự kiện Watchlist` (tóm tắt đầy đủ nhất + cập nhật mới nhất + song song góc nhìn + Core-Consensus entities + `n_independent_sources`), giữ nguyên 15 cột `Watchlist News` (`wb.active`, ẩn bài `copy` cùng ngày kèm `(+k đăng lại)`), đồng bộ `trade_date_of` theo lịch nghỉ lễ HOSE (`trading_calendar.json`).
  - `project/src/ops/watchlist_alerts.py`: Kênh đẩy Telegram chỉ đọc cho người đăng ký watchlist (`NEWS_SCAPE_SUB_TG_TOKEN`, `NEWS_SCAPE_SUB_TG_CHAT_MAP`), chống trùng qua `ops_watchlist_alert_ledger`, trần 5 tin/phiên và cho phép cảnh báo lại khi có đính chính chính thức.
  - `plugins/fpts-market-intel/` (`v1.2.0`, `PRP-20261022` Phương án A): Bộ đệm DuckDB khóa theo `manifest.json` (`lakehouse-cache/3`) + cắt PIT `cutoff` không rò rỉ dữ liệu tương lai, khóa cứng `enable_external_access = false` kết hợp danh sách trắng hàm/bảng cho `sql`, chuẩn hóa `is_enriched`/`is_urgent`/`is_hot`/`share_today`, gộp 12 skill thành 6 skill cốt lõi (`news-timeline`, `news-explain-session`, `news-what-is-hot`, `news-sentiment`, `news-who-is-affected`, `news-morning-brief`).

---

## 2. Bằng Chứng Kiểm Định & Đo Kiểm Thực Tế

- **Kiểm thử tự động:** `78/78 passed` trên Python 3.13 (`DuckDB` + `Stage 1` + `Plugin` + `Story Cluster`), `99/99 passed` trên venv (`Stage 1` + `article_tick` + `ops_core` + `story_cluster`), `21/21` `AUTOMATION_CLIS` `--help` chạy sạch qua pipe.
- **Chất lượng mã & tài liệu:** `400` tệp Python hợp lệ AST 100%, `0` thiếu public docstring, `0` từ cấm Rule 06, `doc lint` `0` lỗi, phản biện độc lập qua subagent `breaker` (4 `BLOCKER` + 4 `NIT` đã xử lý trọn vẹn).
- **Benchmark Lakehouse thật (`FRA - Data/news`, `80.355` bài):**
  - `status` ấm từ bộ đệm DuckDB: **`107.367 ms → 1.254 ms` (nhanh gấp `85,6x`)**.
  - `buzz --universe vn30 --top 3` ấm: **`800 ms` (nhanh gấp `33,7x` so với mốc 27 giây cũ)**.

---

## 3. Việc Vận Hành Kế Tiếp (Tùy Chọn Theo Lịch Chủ Dự Án)

1. Chạy thử chế độ xem trước rồi áp dụng dọn cụm lịch sử bị gộp sai trên `C:\data\news-scape\monocle.db` khi daemon tạm nghỉ:
   `python scripts/maintenance/clean_bad_story_clusters.py --dry-run` → `--apply`.
2. Xuất bảng chấm mù 231 cặp `CON-1` cho 2 chuyên viên phân tích trước khi xét cổng lên Chốt 2 (`Bậc 1B/2B`):
   `python scripts/maintenance/prepare_con1_gold_sample.py`.
3. Cấu hình `NEWS_SCAPE_SUB_TG_TOKEN` và `NEWS_SCAPE_SUB_TG_CHAT_MAP` trong môi trường hệ thống nếu muốn kích hoạt đẩy cảnh báo Telegram Watchlist tự động (`Bậc 5A`).
