"""Company names resolve with or without their legal-form prefix, and only when one company owns the name."""
import pytest

from src.agent.entities import EntityRegistry
from src.agent.intent_resolve import IntentResolver


def _ticker(code, name, aliases=()):
    return {"entity_id": f"TICKER:{code}", "type": "TICKER", "code": code, "canonical_name": name,
            "aliases": list(aliases)}


@pytest.fixture
def resolver():
    return IntentResolver(EntityRegistry([
        _ticker("HPG", "Công ty Cổ phần Tập đoàn Hòa Phát"),
        _ticker("VCB", "Ngân hàng TMCP Ngoại thương Việt Nam", ["Vietcombank"]),
        _ticker("AAA", "Công ty Cổ phần Nhựa An Phát Xanh"),
        _ticker("ABC", "CTCP Xây dựng Miền Nam"),
        _ticker("XYZ", "Tổng công ty Xây dựng Miền Nam"),
    ]))


@pytest.mark.parametrize("surface", ["Tập đoàn Hòa Phát", "Hòa Phát", "CTCP Tập đoàn Hòa Phát", "hoa phat"])
def test_short_and_prefixed_names_resolve(resolver, surface):
    assert resolver.resolve_one(surface, "COM").entity_id == "TICKER:HPG"


def test_bank_legal_form_is_stripped(resolver):
    assert resolver.resolve_one("Ngân hàng Ngoại thương Việt Nam", "COM").entity_id == "TICKER:VCB"


def test_a_stripped_name_two_companies_share_resolves_to_neither(resolver):
    out = resolver.resolve_one("Xây dựng Miền Nam", "COM")
    assert out.entity_id is None and not out.in_list


def test_the_full_legal_name_still_resolves_when_its_short_form_is_ambiguous(resolver):
    assert resolver.resolve_one("CTCP Xây dựng Miền Nam", "COM").entity_id == "TICKER:ABC"


def test_exact_names_keep_working(resolver):
    assert resolver.resolve_one("Vietcombank", "COM").entity_id == "TICKER:VCB"
