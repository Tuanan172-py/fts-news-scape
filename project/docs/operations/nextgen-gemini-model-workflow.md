# Runbook — Quy Trình Ứng Dụng Mô Hình Gemini Thế Hệ Mới

- **Loại tài liệu:** hướng dẫn thao tác (how-to).
- **Đối tượng:** người vận hành và kỹ sư pipeline.
- **Cập nhật:** 2026-11-27
- **Quyết định liên quan:** ADR-0011, ADR-0017, ADR-0026, ADR-0028, ADR-0032

## 1. Mục đích

Chuẩn hóa quy trình đánh giá, kiểm chứng bộ vàng, triển khai cuốn chiếu (`legacy -> canary -> nextgen`) và hoàn tác khi chuyển dịch các tác vụ LLM từ `gemini-3.8-flash-low` sang dòng Gemini 4 (`gemini-4-hydrogen`, `gemini-4-neon`) mà không làm gián đoạn daemon đang chạy và không gây xung đột merge trong giai đoạn đồng bộ `fpa-toolkit` (M1–M3).

## 2. Nguyên tắc cách ly xung đột khi đang merge vào `fpa-toolkit`

Toàn bộ chính sách mô hình và công cụ đo nằm trong tệp riêng biệt, không chạm vùng tệp đang đồng bộ giữa `dev/us038`, `m1/us058-v3` và `fpa-toolkit/main`:

| Tệp của quy trình này | Trạng thái | Ghi chú cách ly xung đột |
| :--- | :---: | :--- |
| `project/config/models.yaml` | Mới | Tách riêng khỏi `config/ops.yaml` (vùng `article.contract` của `m1/us058-v3`). Mặc định `rollout_mode: legacy`. |
| `project/src/agent/model_policy.py` | Mới | Không sửa `agy_runner.py`, `article_contract.py`, `prefix.py` hay `src/ops/config.py`. |
| `project/scripts/model_benchmark.py` | Mới | Công cụ đo A/B cô lập riêng, không chạm `v3_cost_sample.py`. |
| `project/src/ops/sentinel.py` | Sửa nhỏ | Không nằm trong diff `m1/us058-v3` hay `fpa-toolkit`. |
| `project/src/ops/wave_flow.py` | Sửa nhỏ | Không nằm trong diff `m1/us058-v3` hay `fpa-toolkit`; giữ nguyên lệnh cũ khi `rollout_mode: legacy`. |
| `project/scripts/article_run.py` | Sửa nhỏ | Chỉ thêm cờ `--model`, `--model-profile`, `--repair-round` cách xa các hunk v3 ≥180 dòng. |
| `docs/INDEX.md`, `docs/decisions/*`, `docs/stories/*` | **Không chạm** | Tránh đụng độ đánh số ADR/US và xung đột `docs/INDEX.md` trước khi M2/M3 hợp nhất xong. |

## 3. Điều kiện tiên quyết

- Môi trường Python ở `C:\venvs\news-scape`. Mọi lệnh chạy với thư mục hiện tại là `project/`.
- Tuyệt đối không ghi kết quả benchmark vào `C:\data\news-scape`. Công cụ `model_benchmark.py` tự chặn nếu `--out` nằm trong thư mục dữ liệu thật.
- Kiểm tra breaker của `agy` đang `CLOSED` trên `ops.db` (chỉ đọc) trước khi chạy benchmark để không cạnh tranh quota khi daemon gặp sự cố.

## 4. Quy trình 4 giai đoạn

### Giai đoạn 0 — Kiểm tra chính sách & hạ tầng (0 token)

```powershell
cd project
& "C:\venvs\news-scape\Scripts\python.exe" scripts/model_benchmark.py inspect --profile nextgen --check-agy
& "C:\venvs\news-scape\Scripts\python.exe" scripts/model_benchmark.py preflight
```

Kiểm tra các bất biến bắt buộc:
- Không có mô hình `gemini-pro-orchestrator*` ở các vai trò Zero-Tool (`article_processor_*`, `ops_sentinel`).
- Cảnh báo hạn tăng giá (`price_cliff_upcoming:gemini-3.8-flash-low:2027-01-01`).
- Kiểm tra tách họ model (cross-family QA) giữa `article_processor` và `adversarial_verifier`.

### Giai đoạn 1 — Spike 0 đo A/B cô lập (dữ liệu thật, chỉ đọc DB)

Chạy so sánh nhiều nhánh trên cùng tập bài phân tầng (ghi hoàn toàn ra `%TEMP%`):

```powershell
& "C:\venvs\news-scape\Scripts\python.exe" scripts/model_benchmark.py bench `
  --limit 50 `
  --arm gemini-3.8-flash-low:50 `
  --arm gemini-3.8-flash-low:25 `
  --arm gemini-4-hydrogen-low:25 `
  --arm gemini-4-hydrogen-medium:25 `
  --out "$env:TEMP\news-scape-spike0"
```

Chạy cổng đánh giá tự động trên kết quả đo:

```powershell
& "C:\venvs\news-scape\Scripts\python.exe" scripts/model_benchmark.py gate `
  --summary "$env:TEMP\news-scape-spike0\bench_summary.json" `
  --candidate gemini-4-hydrogen-low:25
```

Tiêu chí đỗ cổng (`config/models.yaml::promotion_gates`):
- Tỷ lệ hợp lệ lượt đầu `>= 90%`, tỷ lệ thiếu bài `<= 2%`, tỷ lệ lỗi domain `<= 5%`.
- Tổng token mỗi bài hợp lệ `<= 1,35x` baseline (tính đủ `thinking_tokens` nằm trong `output_tokens`).
- Đạt cổng bộ vàng 30 bài `provider_conformance.py` (ADR-0017 D7) với biên độ `<= 0,05` ở `agree_sn`, `agree_ts`, `tic_f1`.

### Giai đoạn 2 — Chuyển thử nghiệm `canary` (rủi ro thấp)

Sau khi M2/M3 đồng bộ xong và Operator duyệt ADR cập nhật `ADR-0011`/`ADR-0017`/`ADR-0028`:
1. Chuyển `rollout_mode: canary` trong `project/config/models.yaml` (hoặc thử 1 đợt tay với `--model-profile canary`):
   - `wave.batch` tự động hạ `50 -> 25`.
   - `ops-sentinel` chuyển sang `gemini-4-hydrogen-medium`.
   - Lượt đầu `article-processor` giữ `gemini-3.8-flash-low` (`batch=25`); vòng vá 1/2 leo thang sang `gemini-4-hydrogen-low` / `-medium`.
2. Theo dõi tối thiểu **5 sóng liên tiếp sạch (`DONE`, độ phủ `>= 95%`, breaker `CLOSED`)**.

### Giai đoạn 3 — Chuyển hoàn chỉnh `nextgen`

Đổi `rollout_mode: nextgen` trong `project/config/models.yaml` ngoài các khung `flush_windows` (`07:15–07:45`, `08:15–08:40`, `12:15–12:45`, `15:15–15:45`, `17:15–17:45`):
- `article_processor_v2` / `v3`: `gemini-4-hydrogen-low`, `batch=25`, leo thang repair vòng 2 sang `gemini-4-hydrogen-medium`.
- `ops_sentinel` / `daily_brief_synthesizer`: `gemini-4-hydrogen-medium`.
- `entity_curator` / `market_intel_standard`: `gemini-4-hydrogen-high`.
- `market_intel_deep`: `gemini-4-neon-medium`.
- `adversarial_verifier` / `harness_auditor`: `gemini-4-neon-high` (ưu tiên `claude-sonnet-5-5-medium` khác họ cho QA offline).

## 5. Khắc phục sự cố & Hoàn tác tức thì (Rollback)

- **Điều kiện hoàn tác:** 2 sóng liên tiếp lỗi, tỷ lệ DoD `< 90%`, hoặc breaker `agy` mở liên tục vì quota `QUOTA_429`.
- **Thao tác 1 bước (0 sửa mã):** Đổi `rollout_mode: legacy` trong `project/config/models.yaml` (hoặc đặt biến môi trường `NEWS_SCAPE_MODEL_PROFILE=legacy`).
- Hệ thống lập tức quay về `gemini-3.8-flash-low`, `batch=50`, giữ nguyên toàn bộ dữ liệu đã nạp nhờ tem `model_used` trong `agent_outputs` và `l1_outputs`.
