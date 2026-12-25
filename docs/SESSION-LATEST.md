# Bàn giao Phiên Vận Hành (Session Handoff)

**Thời điểm:** 2026-12-25 17:15 +07:00
**Nhiệm vụ hoàn tất:** Triển khai trọn gói Quyết định Chủ dự án `1A, 2A, 3A, 4a–4d, 5A` (Story `US-063`, `0` lời gọi LLM mới, giữ nguyên `article.contract: v2` và `OBT_SCHEMA = "obt/2"`), tách nhánh tích hợp tuyến tính riêng cho máy chủ **`origin/feat/us063-on-dev-us038`** cách ly tuyệt đối khỏi các nhánh tích hợp Monorepo `fpa-toolkit`, kèm Runbook thực thi chuẩn cho Agent phiên máy chủ.

---

## 0. CHỈ DẪN BẮT BUỘC CHO AGENT PHIÊN MÁY CHỦ (`C:\src\news-scraper`)

- **Runbook thực thi từng bước (Steps + Lệnh kiểm tra + Rollback):** Đọc và làm đúng thứ tự tại [`project/docs/operations/server-integration-for-us-063-with-monorepo-branch.md`](../project/docs/operations/server-integration-for-us-063-with-monorepo-branch.md) (`RB-server-integration-for-us-063-with-monorepo-branch`) và [`docs/knowledge/facts/monorepo-one-way-sync-and-server-branch-isolation.md`](knowledge/facts/monorepo-one-way-sync-and-server-branch-isolation.md) (`FACT-monorepo-one-way-sync-and-server-branch-isolation`).
- **Nhánh DUY NHẤT dùng để đưa lên `dev/us038` trên máy chủ:** **`origin/feat/us063-on-dev-us038`** (nhánh con tuyến tính tách trực tiếp từ `origin/dev/us038` @ `9a76ffe`, dùng `git merge --ff-only`, `0` tổ tiên từ `main` hay `m3/v3-readiness`, giữ nguyên `OBT_SCHEMA = "obt/2"` và giữ nguyên các dòng `.gitignore` cục bộ `.agents/teamwork/`).
- **CẤM TUYỆT ĐỐI chạm hoặc merge ngược các nhánh đang trong giai đoạn tích hợp Monorepo `fpa-toolkit`:**
  1. **KHÔNG** merge `origin/feat/chot1-event-foundation` trực tiếp vào `dev/us038` trước mốc M3 (nhánh này là bản tham chiếu hợp nhất sẵn 3 luồng `main` + `m3/v3-readiness` + `dev/us038` dành riêng cho kỳ mở M3 sau này).
  2. **KHÔNG** merge `origin/main` (`5c1ff9f`) hoặc `origin/import/clean-*` (`82793aa`, `f1d655c`, `c99f755`, `e925b6b`) ngược vào `dev/us038` (bất biến một chiều `PLN-20261123-1510.D2`).
  3. **KHÔNG** ghi đè, rebase hay push vào `origin/main`, `origin/import/clean-*`, `origin/task/monorepo-satellite-init` (`5703464`), `origin/m3/v3-readiness` (`5b1491f`), `origin/research_spearhead_financial_toolkit` (`c28829b`), `origin/dev/us049-codebase-modularization` (`cabd419`), và `origin/feat/nextgen-gemini-model-workflow` (`9f4b3f6`).

---

## 1. Kết Quả Triển Khai `US-063` (`implemented`)

- **Bậc 0 — Vận hành nền & Hot Lane (`2A`, `0 USD/tháng`):**
  - `project/src/ops/sensor.py`, `lanes.py`, `probes.py`, `daemon.py`, `commands.py`, `wave_flow.py`, `project/config/ops.yaml`: Làn nóng trong ngày (`<= 6h`, `hot_batch: 25`, `hot_limit: 50`, `preferred_target_date` ưu tiên ngày có tin tươi trước backlog cũ), cảm biến `probe_analysis_lag`, thu hồi an toàn đợt `PARKED` quá hạn (`status='CANCELLED'`, `resume_on_breaker=0`, hoàn `attempt_count` cho bài chưa nạp).
  - `project/src/agent/agy_runner.py`: Tái sử dụng hồ sơ `agy` cố định theo từng khe worker (`pool_article-processor_<hash>_s<slot>`) tránh phình ~195 MB mỗi batch.
  - `project/scripts/article_tick.py`: Tuân thủ chặt `level == "L0"` và hạn `valid_until` qua `src.ops.order.load_order` (chặn `--analyze` khi `L0`/hết hạn, tự chạy `--finish` khi `L1`).
  - `project/src/export/publisher.py` & `project/src/core/proclock.py`: Xử lý `PUB-2` cho `.xlsx` người dùng đã được manifest ngày `vouch`, và thay `os.kill(pid, 0)` trên Windows bằng Win32 `OpenProcess`/`GetExitCodeProcess`.
- **Bậc 1A — Cụm câu chuyện bền & Bảo hiểm Pháp lý (`3A`, `4a–4d`):**
  - `project/src/pipeline/story_cluster.py`: 5 rào `P1-fixed` trong `is_valid_copy_pair`; quy tắc miền `3A` (miễn gộp mờ CBTT trừ trùng khóa văn bản/trái phiếu của cùng tổ chức phát hành & khớp từ khóa chủ đề thực chất `_legal_subject_overlap`), `4a` (vàng theo thương hiệu/phiên), `4b` (`VN-Index` vs `Khối ngoại`/`Tự doanh`), `4c` (hội nghị đa chủ đề & PR giải thưởng), `4d` (bài tổng hợp đa mã không gộp/bắc cầu); bảo toàn `cluster_id` qua cửa sổ trượt và tính đúng `n_members`.
  - Công cụ bảo trì: `project/scripts/maintenance/clean_bad_story_clusters.py` và `project/scripts/maintenance/prepare_con1_gold_sample.py`.
- **Bậc 2A & 5A — Đầu ra Excel, Cảnh báo Telegram & Plugin `fpts-market-intel v1.2.0` (`5.1`, `5.2`, `5.3`):**
  - `project/src/delivery/user_output.py` & `project/src/analytics/signals.py`: Thêm sheet đầu tiên `Sự kiện Watchlist` (index `0`) cạnh 15 cột `Watchlist News` (`wb.active`, ẩn bài `copy` cùng ngày kèm `(+k đăng lại)`), đồng bộ `trade_date_of` theo lịch nghỉ lễ HOSE (`trading_calendar.json`).
  - `project/src/ops/watchlist_alerts.py`: Kênh đẩy Telegram chỉ đọc cho người đăng ký watchlist (`NEWS_SCAPE_SUB_TG_TOKEN`, `NEWS_SCAPE_SUB_TG_CHAT_MAP`), chống trùng qua `ops_watchlist_alert_ledger` (trần 5 tin/phiên, giữ an toàn watermark khi gửi lỗi).
  - `plugins/fpts-market-intel/` (`v1.2.0`, `PRP-20261022` Phương án A): Bộ đệm DuckDB khóa theo `manifest.json` (`lakehouse-cache/3`) + cắt PIT `cutoff` trên cả `stories` và `raw_articles`, khóa cứng `SET enable_external_access = false` + danh sách trắng hàm/bảng cho `sql`, chuẩn hóa `is_enriched`/`is_urgent`/`is_hot`/`share_today`/`check-env`, gộp 12 skill xuống 6 skill cốt lõi.

---

## 2. Bằng Chứng Kiểm Định & Đo Kiểm Thực Tế

- **Kiểm thử tự động:** `78/78 passed` trên Python 3.13 (`DuckDB` + `Stage 1` + `Plugin` + `Story Cluster`), `99/99 passed` trên venv (`Stage 1` + `article_tick` + `ops_core` + `story_cluster`), `21/21` `AUTOMATION_CLIS` `--help` chạy sạch qua pipe.
- **Chất lượng mã & tài liệu:** `400` tệp Python hợp lệ AST 100%, `0` thiếu public docstring, `0` từ cấm Rule 06, `doc lint` `0` lỗi, phản biện độc lập `breaker` đạt **`PASS`**.
- **Benchmark Lakehouse thật (`FRA - Data/news`, `80.355` bài):** `status` ấm **`107.367 ms → 1.254 ms` (`85,6x`)**; `buzz --universe vn30 --top 3` ấm **`800 ms` (`33,7x` so với mốc 27 giây cũ)**.
