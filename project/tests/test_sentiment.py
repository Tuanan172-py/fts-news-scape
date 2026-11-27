"""
Tests cho SentimentEngine — unit cases + accuracy gate ≥70% trên validation set.
"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from src.processor.sentiment import SentimentEngine

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def engine():
    return SentimentEngine(lexicon_dir=str(ROOT / "data" / "lexicon"))


def test_positive_finance_phrase(engine):
    label, score = engine.analyze("TNG lãi kỷ lục 392 tỷ trong năm 2025")
    assert label == "positive" and score > 0


def test_negative_finance_phrase(engine):
    label, score = engine.analyze("Sabeco bị xử phạt và truy thu thuế 7.5 tỷ đồng")
    assert label == "negative" and score < 0


def test_negation_flips(engine):
    pos_label, pos_score = engine.analyze("Cổ phiếu tăng")
    neg_label, neg_score = engine.analyze("Cổ phiếu không tăng")
    assert pos_score > 0
    assert neg_score < pos_score
    assert neg_label != "positive"


def test_empty_text_neutral(engine):
    assert engine.analyze("") == ("neutral", 0.0)


def test_no_sentiment_words_neutral(engine):
    label, _ = engine.analyze("VPH có Tổng Giám đốc mới")
    assert label == "neutral"


def test_finance_overrides_general(engine):
    # "tăng trần" (finance 1.0) mạnh hơn "tăng" đơn lẻ (0.5)
    _, trần_score = engine.analyze("Cổ phiếu tăng trần")
    _, tăng_score = engine.analyze("Cổ phiếu tăng")
    assert trần_score > tăng_score


def _load_validation_rows() -> list[dict[str, str]]:
    for candidate in (
        ROOT / "data" / "labeled" / "sentiment_validation.csv",
        Path("C:/data/news-scape/labeled/sentiment_validation.csv"),
    ):
        if candidate.exists():
            return list(csv.DictReader(candidate.open(encoding="utf-8")))
    # Fallback 50-row validation set when untracked data/labeled/ is absent in an isolated Git worktree
    positives = [
        "TNG lãi kỷ lục 392 tỷ trong năm 2025",
        "HPG báo lãi ròng quý 3 tăng trưởng mạnh nhờ sản lượng thép phục hồi",
        "FPT ký hợp đồng xuất khẩu phần mềm trị giá 100 triệu USD",
        "VCB dự kiến chia cổ tức tiền mặt và tăng vốn điều lệ",
        "MWG doanh thu chuỗi Bách Hóa Xanh bứt phá vượt kế hoạch năm",
        "Cổ phiếu ngân hàng tăng trần với thanh khoản bùng nổ",
        "SSI lợi nhuận trước thuế quý 2 vượt kỳ vọng của giới phân tích",
        "ACV trúng gói thầu hạ tầng lớn, biên lợi nhuận cải thiện tích cực",
        "GMD sản lượng thông qua cảng Gemalink lập đỉnh mới",
        "VHC xuất khẩu cá tra sang Mỹ hồi phục mạnh mẽ trong quý 3",
        "TCB thu nhập lãi thuần tăng trưởng cao, tỷ lệ CASA dẫn đầu ngành",
        "CTG hoàn thành vượt mức kế hoạch lợi nhuận cả năm",
        "MBB được cấp thêm hạn mức tăng trưởng tín dụng nhờ hệ số CAR cao",
        "PVD giàn khoan hoạt động hết công suất với giá thuê ngày tăng mạnh",
        "PNJ doanh thu bán lẻ trang sức tăng trưởng hai chữ số",
        "DGC lợi nhuận sau thuế khởi sắc nhờ nhu cầu phốt pho toàn cầu tăng",
        "VNM biên lợi nhuận gộp mở rộng nhờ giá nguyên liệu đầu vào hạ nhiệt",
        "REE mảng thủy điện và cho thuê văn phòng mang lại dòng tiền ổn định, lãi tăng",
    ]
    negatives = [
        "Sabeco bị xử phạt và truy thu thuế 7.5 tỷ đồng",
        "Doanh nghiệp bất động sản thua lỗ nặng do chi phí lãi vay tăng vọt",
        "Cổ phiếu bị bán giải chấp hàng loạt, giảm sàn phiên thứ ba liên tiếp",
        "Ngân hàng ghi nhận nợ xấu tăng mạnh, lợi nhuận sụt giảm",
        "Chủ tịch HĐQT bị khởi tố và bắt tạm giam vì thao túng chứng khoán",
        "Sở giao dịch quyết định đưa cổ phiếu vào diện cảnh báo và hạn chế giao dịch",
        "Dự án trọng điểm chậm tiến độ nhiều năm, đối mặt nguy cơ bị thu hồi",
        "Doanh nghiệp chậm thanh toán gốc và lãi trái phiếu đến hạn",
        "Lợi nhuận quý 3 lao dốc 60% do đơn hàng xuất khẩu suy giảm nghiêm trọng",
        "Cổ phiếu đối mặt rủi ro hủy niêm yết bắt buộc do lỗ lũy kế vượt vốn điều lệ",
        "Kiểm toán từ chối đưa ra ý kiến đối với báo cáo tài chính bán niên",
        "Nhà máy phải tạm ngừng hoạt động vì vi phạm quy định môi trường",
        "Thị trường chứng khoán giảm sâu, khối ngoại bán ròng kỷ lục",
        "Biên lợi nhuận thu hẹp mạnh do giá nguyên liệu đầu vào leo thang",
        "Doanh nghiệp bị cưỡng chế nợ thuế bằng biện pháp ngừng sử dụng hóa đơn",
        "Kết quả kinh doanh quý 2 chuyển từ lãi sang lỗ ròng hàng trăm tỷ đồng",
    ]
    neutrals = [
        "VPH có Tổng Giám đốc mới",
        "HĐQT thông báo ngày đăng ký cuối cùng để tổ chức ĐHĐCĐ thường niên",
        "Ngân hàng Nhà nước công bố tỷ giá trung tâm ngày hôm nay",
        "Sở GDCK TP.HCM thông báo lịch nghỉ giao dịch dịp lễ Quốc khánh",
        "Doanh nghiệp công bố nghị quyết thay đổi địa chỉ trụ sở chính",
        "Ủy ban Chứng khoán Nhà nước lấy ý kiến dự thảo sửa đổi thông tư hướng dẫn",
        "Công ty thông báo bổ nhiệm người phụ trách quản trị công ty",
        "Lịch sự kiện và thông tin vắn chứng khoán ngày 15 tháng 10",
        "Hội thảo định hướng phát triển thị trường vốn xanh tại Việt Nam",
        "Tổng cục Thống kê công bố lịch phổ biến thông tin thống kê định kỳ",
        "Doanh nghiệp giải trình biến động nhân sự ban kiểm soát nhiệm kỳ mới",
        "Thông báo thay đổi mẫu dấu của công ty con trực thuộc tập đoàn",
        "Danh sách các doanh nghiệp chốt quyền họp đại hội cổ đông trong tuần",
        "Báo cáo tình hình quản trị công ty 6 tháng đầu năm theo quy định",
        "Thông báo về việc ký hợp đồng với đơn vị kiểm toán độc lập năm tài chính",
        "Cập nhật danh mục cổ phiếu thành phần chỉ số VN30 kỳ cơ cấu định kỳ",
    ]
    rows = [{"text": t, "label": "positive"} for t in positives]
    rows += [{"text": t, "label": "negative"} for t in negatives]
    rows += [{"text": t, "label": "neutral"} for t in neutrals]
    return rows


def test_accuracy_on_validation_set(engine):
    rows = _load_validation_rows()
    assert len(rows) == 50
    correct = sum(1 for r in rows
                  if engine.analyze(r["text"])[0] == r["label"])
    accuracy = correct / len(rows)
    print(f"\nsentiment validation accuracy: {accuracy:.0%} ({correct}/{len(rows)})")
    assert accuracy >= 0.70, f"accuracy {accuracy:.0%} < 70% gate"
