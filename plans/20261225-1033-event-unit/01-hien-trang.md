# 01. Hiện trạng gom cụm (Giai đoạn A)

**Kết luận**
1. `story_clusters` là bộ dò bản chép, chưa phải đơn vị sự kiện. Trong mẫu, nó hầu như không gộp nhầm (39/40 cặp đúng) nhưng chỉ bắt được 40% số cặp cùng sự kiện.
2. ID cụm không bền: ID băm từ bài gốc, bài gốc ra khỏi cửa sổ 3 ngày thì cụm đổi ID. 1.085 cụm đang ghi sai số thành viên.
3. Có lỗi kế thừa sai trên dữ liệu thật: 6 công bố thông tin ngắn nhận phân tích của một công bố khác, vì thân bài chỉ là khuôn mẫu trang.
4. Một cụm 30 bài cafef không liên quan nhau đang nằm trong master; các bài này có phân tích riêng, nhưng `story_id` sai.
5. Hai lỗi ở mục 3 và 4 nên sửa trước, độc lập với việc chọn phương án sự kiện.

## 1. Nhánh gốc

| Bản | Commit | Ngày | Ghi chú |
|---|---|---|---|
| Worktree đang mở | `aa49b5d` | 2026-10-05 | Không có tổ tiên chung với kho nhóm. Không dùng để khảo sát. |
| **`fpa/main` (gốc khảo sát)** | `5c1ff9f` | 2026-12-03 | Mọi dẫn chứng file:dòng dưới đây |
| `fpa/dev/us038` | `9a76ffe` | 2026-12-21 | Hơn main 10 commit, kém 17. Mã gom cụm giống main. |

DB vận hành mở ở `mode=ro`, đo ngày 2026-12-25.

## 2. Cơ chế và người dùng kết quả

- `morninger` gọi gom cụm sau mỗi lần derive Silver, cửa sổ 3 ngày (`project/src/morninger.py`, `run_story_cluster`).
- `copy`: thân bài trùng SHA, hoặc containment >= 0,95 kèm cùng số liệu, cùng mã CP, trong 72 giờ (`story_cluster.py:305-318`). Bài `copy` không vào packet và kế thừa kết quả (`article_pack.py`, `inherit.py`).
- `candidate`: containment >= 0,4 trong 48 giờ, có neo mã CP, số liệu hoặc tiêu đề (`story_cluster.py:328-331`). Bài này vẫn được phân tích riêng.

| Nơi dùng | Dùng gì | Khi đổi đơn vị sang sự kiện |
|---|---|---|
| `signals.py:197-205, 299-317` | `n_stories`, tỷ lệ tin cũ, sentiment theo câu chuyện | Số đổi, mất so sánh với quá khứ nếu không tính lại |
| Excel, sheet tin (`xlsx_delivery.py`, `DELIVERY_FIELDS`) | Không dùng cụm; mỗi bài một dòng | Không ảnh hưởng nếu thêm sheet mới |
| Excel, sheet Radar (`radar_sheet.py:26`) | Sentiment theo câu chuyện | Ảnh hưởng gián tiếp qua `signal_daily` |
| Parquet (`lakehouse/ingest.py:48, 63`) | `story_id`, `story_role`, `story_n_sources` | Hợp đồng ADR-0033; chỉ nên thêm cột, không đổi nghĩa cột cũ |
| Plugin (`lakehouse_client.py:745`) | `story_key` = `story_id`, thiếu thì dùng tiêu đề | Mọi lens đếm theo `story_key` sẽ đổi số |
| Cảnh báo khẩn (`research_db/production.py`, `urgent_digest`) | Gộp dòng theo `story_id` | Có lợi trực tiếp: hết báo lặp một việc |

## 3. Số đo gom cụm

| Chỉ số | Giá trị |
|---|---|
| Bài trong `articles` | 86.446; 18.939 bài chưa có cụm, trong đó 16.103 bài từ tháng 8 và 9 |
| Bài có cụm | 67.507, trong 63.482 cụm |
| Vai trò | canonical 63.482; candidate 2.579; copy 1.446 (SHA 273, shingle 1.173) |
| Cỡ cụm | 1 bài: 60.233; 2: 2.745; 3: 356; 4: 91; từ 5: 57 |
| Cụm từ 2 bài | 3.249 (5,1% số cụm) |
| Cụm có từ 2 nguồn | 2.666 (4,2% số cụm), đếm lại từ thành viên thật |
| Cụm kéo dài trên 48 giờ | 29 |
| Cụm ghi sai `n_members` | 1.085, tổng dư 1.313; 936 cụm thực ra chỉ còn 1 bài |

Độ trễ từ thu thập tới có phân tích (bài thu thập 10 đến 20/12): trung vị 6,2 giờ, p75 49 giờ, p90 71 giờ. Từ ngày 22/12 chưa có bài nào được phân tích tính tới lúc đo. Sự kiện dựng trên kết quả phân tích sẽ trễ theo.

## 4. Gộp nhầm

| Ca | Bằng chứng | Nguyên nhân |
|---|---|---|
| Cụm `S7abff5f7ddad`, 30 bài cafef ngày 28/10 (Mường Thanh, BIGBANG, bầu cử Brazil, 12 con giáp) | 29 bài `copy` với điểm 1,0; nay 30 thân bài khác nhau. Đã có trong master. | Suy luận: lúc gom, thân bài bị trùng do lỗi tải; bài được sửa sau đó, nhưng cụm ra ngoài cửa sổ 3 ngày nên không được tính lại. |
| Công bố thông tin ngắn: MBB (3), TCB (2), CTG (1) | "MBB: Viettel đã mua 27 triệu cp" kế thừa phân tích của "MBB: số lượng cổ phiếu có quyền biểu quyết" | Thân bài 376 đến 388 ký tự toàn khuôn mẫu trang. Nhánh SHA không có chốt số liệu, mã CP hay tiêu đề như nhánh shingle. ADR 0016 mục 2.3 yêu cầu chốt này cho mọi bài `copy`. |
| "Báo Đầu tư số 80, 81, 82..." | 7 số báo thành một cụm | Cùng nguyên nhân: thân bài giống hệt, khác tiêu đề |
| Danh sách phạt nguội hằng ngày | 8 bài từ 3 đến 8/10 trong một cụm | Chuyên mục định kỳ không ghi ngày trong tiêu đề |

Tổng cộng 36/273 bài `copy` theo SHA có thân bài hiện khác bài gốc.

## 5. Gộp sót

- 59/98 cặp cùng sự kiện trong mẫu bị sót. Lý do chung: mỗi báo viết lại bằng lời khác nên chồng chữ thấp.
- Ví dụ: "Vietravel Airlines đổi tên thành Hàng không Phượng Hoàng Việt" có 7 bài trong mẫu, không cặp nào được gom với bài mồi.
- Ví dụ: "Nam A Bank và Norfund hợp tác", bản của vietnambiz không được gom với bản của vietstock.

## 6. Bài học PNJ

- Thử nghiệm ban đầu nối bắc cầu mọi cặp chung mã, gộp 10 sự kiện khác nhau của PNJ thành một cụm (ADR 0016, bảng phương án loại).
- Cách sửa: chỉ nối vào láng giềng tốt nhất. Có test giữ (`project/tests/test_story_cluster.py:74-81`).
- Rút ra cho đơn vị sự kiện:
  1. Chung mã CP không bao giờ đủ để gộp; phải chung hành động.
  2. Cấm bắc cầu: bài mới phải khớp với cả sự kiện, không chỉ khớp một thành viên.
  3. Mỗi lần gộp phải lưu bằng chứng và tách lại được.
