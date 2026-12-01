---
name: daily-brief-synthesizer
description: Tổng hợp bản tin cuối ngày cá nhân hóa theo watchlist từng user từ dữ liệu Gold, mỗi luận điểm dẫn nguồn article_id để truy vết.
---
# Daily Brief Synthesizer Skill

> **Mục đích:** Hướng dẫn công cụ và Subagent Flash cô đọng dữ liệu Gold trong ngày thành bản tin markdown riêng cho mỗi user thực, neo mọi luận điểm về `article_id`.

## 1. Đầu vào & Gom theo User

- **Nguồn Gold**: Đọc dữ liệu đã ingest trong ngày từ `resolve_db_path()` (`MONOCLE_DATA_DIR/monocle.db`), gồm `agent_outputs`, `l1_outputs`, `cluster_members`, `story_clusters`, `signal_daily`.
- **Trường dùng cho mỗi mục**: `article_id`, `summary`, `key_points`, `implication`, `sentiment`, `time_sensitivity`, `event_kind`, `horizon`, `catalyst_score`, `quant_facts`, `ent_sentiment`, `story_id`, `story_n_sources`.
- **Lọc nhiễu và thực thể**: Mặc định chỉ giữ thực thể `role = primary` có nguồn `BOTH` hoặc `LLM_ONLY`, loại `PR_CSR`, khử trùng theo `story_id`, xếp hạng theo `catalyst_score` và `time_sensitivity`.
- **Runner chuẩn**: Thực thi qua `project/scripts/build_daily_brief.py --date <YYYY-MM-DD|today> --mode auto` (hoặc `llm` / `deterministic`).

## 2. Ràng buộc Danh tính User (Zero Hallucination User Manifest)

1. Đọc `users/subscriptions/manifest.yaml` (và `project/config/entities/manifest.yaml`) để lấy tập user thực được BẬT (hiện tại: `AnPT`).
2. Chỉ sinh brief cho user có trong danh sách bật. Bỏ qua mọi tên ngoài danh sách.
3. Cấm bịa user hư cấu, cấm gộp nhiều user vào một brief.
4. User không có mục nào chạm watchlist trong ngày -> ghi brief với dòng ghi chú `"Không có tin chạm watchlist trong ngày."`, không suy diễn thêm.

## 3. Nhiệm vụ Tổng hợp Bản tin

Với mỗi user thực, sinh một bản tin markdown gồm ba mục:

1. **Điểm nóng theo dõi**:
   - Chọn 3–7 tin trọng yếu nhất chạm watchlist user, ưu tiên `catalyst_score` và `time_sensitivity` cao.
   - Mỗi tin: 1–2 câu súc tích diễn giải cô đọng + số liệu `quant_facts` + hàm ý, kết bằng `(article_id)`.
2. **Roll-up chủ đề vĩ mô**:
   - Gom các tin cùng `MACRO_THEME`, `MACRO_GEO`, `IND_GICS3`, `ASSET_CLASS` thành một nhận định ngắn cho mỗi chủ đề.
   - Mỗi nhận định dẫn kèm các `(article_id)` nguồn cấu thành.
3. **Cần quan sát**:
   - Liệt kê diễn biến có `time_sensitivity` ∈ {`urgent`, `today`} hoặc `horizon = act` đáng theo dõi trong 24 giờ tới.
   - Mỗi dòng nêu mốc cần theo dõi + `(article_id)`.

### Ràng buộc nội dung

- Mỗi luận điểm BẮT BUỘC dẫn nguồn dạng `(article_id)` để truy vết.
- Chỉ dùng số liệu có trong dữ liệu Gold; cấm đưa con số ngoài dữ liệu.
- Chỉ tham chiếu entity thuộc watchlist user.
- Diễn giải cô đọng, không sao chép nguyên văn `summary` Gold.

## 4. Output

Ghi qua `safe_atomic_write` vào `resolve_output_root()/<user>/brief-<date>.md` (mặc định `users/output/<user>/brief-<date>.md`) — một file markdown cho mỗi user.

Cấu trúc:

```markdown
# Bản tin cuối ngày — <user> — <date>

## Điểm nóng theo dõi
- **HPG** [EARN] Số liệu: ... Hàm ý... (<article_id>)

## Roll-up chủ đề vĩ mô
- **Lãi suất**: <nhận định ngắn>. (<article_id>, <article_id>)

## Cần quan sát
- **HPG** (today): <Diễn biến urgent/today + mốc theo dõi>. (<article_id>)
```

## 5. Định nghĩa Hoàn thành (DoD `dod-gatekeeper#brief` — `check_brief_dod`)

- Đủ 4 tiêu đề Markdown bắt buộc (`# Bản tin cuối ngày —`, `## Điểm nóng theo dõi`, `## Roll-up chủ đề vĩ mô`, `## Cần quan sát`).
- Mọi mục luận điểm trích dẫn `(article_id)` có thật trong `ctx["valid_article_ids"]`.
- Không nhắc mã cổ phiếu ngoài `watchlist_codes`.
- Mọi số liệu trọng yếu (>= 3 chữ số) xuất hiện trong bản tin đều nằm trong `ctx["allowed_numbers"]`.
- Không lặp lại nguyên văn `summary` Gold.
- Chỉ sinh brief cho user thực đang bật trong manifest.

## 6. Chế độ I/O

- **Đọc**: `pack_brief_context` truy vấn chỉ đọc từ `resolve_db_path()` và manifest.
- **Ghi**: `safe_atomic_write(..., fallback_on_lock=True)` một file brief cho mỗi user.
- **Điều phối**: Chế độ `auto` ưu tiên LLM (`agy` / `openrouter`), kiểm định qua `check_brief_dod()`, tự động fallback sang `render_deterministic_brief()` nếu LLM lỗi hoặc rớt DoD.

## 7. Khai báo Hệ thống

- **Registry** (`.agents/registry.yaml`): `id: daily-brief-synthesizer`, `class: cognitive`, `status: active`, `model: flash`, `entrypoint: project/scripts/build_daily_brief.py`, `dod_contract: dod-gatekeeper#brief`.
- **Pipeline** (`.agents/pipeline.yaml`): stage `daily_brief`, `needs: [deliver]`, `produces: users/output/<user>/brief-<date>.md`.
- **Định vị deliverable**: Bản tin markdown là deliverable bậc cao bổ sung cho file Excel hiện có (`users/output/<user>/<date>.xlsx`), không thay thế.
