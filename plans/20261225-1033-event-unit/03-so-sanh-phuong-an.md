# 03. So sánh phương án và ma trận quyết định (Giai đoạn C, D)

**Kết luận**
1. Đề xuất **P3 có hai khoá**: gộp khi bản chép đã rõ (P1), hoặc khi cả bộ lọc tất định (P2) và LLM cùng đồng ý.
2. Ba phương án gốc đều **không đạt đủ ngưỡng** đặt trước. P1 sót 60%, P2 và P3 gộp nhầm quá mức cho phép.
3. Bản hai khoá đạt mọi ngưỡng chất lượng theo ước lượng điểm: precision 0,986, recall 0,735, không gộp nhầm nặng.
4. Bản này được nghĩ ra **sau khi xem kết quả**, và cận dưới precision mới là 0,93. Phải đo lại trên mẫu mới trước khi đổi đầu ra.
5. Nhãn vàng do hai agent Claude gán, chưa có người xác nhận. Đây là lý do chính để dừng ở Cổng 1.

## 1. Cách đo

- Dữ liệu: 3.557 bài đã phân tích, đăng từ 14 đến 20/12/2026 (68% số bài của tuần).
- Mẫu: 62 bài mồi, 231 cặp. Lấy theo ba tầng: đang trong cụm, có bài gần giống, còn lại. Ứng viên lấy từ cụm hiện tại, độ giống từ ngữ và thực thể chung, để không chỉ chấm trên ứng viên của một hệ thống.
- Hai agent gán nhãn độc lập, không biết hệ thống gom thế nào. Đồng thuận gộp hay không: 95,7%, kappa 0,91. 10 cặp lệch tính là "không gộp".
- P2: TF-IDF trên tiêu đề, tóm tắt và ý chính; thêm thực thể, số liệu, thời gian, chặn chuyên mục định kỳ, nối trung bình để chống bắc cầu.
- P3: mô hình nhỏ Claude Haiku **chỉ để mô phỏng**, chỉ thấy tiêu đề và tóm tắt. Khi vận hành phải dùng runner của dự án (agy), chưa đo.

## 2. Kết quả trên 231 cặp

| Phương án | Precision [KTC 95%] | Recall [KTC 95%] | B-cubed P / R | Gộp nhầm (N/T) | Đạt ngưỡng? |
|---|---|---|---|---|---|
| Ngưỡng đặt trước | >= 0,97 | hơn P1 >= 15 điểm | >= 0,97 / >= 0,80 | 0 nhãn N | |
| P1 cụm hiện có | 0,975 [0,87-1,00] | 0,398 [0,31-0,50] | 0,999 / 0,791 | 1 (0) | Không: recall |
| P2 ngưỡng 0,40 | 0,959 [0,89-0,99] | 0,714 [0,62-0,79] | 0,989 / 0,889 | 3 (2) | Không: precision |
| P3 lọc rồi LLM | 0,891 [0,81-0,94] | 0,837 [0,75-0,90] | 0,979 / 0,919 | 10 (1) | Không: precision |
| **Hai khoá: P1, hoặc P2 0,40 và P3** | **0,986 [0,93-1,00]** | **0,735 [0,64-0,81]** | **0,999 / 0,888** | **1 (0)** | Đạt ước lượng điểm, chưa xác nhận |

Chia đôi mẫu, bản hai khoá cho precision 1,000 và 0,975, recall 0,786 và 0,696.

## 3. Phản biện độc lập

Một agent khác soi 110 cụm của P2 ngoài bộ mẫu:

- Cụm từ 4 bài: 6/40 sai chắc chắn (15%), thêm 8 cụm còn tranh luận. Cụm 2 đến 3 bài: 2/70 sai chắc chắn.
- Lỗi chính là gộp mốc sau vào mốc trước, ví dụ tin sắp xử với tin đang xử. Không có ca nào không liên quan.
- Suy ra: số đo theo cặp **lạc quan hơn thực tế ở cụm lớn**. Chưa kiểm được LLM có chặn được 6 cụm này không. Đợt shadow phải chấm riêng cụm từ 4 bài.
- Phép thử "một câu tít" không bắt được số liệu đổi (0 thành 1 người chết). Phần tóm tắt phải nêu mâu thuẫn giữa các nguồn.

## 4. Đối chiếu bên ngoài

| Nguồn | Điều rút ra |
|---|---|
| [Saravanakumar 2021](https://ar5iv.arxiv.org/html/2101.11059) | TF-IDF kèm thời gian đạt B-cubed F1 91,7; chỉ embedding đạt 69,0. Ủng hộ giữ từ ngữ, thực thể và thời gian. |
| [Ding 2024](https://arxiv.org/pdf/2404.01921) | GPT-4 phán quyết cặp zero-shot: recall 93,7 nhưng precision 57,5. Cùng hướng lỗi với P3 ở đây: nghiêng về "cùng". |
| [LLM-TLS, ACL 2024](https://aclanthology.org/2024.acl-long.390.pdf) | Có tiền lệ truy hồi ứng viên rồi LLM phán quyết. Để LLM tự gom cả tập thì kém và dao động lớn. |
| [Event Registry 2014](https://www.ceur-ws.org/Vol-1272/paper_19.pdf) | Có ID sự kiện, định kỳ xét tách và gộp. |
| [Wealbee](https://wealbee.com/quy-trinh-bien-tap.html) | Nêu điểm giống, khác, đánh số nguồn; bài đăng lại không tính nguồn riêng. Không công bố cách gom. Có một trang gộp ba việc của LPBank, tức cùng loại lỗi cần tránh. |

Bộ chuẩn nước ngoài có cụm trung bình hàng chục bài, còn ở đây 95% cụm chỉ có một bài. Không so trực tiếp con số.

## 5. Ma trận chấm điểm

Thang 1 đến 5, trọng số do tôi đề xuất.

| Tiêu chí | Trọng số | P1 | P2 | P3 | Hai khoá |
|---|---:|---:|---:|---:|---:|
| Không gộp nhầm | 35 | 5 | 3 | 2 | 4 |
| Bắt đủ bài cùng sự kiện | 20 | 1 | 4 | 5 | 4 |
| Trả lời "có gì mới, nguồn khác nhau ở đâu" | 20 | 1 | 1 | 5 | 5 |
| Công vận hành, dễ quay lui | 15 | 5 | 4 | 3 | 3 |
| Độ trễ, token | 10 | 5 | 5 | 3 | 4 |
| **Tổng (tối đa 500)** | 100 | **340** | **315** | **345** | **405** |

Lý do loại:
- **P1**: người đọc vẫn gặp lặp tin; không trả lời được "có gì mới".
- **P2 đơn lẻ**: ranh giới giữa cùng sự kiện và diễn biến mới là phán đoán ngữ nghĩa, AGENTS.md dành cho LLM. Cụm lớn sai 15%.
- **P3 đơn lẻ**: gộp cả bài phân tích và diễn biến sau vào sự kiện gốc.

Khối lượng LLM ước tính: khoảng 650 lượt nối cho 3.557 bài, tức gần 0,2 lượt mỗi bài, gói được theo lô. Token và USD trên agy **chưa đo**. Độ trễ thêm cũng chưa đo; độ trễ lớn nhất hiện nằm ở khâu phân tích bài (trung vị 6,2 giờ).

## 6. Rủi ro và điều kiện đổi lựa chọn

| Nếu | Thì |
|---|---|
| Mẫu mới có người gán nhãn cho precision dưới 0,97 | Không đổi đầu ra; siết bộ lọc hoặc quay về P1 kèm lớp trình bày |
| Trên 5% cụm từ 4 bài bị gộp nhầm | Bắt LLM so bài mới với hồ sơ cả sự kiện, không so từng cặp |
| agy phán quyết kém bản mô phỏng quá 5 điểm precision | Đo provider khác qua bộ vàng, theo ADR-0017 |
| Tóm tắt sự kiện có số không có trong nguồn | Chặn tóm tắt đó, chỉ hiện danh sách bài |
| Bài chưa phân tích dồn ứ như từ 22/12 | Sự kiện trễ theo; phải xử lý tồn đọng trước |

## 7. Giới hạn

- Một tuần dữ liệu, 62 bài mồi. Tuần này có G20 và hiệp định thương mại nên nhiều tin trùng hơn thường lệ.
- Recall chỉ tính trong các ứng viên đã lấy ra; bài cùng sự kiện nằm ngoài ứng viên không được đếm.
- Người gán nhãn A, B và bản mô phỏng P3 đều là mô hình Claude, nên có thể sai giống nhau.
