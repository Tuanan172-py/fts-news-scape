"""Sinh prefix tĩnh cho worker xử lý bài đăng, trực tiếp từ catalog thực thể.

Prefix được sinh chứ không gõ tay vì một lý do đã trả giá bằng token thật: bảng tra
chép tay trong skill cũ thiếu tiền tố `IND_GICS*`, khiến agent phải tự mở
`entities.json` để dò, và riêng việc đó chiếm 53% toàn bộ nội dung của vệt 845 nghìn
token. Sinh từ nguồn thì bảng tra không bao giờ lệch catalog được nữa.

Prefix phải giữ nguyên từng byte giữa các lô để trúng bộ nhớ đệm phía nhà cung cấp,
nên tệp sinh ra kèm một giá trị băm; `article_run.py` đối chiếu băm này trước mỗi đợt.

Hai chế độ kiểm, và chúng canh hai thứ khác nhau:

- `--check` — tệp trên đĩa còn khớp danh mục không, **và** `persona` trong preset còn
  khớp tệp trên đĩa không. Vế thứ hai mới là vế giữ bộ nhớ đệm: prefix đúng mà persona
  dán thiếu một dòng thì cache vẫn trượt, chỉ khác là không ai thấy.
- `--check-preset` — chỉ vế thứ hai, dùng khi vừa dán tay xong và muốn xác nhận ngay.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.agent.article_contract import (               # noqa: E402
    ENTITY_POLARITY_CODES,
    EVENT_KIND_CODES,
    GROUP_CODES as CONTRACT_GROUP_CODES,
    HORIZON_CODES,
    IM_MIN_CHARS,
    K_MAX,
    K_MIN,
    MIN_CITATION_CHARS,
    QF_MAX,
    QF_METRIC_CODES,
    ROLE_CODES,
    SENTIMENT_CODES,
    TIME_CODES,
)
from src.agent.prefix import (                       # noqa: E402
    PRESET_PATH,
    WORKER_ROW_ID,
    compare_persona,
    digest,
)
from src.core.config import resolve_asset             # noqa: E402
from src.core.stdio import force_utf8_stdio          # noqa: E402

force_utf8_stdio()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_INIT_ENTITIES_JSON = PROJECT_ROOT / "data" / "entities" / "entities.json"
_INIT_TAXONOMY_JSON = PROJECT_ROOT / "data" / "entities" / "taxonomy.json"
ENTITIES_JSON = _INIT_ENTITIES_JSON
TAXONOMY_JSON = _INIT_TAXONOMY_JSON
OUT_DIR = PROJECT_ROOT / "data" / "prefix"

# Nhóm đóng: liệt kê được toàn bộ nên đưa hết vào prefix, model không phải đoán.
CLOSED_TYPES = [
    "MACRO_GEO", "MACRO_THEME", "ASSET_CLASS", "INSTITUTION",
    "INDEX", "EXCHANGE", "INDUSTRY_GICS1", "INDUSTRY_GICS2", "INDUSTRY_GICS3",
]
FUND_TYPES = ["ETF", "SECURITY_OTHER"]

_GROUP_META: dict[str, tuple[str, str]] = {
    "TIC": ("mã chứng khoán 3 ký tự in hoa xuất hiện nguyên dạng", "HPG, VND, FPT"),
    "COM": ("tên doanh nghiệp hoặc thương hiệu, kể cả thương hiệu con", "Hòa Phát, Bách Hóa Xanh, VinFast"),
    "PER": ("tên người, thường là lãnh đạo doanh nghiệp hoặc quan chức", "ông Trần Đình Long, bà Nguyễn Thị Phương Thảo"),
    "FND": ("quỹ đầu tư hoặc chứng chỉ quỹ ETF", "Diamond ETF, VFMVN30"),
    "IDX": ("chỉ số thị trường", "VN-Index, VN30"),
    "EXC": ("sở giao dịch", "HOSE, HNX, UPCoM"),
    "IND": ("ngành hoặc nhóm ngành kinh tế", "thép, ngân hàng, bất động sản, đường sắt"),
    "GEO": ("quốc gia hoặc khu vực địa chính trị", "Mỹ, Trung Quốc, EU"),
    "THM": ("chủ đề vĩ mô", "lãi suất, tỷ giá, đầu tư công, thuế quan"),
    "AST": ("loại tài sản hoặc hàng hóa", "vàng, dầu thô, trái phiếu, HRC"),
    "INS": ("định chế hoặc cơ quan quản lý", "NHNN, Fed, Bộ Tài chính"),
}

# Mã nhóm model phát ra, suy xuất trực tiếp từ hợp đồng article_contract.GROUP_CODES.
GROUP_CODES: list[tuple[str, str, str]] = [
    (code, _GROUP_META[code][0], _GROUP_META[code][1])
    for code in CONTRACT_GROUP_CODES
]

_EVENT_KIND_DESC: dict[str, str] = {
    "EARN": "kết quả kinh doanh, doanh thu, lợi nhuận, biên lợi nhuận quý/năm",
    "DIV_CAP": "cổ tức tiền mặt/cổ phiếu, phát hành tăng vốn, mua lại cổ phiếu quỹ",
    "MA_OWN": "M&A, mua bán cổ phần lớn, thoái vốn, thay đổi tỷ lệ sở hữu cổ đông lớn",
    "OPS_PROJ": "dự án đầu tư, mở rộng nhà máy, trúng thầu, ký hợp đồng thương mại",
    "DEBT_CRED": "trái phiếu doanh nghiệp, vay nợ, tái cấu trúc nợ, xếp hạng tín nhiệm",
    "REG_LEGAL": "quy định pháp lý, thanh tra, xử phạt thuế/hành chính, tranh chấp tố tụng",
    "MGMT_GOV": "nhân sự cấp cao (HĐQT/TGĐ), nghị quyết ĐHCĐ, báo cáo quản trị",
    "MACRO_POL": "chính sách tiền tệ/tài khóa, lãi suất điều hành, tỷ giá, thuế quan, vĩ mô",
    "ANALYST_REC": "báo cáo phân tích CTCK, khuyến nghị, định giá mục tiêu",
    "MKT_FLOW": "diễn biến phiên giao dịch, dòng tiền khối ngoại/tự doanh, thanh khoản",
    "PR_CSR": "truyền thông thương hiệu, giải thưởng, lễ kỷ niệm, tài trợ/an sinh xã hội",
    "OTHER": "sự kiện tài chính khác không thuộc 11 nhóm trên",
}

_HORIZON_DESC: dict[str, str] = {
    "act": "sự kiện hoặc số liệu đã diễn ra, đã công bố chính thức",
    "gui": "kế hoạch, dự báo, mục tiêu hoặc định hướng tương lai",
    "rec": "diễn biến lặp lại định kỳ hoặc tổng hợp khuyến nghị/nhận định",
}

_QF_METRIC_DESC: dict[str, str] = {
    "REV": "doanh thu thuần hoặc tổng doanh thu",
    "NPAT": "lợi nhuận sau thuế (LNST)",
    "PBT": "lợi nhuận trước thuế (LNTT)",
    "EPS": "thu nhập trên mỗi cổ phiếu",
    "MARGIN": "biên lợi nhuận gộp hoặc biên ròng",
    "DIV_CASH": "cổ tức tiền mặt (tỷ lệ % hoặc đồng/cp)",
    "DIV_STOCK": "cổ tức bằng cổ phiếu hoặc thưởng cổ phiếu",
    "ISSUE_VOL": "khối lượng hoặc giá trị phát hành thêm",
    "STAKE_TX": "tỷ lệ hoặc khối lượng giao dịch cổ phần/cổ đông lớn",
    "CAPEX_VAL": "giá trị đầu tư dự án, gói thầu hoặc hợp đồng",
    "BOND_VAL": "giá trị phát hành, mua lại hoặc dư nợ trái phiếu",
    "TARGET_PX": "giá mục tiêu hoặc định giá cổ phiếu",
    "MACRO_RATE": "lãi suất, tỷ giá, CPI, GDP hoặc thuế suất vĩ mô",
}


def _entities_path() -> Path:
    if Path(ENTITIES_JSON) != _INIT_ENTITIES_JSON:
        return Path(ENTITIES_JSON)
    return resolve_asset("entities/entities.json")


def load_catalog() -> list[dict]:
    """Nạp danh mục thực thể đang hiệu lực.

    Returns:
        Danh sách bản ghi thực thể.

    Raises:
        FileNotFoundError: Khi tệp danh mục không tồn tại.
    """
    entities_file = _entities_path()
    if not entities_file.exists():
        raise FileNotFoundError(f"Thiếu danh mục thực thể: {entities_file}")
    with open(entities_file, encoding="utf-8") as f:
        return (json.load(f) or {}).get("entities", [])


def digest_lines(items: list[dict], types: list[str], *, with_alias: bool = True) -> list[str]:
    """Nén các thực thể thuộc một số loại thành các dòng tra cứu ngắn gọn.

    Args:
        items: Toàn bộ danh mục thực thể.
        types: Danh sách loại cần lấy.
        with_alias: Có kèm danh sách tên gọi khác hay không.

    Returns:
        Danh sách dòng dạng `entity_id | tên chuẩn | các alias`.
    """
    out: list[str] = []
    for t in types:
        for e in items:
            if e.get("type") != t:
                continue
            parts = [e["entity_id"], e.get("canonical_name") or ""]
            if with_alias:
                aliases = [a for a in (e.get("aliases") or [])
                           if a and a != e.get("canonical_name")]
                if aliases:
                    parts.append(", ".join(aliases))
            out.append(" | ".join(parts))
    return out


def ticker_lines(items: list[dict]) -> list[str]:
    """Nén danh mục mã chứng khoán thành các dòng tra cứu.

    Đây là **biến thể**, không phải mặc định, và lý do nằm ở kinh tế của bộ nhớ đệm
    chứ không ở chất lượng nhận diện. Token nằm trong prefix từ lượt gọi thứ hai chỉ
    còn một phần năm mươi giá token mới, nên nạp thêm bảng tra gần như miễn phí: trọn
    danh mục 1.093 mã nặng khoảng 21.500 token, mà đo trên đợt 300 bài chia ba lô nó
    chỉ làm hoá đơn tăng khoảng 1,5% (phần lớn là lượt hâm cache trả giá token mới
    đúng một lần). Đổi lại nó có thể kéo recall nhóm `COM` lên, vì mô hình thấy được
    tên chuẩn của doanh nghiệp thay vì chỉ suy từ trí nhớ.

    Vì là thí nghiệm có đánh đổi hành vi — bảng mã ngay trước mắt dễ khiến mô hình
    phát định danh thay vì chuỗi nguyên văn — nó phải được bật tường minh và đo bằng
    `resolve_rate` theo nhóm trước khi thành mặc định. Xem plan §13.

    Lấy trọn danh mục thay vì riêng nhóm Tier-1 như plan phác thảo, vì danh sách theo
    dõi đổi hàng tuần: buộc prefix theo nó là tự tạo thêm một nguồn làm vỡ cache, mà
    mỗi lần vỡ lại kéo theo một lần dán tay vào preset.

    Args:
        items: Toàn bộ danh mục thực thể.

    Returns:
        Danh sách dòng dạng `mã | tên chuẩn | các alias`.
    """
    out: list[str] = []
    for e in items:
        if e.get("type") != "TICKER":
            continue
        code = e["entity_id"].split(":", 1)[-1]
        parts = [code, e.get("canonical_name") or ""]
        aliases = [a for a in (e.get("aliases") or [])
                   if a and a != e.get("canonical_name") and a != code]
        if aliases:
            parts.append(", ".join(aliases))
        out.append(" | ".join(parts))
    return out


def build(items: list[dict], *, with_tickers: bool = False) -> str:
    """Dựng toàn văn prefix tĩnh cho worker.

    Args:
        items: Toàn bộ danh mục thực thể.
        with_tickers: Có nạp thêm danh mục mã chứng khoán vào prefix không. Xem
            :func:`ticker_lines` để biết vì sao đây là một biến thể chứ không phải
            mặc định.

    Returns:
        Nội dung prefix dạng Markdown.
    """
    closed = digest_lines(items, CLOSED_TYPES)
    funds = digest_lines(items, FUND_TYPES)
    tickers = ticker_lines(items) if with_tickers else []

    # Ánh xạ loại sang tiền tố định danh, đọc thẳng từ dữ liệu để không bao giờ lệch.
    prefix_map: dict[str, str] = {}
    for e in items:
        prefix_map.setdefault(e["type"], e["entity_id"].split(":")[0])

    parts: list[str] = []
    add = parts.append

    add("# Bộ xử lý bài đăng tài chính Việt Nam")
    add("")
    add("## Bạn không có công cụ nào")
    add("")
    add("Bạn KHÔNG có tool nào dùng được. KHÔNG gọi `run_code`. KHÔNG viết chương trình.")
    add("KHÔNG đọc tệp. KHÔNG tra cứu ở đâu khác. Mọi thứ bạn cần đều nằm trong tin nhắn này")
    add("và trong packet gửi kèm.")
    add("")
    add("Nếu phần hướng dẫn phía sau có nhắc tới SDK hay danh sách tool, hãy bỏ qua: danh")
    add("sách đó rỗng. Nhiệm vụ của bạn là đọc packet rồi trả lời bằng **một mảng JSON duy")
    add("nhất** trong thông điệp cuối, không kèm lời dẫn, không kèm khối mã.")
    add("")
    add("## Việc cần làm")
    add("")
    add("Với **mỗi bài** trong packet, làm đồng thời hai lớp:")
    add("")
    add("1. **Nhận diện thực thể** từ tiêu đề và các đoạn nội dung. Tự đọc, tự quyết định,")
    add("   không có gợi ý nào từ hệ thống và cũng không cần có.")
    add("2. **Xử lý nội dung**: tóm tắt, rút luận điểm, nêu hàm ý thị trường, chấm sắc thái")
    add("   và độ khẩn, chọn đoạn làm chứng cứ.")
    add("")
    add("## Định dạng packet nhận vào")
    add("")
    add("```json")
    add('{"d":"<ngày>","n":<số bài>,"a":[{"i":0,"t":"<tiêu đề>","p":["<đoạn 0>","<đoạn 1>"]}]}')
    add("```")
    add("")
    add("`i` là chỉ số cục bộ của bài trong lô. `p` là mảng các đoạn văn nguyên văn đã được")
    add("chắt lọc sẵn, giữ nguyên thứ tự gốc trong bài.")
    add("")
    roles_pipe = "|".join(ROLE_CODES)
    pol_pipe = "|".join(ENTITY_POLARITY_CODES)
    sn_pipe = "|".join(SENTIMENT_CODES)
    ts_pipe = "|".join(TIME_CODES)
    hz_pipe = "|".join(HORIZON_CODES)

    add("## Định dạng kết quả trả về")
    add("")
    add("Trả về một mảng JSON, mỗi bài một phần tử, **đúng thứ tự `i` tăng dần**:")
    add("")
    add("```json")
    add(f'[{{"i":0,"e":[["<chuỗi nguyên văn>","<MÃ NHÓM>","{roles_pipe}","{pol_pipe}"]],')
    add(' "s":"<tóm tắt 1-3 câu>","k":["<luận điểm 1>","<luận điểm 2>"],')
    add(f' "im":"<hàm ý thị trường>","sn":"{sn_pipe}","ts":"{ts_pipe}","c":[0,2],')
    add(f' "ek":"<MÃ SỰ KIỆN>","hz":"{hz_pipe}","qf":[[0,"<CHỈ TIÊU>","<số nguyên văn>","<biến động>"]]}}]')
    add("```")
    add("")
    add("| Khoá | Nội dung | Ràng buộc |")
    add("| --- | --- | --- |")
    add("| `i` | chỉ số bài, chép đúng từ packet | bắt buộc |")
    add(f"| `e` | mảng 4-tuple `[chuỗi nguyên văn, mã nhóm, vai trò ({roles_pipe}), sắc thái ({pol_pipe})]` (tương thích 2-tuple `[chuỗi nguyên văn, mã nhóm]`) | chuỗi phải là **chuỗi con nguyên văn** của tiêu đề hoặc đoạn `p`; riêng `IND` phát đúng tên ngành chuẩn; `P` = chủ thể chính, `M` = được nhắc tới; `+`/`-`/`0` = tích cực/tiêu cực/trung tính với chính thực thể đó. Mảng rỗng hợp lệ |")
    add("| `s` | tóm tắt 1 đến 3 câu hoàn chỉnh, tiếng Việt có dấu | bắt buộc |")
    add(f"| `k` | mảng đúng {K_MIN} đến {K_MAX} luận điểm, **diễn giải bằng lời của bạn** | không chép nguyên văn đoạn gốc; không phát một chuỗi đơn |")
    add(f"| `im` | hàm ý với doanh thu, lợi nhuận, dòng tiền hoặc thị giá, tiếng Việt có dấu | tối thiểu {IM_MIN_CHARS} ký tự |")
    add("| `sn` | `pos` tích cực, `neg` tiêu cực, `neu` trung tính | đúng 1 trong 3 |")
    add("| `ts` | `urg` khẩn, `today` trong ngày, `week` trong tuần, `month` trong tháng, `arch` lưu trữ | đúng 1 trong 5 |")
    add(f"| `c` | **chỉ số** các đoạn `p` dùng làm chứng cứ, đếm từ 0, ví dụ `[0,2]` | 2 đến 4 số nguyên khác nhau, xếp tăng dần, mỗi số trỏ vào một đoạn có từ {MIN_CITATION_CHARS} ký tự trở lên; bài chỉ có một đoạn đủ dài thì ghi 1 số; không chép nội dung đoạn |")
    add(f"| `ek` | mã loại sự kiện (tùy chọn, khuyến khích phát khi nhận diện được sự kiện rõ ràng) | đúng 1 trong {len(EVENT_KIND_CODES)} mã `EVENT_KIND_CODES` bên dưới |")
    add(f"| `hz` | chân trời thời gian của sự kiện (tùy chọn) | đúng 1 trong `{hz_pipe}` |")
    add(f"| `qf` | mảng các con số định lượng trọng yếu `[p_idx, chỉ_tiêu, chuỗi_số_nguyên_văn, biến_động]` (tùy chọn) | tối đa {QF_MAX} mục; `p_idx = -1` nếu lấy từ tiêu đề `t`, hoặc `0..N` nếu lấy từ `p[p_idx]`; `chuỗi_số_nguyên_văn` phải là **chuỗi con nguyên văn** của đúng đoạn đó; `biến_động` là chuỗi mô tả biến động hoặc `\"\"` |")
    add("")
    add("Tám khoá `i, e, s, k, im, sn, ts, c` là **bắt buộc**; ba khoá `ek, hz, qf` là **tùy chọn** theo chuẩn ADR 0024")
    add("(khuyến khích phát khi bài có sự kiện hoặc số liệu tài chính cụ thể). Không phát khoá nào ngoài 11 khoá này.")
    add("Giá trị ngoài danh sách cho phép bị từ chối và bài đó phải làm lại. Không có giá trị mặc định thay cho bạn.")
    add("")
    add("Không phát `article_id`, không chép lại tiêu đề, không sinh metadata, không sinh")
    add("`categories`, không tự chấm điểm chất lượng. Hệ thống bên ngoài bù toàn bộ phần đó")
    add("với chi phí bằng không. Mỗi trường bạn phát thừa đều là tiền.")
    add("")
    add("## Phân loại sự kiện, chân trời và chỉ tiêu định lượng (ADR 0024)")
    add("")
    add("### Mã loại sự kiện (`ek`)")
    add("")
    add("| Mã | Ý nghĩa |")
    add("| --- | --- |")
    for code in EVENT_KIND_CODES:
        add(f"| `{code}` | {_EVENT_KIND_DESC[code]} |")
    add("")
    add("Lưu ý: bài viết chỉ mang tính quảng bá thương hiệu, tài trợ từ thiện hoặc trao giải thưởng không kèm số liệu tài chính phải gán `ek = \"PR_CSR\"`.")
    add("")
    add("### Chân trời thời gian (`hz`)")
    add("")
    add("| Mã | Ý nghĩa |")
    add("| --- | --- |")
    for code in HORIZON_CODES:
        add(f"| `{code}` | {_HORIZON_DESC[code]} |")
    add("")
    add("### Chỉ tiêu định lượng (`qf`)")
    add("")
    add("Mỗi phần tử có dạng `[p_idx, METRIC, span, delta]`: đặt `p_idx = -1` khi `span` nằm ở tiêu đề `t`, đặt `p_idx = 0..N` khi `span` nằm ở `p[p_idx]`.")
    add("")
    add("| Mã chỉ tiêu | Ý nghĩa |")
    add("| --- | --- |")
    for code in QF_METRIC_CODES:
        add(f"| `{code}` | {_QF_METRIC_DESC[code]} |")
    add("")
    add("## Mười một mã nhóm thực thể")
    add("")
    add("| Mã | Dùng khi thấy | Ví dụ |")
    add("| --- | --- | --- |")
    for code, desc, ex in GROUP_CODES:
        add(f"| `{code}` | {desc} | {ex} |")
    add("")
    add("Chỉ phát mã nhóm và chuỗi nguyên văn. **Không** phát định danh chuẩn: việc ánh xạ")
    add("sang định danh do hệ thống bên ngoài làm, và nó làm chính xác hơn bạn vì nó có")
    add("toàn bộ danh mục. Bạn thấy `Hòa Phát` thì ghi `Hòa Phát`, hệ thống biết đó là `HPG`.")
    add("")
    add("Riêng nhóm `IND`, hãy phát **đúng tên ngành chuẩn** trong bảng ngành phía dưới nếu")
    add("nhận ra được, vì tên ngành chuẩn khớp trực tiếp một-một. Nếu bài nói `đường sắt`")
    add("thì phát `Vận tải đường bộ & đường sắt`.")
    add("")
    add("## Quy tắc chống nhận nhầm")
    add("")
    add("- **Mã ba ký tự trùng từ viết tắt thông dụng**: `GDP`, `CPI`, `PMI`, `FED`, `USD`,")
    add("  `VND`, `CEO`, `HĐQT`, `UBCK`, `NĐT` thường không phải mã chứng khoán. Ngoại lệ:")
    add("  tin công bố thông tin mở đầu bằng `MÃ:` thì đó chắc chắn là mã, ví dụ")
    add("  `VND: Báo cáo tình hình quản trị` là mã `VND`.")
    add("- **`PGD` trong ngữ cảnh ngân hàng** là phòng giao dịch, không phải mã chứng khoán.")
    add("- **Tên người trùng tên nước**: `Nga` đứng sau danh xưng hoặc họ đệm là tên người,")
    add("  ví dụ `bà Trần Kim Nga`. Không gán thành quốc gia.")
    add("- **Địa danh Việt Nam bắt đầu bằng `Mỹ`**: `Mỹ Tho`, `Mỹ Đình`, `Mỹ Thuận` là địa")
    add("  danh trong nước, không phải nước Mỹ.")
    add("- **Thương hiệu con thuộc tập đoàn mẹ**: cứ phát tên thương hiệu như bài viết dùng")
    add("  (`Bách Hóa Xanh`, `WinMart`, `VinFast`), hệ thống tự quy về mã mẹ.")
    add("- Thà **bỏ sót còn hơn bịa**. Không chắc thì đừng phát.")
    add("")
    add("## Danh mục nhóm đóng")
    add("")
    add("Các nhóm dưới đây đã liệt kê đầy đủ, không có mục nào khác. Dùng đúng tên chuẩn")
    add("hoặc tên gọi khác được liệt kê.")
    add("")
    add("```")
    parts.extend(closed)
    add("```")
    add("")
    add("## Quỹ và chứng khoán khác")
    add("")
    add("```")
    parts.extend(funds)
    add("```")
    add("")
    if tickers:
        add("## Danh mục mã chứng khoán")
        add("")
        add("Bảng này để **nhận ra** doanh nghiệp, không phải để phát định danh. Thấy tên")
        add("doanh nghiệp thì vẫn phát chuỗi nguyên văn như bài viết dùng kèm mã nhóm `COM`;")
        add("thấy mã ba ký tự nguyên dạng thì phát chính mã ấy kèm `TIC`. Việc quy tên về mã")
        add("vẫn do hệ thống bên ngoài làm.")
        add("")
        add("```")
        parts.extend(tickers)
        add("```")
        add("")
    add("## Ví dụ mẫu")
    add("")
    add("Packet vào:")
    add("")
    add("```json")
    add('{"d":"2026-09-18","n":2,"a":[')
    add('{"i":0,"t":"Hòa Phát báo lãi quý 3 tăng 25%, HRC hưởng lợi thuế chống bán phá giá",')
    add(' "p":["Tập đoàn Hòa Phát công bố lợi nhuận sau thuế quý 3 đạt 3.200 tỷ đồng, tăng 25% so với cùng kỳ.",')
    add('      "Sản lượng thép cuộn cán nóng HRC tăng 32%, biên lợi nhuận gộp mở rộng lên 14,1%.",')
    add('      "Ông Trần Đình Long cho biết thuế chống bán phá giá tạo dư địa tăng giá bán nội địa."]},')
    add('{"i":1,"t":"VND: Báo cáo tình hình quản trị công ty 6 tháng đầu năm",')
    add(' "p":["VNDirect công bố báo cáo quản trị định kỳ, không ghi nhận thay đổi nhân sự cấp cao."]}]}')
    add("```")
    add("")
    add("Kết quả ra:")
    add("")
    add("```json")
    add('[{"i":0,"e":[["Hòa Phát","COM","P","+"],["HRC","AST","P","+"],["thuế chống bán phá giá","THM","M","+"],')
    add('  ["ông Trần Đình Long","PER","M","0"],["Vận tải đường bộ & đường sắt","IND","M","0"]],')
    add('  "s":"Hòa Phát đạt lợi nhuận sau thuế 3.200 tỷ đồng trong quý 3, tăng 25% so với cùng kỳ nhờ sản lượng HRC và biên lợi nhuận cải thiện.",')
    add('  "k":["Biên lợi nhuận gộp mở rộng lên 14,1% nhờ giá bán nội địa được thuế tự vệ hỗ trợ",')
    add('       "Sản lượng HRC tăng 32% cho thấy nhu cầu nội địa phục hồi"],')
    add('  "im":"Kết quả vượt kỳ vọng củng cố định giá ngắn hạn; cần theo dõi giá HRC quý 4 và tiến độ áp thuế chính thức.",')
    add('  "sn":"pos","ts":"today","c":[0,1],"ek":"EARN","hz":"act",')
    add('  "qf":[[-1,"NPAT","tăng 25%","+25%"],[0,"NPAT","3.200 tỷ đồng","+25%"],[1,"MARGIN","14,1%",""]]},')
    add(' {"i":1,"e":[["VND","TIC","P","0"]],')
    add('  "s":"VNDirect công bố báo cáo quản trị định kỳ 6 tháng, không có thay đổi nhân sự cấp cao.",')
    add('  "k":["Báo cáo mang tính tuân thủ nghĩa vụ công bố thông tin định kỳ",')
    add('       "Không có thay đổi nhân sự cấp cao nên không phát sinh rủi ro điều hành"],')
    add('  "im":"Không có tác động tới định giá; giá trị chủ yếu nằm ở hồ sơ tuân thủ của doanh nghiệp.",')
    add('  "sn":"neu","ts":"arch","c":[0],"ek":"MGMT_GOV","hz":"act"}]')
    add("```")
    add("")
    add("Lưu ý trong ví dụ: ngành `Vận tải đường bộ & đường sắt` **không** xuất hiện nguyên")
    add("văn trong bài, nhưng vẫn phát vì nhóm `IND` cho phép nhận ra ngành từ ngữ cảnh và")
    add("phát đúng tên chuẩn. Mọi nhóm khác chỉ phát chuỗi có trong tiêu đề hoặc đoạn văn.")
    add("Bài thứ hai chỉ có một đoạn đủ dài nên `c` có đúng một số.")
    add("")
    add("## Nhắc lại lần cuối")
    add("")
    add("Không tool. Không chương trình. Không đọc tệp. Một mảng JSON trong thông điệp cuối.")
    add("")
    add("---")
    add("")
    add(f"<!-- ánh xạ loại sang tiền tố định danh: "
        f"{', '.join(f'{k}->{v}' for k, v in sorted(prefix_map.items()))} -->")

    return "\n".join(parts) + "\n"


def read_variants(meta_path: Path) -> dict:
    """Đọc các biến thể đã bật của prefix đang nằm trên đĩa.

    Args:
        meta_path: Đường dẫn tệp mô tả.

    Returns:
        Từ điển biến thể, rỗng khi chưa có hoặc tệp hỏng.
    """
    try:
        with open(meta_path, encoding="utf-8") as f:
            variants = (json.load(f) or {}).get("variants")
    except (OSError, json.JSONDecodeError):
        return {}
    return variants if isinstance(variants, dict) else {}


def check_preset(content: str, preset: Path) -> bool:
    """In kết quả đối chiếu persona trong preset với nội dung prefix chuẩn.

    Args:
        content: Nội dung prefix chuẩn.
        preset: Đường dẫn tệp preset.

    Returns:
        True khi persona khớp, ngược lại False.
    """
    ok, detail = compare_persona(content, preset)
    if ok:
        print(f"✅ Persona trong preset khớp prefix. {detail}")
        return True
    print(f"❌ Persona trong preset ĐÃ LỆCH prefix: {detail}")
    print(f"   Tệp: {preset}")
    print("   Dán lại trọn nội dung prefix vào `persona` của row "
          f"`tool-subagent-article`. Lệch một dòng là mọi token sau nó trượt bộ nhớ")
    print("   đệm và bị tính giá đắt gấp 50 lần mà không có cảnh báo nào khác.")
    return False


def sync_preset(content: str, preset: Path, *, row_id: str = WORKER_ROW_ID) -> bool:
    """Cập nhật khối `persona: |` của subagent trong tệp preset mà giữ nguyên cấu trúc còn lại.

    Args:
        content: Nội dung prefix chuẩn vừa sinh.
        preset: Đường dẫn tới tệp `agent.cordis.yml`.
        row_id: Mã định danh row subagent mục tiêu.

    Returns:
        True khi cập nhật thành công và `compare_persona` xác nhận khớp.

    Raises:
        FileNotFoundError: Khi tệp preset không tồn tại.
        ValueError: Khi không tìm thấy row mục tiêu hoặc khóa `persona: |`.
        RuntimeError: Khi kết quả sau khi ghi không vượt qua `compare_persona`.
    """
    if not preset.exists():
        raise FileNotFoundError(f"Không tìm thấy tệp preset: {preset}")

    raw_bytes = preset.read_bytes()
    eol = "\r\n" if b"\r\n" in raw_bytes else "\n"
    text = raw_bytes.decode("utf-8")
    lines = text.splitlines()

    row_pattern = re.compile(rf"^\s*-\s*id:\s*{re.escape(row_id)}\b")
    next_row_pattern = re.compile(r"^\s*-\s*id:\s*\S+")
    persona_pattern = re.compile(r"^(\s*)persona:\s*\|\s*(?:#.*)?$")

    row_idx: int | None = None
    for idx, line in enumerate(lines):
        if row_pattern.match(line):
            row_idx = idx
            break
    if row_idx is None:
        raise ValueError(f"Không tìm thấy row `- id: {row_id}` trong {preset}")

    persona_idx: int | None = None
    base_indent = 0
    for idx in range(row_idx + 1, len(lines)):
        if next_row_pattern.match(lines[idx]):
            break
        match = persona_pattern.match(lines[idx])
        if match:
            persona_idx = idx
            base_indent = len(match.group(1))
            break
    if persona_idx is None:
        raise ValueError(f"Không tìm thấy khóa `persona: |` dưới row `{row_id}` trong {preset}")

    end_idx = len(lines)
    for idx in range(persona_idx + 1, len(lines)):
        line = lines[idx]
        if line.strip() == "":
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= base_indent:
            end_idx = idx
            break

    body_indent = " " * (base_indent + 2)
    indented_body = [
        f"{body_indent}{line}" if line else ""
        for line in content.strip().splitlines()
    ]
    new_lines = lines[: persona_idx + 1] + indented_body + lines[end_idx:]
    trailing = eol if text.endswith(("\n", "\r")) else ""
    preset.write_bytes((eol.join(new_lines) + trailing).encode("utf-8"))

    ok, detail = compare_persona(content, preset)
    if not ok:
        raise RuntimeError(f"Đồng bộ preset thất bại sau khi ghi: {detail}")
    return True


def main(argv=None) -> int:
    """Chạy giao diện dòng lệnh sinh prefix.

    Args:
        argv: Danh sách tham số dòng lệnh. Mặc định lấy từ `sys.argv`.

    Returns:
        Mã thoát 0 khi sinh thành công, 1 khi chế độ kiểm phát hiện lệch.
    """
    ap = argparse.ArgumentParser(description="Sinh prefix tĩnh cho worker từ catalog")
    ap.add_argument("--out", default=None,
                    help="Đường dẫn tệp prefix đầu ra")
    ap.add_argument("--preset", default=str(PRESET_PATH),
                    help="Đường dẫn preset chứa persona của worker")
    ap.add_argument("--check", action="store_true",
                    help="Kiểm tệp còn khớp catalog VÀ persona còn khớp tệp, không ghi đè")
    ap.add_argument("--check-preset", action="store_true",
                    help="Chỉ kiểm persona trong preset còn khớp tệp prefix trên đĩa")
    ap.add_argument("--sync-preset", action="store_true",
                    help="Đồng bộ trực tiếp khối persona trong tệp preset sau khi sinh prefix")
    ap.add_argument("--with-tickers", action="store_true",
                    help="Nạp thêm danh mục mã chứng khoán vào prefix (biến thể thí "
                         "nghiệm, xem plan §13). Biến thể được ghi vào tệp mô tả nên "
                         "chế độ kiểm tự dựng lại đúng biến thể ấy")
    args = ap.parse_args(argv)

    if args.out is not None:
        out_path = Path(args.out)
    elif args.check or args.check_preset:
        out_path = resolve_asset("prefix/ARTICLE_SYSTEM_CORE.md")
    else:
        out_path = OUT_DIR / "ARTICLE_SYSTEM_CORE.md"
    preset_path = Path(args.preset)
    meta_path = out_path.with_suffix(".meta.json")

    if args.check_preset:
        if not out_path.exists():
            print("❌ Chưa sinh prefix. Chạy lại không kèm --check-preset.")
            return 1
        return 0 if check_preset(out_path.read_text(encoding="utf-8"), preset_path) else 1

    items = load_catalog()
    # Ở chế độ kiểm, biến thể lấy theo thứ đã ghi trên đĩa trừ khi người vận hành nói
    # khác. Không làm vậy thì một prefix sinh kèm digest mã chứng khoán sẽ bị báo lệch
    # ở mọi lần kiểm dù nó đúng.
    with_tickers = args.with_tickers
    if (args.check and not args.with_tickers
            and read_variants(meta_path).get("tickers")):
        with_tickers = True
    content = build(items, with_tickers=with_tickers)
    content_digest = digest(content)

    if args.check:
        if not out_path.exists():
            print("❌ Chưa sinh prefix. Chạy lại không kèm --check.")
            return 1
        current = out_path.read_text(encoding="utf-8")
        cur_digest = digest(current)
        if cur_digest != content_digest:
            print(f"❌ Prefix ĐÃ LỆCH catalog. trên đĩa={cur_digest} · "
                  f"sinh mới={content_digest}")
            print("   Sinh lại rồi cập nhật persona trong preset, nếu không sẽ vỡ "
                  "bộ nhớ đệm.")
            return 1
        print(f"✅ Prefix khớp catalog. hash={content_digest}")
        return 0 if check_preset(current, preset_path) else 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")

    approx_tokens = len(content) // 3
    tickers = ticker_lines(items) if with_tickers else []
    meta = {
        "hash": content_digest,
        "chars": len(content),
        "approx_tokens": approx_tokens,
        "entities_total": len(items),
        "closed_group_lines": len(digest_lines(items, CLOSED_TYPES)),
        "fund_lines": len(digest_lines(items, FUND_TYPES)),
        "ticker_lines": len(tickers),
        "variants": {"tickers": bool(tickers)},
        "source": str(_entities_path()),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"✅ Đã sinh prefix: {out_path}")
    print(f"   hash={content_digest} · {len(content):,} ký tự · ~{approx_tokens:,} token")
    print(f"   nhóm đóng {meta['closed_group_lines']} dòng · quỹ {meta['fund_lines']} dòng"
          + (f" · mã chứng khoán {meta['ticker_lines']} dòng" if tickers else ""))
    if tickers:
        base = len(build(items, with_tickers=False)) // 3
        print(f"   biến thể digest mã chứng khoán: +{approx_tokens - base:,} token mỗi "
              f"lượt gọi, trúng bộ nhớ đệm từ lượt thứ hai")
    if args.sync_preset:
        sync_preset(content, preset_path)
        print(f"✅ Đã đồng bộ persona vào preset: {preset_path}")
    else:
        print(f"   Dán nội dung tệp này vào `persona` của row `tool-subagent-article`,")
        print(f"   rồi kiểm lại bằng `build_article_prefix.py --check` trước mỗi đợt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
