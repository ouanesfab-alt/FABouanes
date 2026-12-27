from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from app.modules.admin import excel_import_service as excel


def save_sheet(directory: Path, rows: Iterable[Sequence[Any]]) -> str:
    path = directory / "Maison_Ali.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows:
        sheet.append(list(row))
    workbook.save(path)
    workbook.close()
    return str(path)


def test_ledger_and_preview_reconcile_across_gaps(tmp_path: Path) -> None:
    path = save_sheet(tmp_path, [
        ["Tél : 0555/12/34/56", "Atelier Nord"],
        ["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"],
        [None, "Ancien solde", None, None, 100],
        [datetime(2024, 3, 5), "Vente", "1.200,50 DA", None, 1301.5],
        [],
        ["Date", "Désignation", "Montant", "Versement"],
        ["Total", None, 900],
        ["04/03/2024", "Sous-total", 900],
        [None, "Erreur", "#REF!", "=1+2"],
        ["2024-03-04T10:30:00", "Règlement", None, 50, 900],
        [None, "Comptant", 20, 20],
        [None, "Partiel", 40, 10],
        [None, "Avoir", -5],
        *([[]] * 60),
        [None, "Autre registre", 999],
    ])
    history = excel.parse_client_history_excel(path)
    preview = excel.parse_excel_client_file(path)
    assert history["client_name"] == preview["name"] == "Atelier Nord"
    assert history["phone"] == preview["phone"] == "0555123456"
    assert history["history_count"] == preview["history_count"] == 6
    assert preview["opening_credit"] == 100
    assert history["solde_final"] == preview["final_balance"] == 1275.5
    assert (history["total_achats"], history["total_verses"]) == (1255.5, 80)
    rows = history["rows"]
    assert [row["type_operation"] for row in rows] == [
        "ouverture", "achat", "versement", "immediat", "mixte", "achat"
    ]
    assert [row["date"] for row in rows] == ["2024-03-05"] * 2 + ["2024-03-04"] * 4
    assert history["nb_dates_estimees"] == history["nb_lignes_sans_date"] == 4
    assert history["nb_ecarts_solde"] == history["nb_dates_hors_ordre"] == 1
    assert len(history["warnings"]) == 3


def test_legacy_layout_and_original_filename(tmp_path: Path) -> None:
    path = save_sheet(tmp_path, [["0555 12 34 56"], ["Nom"], [], ["Jour", "Libellé"], ["02/08/204", "A", 12]])
    history = excel.parse_client_history_excel(path, original_filename="Maison_Sud.xlsx")
    assert history["client_name"] == "Maison Sud"
    assert history["phone"] == "0555123456"
    assert history["rows"][0]["date"] == "2024-08-02"
    assert history["solde_final"] == 12


def test_preview_without_explicit_opening(tmp_path: Path) -> None:
    path = save_sheet(tmp_path, [["Tel:", "0555123456"], ["Date", "Designation"], [None, "A", 12, 4]])
    preview = excel.parse_excel_client_file(path)
    assert preview["name"] == "Maison Ali"
    assert preview["opening_credit"] == preview["final_balance"] == 8


def test_history_rejects_empty_or_unusable_sheets(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="vide"):
        excel.parse_client_history_excel(save_sheet(tmp_path, []))
    with pytest.raises(ValueError, match="Aucune ligne"):
        excel.parse_client_history_excel(save_sheet(tmp_path, [["Designation"], [None, "A", 0]]))
    with pytest.raises(ValueError, match="Impossible de lire") as caught:
        excel.parse_client_history_excel(str(tmp_path / "missing.xlsx"))
    assert isinstance(caught.value.__cause__, FileNotFoundError)


@pytest.mark.parametrize(("value", "expected"), [
    (date(2024, 1, 2), "2024-01-02"),
    (" 02 /01/2024 ", "2024-01-02"),
    ("02/01/24 extra", "2024-01-02"),
    ("2 January 2024", "2024-01-02"),
    ("31/02/2024", None),
    ("nan", None),
])
def test_dates_without_implicit_today(value: object, expected: str | None) -> None:
    assert excel.parse_flexible_date(value, fallback_to_today=False) == expected


@pytest.mark.parametrize(("value", "expected"), [
    (True, 0), (None, 0), ("", 0), ("#VALUE!", 0),
    (Decimal("12.34"), 12.34), (float("nan"), 0), ("Infinity", 0),
    ("1,234.50", 1234.5), ("1,234", 1234), ("0,125", 0.125),
    ("1,234,567", 1234567), ("1.234.567", 1234567), ("reste -25,5 DA", -25.5),
])
def test_import_amounts(value: object, expected: float) -> None:
    assert excel.parse_flexible_amount(value) == expected


def test_bulk_clients_mapped_and_positional(tmp_path: Path) -> None:
    path = save_sheet(tmp_path, [
        ["Liste"], ["GSM", None, "Ville", "Raison sociale", "Crédit", "Observations"],
        [], [None, None, None, "Somme", 100],
        ["0555123456", None, "Oran", " Atelier ", "12,50", "Appeler"],
    ])
    assert excel.parse_excel_bulk_clients(path) == [
        {"name": "Atelier", "phone": "0555123456", "address": "Oran", "opening_credit": 12.5, "notes": "Appeler"}
    ]
    path = save_sheet(tmp_path, [["A", "B", "C", "D"], ["Ali", "0555123456", "Oran", 35]])
    client, = excel.parse_excel_bulk_clients(path)
    assert (client["name"], client["phone"], client["address"], client["opening_credit"]) == (
        "Ali", "0555123456", "Oran", 35
    )
    assert client["notes"].endswith(Path(path).name)


def test_bulk_products_mapped_and_positional(tmp_path: Path) -> None:
    expected = {"name": "Farine", "unit": "kg", "stock_qty": 12, "sale_price": 45, "avg_cost": 30, "alert_threshold": 4}
    path = save_sheet(tmp_path, [
        ["Prix achat", "Seuil", None, "Article", "Quantité", "Unité", "Tarif"],
        [], [12, None, None, "Total"], [30, 4, None, "Farine", 12, None, 45],
    ])
    assert excel.parse_excel_bulk_products(path) == [expected]
    path = save_sheet(tmp_path, [["A", "B", "C", "D", "E", "F"], ["Farine", "kg", 12, 45, 30, 4]])
    assert excel.parse_excel_bulk_products(path) == [expected]


READERS = [excel.parse_excel_client_file, excel.parse_excel_bulk_clients, excel.parse_excel_bulk_products]


@pytest.mark.parametrize("reader", READERS)
def test_missing_excel_dependency(reader: Callable[[str], object], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(RuntimeError, match="openpyxl") as caught:
        reader("absent.xlsx")
    assert isinstance(caught.value.__cause__, ImportError)


@pytest.mark.parametrize("reader", [*READERS, excel.parse_client_history_excel])
def test_close_failure_preserves_result(
    reader: Callable[[str], Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_caplog: pytest.LogCaptureFixture
) -> None:
    path = save_sheet(tmp_path, [["Nom", "Designation"], ["Ali", "Farine", 20]])
    close = openpyxl.Workbook.close

    def failing_close(workbook: openpyxl.Workbook) -> None:
        close(workbook)
        raise OSError("close sentinel")

    monkeypatch.setattr(openpyxl.Workbook, "close", failing_close)
    with app_caplog.at_level(logging.DEBUG, logger=excel.logger.name):
        result = reader(path)
    if isinstance(result, list):
        expected = "Farine" if reader is excel.parse_excel_bulk_products else "Ali"
        assert result[0]["name"] == expected
    else:
        assert result["history_count"] == 1
    assert "close sentinel" in app_caplog.text
