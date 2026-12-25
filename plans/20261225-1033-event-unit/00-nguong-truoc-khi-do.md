# Ngưỡng đạt, ghi trước khi đo (2026-12-25)

Tệp này được viết trước khi dựng nhãn và chạy phương án. Không sửa ngưỡng sau khi thấy kết quả.

Đơn vị đo: cặp bài và B-cubed theo bài mồi. "Đúng gộp" là nhãn C, R hoặc E (xem 02). Nhãn U, T, N là không được gộp.

| Chỉ số | Ngưỡng đề xuất | Vì sao |
|---|---|---|
| Precision theo cặp | >= 0,97 | Gộp nhầm làm người đọc tin sai |
| Gộp nhầm nặng (khác chủ thể hoặc khác vụ việc, nhãn N) | 0 trong mẫu | Không chấp nhận được với người dùng |
| B-cubed precision | >= 0,97 | Như trên, tính theo bài |
| B-cubed recall | >= 0,80 | Gộp sót chỉ gây lặp tin |
| Recall theo cặp so với P1 | tăng >= 15 điểm | Dưới mức này thì không đáng thêm lớp mới |
| Độ trễ thêm sau khi có phân tích bài | <= 15 phút | Kịp một chu kỳ derive |
| Token, USD | ghi nhận, không làm cổng | AGENTS.md 7.2 |

Mẫu nhỏ nên mọi tỷ lệ phải kèm khoảng tin cậy Wilson 95%.
