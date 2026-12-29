from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.reconciliation import journal
from app.modules.workbooks.watch import automatic_form
from app.modules.workbooks.web import _review, grid_operation, proposed_balance
from app.modules.workbooks.writer import Conflict

PRODUCTS = [
    SimpleNamespace(id=1, name="Aliment Bovin", sale_price=Decimal("60")),
    SimpleNamespace(id=2, name="Aliment Croissance", sale_price=Decimal("80")),
]


@pytest.mark.parametrize("charge,receipt,debit,credit", [
    ("2400", "0", "411", "700"),
    ("2400", "2400", "530", "700"),
    ("0", "2400", "530", "411"),
])
def test_register_journal_reverses_both_accounts(charge, receipt, debit, credit):
    day = "2025-01-02"
    rows = [[day, "Opération", charge, receipt, "0"],
            [day, "Annulation", -Decimal(charge), -Decimal(receipt), "0"]]
    assert journal(rows) == [
        {"compte": debit, "debit": "2400", "date": day},
        {"compte": credit, "credit": "2400", "date": day},
        {"compte": credit, "debit": "2400", "date": day},
        {"compte": debit, "credit": "2400", "date": day},
    ]


def test_register_journal_rejects_partial_cash_sale():
    with pytest.raises(Conflict, match="intégralement"):
        journal([["2025-01-02", "1 bv", "2400", "200", "2200"]])


def test_external_sale_requires_a_unique_product_and_current_price():
    row = ["2025-01-02", "3 croissance", "12000", "0", "12000"]
    form = automatic_form(row, PRODUCTS)
    assert form["line_0_stock"] == "2" and form["kind"] == "credit"
    assert preview_form(form, PRODUCTS).lines[0].kg == 150
    with pytest.raises(ValueError):
        automatic_form(row, PRODUCTS + [SimpleNamespace(id=3, name="Aliment Croissance", sale_price=Decimal(80))])


@pytest.mark.parametrize(("label", "debit", "credit"), [
    ("2 sacs de 40 kg BV", "4900", "0"),
    ("non identifié", "2400", "0"),
    ("1 bv", "2400", "300"),
    ("régularisation", "0", "150"),
    ("avance", "0", "100"),
])
def test_uncertain_external_rows_require_review(label, debit, credit):
    with pytest.raises(ValueError):
        automatic_form(["2025-01-02", label, debit, credit, "0"], PRODUCTS)


@pytest.mark.parametrize(("name", "total", "weight", "count"), [
    ("3 croissance", "12000", 150, 3),
    ("2 sacs de 40 kg BV", "4900", 80, 2),
    ("2qtbv", "12000", 200, 2),
    ("1,5 kg cr", "120", Decimal("1.5"), Decimal("1.5")),
    ("2 sacs BV", "4800", 80, 2),
])
def test_quantity_and_pack_in_designation(name, total, weight, count):
    draft = preview_form({"line_0_name": name, "line_0_qty": "1", "line_0_amount": total}, PRODUCTS)
    assert draft.kg == weight
    assert draft.lines[0].quantity == count
    assert draft.lines[0].stock_id in (1, 2)


@pytest.mark.parametrize(("name", "qty", "unit"), [
    ("3 croissance", "2", ""), ("2 sacs 40 kg BV", "2", "50"), ("1 qt BV", "1", "1"),
])
def test_conflicting_quantity_or_unit_rejected(name, qty, unit):
    with pytest.raises(ValueError):
        preview_form({"line_0_name": name, "line_0_qty": qty, "line_0_unit": unit,
                      "line_0_amount": "12000"}, PRODUCTS)


@pytest.mark.parametrize(("kind", "expected"), [
    ("credit", "14500"), ("cash", "100"), ("versement", "-14300"), ("avance", "-14300"),
])
def test_projected_balance_uses_payment_direction(kind, expected):
    review = [("BV", "40 kg", Decimal("2400")), ("CR", "150 kg", Decimal("12000"))]
    assert proposed_balance(kind, Decimal("100"), review) == Decimal(expected)


def test_review_checks_remaining_stock_across_rows():
    product = SimpleNamespace(id=1, name="Aliment Bovin", sale_price=Decimal("60"), stock_qty=Decimal("70"))
    form = {"day": "2025-01-02", "kind": "credit", "line_0_name": "1 BV", "line_0_qty": "1",
            "line_0_amount": "2400", "line_1_name": "BV", "line_1_qty": "1", "line_1_amount": "2400"}
    with pytest.raises(ValueError, match="Stock insuffisant"):
        _review(form, {1: product.name}, None, [product])
    product.stock_qty = Decimal("80")
    review = _review(form, {1: product.name}, None, [product])
    assert len(review) == 2 and "reste 0 kg" in review[-1][1]


@pytest.mark.parametrize(("label", "product", "weight"), [
    ("2 qtvl", "Aliment Vache Laitière", 200), ("2 qt fin", "Aliment Finition", 200),
    ("2 dem", "Aliment Démarrage", 80), ("1ov", "Aliment Ovin", 50),
    ("3 qt cr", "Aliment Croissance", 300), ("1 vl", "Vache laitière", 40),
])
def test_register_abbreviations(label, product, weight):
    catalog = [SimpleNamespace(id=1, name=product, sale_price=Decimal(60))]
    result = preview_form({"line_0_name": label, "line_0_qty": "1", "line_0_amount": str(weight * 60)}, catalog)
    assert result.lines[0].kg == weight and result.lines[0].stock_id == 1


def test_grid_payment_does_not_discard_another_sale_row():
    with pytest.raises(ValueError, match="versement"):
        grid_operation({"payment": "300", "line_0_name": "", "line_0_amount": "",
                        "line_1_name": "BV", "line_1_qty": "1", "line_1_amount": "2400"})


def test_catalog_lines_use_amount_as_line_total():
    draft = preview_form({
        "line_0_name": "BV", "line_0_qty": "1", "line_0_amount": "2400",
        "line_1_name": "croissance", "line_1_qty": "3", "line_1_amount": "12 000",
    }, PRODUCTS)
    assert draft.total == 14400 and draft.kg == 190
    assert [line.stock_id for line in draft.lines] == [1, 2]


def test_manual_unit_and_alias_preserve_negotiated_total():
    draft = preview_form({"line_0_name": "bovin client", "line_0_qty": "2",
                          "line_0_unit": "40", "line_0_amount": "4900", "line_0_stock": "1"}, PRODUCTS)
    assert draft.kg == 80 and draft.total == 4900
    assert draft.lines[0].stock_id == 1


def test_free_text_does_not_move_stock():
    line, = preview_form({"line_0_name": "Livraison", "line_0_qty": "1", "line_0_amount": "350"}, PRODUCTS).lines
    assert line.total == 350 and line.stock_id is None and line.reason


@pytest.mark.parametrize("changes", [
    {"line_0_unit": "90"}, {"line_0_qty": "0"}, {"line_0_amount": "1.105"},
    {"line_0_stock": "456"}, {"line_0_stock": "2"}, {"line_0_name": ""},
])
def test_bad_row_cannot_be_confirmed(changes):
    fields = {"line_0_name": "bv", "line_0_qty": "1", "line_0_amount": "2400"}
    with pytest.raises(ValueError):
        preview_form({**fields, **changes}, PRODUCTS)
