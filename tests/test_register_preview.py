from decimal import Decimal

import pytest

from app.modules.workbooks.preview import preview


@pytest.mark.parametrize("separator", [" et ", "+", "\n", " ET "])
def test_one_preview_for_several_lines(separator):
    draft = preview(f"1 bv 2400 DA{separator}3 croissance 12 000", {"bv": "60", "cr": "80"})
    assert draft.total == 14400
    assert draft.kg == 190
    assert [line.unit_price for line in draft.lines] == [2400, 4000]


def test_no_partial_weight_or_automatic_free_item():
    draft = preview("1 qtvl 6000\nLivraison : 350,50", {})
    assert draft.total == Decimal("6350.50")
    assert draft.kg is None
    assert draft.lines[1].reason == "unrecognized"


def test_repeated_products_and_distinct_tariffs():
    draft = preview("1 bv 2400 + 1 bv 3000 + 1 vl 3000", {"bv": "60", "vl": "75"})
    assert [line.kg for line in draft.lines] == [40, 50, 40]
    assert draft.total == 8400


@pytest.mark.parametrize("text", [
    "1 bv+3 cr 14400", "1 bv 2400 +", "1 vl -1", "1 vl 0", "1 vl 1.234",
    "", "1 bv 2400\n3 croissance", "1 bv 2400 + 1 vl 0", "1 vl 1e500",
])
def test_reject_incomplete_or_invalid_draft(text):
    with pytest.raises(ValueError):
        preview(text, {})


def test_no_wrong_product_price_fallback():
    draft = preview("1 bv 2400", {"vl": "60"})
    assert draft.lines[0].reason == "missing_rate"
    assert draft.kg is None


def test_custom_alias_does_not_override_stock_codes():
    draft = preview("2 fin 8000 + 1 vl 2400", {"alias": "fin", "custom": "80", "vl": "60"})
    assert [line.kg for line in draft.lines] == [100, 40]
    assert draft.total == 10400
    with pytest.raises(ValueError):
        preview("1 vl 2400", {"alias": "vl", "custom": "60"})
    assert preview("1 fin 4000", {}).kg is None
