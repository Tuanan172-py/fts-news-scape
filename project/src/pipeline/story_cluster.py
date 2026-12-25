"""Cluster duplicate articles by story deterministically without deleting or modifying articles (ADR 0016)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

VN_TZ = timezone(timedelta(hours=7))

COPY_CONTAINMENT = 0.95       # copy: nearly verbatim, so inherited citations stay accurate
CANDIDATE_CONTAINMENT = 0.4   # same event: rewritten, partial text overlap
CANDIDATE_STRONG = 0.5
REWRITE_TITLE_STRONG = 0.55
REWRITE_MIN_CONTAINMENT = 0.28
VISUAL_GROUP_TITLE_MIN = 0.40
LEGAL_COPY_TITLE_MIN = 0.90
SHORT_STUB_MAX_CHARS = 600
MIN_SHINGLES_FOR_MATCH = 40   # containment is unreliable for very short articles
TITLE_OVERLAP_MIN = 0.3
COPY_WINDOW_H = 72.0
CANDIDATE_WINDOW_H = 48.0
DOC_KEY_WINDOW_H = 168.0
SHINGLE_WORDS = 5
MIN_BODY_CHARS = 200
BOILERPLATE_DF_RATIO = 0.02   # a shingle present in more than 2% of articles is boilerplate
MAX_POSTING = 200

_WORD = re.compile(r"\w+", re.UNICODE)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_UPPER3 = re.compile(r"\b[A-Z]{3}\b")
_LEGAL_PREFIX_RE = re.compile(r"^\s*[A-Z0-9]{3}\s*:\s+\S")
_INSIDER_TRADE_RE = re.compile(
    r"(?:giao\s+dịch\s+cổ\s+phiếu\s+của\s+người\s+(?:nội\s+bộ|có\s+liên\s+quan)"
    r"|báo\s+cáo\s+kết\s+quả\s+giao\s+dịch|thông\s+báo\s+giao\s+dịch\s+cổ\s+phiếu"
    r"|đăng\s+ký\s+(?:mua|bán)\s+[\d.,]+\s*(?:triệu\s+|nghìn\s+)?cổ\s+phiếu)",
    re.IGNORECASE,
)
_BOND_DEFAULT_RE = re.compile(
    r"(?:chậm\s+thanh\s+toán\s+(?:gốc|lãi)|không\s+thanh\s+toán\s+đúng\s+hạn.*trái\s+phiếu"
    r"|khất\s+nợ\s+trái\s+phiếu)",
    re.IGNORECASE,
)
_ATTACHMENT_STUB_RE = re.compile(
    r"(?:tài\s+liệu\s+đính\s+kèm|tệp\s+đính\s+kèm|file\s+đính\s+kèm"
    r"|xem\s+chi\s+tiết\s+(?:tại|văn\s+bản)|theo\s+thông\s+báo\s+đính\s+kèm|link\s+tải)",
    re.IGNORECASE,
)
_LEGAL_DOC_CODE_RE = re.compile(
    r"\b(?:nghị\s+quyết|quyết\s+định|thông\s+tư|nghị\s+định|công\s+văn)\s+(?:số\s+)?"
    r"(\d{1,5}\s*/\s*(?:\d{4}\s*/\s*)?[a-zđ0-9-]+)\b",
    re.IGNORECASE,
)
_BOND_CODE_RE = re.compile(r"\b([A-Z]{3,5}H\d{6,8}|[A-Z]{3}\d{4,8})\b")

_GOLD_SERIES_RE = re.compile(r"(?:giá\s+vàng|vàng\s+miếng|vàng\s+nhẫn)", re.IGNORECASE)
_GOLD_BRAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sjc", re.compile(r"\bsjc\b", re.IGNORECASE)),
    ("pnj", re.compile(r"\bpnj\b", re.IGNORECASE)),
    ("doji", re.compile(r"\bdoji\b", re.IGNORECASE)),
    ("btmc", re.compile(r"(?:\bbtmc\b|bảo\s+tín\s+minh\s+châu)", re.IGNORECASE)),
    ("btmh", re.compile(r"(?:\bbtmh\b|bảo\s+tín\s+mạnh\s+hải)", re.IGNORECASE)),
    ("phu_quy", re.compile(r"phú\s+quý", re.IGNORECASE)),
    ("mi_hong", re.compile(r"mi\s+hồng", re.IGNORECASE)),
    ("ngoc_tham", re.compile(r"ngọc\s+thẩm", re.IGNORECASE)),
)
_SESSION_PART_RE = re.compile(r"\b(sáng|trưa|chiều|tối|đầu\s+ngày|cuối\s+ngày|đóng\s+cửa)\b", re.IGNORECASE)

_FOREIGN_FLOW_RE = re.compile(
    r"(?:khối\s+ngoại|nhà\s+đầu\s+tư\s+nước\s+ngoài|vốn\s+ngoại|nđtnn)",
    re.IGNORECASE,
)
_PROP_DESK_RE = re.compile(r"\btự\s+doanh\b", re.IGNORECASE)
_INDEX_RECAP_RE = re.compile(
    r"(?:vn-?index|hnx-?index|chứng\s+khoán\s+(?:hôm\s+nay|ngày|phiên)|thị\s+trường\s+phiên|kết\s+phiên)",
    re.IGNORECASE,
)

_AWARD_PR_RE = re.compile(
    r"(?:lễ\s+trao\s+giải|vinh\s+danh|nhận\s+giải\s+thưởng|đạt\s+giải|top\s+(?:10|50|100|500)\b"
    r"|thương\s+hiệu\s+quốc\s+gia)",
    re.IGNORECASE,
)
_CONFERENCE_RE = re.compile(
    r"(?:hội\s+nghị|diễn\s+đàn|tọa\s+đàm|hội\s+thảo)\b",
    re.IGNORECASE,
)
_ROUNDUP_TITLE_RE = re.compile(
    r"(?:điểm\s+tin|tâm\s+điểm|lịch\s+chốt\s+quyền|cổ\s+phiếu\s+cần\s+quan\s+tâm"
    r"|tin\s+doanh\s+nghiệp\s+đáng\s+chú\s+ý|nhận\s+định\s+thị\s+trường)",
    re.IGNORECASE,
)
_COLLAB_VERB_RE = re.compile(
    r"(?:liên\s+danh|hợp\s+tác|ký\s+kết|đồng\s+tài\s+trợ|hợp\s+vốn|sáp\s+nhập"
    r"|thâu\s+tóm|mua\s+lại|chuyển\s+nhượng\s+cho|thoái\s+vốn\s+tại)",
    re.IGNORECASE,
)

_ROUND_RE = re.compile(r"\b(?:lần|đợt)\s+(\d{1,2})\b", re.IGNORECASE)

_NOT_TICKER = frozenset({
    "CEO", "CFO", "COO", "USD", "GDP", "CPI", "IPO", "ETF", "VND", "EUR", "JPY", "CNY",
    "FED", "WTO", "IMF", "OPEC", "ESG", "SME", "FDI", "ODA", "BOT", "VAT", "OTC", "GMT",
    "ROE", "ROA", "EPS", "NHNN", "HDQT", "DHCD", "BCTC", "TTCK", "AI", "PMI", "SJC",
    "TOP", "VIP", "ubnd".upper(),
})


@dataclass
class Doc:
    """Condensed view of an article used for matching.

    Attributes:
        id: `url_title_hash` of the article.
        title: Article title.
        source: Source domain.
        ts: Publication time as epoch seconds, or None.
        text: Plain body text.
        symbols: Stock symbols assigned to the article.
        norm_title: Lowercased NFC-normalized title with collapsed whitespace.
        series: Periodic-series key derived from the normalized title.
        body_sha: SHA-256 of the normalized body, empty when the body is too short.
        nums: Normalized numbers in the title and lead.
        sig_nums: Significant numbers among `nums`.
        tickers: Stock tickers from symbols and the title.
        shingles: Hashes of consecutive word groups of the body.
        raw_len: Length of the normalized body in characters.
        extra: Precomputed domain classification flags and natural document keys.
    """

    id: str
    title: str
    source: str
    ts: float | None
    text: str
    symbols: frozenset[str] = frozenset()
    norm_title: str = ""
    series: str = ""
    body_sha: str = ""
    nums: frozenset[str] = frozenset()
    sig_nums: frozenset[str] = frozenset()
    tickers: frozenset[str] = frozenset()
    shingles: frozenset[int] = frozenset()
    raw_len: int = 0
    extra: dict = field(default_factory=dict)


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", (s or "").lower())


def normalize_number(tok: str) -> str:
    """Strip thousands and decimal separators so two spellings of one number compare equal.

    Args:
        tok: Number string such as `10.000` or `7,5`.

    Returns:
        String containing digits only.
    """
    return re.sub(r"[.,]", "", tok)


def numbers_of(text: str) -> frozenset[str]:
    """Extract the set of normalized numbers that appear in a text.

    Args:
        text: Source text.

    Returns:
        Set of number strings.
    """
    return frozenset(normalize_number(m) for m in _NUMBER.findall(text or ""))


def significant_numbers(nums: frozenset[str]) -> frozenset[str]:
    """Keep numbers with business meaning: at least 3 digits and not a year.

    Args:
        nums: Set of normalized numbers.

    Returns:
        Subset that excludes dates, short ordinals and the years 1990 to 2100.
    """
    return frozenset(n for n in nums if len(n) >= 3 and not (len(n) == 4 and 1990 <= int(n) <= 2100))


def tickers_of(title: str, symbols: frozenset[str]) -> frozenset[str]:
    """Merge the stock symbols assigned to an article with 3-letter uppercase codes in the title.

    Args:
        title: Article title.
        symbols: Stock symbols the scraper assigned to the `symbols` column.

    Returns:
        Set of stock tickers. Used to block wrong merges, not as a recognition result.
    """
    found = {t for t in _UPPER3.findall(title or "") if t not in _NOT_TICKER}
    clean_syms = {s for s in symbols if s not in _NOT_TICKER}
    return frozenset(found | clean_syms)


def series_key(norm_title: str) -> str:
    """Build the periodic-series key: the normalized title with every number replaced by `#`.

    Args:
        norm_title: Lowercased normalized title.

    Returns:
        Key; two articles with the same key but different titles are different issues of one
        series.
    """
    return _NUMBER.sub("#", norm_title)


def shingle_set(text: str, k: int = SHINGLE_WORDS) -> frozenset[int]:
    """Hash every run of k consecutive words of a text into a set of 64-bit integers.

    Args:
        text: Source text.
        k: Number of words per group.

    Returns:
        Set of hashes; empty when the text has fewer than k words.
    """
    words = _WORD.findall(_nfc_lower(text))
    return frozenset(
        int.from_bytes(hashlib.blake2b(" ".join(words[i:i + k]).encode(), digest_size=8).digest(), "big")
        for i in range(max(len(words) - k + 1, 0)))


def _extract_doc_features(title: str, norm_title: str, body: str, tickers: frozenset[str],
                          shingles_count: int) -> dict:
    """Extract deterministic legal, periodic-series, facet, conference and roundup markers.

    Args:
        title: Raw article title.
        norm_title: Lowercased normalized title.
        body: Lowercased normalized body text.
        tickers: Extracted stock tickers.
        shingles_count: Number of body word shingles.

    Returns:
        Feature dictionary stored on `Doc.extra`.
    """
    lead_norm = f"{norm_title} {body[:500]}"
    has_legal_prefix = bool(_LEGAL_PREFIX_RE.match(title or ""))
    has_insider = bool(_INSIDER_TRADE_RE.search(norm_title))
    has_bond_default = bool(_BOND_DEFAULT_RE.search(lead_norm))
    bond_codes = frozenset(m.upper() for m in _BOND_CODE_RE.findall(f"{title or ''} {(body or '')[:500].upper()}"))
    doc_codes = frozenset(
        re.sub(r"\s+", "", m.lower()) for m in _LEGAL_DOC_CODE_RE.findall(lead_norm)
    )
    doc_keys = frozenset(
        {f"doc:{c}" for c in doc_codes} | {f"bond:{b}" for b in bond_codes}
    )
    is_legal = has_legal_prefix or has_insider or (has_bond_default and not bond_codes)
    is_stub = len(body) < SHORT_STUB_MAX_CHARS and (
        shingles_count < MIN_SHINGLES_FOR_MATCH or bool(_ATTACHMENT_STUB_RE.search(body))
    )

    is_gold_series = bool(_GOLD_SERIES_RE.search(norm_title))
    gold_brands = frozenset(
        name for name, pat in _GOLD_BRAND_PATTERNS if pat.search(norm_title)
    ) if is_gold_series else frozenset()
    sess_match = _SESSION_PART_RE.search(norm_title)
    session_part = sess_match.group(1).lower() if sess_match else ""

    has_foreign = bool(_FOREIGN_FLOW_RE.search(norm_title))
    has_prop = bool(_PROP_DESK_RE.search(norm_title))
    has_index = bool(_INDEX_RECAP_RE.search(norm_title))
    if has_foreign:
        market_facet = "foreign_flow"
    elif has_prop:
        market_facet = "prop_desk"
    elif has_index:
        market_facet = "index_session"
    else:
        market_facet = ""

    is_award = bool(_AWARD_PR_RE.search(norm_title))
    is_conference = bool(_CONFERENCE_RE.search(norm_title))
    is_roundup = (
        bool(_ROUNDUP_TITLE_RE.search(norm_title))
        or (len(tickers) >= 3 and not bool(_COLLAB_VERB_RE.search(lead_norm)))
    )
    rounds = frozenset(_ROUND_RE.findall(norm_title))

    return {
        "is_legal": is_legal,
        "is_stub": is_stub,
        "doc_keys": doc_keys,
        "is_gold_series": is_gold_series,
        "gold_brands": gold_brands,
        "session_part": session_part,
        "market_facet": market_facet,
        "is_award": is_award,
        "is_conference": is_conference,
        "is_roundup": is_roundup,
        "rounds": rounds,
    }


def make_doc(article_id: str, title: str, source: str, ts: float | None, text: str,
             symbols: frozenset[str] = frozenset()) -> Doc:
    """Build a Doc from the raw fields of an article.

    Args:
        article_id: `url_title_hash` of the article.
        title: Title.
        source: Source domain.
        ts: Publication time as epoch seconds, or None.
        text: Plain body text.
        symbols: Stock symbols assigned to the article.

    Returns:
        Doc with all matching features precomputed.
    """
    norm_title = re.sub(r"\s+", " ", _nfc_lower(title)).strip()
    body = re.sub(r"\s+", " ", _nfc_lower(text)).strip()
    lead = f"{title} {(text or '')[:600]}"
    nums = numbers_of(lead)
    tickers = tickers_of(title, symbols)
    shingles = shingle_set(text or "")
    extra = _extract_doc_features(title or "", norm_title, body, tickers, len(shingles))
    return Doc(
        id=article_id, title=title, source=source, ts=ts, text=text or "", symbols=symbols,
        norm_title=norm_title, series=series_key(norm_title),
        body_sha=hashlib.sha256(body.encode()).hexdigest() if len(body) >= MIN_BODY_CHARS else "",
        nums=nums, sig_nums=significant_numbers(nums),
        tickers=tickers, shingles=shingles, raw_len=len(body), extra=extra)


class _UF:
    """Track disjoint sets with path compression for connected-component clustering."""

    def __init__(self, items) -> None:
        """Initialize each item in its own singleton set."""
        self.p = {i: i for i in items}

    def find(self, x):
        """Return the root representative of `x` with path compression."""
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b) -> None:
        """Merge the sets containing `a` and `b`."""
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _hours(a: Doc, b: Doc) -> float:
    if a.ts is None or b.ts is None:
        return 0.0
    return abs(a.ts - b.ts) / 3600.0


_DATE_TOKEN = re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b")


def has_legal_antonym_flip(a: Doc, b: Doc) -> bool:
    """Detect opposing corporate-action directions or tranche numbers between two titles.

    Blocks merging opposite insider trades (buy versus sell), opposite equity transfers
    (acquire versus divest), registration notices versus completion reports, approvals versus
    cancellations, appointments versus dismissals, and distinct tranche ordinals.

    Args:
        a: First article.
        b: Second article.

    Returns:
        True when the two titles express mutually exclusive legal actions or tranches.
    """
    ta, tb = a.norm_title, b.norm_title
    ra, rb = a.extra.get("rounds") or frozenset(), b.extra.get("rounds") or frozenset()
    if ra and rb and ra != rb:
        return True

    def _exclusive_flip(pat_pos: str, pat_neg: str, mask: str | None = None) -> bool:
        sa = re.sub(mask, " ", ta) if mask else ta
        sb = re.sub(mask, " ", tb) if mask else tb
        pa, na = bool(re.search(pat_pos, sa)), bool(re.search(pat_neg, sa))
        pb, nb = bool(re.search(pat_pos, sb)), bool(re.search(pat_neg, sb))
        return (pa and not na and nb and not pb) or (na and not pa and pb and not nb)

    if _exclusive_flip(r"\b(?:đăng\s+ký\s+mua|mua\s+vào|mua\s+thêm)\b",
                       r"\b(?:đăng\s+ký\s+bán|bán\s+ra|bán\s+bớt|thoái\s+vốn)\b"):
        return True
    if _exclusive_flip(r"nhận\s+chuyển\s+nhượng", r"chuyển\s+nhượng", mask=r"nhận\s+chuyển\s+nhượng"):
        return True
    if _exclusive_flip(r"\bđăng\s+ký\s+(?:mua|bán|giao\s+dịch)\b",
                       r"\b(?:báo\s+cáo\s+kết\s+quả|kết\s+quả\s+giao\s+dịch|đã\s+hoàn\s+tất|hoàn\s+tất\s+giao\s+dịch)\b"):
        return True
    if _exclusive_flip(r"\b(?:thông\s+qua|phê\s+duyệt|chấp\s+thuận)\b",
                       r"\b(?:tạm\s+dừng|hủy\s+bỏ|thu\s+hồi|bãi\s+bỏ)\b"):
        return True
    if _exclusive_flip(r"\bbổ\s+nhiệm\b", r"\b(?:miễn\s+nhiệm|từ\s+nhiệm|bãi\s+nhiệm)\b"):
        return True
    return False


def _same_series_other_issue(a: Doc, b: Doc) -> bool:
    """Return True if the two articles are different issues or brand tables of a periodic series.

    Separates dated columns across days and separates same-day gold price tables published for
    different jewellery brands or different intraday sessions (Decision 4a).

    Args:
        a: First article.
        b: Second article.

    Returns:
        True for different issues or brand tables of a periodic series.
    """
    if a.extra.get("is_gold_series") and b.extra.get("is_gold_series"):
        ba = a.extra.get("gold_brands") or frozenset()
        bb = b.extra.get("gold_brands") or frozenset()
        if ba != bb:
            return True
        sa = a.extra.get("session_part") or ""
        sb = b.extra.get("session_part") or ""
        if sa and sb and sa != sb:
            return True
    if a.norm_title == b.norm_title:
        return False
    da, db = set(_DATE_TOKEN.findall(a.norm_title)), set(_DATE_TOKEN.findall(b.norm_title))
    if da and db and da != db:
        return True
    return bool(a.series) and a.series == b.series and "#" in a.series


_LEGAL_BOILERPLATE_PHRASES = (
    "nghị quyết", "quyết định", "thông tư", "nghị định", "công văn", "tờ trình",
    "công bố thông tin", "hội đồng quản trị", "đại hội đồng cổ đông",
    "ủy ban nhân dân", "uỷ ban nhân dân", "thành phố", "tỉnh",
    "ban hành", "thông qua", "phê duyệt", "về việc",
)
_LEGAL_BOILERPLATE_WORDS = frozenset({
    "số", "về", "việc", "qua", "của", "tại", "ngày", "tháng", "năm", "lần", "đợt",
    "theo", "từ", "đã", "vừa", "ký", "trong", "với", "các", "cho", "được",
    "hđqt", "đhđcđ", "ubnd", "nhnn", "btc", "cp", "nq", "qđ", "tt", "nđ", "cv", "tb",
})


def _legal_subject_words(d: Doc) -> set[str]:
    """Extract substantive non-boilerplate words from an article title and lead snippet.

    Args:
        d: Article document to inspect.

    Returns:
        Lowercase substantive subject words with legal citation boilerplate removed.
    """
    raw = f"{d.norm_title} {_nfc_lower((d.text or '')[:350])}"
    for phrase in _LEGAL_BOILERPLATE_PHRASES:
        raw = raw.replace(phrase, " ")
    return {
        w for w in _WORD.findall(raw)
        if len(w) > 1 and not w.isdigit() and w not in _LEGAL_BOILERPLATE_WORDS
    }


def _legal_subject_overlap(a: Doc, b: Doc) -> float:
    """Compute non-boilerplate title-and-lead Jaccard similarity for legal document comparisons.

    Strips generic legal citation phrases and digits so two unrelated issuers or provinces sharing
    an annual sequence number such as `01/2026/NQ-HĐQT` or `15/2026/QĐ-UBND` score near zero.

    Args:
        a: First article.
        b: Second article.

    Returns:
        Jaccard similarity from 0.0 to 1.0 over substantive subject words.
    """
    wa = _legal_subject_words(a)
    wb = _legal_subject_words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _domain_boundary_conflict(a: Doc, b: Doc, tj: float) -> bool:
    """Enforce owner-approved domain separation rules 3A, 4a, 4b, 4c, and 4d on non-copy pairs.

    Args:
        a: First article.
        b: Second article.
        tj: Jaccard word overlap between the two normalized titles.

    Returns:
        True when a domain boundary forbids merging the pair into one story cluster.
    """
    if has_legal_antonym_flip(a, b):
        return True
    # Decision 4d: multi-ticker roundups never merge into or bridge story clusters.
    if a.extra.get("is_roundup") or b.extra.get("is_roundup"):
        return True
    # Decision 4a: gold price tables with distinct brands or distinct series issues stay separate.
    if _same_series_other_issue(a, b):
        return True
    # Decision 4b: VN-Index session recap vs foreign/prop-desk trading flow stay separate.
    fa, fb = a.extra.get("market_facet") or "", b.extra.get("market_facet") or ""
    if fa and fb and fa != fb:
        return True
    # Decision 4c: award PR articles and multi-topic conference speeches stay separate unless title topic matches.
    if a.extra.get("is_award") or b.extra.get("is_award"):
        if a.tickers != b.tickers or tj < 0.65:
            return True
    if (a.extra.get("is_conference") or b.extra.get("is_conference")) and tj < 0.45:
        shared_keys = (a.extra.get("doc_keys") or frozenset()) & (b.extra.get("doc_keys") or frozenset())
        if not shared_keys or (a.tickers != b.tickers) or _legal_subject_overlap(a, b) < 0.25:
            return True
    # Decision 3A: legal disclosures are exempt from fuzzy semantic merging unless sharing an exact doc/bond key
    # belonging to the same issuer and substantive subject.
    if a.extra.get("is_legal") or b.extra.get("is_legal"):
        shared_keys = (a.extra.get("doc_keys") or frozenset()) & (b.extra.get("doc_keys") or frozenset())
        if not shared_keys:
            return True
        if (a.tickers or b.tickers) and a.tickers != b.tickers:
            return True
        has_bond_key = any(k.startswith("bond:") for k in shared_keys)
        min_subj = 0.12 if a.tickers else 0.28
        if not has_bond_key and _legal_subject_overlap(a, b) < min_subj:
            return True
    return False


def title_overlap(a: Doc, b: Doc) -> float:
    """Compute the word overlap between two titles as Jaccard similarity over word sets.

    Args:
        a: First article.
        b: Second article.

    Returns:
        Value from 0 to 1.
    """
    wa, wb = set(_WORD.findall(a.norm_title)), set(_WORD.findall(b.norm_title))
    return len(wa & wb) / max(len(wa | wb), 1)


def is_valid_copy_pair(a: Doc, b: Doc, *, containment: float = 1.0) -> bool:
    """Verify all five P1-fixed copy guards before allowing two articles to share a copy component.

    Guards enforced:
    1. Exact ticker-set equality (`a.tickers == b.tickers`).
    2. Exact normalized number-set equality (`a.nums == b.nums`).
    3. Within the 72-hour copy window and not distinct issues/brands of a periodic series.
    4. Containment at least `COPY_CONTAINMENT`; legal disclosures or short attachment stubs
       additionally require title word overlap at least `LEGAL_COPY_TITLE_MIN` (0.90).
    5. Zero opposing corporate-action verbs or tranche flips (`has_legal_antonym_flip`).

    Args:
        a: First article.
        b: Second article.
        containment: Shingle containment score (1.0 for exact `body_sha` matches).

    Returns:
        True when `b` can safely inherit the analysis of `a` as a verbatim copy.
    """
    if containment < COPY_CONTAINMENT:
        return False
    if _hours(a, b) > COPY_WINDOW_H:
        return False
    if a.tickers != b.tickers:
        return False
    if a.nums != b.nums:
        return False
    if _same_series_other_issue(a, b):
        return False
    if has_legal_antonym_flip(a, b):
        return False
    fa, fb = a.extra.get("market_facet") or "", b.extra.get("market_facet") or ""
    if fa and fb and fa != fb:
        return False
    tj = title_overlap(a, b)
    if (a.extra.get("is_conference") or b.extra.get("is_conference")) and tj < 0.45:
        return False
    if (a.extra.get("is_award") or b.extra.get("is_award")) and tj < 0.65:
        return False
    if (a.extra.get("is_roundup") or b.extra.get("is_roundup")) and tj < 0.60:
        return False
    needs_strict_title = (
        a.extra.get("is_legal")
        or b.extra.get("is_legal")
        or a.extra.get("is_stub")
        or b.extra.get("is_stub")
    )
    if needs_strict_title and tj < LEGAL_COPY_TITLE_MIN:
        return False
    return True


def _pick_rep(members: list[Doc]) -> Doc:
    return min(members, key=lambda d: (d.ts if d.ts is not None else float("inf"), -d.raw_len, d.id))


def _pair_scores(docs: list[Doc]) -> dict[tuple[int, int], tuple[float, float, int]]:
    """Compute containment and Jaccard for pairs that share non-boilerplate shingles."""
    df: Counter = Counter()
    for d in docs:
        df.update(d.shingles)
    limit = max(5, int(BOILERPLATE_DF_RATIO * len(docs)))
    kept = [frozenset(s for s in d.shingles if df[s] <= limit) for d in docs]
    index: dict[int, list[int]] = defaultdict(list)
    for i, sh in enumerate(kept):
        for s in sh:
            index[s].append(i)
    shared: Counter = Counter()
    for posting in index.values():
        if 1 < len(posting) <= MAX_POSTING:
            for x in range(len(posting)):
                for y in range(x + 1, len(posting)):
                    shared[(posting[x], posting[y])] += 1
    out = {}
    for (i, j), n in shared.items():
        union = len(kept[i]) + len(kept[j]) - n
        cont = n / max(min(len(kept[i]), len(kept[j])), 1)
        if min(len(kept[i]), len(kept[j])) < MIN_SHINGLES_FOR_MATCH:
            continue
        out[(i, j)] = (cont, n / max(union, 1), n)
    return out


def _cluster_id(canonical_id: str) -> str:
    return "S" + hashlib.sha1(canonical_id.encode()).hexdigest()[:12]


def build_clusters(docs: list[Doc]) -> list[dict]:
    """Group articles into story clusters and assign a role to each article.

    Roles: `canonical` (full analysis), `copy` (inherits the result of an article in the
    same copy component after passing all five P1-fixed guards), `candidate` (same event as
    another component in the cluster).

    Args:
        docs: Articles in the window to cluster.

    Returns:
        Rows for `cluster_members`; each row has the keys article_id, cluster_id, role,
        method, score and evidence (dict).
    """
    n = len(docs)
    ids = list(range(n))
    copy_uf = _UF(ids)
    copy_edge: dict[int, tuple[float, str]] = {}      # vertex -> (score, method) of the merged edge

    # T0 (P1-fixed): identical body hash guarded by ticker, number, window, title-stub, and antonym checks.
    by_sha: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(docs):
        if d.body_sha:
            by_sha[d.body_sha].append(i)
    for group in by_sha.values():
        ordered = sorted(
            group,
            key=lambda idx: (docs[idx].ts if docs[idx].ts is not None else float("inf"), docs[idx].id),
        )
        for pos, k in enumerate(ordered[1:], start=1):
            for prev in ordered[:pos]:
                if is_valid_copy_pair(docs[prev], docs[k], containment=1.0):
                    copy_uf.union(prev, k)
                    copy_edge[k] = (1.0, "sha")
                    break

    # T1 copy shingles and T2/T3 candidate edges.
    pair_map = _pair_scores(docs)
    cand_edges: list[tuple[int, int, float, dict]] = []
    seen_cand_pairs: set[tuple[int, int]] = set()
    visual_links: dict[int, tuple[float, str]] = {}

    for (i, j), (cont, jac, _shared) in pair_map.items():
        a, b = docs[i], docs[j]
        if is_valid_copy_pair(a, b, containment=cont):
            copy_uf.union(i, j)
            copy_edge.setdefault(i, (round(cont, 3), "shingle"))
            copy_edge.setdefault(j, (round(cont, 3), "shingle"))
            continue
        dt = _hours(a, b)
        if dt > CANDIDATE_WINDOW_H:
            continue
        tj = title_overlap(a, b)
        shared_t = a.tickers & b.tickers
        shared_n = a.sig_nums & b.sig_nums
        if _domain_boundary_conflict(a, b, tj):
            # Record adjacent visual-group hint when a legal filing and press article cover the same ticker/numbers.
            if (shared_t and tj >= VISUAL_GROUP_TITLE_MIN and not has_legal_antonym_flip(a, b)
                    and not a.extra.get("is_roundup") and not b.extra.get("is_roundup")):
                later_idx, earlier_doc = (j, a) if (a.ts or 0) <= (b.ts or 0) else (i, b)
                if tj > visual_links.get(later_idx, (0.0, ""))[0]:
                    visual_links[later_idx] = (round(tj, 3), earlier_doc.id)
            continue
        anchored = bool(shared_t) or len(shared_n) >= 2
        strong = cont >= CANDIDATE_STRONG and anchored and (bool(shared_n) or tj >= TITLE_OVERLAP_MIN)
        untagged = cont >= CANDIDATE_CONTAINMENT and not a.tickers and not b.tickers and tj >= TITLE_OVERLAP_MIN
        rewrite_match = (
            cont >= REWRITE_MIN_CONTAINMENT
            and tj >= REWRITE_TITLE_STRONG
            and a.tickers == b.tickers
            and (not a.sig_nums or not b.sig_nums or bool(shared_n))
        )
        if strong or untagged or rewrite_match:
            pair_key = (min(i, j), max(i, j))
            seen_cand_pairs.add(pair_key)
            cand_edges.append((i, j, round(max(cont, tj * 0.85), 3), {
                "containment": round(cont, 3), "jaccard": round(jac, 3), "title_overlap": round(tj, 3),
                "shared_tickers": sorted(shared_t), "shared_numbers": sorted(shared_n)[:6]}))

    # Deterministic natural-key edges (exact Resolution/Decision/Circular or Bond code within 7 days).
    by_doc_key: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(docs):
        for dk in d.extra.get("doc_keys") or ():
            by_doc_key[dk].append(i)
    for dk, members in by_doc_key.items():
        if not (1 < len(members) <= 40):
            continue
        for x in range(len(members)):
            for y in range(x + 1, len(members)):
                i, j = members[x], members[y]
                pair_key = (min(i, j), max(i, j))
                if pair_key in seen_cand_pairs:
                    continue
                a, b = docs[i], docs[j]
                if _hours(a, b) > DOC_KEY_WINDOW_H:
                    continue
                is_bond = dk.startswith("bond:")
                if (a.tickers or b.tickers) and a.tickers != b.tickers:
                    continue
                cont, _jac, _n_sh = pair_map.get(pair_key, (0.0, 0.0, 0))
                tj = title_overlap(a, b)
                subj_tj = _legal_subject_overlap(a, b)
                if not is_bond:
                    if a.tickers:
                        if subj_tj < 0.12 and cont < 0.25:
                            continue
                    else:
                        if subj_tj < 0.28 or (cont < 0.25 and tj < 0.35):
                            continue
                if _domain_boundary_conflict(a, b, tj):
                    continue
                seen_cand_pairs.add(pair_key)
                cand_edges.append((i, j, 0.92, {
                    "doc_key": dk, "title_overlap": round(tj, 3),
                    "shared_tickers": sorted(a.tickers & b.tickers),
                    "shared_numbers": sorted(a.sig_nums & b.sig_nums)[:6]}))

    # High-title-overlap visual grouping hints for unmerged same-ticker items within 48h.
    by_ticker: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(docs):
        if len(d.tickers) == 1 and not d.extra.get("is_roundup"):
            by_ticker[next(iter(d.tickers))].append(i)
    for t_members in by_ticker.values():
        if not (1 < len(t_members) <= 60):
            continue
        for x in range(len(t_members)):
            for y in range(x + 1, len(t_members)):
                i, j = t_members[x], t_members[y]
                a, b = docs[i], docs[j]
                if _hours(a, b) > CANDIDATE_WINDOW_H or has_legal_antonym_flip(a, b):
                    continue
                tj = title_overlap(a, b)
                if tj >= VISUAL_GROUP_TITLE_MIN:
                    later_idx, earlier_doc = (j, a) if (a.ts or 0) <= (b.ts or 0) else (i, b)
                    if tj > visual_links.get(later_idx, (0.0, ""))[0]:
                        visual_links[later_idx] = (round(tj, 3), earlier_doc.id)

    # Copy component to representative.
    comp_members: dict[int, list[int]] = defaultdict(list)
    for i in ids:
        comp_members[copy_uf.find(i)].append(i)
    rep_of_comp = {c: _pick_rep([docs[i] for i in m]) for c, m in comp_members.items()}
    comp_of = {i: copy_uf.find(i) for i in ids}

    # Story clusters: each component links only to its best earlier neighbour, so a chain of
    # weak edges does not bridge several different events of the same ticker.
    def _order(c: int) -> tuple:
        r = rep_of_comp[c]
        return (r.ts if r.ts is not None else float("inf"), r.id)

    neighbours: dict[int, list[tuple[float, int, dict]]] = defaultdict(list)
    for i, j, score, ev in cand_edges:
        ci, cj = comp_of[i], comp_of[j]
        if ci == cj:
            continue
        later, earlier = (ci, cj) if _order(ci) > _order(cj) else (cj, ci)
        neighbours[later].append((score, earlier, ev))
    story_uf = _UF(list(comp_members))
    best_anchor: dict[int, tuple[float, int, dict]] = {}
    for c, options in neighbours.items():
        score, parent, ev = max(options, key=lambda o: o[0])
        story_uf.union(parent, c)
        best_anchor[c] = (score, parent, ev)

    stories: dict[int, list[int]] = defaultdict(list)
    for c in comp_members:
        stories[story_uf.find(c)].append(c)

    series_groups: Counter = Counter(
        d.series for d in docs if ("#" in d.series or d.extra.get("is_gold_series"))
    )
    now = datetime.now(VN_TZ).isoformat(timespec="seconds")
    rows: list[dict] = []
    for comps in stories.values():
        reps = {c: rep_of_comp[c] for c in comps}
        canon_comp = min(comps, key=lambda c: (
            reps[c].ts if reps[c].ts is not None else float("inf"), -reps[c].raw_len, reps[c].id))
        canonical = reps[canon_comp]
        cid = _cluster_id(canonical.id)
        for c in comps:
            rep = reps[c]
            for i in comp_members[c]:
                d = docs[i]
                if d.id == rep.id:
                    if c == canon_comp:
                        role, method, score, ev = "canonical", "single", None, {}
                        if series_groups.get(d.series, 0) > 1 or d.extra.get("is_gold_series"):
                            if series_groups.get(d.series, 0) > 1 or d.extra.get("gold_brands"):
                                method = "series"
                                ev = {"series_key": d.series}
                                if d.extra.get("gold_brands"):
                                    ev["gold_brands"] = sorted(d.extra["gold_brands"])
                        if d.extra.get("is_roundup"):
                            ev = {**ev, "is_roundup": True}
                        if i in visual_links:
                            ev = {**ev, "visual_anchor": visual_links[i][1]}
                    else:
                        score, anchor_c, ev = best_anchor.get(c, (None, canon_comp, {}))
                        ev = {**ev, "same_event_as": rep_of_comp[anchor_c].id}
                        role = "candidate"
                        method = "doc_key" if "doc_key" in ev else "shingle"
                else:
                    sc, how = copy_edge.get(i, (1.0, "sha"))
                    role, method, score = "copy", how, sc
                    ev = {"inherit_from": rep.id}
                rows.append({"article_id": d.id, "cluster_id": cid, "role": role, "method": method,
                             "score": score, "evidence": ev, "decided_by": "code", "decided_at": now})
    return rows


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=VN_TZ)).timestamp()


def _symbols(raw) -> frozenset[str]:
    if not raw:
        return frozenset()
    try:
        val = json.loads(raw)
        return frozenset(str(x).upper() for x in val) if isinstance(val, list) else frozenset()
    except (ValueError, TypeError):
        return frozenset(s.strip().upper() for s in str(raw).split(",") if s.strip())


def load_docs(conn: sqlite3.Connection, since_day: str) -> list[Doc]:
    """Load articles with content from `since_day` onward for clustering.

    Args:
        conn: Connection to the operational DB.
        since_day: ISO day `YYYY-MM-DD` used as the lower bound on publication or capture time.

    Returns:
        Docs, with articles lacking content excluded.
    """
    rows = conn.execute(
        "SELECT url_title_hash, title, source_domain, published_at, fetched_at, content_text, symbols "
        "FROM articles WHERE COALESCE(NULLIF(published_at,''), fetched_at) >= ? "
        "AND content_text IS NOT NULL AND length(content_text) > 0", (since_day,)).fetchall()
    return [make_doc(r[0], r[1], r[2], _epoch(r[3]) or _epoch(r[4]), r[5], _symbols(r[6]))
            for r in rows]


def _stabilize_cluster_ids(conn: sqlite3.Connection, rows: list[dict],
                           by_id: dict[str, Doc]) -> tuple[list[dict], set[str]]:
    """Preserve existing cluster IDs across rolling windows so aging out day-1 articles never mutates IDs.

    Args:
        conn: Connection to the operational DB.
        rows: Newly computed rows from `build_clusters`.
        by_id: Map from `article_id` to `Doc`.

    Returns:
        Pair of (rows with stabilized `cluster_id`, set of prior cluster IDs touched by these articles).
    """
    if not rows:
        return rows, set()
    aids = [r["article_id"] for r in rows]
    prior_cid_of: dict[str, str] = {}
    for i in range(0, len(aids), 500):
        chunk = aids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for aid, old_cid in conn.execute(
                f"SELECT article_id, cluster_id FROM cluster_members WHERE article_id IN ({marks})",
                chunk):
            if old_cid:
                prior_cid_of[aid] = old_cid
    if not prior_cid_of:
        return rows, set()

    old_cids = sorted(set(prior_cid_of.values()))
    prior_canon_of: dict[str, str] = {}
    prior_size_of: dict[str, int] = {}
    for i in range(0, len(old_cids), 500):
        chunk = old_cids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for cid, canon_id, n_mem in conn.execute(
                f"SELECT cluster_id, canonical_id, COALESCE(n_members, 0) "
                f"FROM story_clusters WHERE cluster_id IN ({marks})",
                chunk):
            prior_canon_of[cid] = canon_id or ""
            prior_size_of[cid] = int(n_mem or 0)

    grouped: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        grouped[r["cluster_id"]].append(r)

    def _cluster_sort_key(item: tuple[str, list[dict]]) -> tuple:
        _, members = item
        stamps = [by_id[m["article_id"]].ts for m in members if by_id[m["article_id"]].ts is not None]
        return (min(stamps) if stamps else float("inf"), -len(members), item[0])

    claimed_cids: set[str] = set()
    remap: dict[str, str] = {}
    for new_cid, members in sorted(grouped.items(), key=_cluster_sort_key):
        member_ids = {m["article_id"] for m in members}
        candidate_old: list[tuple[int, int, str]] = []
        counts = Counter(prior_cid_of[m["article_id"]] for m in members if m["article_id"] in prior_cid_of)
        for old_cid, overlap_n in counts.items():
            if old_cid in claimed_cids:
                continue
            # Do not inherit IDs from polluted mega-clusters (> 20 members) when splitting into small clusters.
            if prior_size_of.get(old_cid, 0) > 20 and len(members) <= 3:
                continue
            has_orig_canon = 1 if prior_canon_of.get(old_cid) in member_ids else 0
            # Only preserve an aged-out multi-member cluster ID when the surviving group still represents
            # that cluster cleanly (either holds original canonical or all surviving window members stay together).
            total_in_window_with_old = sum(1 for v in prior_cid_of.values() if v == old_cid)
            if has_orig_canon or overlap_n == total_in_window_with_old:
                candidate_old.append((has_orig_canon, overlap_n, old_cid))
        if candidate_old:
            chosen = max(candidate_old)[2]
            remap[new_cid] = chosen
            claimed_cids.add(chosen)
        else:
            claimed_cids.add(new_cid)

    if remap:
        for r in rows:
            r["cluster_id"] = remap.get(r["cluster_id"], r["cluster_id"])
    return rows, set(prior_cid_of.values())


def refresh_story_cluster_rollups(conn: sqlite3.Connection, cluster_ids: set[str],
                                  now_iso: str) -> None:
    """Recompute `story_clusters` counts and bounds directly from `cluster_members JOIN articles`.

    Eliminates `n_members` and `n_sources` drift when earlier window members age out or split
    into new clusters.

    Args:
        conn: Write connection to the operational DB.
        cluster_ids: Set of touched cluster identifiers (both newly written and previously held).
        now_iso: Timestamp recorded in `story_clusters.built_at`.
    """
    if not cluster_ids:
        return
    cids = sorted(c for c in cluster_ids if c)
    for i in range(0, len(cids), 400):
        chunk = cids[i:i + 400]
        marks = ",".join("?" * len(chunk))
        member_rows = conn.execute(
            f"SELECT cm.cluster_id, cm.article_id, cm.role, a.source_domain, "
            f"COALESCE(NULLIF(a.published_at, ''), a.fetched_at) AS ts_raw "
            f"FROM cluster_members cm "
            f"LEFT JOIN articles a ON a.url_title_hash = cm.article_id "
            f"WHERE cm.cluster_id IN ({marks})",
            chunk,
        ).fetchall()
        by_cid: dict[str, list[tuple]] = defaultdict(list)
        for row in member_rows:
            by_cid[row[0]].append(row)
        for cid in chunk:
            mrows = by_cid.get(cid)
            if not mrows:
                conn.execute("DELETE FROM story_clusters WHERE cluster_id = ?", (cid,))
                continue
            canons = [m for m in mrows if m[2] == "canonical"]
            ordered_all = sorted(mrows, key=lambda m: (_epoch(m[4]) or float("inf"), m[1]))
            if canons:
                canon_pick = min(canons, key=lambda m: (_epoch(m[4]) or float("inf"), m[1]))
            else:
                canon_pick = ordered_all[0]
                conn.execute(
                    "UPDATE cluster_members SET role = 'canonical' WHERE article_id = ?",
                    (canon_pick[1],),
                )
            epochs = [_epoch(m[4]) for m in mrows if _epoch(m[4]) is not None]
            fmt_ts = (
                lambda ep: datetime.fromtimestamp(ep, VN_TZ).isoformat(timespec="seconds")
                if ep is not None
                else None
            )
            sources = {m[3] for m in mrows if m[3]}
            conn.execute(
                "INSERT INTO story_clusters (cluster_id, canonical_id, first_seen_at, last_seen_at, "
                "n_members, n_sources, built_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cluster_id) DO UPDATE SET canonical_id=excluded.canonical_id, "
                "first_seen_at=excluded.first_seen_at, last_seen_at=excluded.last_seen_at, "
                "n_members=excluded.n_members, n_sources=excluded.n_sources, built_at=excluded.built_at",
                (
                    cid,
                    canon_pick[1],
                    fmt_ts(min(epochs)) if epochs else None,
                    fmt_ts(max(epochs)) if epochs else None,
                    len(mrows),
                    max(len(sources), 1) if mrows else 0,
                    now_iso,
                ),
            )


def write_clusters(conn: sqlite3.Connection, rows: list[dict], docs: list[Doc]) -> dict[str, int]:
    """Write clusters to `cluster_members` and `story_clusters` with stable IDs and exact rollups.

    Args:
        conn: Write connection to the operational DB. The function commits when done.
        rows: Output of `build_clusters`.
        docs: Docs used to build the clusters, used to count sources and time bounds.

    Returns:
        Counts per role and the number of clusters in the current window.
    """
    by_id = {d.id: d for d in docs}
    now = datetime.now(VN_TZ).isoformat(timespec="seconds")
    rows, prior_cids = _stabilize_cluster_ids(conn, rows, by_id)
    conn.executemany(
        "INSERT INTO cluster_members (article_id, cluster_id, role, method, score, evidence, "
        "decided_by, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(article_id) DO UPDATE SET cluster_id=excluded.cluster_id, role=excluded.role, "
        "method=excluded.method, score=excluded.score, evidence=excluded.evidence, "
        "decided_by=excluded.decided_by, decided_at=excluded.decided_at",
        [(r["article_id"], r["cluster_id"], r["role"], r["method"], r["score"],
          json.dumps(r["evidence"], ensure_ascii=False), r["decided_by"], r["decided_at"])
         for r in rows])
    active_cids = {r["cluster_id"] for r in rows}
    refresh_story_cluster_rollups(conn, active_cids | prior_cids, now)
    conn.execute("DELETE FROM story_clusters WHERE cluster_id NOT IN "
                 "(SELECT DISTINCT cluster_id FROM cluster_members)")
    conn.commit()
    roles = Counter(r["role"] for r in rows)
    return {"clusters": len(active_cids), **{k: roles.get(k, 0) for k in ("canonical", "copy", "candidate")},
            "series": sum(1 for r in rows if r["method"] == "series")}


def run(conn: sqlite3.Connection, days: int = 3, today: datetime | None = None) -> dict[str, int]:
    """Cluster the articles of the most recent `days` days and write the result.

    Args:
        conn: Write connection to the operational DB.
        days: Number of most recent days, including today.
        today: Current time; defaults to the clock.

    Returns:
        Statistics from `write_clusters` plus `docs`.
    """
    today = today or datetime.now(VN_TZ)
    since = (today - timedelta(days=days - 1)).date().isoformat()
    docs = load_docs(conn, since)
    stats = write_clusters(conn, build_clusters(docs), docs)
    return {"docs": len(docs), **stats}
