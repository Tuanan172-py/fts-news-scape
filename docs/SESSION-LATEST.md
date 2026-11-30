# Bàn giao Phiên Vận Hành (Session Handoff)

**Thời điểm:** 2026-11-30 11:08 +07:00
**Nhiệm vụ hoàn tất:** Kiểm toán toàn bộ quy trình `ops_daemon` & gói subscription `agy`, khắc phục triệt để 6 lỗ hổng vận hành (`US-061`), dọn 42,09 GiB rác `agy_profiles`/`agy_work`, vệ sinh `ops_article_attempts`, và hoàn tất backfill toàn bộ tin cuối tuần (`28–29/11/2026`).

---

## 1. Kết Quả Triển Khai `US-061` & Tri Thức Đúc Kết

- **Story `US-061` (`implemented`):**
  1. `project/src/agent/agy_runner.py`: sửa đường dẫn và schema `hooks.json` sang `<profile>/.gemini/config/hooks.json` kèm `zero_tool_deny.json` (`type`/`cat`) — đã chứng minh trên `agy.exe` thật nạp `loaded 1 named hooks from 1 hooks.json file(s)`; tự động dọn `work_dir` và `profile_dir` sau mỗi lô (chỉ giữ `profile_dir` khi `VIOLATION`), thêm `cleanup_stale_profiles()`; giữ nguyên `Resets in <duration>` / `spending limit reached` và bỏ qua vòng lặp retry 15s vô ích khi gặp trần quota dài.
  2. `project/src/ops/breakers.py` & `project/src/ops/config.py`: thêm `parse_reset_minutes()` và backoff có trần `quota_max_open_minutes` (`240` phút trong `ops.yaml`), chặn bão thử lại 15 phút suốt đêm.
  3. `project/src/ops/store.py` & `project/src/ops/wave_flow.py`: thêm `prune_completed_attempts()`, truyền `detail` vào `Breakers.record()`, bỏ ghi `agent_metrics` cho đợt `PARKED` chờ breaker (`resume_on_breaker=True`), và tự cắt các bài đã đạt `dod_pass=1` khỏi `ops_article_attempts` sau mỗi đợt `DONE` (giữ nguyên bộ đếm bài hỏng).
  4. `project/config/ops.yaml`: nâng `research_publish.stale_hours` từ `12` lên `18` (phủ khoảng nghỉ đêm `17:50→07:50` và `15:50→07:50`, chấm dứt cảnh báo đỏ giả `probe.research.failed`).
- **Tri thức nền mới:** `FACT-agy-keyring-clobber-by-stale-cli-process-and` (ghi nhận cơ chế chia sẻ Windows Credential Manager `gemini:antigravity` và lỗi tiến trình `agy.EXE` cũ ghi đè keyring mỗi giờ).
- **Kiểm định:**
  - Targeted ops + runner: `139 passed`.
  - Full suite (`NEWS_SCAPE_PRODUCTION_HOST=""`): `1209 passed, 21 skipped, 0 failed`.
  - AST docstring linter: `100.00%` coverage (`src/agent` & `src/ops`); banned phrase scanner: `0` lỗi; `doc lint`: `0` lỗi; `audit --codebase`: AST `376/376` hợp lệ, `0` từ cấm.

---

## 2. Dọn Dẹp Live & Trạng Thái Production (`30/11 11:08`)

- **Dọn đĩa:** xóa `4.005` thư mục `agy_profiles` (`42,00 GiB`) + `4.006` thư mục `agy_work` (`96,7 MiB`), `0` lỗi; dung lượng trống ổ `C:` tăng từ `53,13 GiB` → `94,03 GiB`.
- **Vệ sinh `ops_article_attempts` (`C:\data\news-scape\ops.db`):** cắt từ `60.236` dòng (`21.303` dòng `attempts >= 2`) xuống còn `6` dòng thực sự chưa qua DoD; thời gian đo sensor giảm từ `2 ph 36 s` xuống `20 s`.
- **Backfill cuối tuần:**
  - `28/11/2026`: `0` bài chờ (`W11300955` DONE; `2026-11-28.xlsx` đã cập nhật; `part-20261128.parquet` = `572` bài).
  - `29/11/2026`: `0` bài chờ (`W11290725`, `W11300957`, `W11301023`, `W11301030`, `W11301038`, `W11301044` đều DONE 100%; `2026-11-29.xlsx` đã cập nhật; `part-20261129.parquet` = `458` bài).
  - `30/11/2026`: `W11301046` & `W11301053` (`200/200` DONE); `FRA - Data/news` đã lên `date_to: 2026-11-30` (`updated_at: 2026-11-30T10:51:15+07:00`).

---

## 3. Việc Cần Operator Xử Lý Ngay (Chấm Dứt Ghi Đè Keyring Hàng Giờ)

1. Đóng tiến trình `agy.EXE` tương tác cũ (`PID 27036`, mở từ `26/11 08:55`, đang đăng nhập `tuanan9961172@gmail.com` đã hết hạn mức và cứ phút `:56:34` mỗi giờ lại ghi đè Windows Credential Manager):
   ```powershell
   Stop-Process -Id 27036
   ```
2. Đảm bảo tài khoản đang đăng nhập là `tuananan111@gmail.com` (mở `agy` kiểm tra nếu cần rồi đóng ngay), sau đó mở khóa breaker:
   ```powershell
   Set-Location C:\src\news-scraper\project; & "C:\venvs\news-scape\Scripts\python.exe" scripts/ops_daemon.py send /reset agy
   ```
3. Giữ nguyên lộ trình M2/M3 `article-compact-v3` (`import/clean-20261126` `e925b6b`, chờ M2 từ `fpa-toolkit`).
