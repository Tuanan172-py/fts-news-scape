"""A stripped company name resolves to its single owner, to the subsidiary when a parent and its
subsidiary share it, and to nothing when two unrelated companies share it (issue #10)."""
import pytest

from src.agent.entities import EntityRegistry
from src.agent.intent_resolve import IntentResolver


def _ent(etype, code, name, aliases=(), parent=None):
    ent = {"entity_id": f"{etype}:{code}", "type": etype, "code": code, "canonical_name": name,
           "aliases": list(aliases)}
    if parent:
        ent["attributes"] = {"parent_entity_id": parent}
    return ent


@pytest.fixture
def resolver():
    return IntentResolver(EntityRegistry([
        _ent("TICKER", "VIC", "Tập đoàn Vingroup - CTCP", ["Vingroup", "VinFast"]),
        _ent("UNLISTED_ORG", "VINFAST", "Công ty Cổ phần Sản xuất và Kinh doanh VinFast", ["VinFast"],
             parent="TICKER:VIC"),
        _ent("TICKER", "MSN", "CTCP Tập đoàn Masan", ["Masan", "WinCommerce"]),
        _ent("UNLISTED_ORG", "WINCOMMERCE", "Công ty Cổ phần Dịch vụ Thương mại Tổng hợp WinCommerce",
             ["WinCommerce"], parent="TICKER:MSN"),
        _ent("TICKER", "MSB", "Ngân hàng TMCP Hàng Hải Việt Nam", ["Ngân hàng Hàng Hải"]),
        _ent("TICKER", "MVN", "Tổng Công ty Hàng hải Việt Nam - CTCP"),
        _ent("TICKER", "VC1", "CTCP Xây dựng Số 1"),
        _ent("TICKER", "CC1", "Tổng Công ty Xây dựng Số 1 - CTCP"),
    ]))


def test_subsidiary_legal_name_resolves_to_the_subsidiary_and_adds_the_parent(resolver):
    out = resolver.resolve_many([["Công ty Cổ phần VinFast", "COM"]])
    assert [r.entity_id for r in out] == ["UNLISTED_ORG:VINFAST", "TICKER:VIC"]


def test_short_legal_form_cong_ty_cp_is_stripped(resolver):
    assert resolver.resolve_one("Công ty CP WinCommerce", "COM").entity_id == "UNLISTED_ORG:WINCOMMERCE"


def test_core_shared_by_unrelated_companies_resolves_to_neither(resolver):
    out = resolver.resolve_one("Tổng công ty Hàng hải Việt Nam", "COM")
    assert out.entity_id is None and not out.in_list


def test_exact_legal_name_wins_over_an_ambiguous_core(resolver):
    assert resolver.resolve_one("CTCP Xây dựng số 1", "COM").entity_id == "TICKER:VC1"


def test_exact_alias_is_unchanged(resolver):
    assert resolver.resolve_one("Ngân hàng Hàng Hải", "COM").entity_id == "TICKER:MSB"
