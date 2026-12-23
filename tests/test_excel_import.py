"""Tests unitaires et de régression pour l'import Excel (clients, historique, catalogue)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import jinja2
import openpyxl
import pytest

from app.modules.admin.excel_import_service import (
    parse_client_history_excel,
    parse_excel_bulk_clients,
    parse_excel_bulk_products,
    parse_excel_client_file,
)


def _save_workbook(path: Path, rows: list[list]) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    wb.save(path)
    wb.close()
    return path


def test_parse_client_history_excel_accented_headers_and_native_dates(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "client_accent.xlsx",
        [
            ["Client:", "SARL Atlas", "Tél:", "0550123456"],
            [],
            ["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"],
            [datetime(2026, 5, 1), "Ancien solde", 10000, 0, 10000],
            [datetime(2026, 5, 3), "Aliment Volaille", 5000, 2000, 13000],
            [datetime(2026, 5, 5), "Versement", 0, 15000, -2000],
            ["Total", "", 15000, 17000, -2000],
        ],
    )

    data = parse_client_history_excel(str(xlsx))
    assert data["client_name"] == "SARL Atlas"
    assert data["nb_lignes"] == 3
    assert data["rows"][0]["date"] == "2026-05-01"
    assert data["rows"][0]["type_operation"] == "ouverture"
    assert data["rows"][2]["solde_cumule"] == -2000.0
    assert data["solde_final"] == -2000.0
    assert data["total_achats"] == 15000.0
    assert data["total_verses"] == 17000.0


def test_parse_excel_client_file_accented_headers_and_ignores_total_row(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "client_summary.xlsx",
        [
            ["Client:", "Benali Karim", "Tél: 0661001122"],
            [],
            ["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"],
            ["01/06/2026", "Ancien solde", 4500, 0, 4500],
            ["04/06/2026", "Sac 50kg", 3500, 1000, 7000],
            ["Total", "TOTAL", 8000, 1000, 7000],
        ],
    )

    parsed = parse_excel_client_file(xlsx)
    assert parsed["name"] == "Benali Karim"
    assert parsed["phone"] == "0661001122"
    assert parsed["history_count"] == 2
    assert parsed["opening_credit"] == 4500.0


def test_parse_excel_bulk_clients_accented_headers(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "bulk_clients.xlsx",
        [
            ["Nom Client", "Tél", "Adresse", "Crédit initial", "Note"],
            ["Ferme Nord", "0770112233", "Béjaïa", "12 500,50", "VIP"],
            ["TOTAL", "", "", 12500.50, ""],
        ],
    )

    rows = parse_excel_bulk_clients(str(xlsx))
    assert len(rows) == 1
    assert rows[0]["name"] == "Ferme Nord"
    assert rows[0]["phone"] == "0770112233"
    assert rows[0]["opening_credit"] == 12500.5


def test_parse_excel_bulk_products_accented_headers(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "bulk_products.xlsx",
        [
            ["Désignation", "Unité", "Quantité Stock", "Prix Vente", "Coût Achat", "Seuil Alerte"],
            ["Maïs Concassé", "kg", 2500, 75, 62.5, 300],
        ],
    )

    rows = parse_excel_bulk_products(str(xlsx))
    assert len(rows) == 1
    assert rows[0]["name"] == "Maïs Concassé"
    assert rows[0]["unit"] == "kg"
    assert rows[0]["stock_qty"] == 2500.0
    assert rows[0]["avg_cost"] == 62.5
    assert rows[0]["alert_threshold"] == 300.0


@pytest.mark.parametrize("bad_credit", [None, 0.0, -2000.0])
def test_preview_single_template_sums_totals_with_namespace(bad_credit):
    env = jinja2.Environment(loader=jinja2.FileSystemLoader("templates"))
    env.globals["url_for"] = lambda name, **kw: f"/static/{kw.get('filename', name)}"
    tpl = env.get_template("client_import_preview_single.html")
    rendered = tpl.render(
        csp_nonce="testnonce",
        row={
            "name": "SARL Atlas",
            "phone": "0550123456",
            "address": "",
            "filename": "atlas.xlsx",
            "opening_credit": bad_credit or 0.0,
            "history_rows": [
                {"date": "2026-05-01", "designation": "Achat 1", "montant_achat": 10000.0, "montant_verse": 2500.0, "solde_cumule": 7500.0},
                {"date": "2026-05-02", "designation": "Achat 2", "montant_achat": 5000.0, "montant_verse": 1000.0, "solde_cumule": 11500.0},
            ],
        },
    )
    assert "15000.00 DA" in rendered
    assert "3500.00 DA" in rendered


def test_mobile_connect_tailscale_banner_uses_namespace():
    content = Path("templates/mobile_connect.html").read_text(encoding="utf-8")
    assert "namespace(has_tailscale=false)" in content
    assert "{% if net_flags.has_tailscale %}" in content


def test_parse_real_register_quirks_missing_formulas_undated_opening_and_phone(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "Ait Gharbi Test.xlsx",
        [
            [],
            ["             ", "Ait Gharbi Test", None, "0553/33/96/95", None],
            [],
            ["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"],
            [None, "Ancien Solde", 100000, None, 100000],
            ["02 /08/2024", "02 qt vl", 12000, 6000, None],
            ["05/09/204", "08 qt cr", 60800, None, None],
            [None, "reste a regle", 166800, None, None],
        ],
    )

    data = parse_client_history_excel(str(xlsx))
    assert data["client_name"] == "Ait Gharbi Test"
    assert data["phone"] == "0553339695"
    # Undated 'Ancien Solde' kept, trailing 'reste a regle' skipped
    assert data["nb_lignes"] == 3
    assert data["rows"][0]["type_operation"] == "ouverture"
    assert data["rows"][0]["date"] == "2024-08-02"
    assert data["rows"][0]["date_estimated"] is True
    assert data["rows"][1]["date"] == "2024-08-02"
    assert data["rows"][2]["date"] == "2024-09-05"
    # Exact running balance computed despite missing Excel formulas in column E
    assert data["solde_final"] == 166800.0
    assert data["nb_dates_estimees"] == 1
    assert data["warnings"]

    summary = parse_excel_client_file(xlsx)
    assert summary["name"] == "Ait Gharbi Test"
    assert summary["phone"] == "0553339695"
    assert summary["opening_credit"] == 100000.0
    assert summary["final_balance"] == 166800.0


def test_parse_placeholder_nom_du_client_falls_back_to_filename(tmp_path: Path):
    xlsx = _save_workbook(
        tmp_path / "Daira Ali.xlsx",
        [
            [],
            ["             ", "NOM DU CLIENT", None, "TEL : ", None],
            [],
            ["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"],
            ["05/08/2020", "Ancien Solde", 14300, None, 14300],
        ],
    )

    data = parse_client_history_excel(str(xlsx))
    assert data["client_name"] == "Daira Ali"
    assert data["solde_final"] == 14300.0

    summary = parse_excel_client_file(xlsx)
    assert summary["name"] == "Daira Ali"
    assert summary["opening_credit"] == 14300.0
