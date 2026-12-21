# Bàn giao Phiên Vận Hành (Session Handoff)

**Thời điểm:** 2026-12-21 14:55 +07:00
**Nhiệm vụ hoàn tất:** Nghiên cứu và benchmark thực nghiệm 10/10 model OpenCode free tier (`opencode v2.1.2`), triển khai Story `US-062` tích hợp `opencode` làm provider hạng nhất trong `ops_daemon` (`batch: 25`, failover tự động 3 tầng `opencode → agy → openrouter`), vá xác thực sandbox `agy v1.6.0` (`antigravity-unified-session`), deploy production và nghiệm thu đợt thật `W12211443` đạt `100/100 DONE`.

---

## 1. Kết Quả Triển Khai `US-062` (`implemented`) & Tri Thức Đúc Kết

- **`project/src/agent/opencode_runner.py`:**
  - Cập nhật chuỗi model đã đo kiểm: `opencode/hy4-flash-free#none` → `opencode/muse-ember-1.1-free` → `opencode/nemotron-3.5-super-vl-free#none` (≤25 bài) → `opencode/iceman-free` (≤15 bài); hỗ trợ override qua `config/ops.yaml` (`wave.opencode_models`) hoặc biến `OPENCODE_MODELS`.
  - Cô lập chạy `--standalone` trong `cwd` rỗng tạm thời, giãn nhịp khởi động `2,5s` + tự retry 1 lần lỗi startup race, tăng `DEFAULT_TIMEOUT_SECONDS = 300`, phân loại chuẩn `AUTH`/`QUOTA`/`RETRYABLE`/`TIMEOUT` cho `Breakers`, bổ sung rào cấm tiền tố nhóm cũ (`IND_GICS*`, `MACRO_*`) và giới hạn `k`/`ek` vào `INSTRUCTION_GUARD`.
- **`project/src/agent/agy_runner.py`:**
  - `build_sandbox_profile()` tự động sao chép tệp đánh dấu 0-byte `.gemini/antigravity-unified-session` từ host vào sandbox (khắc phục lỗi `agy v1.6.0` báo `Authentication required` trong sandbox từ 17–18/12).
- **`project/src/ops/` (`order.py`, `breakers.py`, `daemon.py`, `commands.py`, `wave_flow.py`, `sentinel.py`) & `scripts/ops_daemon.py`, `config/ops.yaml`:**
  - Mở rộng `PROVIDERS = ("agy", "opencode", "openrouter")` (ADR-0026.D3); failover duyệt toàn bộ chuỗi dự phòng; tự tái gắn provider cho đợt `PARKED` khi đổi `/provider` hoặc `failover == "auto"`; `ops-sentinel` tự fallback sang `opencode` khi `agy` lỗi; cấu hình `wave.runner: opencode`, `wave.batch: 25`.
- **Tri thức nền mới:** `FACT-opencode-free-tier-reasoning-variants-and-agy-v1` (ghi nhận bẫy reasoning mặc định trên OpenCode free tier, hậu tố `#none`, startup stagger `--standalone`, và cơ chế unified-session marker của `agy v1.6.0`).
- **Kiểm định:** `230 passed, 0 failed` (`139` runner/ops/CLI + `91` ops supervision/manual/trace); AST docstring `100.00%`; banned phrases `0` lỗi; `doc lint`: `0` lỗi.

---

## 2. Trạng Thái Production (`21/12 14:54`)

- **Daemon `news-scape-ops`:** Đang sống trên mã mới (`provider: opencode`, `failover: auto`, `batch: 25`, mandate L1 hạn `10/01/2027`), breaker `agy` đã đóng sẵn sàng làm dự phòng.
- **Giải phóng kẹt:** Đã huỷ `W12171140` (kẹt 4 ngày).
- **Nghiệm thu thực tế:**
  - **`W12211443` (`2026-12-18`, `opencode`):** `DONE` — **`100/100` bài nạp DB (`0,0%` hỏng, `TIC` lookup `38/39 = 97%`), đã giao `2026-12-18.xlsx`** (`analyze` 180s + `repair1` 65s + `finish` 58s + `deliver` 34s).
  - **`W12211454` (`2026-12-18`, `opencode`):** Đã tự động mở lúc 14:54 (`100` bài) và đang chạy cuốn chiếu để xả nốt ~1.631 bài chờ (18–21/12).

---

## 3. Việc Cần Theo Dõi Phiên Sau

1. Theo dõi tiến độ xả 1.631 bài chờ (`18–21/12`) và cập nhật `FRA - Data/news` ở khung `15:50` / `17:50` (`python scripts/ops_daemon.py status`).
2. Nếu OpenCode xoay vòng gỡ `hy4-flash-free` hoặc `muse-ember-1.1-free`, chỉ cần cập nhật `wave.opencode_models` trong `project/config/ops.yaml` (không cần sửa mã Python).
3. Nếu muốn đảo lại `agy` làm primary sau khi kiểm chứng ổn định `agy v1.6.0`, chỉ cần chạy `/provider agy confirm` (failover vẫn tự động đỡ sang `opencode` khi `agy` gặp sự cố).
