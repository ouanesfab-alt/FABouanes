from datetime import datetime
from decimal import Decimal

import pytest
from openpyxl import Workbook

from app.modules.workbooks.designation import interpret
from scripts.analyze_register import analyze, evaluate


def test_two_line_sale_uses_line_totals():
    bovin = interpret("1 bv", 2400, [60])
    croissance = interpret("3 croissance", 12000, [80])
    assert bovin.product == "Aliment Bovin"
    assert croissance.product == "Aliment Croissance"
    assert (bovin.unit, croissance.unit) == ("sac (40kg)", "sac (50kg)")
    assert croissance.unit_price == 4000
    assert bovin.kg + croissance.kg == 190
    assert bovin.total + croissance.total == 14400


@pytest.mark.parametrize(("label", "total", "rate", "kg"), [
    ("1 sp", 2000, 40, 50),
    ("1 VL", 2400, 60, 40),
    ("1vl", 3000, 60, 50),
    ("1 vl", 3000, 75, 40),
    ("2 sacs cr", 4000, 80, 50),
    ("1,5 qtvl", 9000, 60, 150),
    ("3kg bv", 180, 60, 3),
    ("2 sacs de 40 kg BV", 4800, 60, 80),
    ("3 cr", 24000, 80, 300),
    ("1 Aliment Vache Laitière", 60, 60, 1),
])
def test_unit_and_rate(label, total, rate, kg):
    result = interpret(label, total, [rate])
    assert result.kg == kg
    assert result.reason is None


def test_history_alone_cannot_validate_stock():
    result = interpret("1 bv", 2400, [60], historical=True)
    assert result.candidates == (40,)
    assert result.reason == "confirm_history"
    assert result.kg is None
    assert interpret("1 qt bv", 6000, [60], historical=True).kg == 100


def test_conflicting_prices_require_review():
    result = interpret("1 vl", 3000, [60, 75])
    assert result.candidates == (40, 50)
    assert result.kg is None
    assert result.reason == "ambiguous"


@pytest.mark.parametrize("label", ["1 qt vl+1 bv", "ancien solde", "1 jbv", "1 fin", "versement", "1 bv et 3 cr"])
def test_no_guesses(label):
    result = interpret(label, 2400, [60])
    assert result.kg is None
    assert result.total == 2400
    assert result.label == label


def test_explicit_weight_never_replaced_by_price():
    result = interpret("1 qt vl", 2400, [60])
    assert result.reason == "price_mismatch"
    assert result.kg is None
    assert result.candidates == (100,)
    assert interpret("1 qt vl", 2400).kg == 100
    assert interpret("1 vl", 2400).reason == "missing_rate"
    assert interpret("1 sac vl", 6000, [60]).kg is None


@pytest.mark.parametrize("total", [0, -1, "NaN", Decimal("Infinity")])
def test_invalid_amount(total):
    with pytest.raises(ValueError):
        interpret("1 vl", total, [60])


def test_workbook_masks_units_without_using_same_day_or_future_prices(tmp_path):
    path = tmp_path / "registre.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Désignation", "Montant", "Versement", "Solde"])
    for day, amount in [(3, 7500), (1, 6000), (2, 7500), (2, 7500)]:
        sheet.append([datetime(2025, 9, day), "1 qtvl", amount, None, "=C2-D2"])
    sheet.append([None, "1 bv+1 vl", 4800])
    sheet.append([None, "1 qtvl", 7500, 1000])
    sheet.append([None, "ancien solde", 800])
    sheet.append([None, "1 vl", 3000])
    workbook.save(path)
    original = path.read_bytes()
    counts, headers, units, rates = analyze(tmp_path)
    assert headers == {1: 1}
    assert counts["compound_marker"] == counts["also_payment"] == counts["missing_rate"] == 1
    assert units == {"qt": 4}
    assert evaluate(rates) == {"no_history": 1, "price_mismatch": 2, "correct": 1}
    assert path.read_bytes() == original
