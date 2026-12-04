"""A record whose summary describes another article of the batch is not published under the wrong article.

Real case (2026-11-13): 50 of 691 published rows carried a summary that matched another article of the
day far better than their own, for example a household-savings story with the Vietcombank rate-cut summary.
"""
from src.agent.article_contract import misassigned_records

ARTICLES = {
    "0": {"i": 0, "t": "Vietcombank hạ lãi vay cuối năm, gần 25.000 khách hàng hưởng lợi",
          "p": ["Vietcombank giảm lãi suất cho vay từ 1,5% đến 2%/năm cho các lĩnh vực ưu tiên đến hết năm."]},
    "1": {"i": 1, "t": "Mẹ 2 con ở Hà Nội lương 9 triệu, tháng nào cũng tiết kiệm 4 triệu",
          "p": ["Chị Lan chia sẻ cách chi tiêu gia đình, đi chợ theo tuần và gửi tiết kiệm mỗi tháng."]},
    "2": {"i": 2, "t": "Giá thép hôm nay: quặng sắt xuống thấp nhất hai tuần",
          "p": ["Giá quặng sắt và than cốc kỳ hạn giảm do giao dịch trầm lắng tại cảng Trung Quốc."]},
}


def _rec(summary):
    return {"s": summary, "e": []}


def test_a_summary_that_belongs_to_another_article_is_flagged():
    records = {
        "0": _rec("Vietcombank giảm lãi suất cho vay từ 1,5% đến 2%/năm cho lĩnh vực ưu tiên."),
        "1": _rec("Vietcombank triển khai đợt hạ lãi suất cho vay cho các lĩnh vực ưu tiên đến hết năm."),
        "2": _rec("Giá quặng sắt giảm xuống mức thấp nhất hai tuần do giao dịch tại cảng trầm lắng."),
    }
    assert misassigned_records(records, ARTICLES) == {"1": "0"}


def test_matching_summaries_are_not_flagged():
    records = {
        "0": _rec("Vietcombank giảm lãi suất cho vay đến hết năm."),
        "1": _rec("Một gia đình ở Hà Nội tiết kiệm 4 triệu mỗi tháng từ lương 9 triệu."),
        "2": _rec("Quặng sắt và than cốc giảm giá."),
    }
    assert misassigned_records(records, ARTICLES) == {}


def test_a_single_article_batch_cannot_be_misassigned():
    assert misassigned_records({"0": _rec("Bất kỳ nội dung nào.")}, {"0": ARTICLES["0"]}) == {}


def test_records_without_a_summary_are_skipped():
    assert misassigned_records({"0": {"e": []}, "1": _rec("")}, ARTICLES) == {}


def test_null_paragraphs_and_titles_do_not_stop_the_check():
    articles = {**ARTICLES, "3": {"i": 3, "t": None, "p": ["Quặng sắt giảm giá.", None, 7]}}
    assert misassigned_records({"3": _rec("Quặng sắt giảm giá.")}, articles) == {}
