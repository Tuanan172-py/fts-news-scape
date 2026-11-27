# ADR 0023 — Đồ thị Tri thức Tài chính, chặn hình thái ở `IntentResolver` và cổng kiểm định hệ quả ngữ nghĩa

- **Loại tài liệu:** giải thích (explanation), ghi lại một quyết định.
- **Ngày:** 2026-11-27
- **Trạng thái:** accepted
- **Lane:** high-risk (nâng cấp `entities.py`, `intent_resolve.py`, `kg_resolver.py`, `inherit.py`, `story_cluster.py`, `dod.py`)
- **Story:** US-040
- **Kế thừa:** ADR 0003, ADR 0010, ADR 0016, ADR 0017.

## 1. Bối cảnh

Kiểm toán tầng nhận diện thực thể, cụm hoá câu chuyện và cổng DoD phát hiện bốn điểm mù:

| Điểm mù | Hiện trạng và tác hại |
|---|---|
| `IntentResolver` bỏ qua rào cản hình thái | `IntentResolver._lookup` tra thẳng chuỗi bỏ dấu mà không gọi `_blocked_by_morphology` hay `_blocked_by_context`. Các từ như `"Mỹ"` trong `"Mỹ Đình"` hoặc `"Nước"` trong `"trong nước"` lọt qua dưới nhãn `LLM_ONLY`. |
| Thiếu liên kết lãnh đạo, dự án và chuỗi giá trị | Nhóm `PER` chưa có bộ phân giải về mã cổ phiếu. Các dự án lớn, công ty con chưa niêm yết và cú sốc chi phí đầu vào chưa được ánh xạ tất định. |
| Lệch tiêu đề khi kế thừa bài chép | `apply_inheritance()` chép nguyên danh sách thực thể tiêu đề của bài gốc sang bài `copy` dù tiêu đề bài chép đã đổi. |
| Khoảng trống hệ quả ngữ nghĩa ở `dod.py` | Trích dẫn theo chỉ số đoạn luôn khớp chuỗi con nguyên văn do cấu trúc. Tuy nhiên `dod.py` chưa kiểm tra số liệu bịa đặt, trích dẫn lệch đoạn hoặc câu sao chép sửa vài từ. |

## 2. Quyết định

1. **Chặn hình thái đa vị trí.** Bổ sung `strip_legal_affixes()` và `EntityRegistry.is_blocked_surface()` trong `project/src/agent/entities.py`. Hàm kiểm tra mọi vị trí xuất hiện và chỉ chặn khi mọi vị trí đều vi phạm.
2. **Đồ thị Tri thức Tài chính (`FinancialKG`).** Khai báo `project/config/entities/knowledge_graph.yaml` và `project/src/agent/kg_resolver.py`. Phân giải 1-hop từ lãnh đạo (`PER`), công ty con và dự án sang mã cổ phiếu. Lan truyền 2-hop từ cú sốc vĩ mô sang mã hưởng lợi hoặc chịu thiệt.
3. **Tái căn cứ thực thể kế thừa.** Bổ sung `_reground_l1_for_copy()` trong `inherit.py` để đối chiếu lại thực thể với tiêu đề bài chép. Trong `story_cluster.py`, tính độ mới theo số liệu mới và nối chuỗi sự kiện 60 ngày (`event_chain_id`).
4. **Ba cổng hệ quả ngữ nghĩa 0-token.** Bổ sung `check_number_grounding`, `check_citation_entailment` và `check_near_copy_shingles` trong `dod.py`. Thêm công cụ `project/scripts/curate_entities_pack.py` gom ứng viên mở rộng danh mục.

## 3. Phương án đã loại

- **Dùng mô hình thứ hai kiểm định.** Tăng gấp đôi chi phí token và độ trễ xử lý.
- **Nới lỏng khớp tiêu đề.** Làm mất tính truy vết nguyên văn của thực thể cấp tiêu đề.

## 4. Hệ quả

- Triệt tiêu lỗi dương tính giả do trùng âm địa danh và tên người ở nhánh `LLM_ONLY`.
- Tự động nhận diện mã cổ phiếu khi bài báo chỉ nhắc tên lãnh đạo, công ty con hoặc dự án trọng điểm.
- Chặn được số liệu bịa đặt và trích dẫn lệch đoạn ngay tại cổng nạp với chi phí 0 token.

## 5. Quay lui

Tắt cờ kiểm tra số liệu trong `thresholds` của `check_dod()` hoặc truyền `kg=None` khi cần quay về chế độ tra bảng phẳng.
