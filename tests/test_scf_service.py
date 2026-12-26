"""Tests unitaires pour app/modules/accounting/scf_service.py (Phase 3.1)."""

from __future__ import annotations

import pytest
from unittest.mock import patch
from app.modules.accounting.scf_service import SCFService


def test_get_plan_comptable():
    plan = SCFService.get_plan_comptable()
    assert isinstance(plan, list)
    assert len(plan) > 0
    codes = [item["code"] for item in plan]
    assert "700" in codes
    assert "530" in codes


def test_get_balance_generale_raw_fallback():
    def mock_query_db(sql: str, one: bool = True):
        if "supplier_payments" in sql:
            return {"purchased": 3000, "paid": 300, "payables": 2800, "advances": 100}
        if "sale_type = 'cash'" in sql:
            return {"total": 0.0}
        if "sales" in sql and "raw_sales" not in sql:
            return {"total": 5000.0}
        if "raw_sales" in sql:
            return {"total": 2000.0}
        if "payments" in sql:
            return {"total": 4000.0}
        if "expenses" in sql:
            return {"total": 500.0}
        if "clients_with_stats" in sql:
            return {"receivables": 1700, "advances": 200}
        if "raw_materials" in sql:
            return {"val": 1000.0}
        if "finished_products" in sql:
            return {"val": 2500.0}
        return {"total": 0.0, "val": 0.0, "total_debt": 0.0}

    with patch("app.modules.accounting.scf_service.query_db", side_effect=mock_query_db):
        balance = SCFService._get_balance_generale_raw()
        assert isinstance(balance, list)
        assert len(balance) == 9

        codes = {item["code"]: item for item in balance}
        assert codes["700"]["credit"] == 5000.0
        assert codes["707"]["credit"] == 2000.0
        assert codes["600"]["debit"] == 3000.0
        assert codes["401"]["credit"] == 2800
        assert codes["401"]["debit"] == 100
        assert codes["411"]["solde_debiteur"] == 1700
        assert codes["411"]["solde_crediteur"] == 200
        assert codes["530"]["debit"] == 3200.0  # 4000 encaisse - 500 depenses - 300 fournisseurs


@pytest.mark.asyncio
async def test_get_tcr_and_bilan():
    mock_balance = [
        {"code": "300", "debit": 1000.0, "credit": 0.0, "solde_debiteur": 1000.0, "solde_crediteur": 0.0},
        {"code": "355", "debit": 2000.0, "credit": 0.0, "solde_debiteur": 2000.0, "solde_crediteur": 0.0},
        {"code": "411", "debit": 1500.0, "credit": 0.0, "solde_debiteur": 1500.0, "solde_crediteur": 0.0},
        {"code": "401", "debit": 0.0, "credit": 500.0, "solde_debiteur": 0.0, "solde_crediteur": 500.0},
        {"code": "530", "debit": 3000.0, "credit": 0.0, "solde_debiteur": 3000.0, "solde_crediteur": 0.0},
        {"code": "600", "debit": 4000.0, "credit": 0.0, "solde_debiteur": 4000.0, "solde_crediteur": 0.0},
        {"code": "629", "debit": 500.0, "credit": 0.0, "solde_debiteur": 500.0, "solde_crediteur": 0.0},
        {"code": "700", "debit": 0.0, "credit": 8000.0, "solde_debiteur": 0.0, "solde_crediteur": 8000.0},
    ]

    with patch.object(SCFService, "get_balance_generale", return_value=mock_balance):
        tcr = await SCFService.get_tcr()
        assert tcr["chiffre_affaires"] == 8000.0
        assert tcr["achats_consommes"] == 4000.0
        assert tcr["marge_brute"] == 4000.0
        assert tcr["resultat_net"] == 3500.0

        bilan = await SCFService.get_bilan()
        assert "actif" in bilan
        assert "passif" in bilan
        assert bilan["actif"]["total"] == 7500.0  # 3000 (stocks) + 1500 (creances) + 3000 (tresorerie)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_get_balance_generale_orm():
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from app.core.async_db import get_async_sessionmaker
    from app.core.models import Client, Expense, FinishedProduct, RawMaterial, Supplier, SupplierPayment
    from app.modules.purchases.service import PurchaseService
    from app.modules.sales.commands import SalesCommands

    async def balances(session):
        rows = await SCFService.get_balance_generale(db=session)
        assert len(rows) == 9
        return {row["code"]: row["debit"] - row["credit"] for row in rows}

    async with get_async_sessionmaker()() as session:
        before = await balances(session)
        today = date.today()
        customer = Client(name=uuid4().hex)
        supplier = Supplier(name=uuid4().hex)
        product = FinishedProduct(name=uuid4().hex, stock_qty=10, avg_cost=3)
        material = RawMaterial(name=uuid4().hex)
        session.add_all([customer, supplier, product, material])
        await session.flush()
        await PurchaseService(session).create_purchase_record(supplier.id, "raw", material.id, 10, "kg", 4, today, "")
        sales = SalesCommands(session)
        await sales.create_sale_record(customer.id, "finished", product.id, 2, "kg", 9, "credit", today, "", 5)
        await sales.create_sale_record(None, "raw", material.id, 3, "kg", 8, "cash", today, "")
        session.add(SupplierPayment(supplier_id=supplier.id, payment_date=today, amount=15))
        session.add(Expense(date=today, amount=Decimal("3.55")))
        await session.flush()
        after = await balances(session)
        assert {code: after[code] - before[code] for code in before} == {
            "300": 7 * 4, "355": 8 * 3, "401": -(40 - 15), "411": 18 - 5,
            "530": 5 + 24 - 15 - Decimal("3.55"), "600": 40, "629": Decimal("3.55"),
            "700": -18, "707": -24,
        }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bilan_keeps_opposite_balances_of_distinct_parties():
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from app.core.async_db import get_async_sessionmaker
    from app.core.models import Client, Payment, RawMaterial, Supplier, SupplierPayment
    from app.core.models_pkg.payments import PaymentType
    from app.modules.purchases.service import PurchaseService

    async with get_async_sessionmaker()() as session:
        before = await SCFService.get_bilan(db=session)
        debtor = Client(name=uuid4().hex, opening_credit=Decimal("13.25"))
        customer = Client(name=uuid4().hex)
        vendor = Supplier(name=uuid4().hex)
        prepaid = Supplier(name=uuid4().hex)
        material = RawMaterial(name=uuid4().hex)
        session.add_all([debtor, customer, vendor, prepaid, material])
        await session.flush()
        today = date.today()
        await PurchaseService(session).create_purchase_record(vendor.id, "raw", material.id, 10, "kg", 4, today, "")
        session.add_all([
            Payment(client_id=customer.id, payment_date=today, amount=Decimal("5.03"), payment_type=PaymentType.AVANCE),
            SupplierPayment(supplier_id=vendor.id, payment_date=today, amount=15),
            SupplierPayment(supplier_id=prepaid.id, payment_date=today, amount=Decimal("12.51")),
        ])
        await session.flush()
        after = await SCFService.get_bilan(db=session)
        for side, field, expected in (
            ("actif", "creances_clients", "13.25"),
            ("passif", "avances_clients", "5.03"),
            ("passif", "dettes_fournisseurs", "25.00"),
            ("actif", "avances_fournisseurs", "12.51"),
        ):
            assert after[side][field] - before[side][field] == Decimal(expected), field


@pytest.mark.asyncio
async def test_export_scf_excel():
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import Request
    from app.modules.accounting.web import export_scf_excel

    mock_request = MagicMock(spec=Request)
    mock_balance = [
        {
            "code": "300",
            "label": "Stocks MP",
            "debit": 1000.0,
            "credit": 0.0,
            "solde_debiteur": 1000.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "355",
            "label": "Stocks PF",
            "debit": 2000.0,
            "credit": 0.0,
            "solde_debiteur": 2000.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "411",
            "label": "Clients",
            "debit": 1500.0,
            "credit": 0.0,
            "solde_debiteur": 1500.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "401",
            "label": "Fournisseurs",
            "debit": 0.0,
            "credit": 500.0,
            "solde_debiteur": 0.0,
            "solde_crediteur": 500.0,
        },
        {
            "code": "530",
            "label": "Caisse",
            "debit": 3000.0,
            "credit": 0.0,
            "solde_debiteur": 3000.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "600",
            "label": "Achats",
            "debit": 4000.0,
            "credit": 0.0,
            "solde_debiteur": 4000.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "629",
            "label": "Charges",
            "debit": 500.0,
            "credit": 0.0,
            "solde_debiteur": 500.0,
            "solde_crediteur": 0.0,
        },
        {
            "code": "700",
            "label": "Ventes",
            "debit": 0.0,
            "credit": 8000.0,
            "solde_debiteur": 0.0,
            "solde_crediteur": 8000.0,
        },
    ]

    with (
        patch("app.modules.accounting.web.require_permission", return_value=None),
        patch.object(SCFService, "get_balance_generale", new_callable=AsyncMock, return_value=mock_balance),
    ):
        response = await export_scf_excel(mock_request)
        assert response.status_code == 200
        assert "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" in response.media_type
        assert "etats_financiers_scf_" in response.headers["Content-Disposition"]

    # Test unauthenticated redirect (RBAC fail-closed)
    from fastapi.responses import RedirectResponse

    with patch("app.modules.accounting.web.require_permission", return_value=RedirectResponse("/login", status_code=303)):
        redirect = await export_scf_excel(mock_request)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login"


@pytest.mark.asyncio
async def test_accounting_dashboard_web():
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import Request
    from app.modules.accounting.web import accounting_dashboard

    mock_request = MagicMock(spec=Request)
    mock_request.scope = {"type": "http", "route": None, "session": {}}
    mock_request.state = MagicMock()
    mock_request.state.csrf_token = "test"
    mock_balance = [{"code": "700", "label": "Ventes", "debit": 0.0, "credit": 5000.0, "solde_debiteur": 0.0, "solde_crediteur": 5000.0}]

    with (
        patch("app.modules.accounting.web.require_permission", return_value=None),
        patch.object(SCFService, "get_balance_generale", new_callable=AsyncMock, return_value=mock_balance),
        patch("app.modules.accounting.web.templates.TemplateResponse") as mock_tmpl,
    ):
        mock_tmpl.return_value = MagicMock(status_code=200)
        res = await accounting_dashboard(mock_request)
        assert res.status_code == 200
        mock_tmpl.assert_called_once()


@pytest.mark.asyncio
async def test_export_balance_web():
    from unittest.mock import AsyncMock, MagicMock
    from fastapi import Request
    from app.modules.accounting.web import export_balance

    mock_request = MagicMock(spec=Request)
    mock_balance = [
        {"code": "300", "label": "Stocks MP", "debit": 100.0, "credit": 0.0, "solde_debiteur": 100.0, "solde_crediteur": 0.0},
        {"code": "700", "label": "Ventes", "debit": 0.0, "credit": 100.0, "solde_debiteur": 0.0, "solde_crediteur": 100.0},
    ]

    with (
        patch("app.modules.accounting.web.require_permission", return_value=None),
        patch.object(SCFService, "get_balance_generale", new_callable=AsyncMock, return_value=mock_balance),
    ):
        res = await export_balance(mock_request)
        assert res.status_code == 200
        assert res.media_type == "text/csv; charset=utf-8"
        assert "balance_generale_scf_" in res.headers["Content-Disposition"]


@pytest.mark.parametrize("debit,credit", [("10.004", "10.00"), ("10.00", "10.001")])
def test_journal_never_masks_subcent_imbalance(debit, credit):
    from app.core.exceptions import ValidationError

    with pytest.raises(ValidationError, match="décimales"):
        SCFService.validate_journal_entry([
            {"compte": "530", "debit": debit},
            {"compte": "411", "credit": credit},
        ])


def test_bilan_export_reconciles_advances_and_cash_deficit(erp_client):
    from decimal import Decimal
    from io import BytesIO
    from openpyxl import load_workbook

    balance = SCFService._build_balance_accounts(
        val_stock_raw=100, val_stock_fin=0, solde_clients=Decimal("-5.03"),
        solde_fournisseurs=Decimal("-12.51"), solde_caisse=Decimal("-2.02"),
        total_achats=0, total_depenses=0, total_ventes_prod=0, total_ventes_raw=0,
    )
    with patch.object(SCFService, "get_balance_generale", return_value=balance):
        response = erp_client.get("/accounting/scf/export-excel")
    assert response.status_code == 200
    workbook = load_workbook(BytesIO(response.content), read_only=True, data_only=True)
    try:
        rows = list(workbook["Bilan Comptable"].values)[1:]
    finally:
        workbook.close()
    for column in (1, 4):
        subtotal = sum(Decimal(str(row[column] or 0)) for row in rows[:-1])
        assert subtotal == Decimal(str(rows[-1][column])) == Decimal("112.51")
    amounts = {row[index]: Decimal(str(row[index + 1])) for row in rows[:-1] for index in (0, 3) if row[index]}
    assert amounts["Avances fournisseurs"] == Decimal("12.51")
    assert amounts["Avances clients"] == Decimal("5.03")
    assert amounts["Découvert de caisse"] == Decimal("2.02")


def test_validate_ecriture_comptable_balanced():
    from decimal import Decimal
    lignes = [
        {"compte": "530", "debit": Decimal("1500.50"), "credit": Decimal("0.00")},
        {"compte": "411", "debit": Decimal("0.00"), "credit": Decimal("1500.50")},
    ]
    # Should pass without error
    SCFService.validate_ecriture_comptable(lignes)


def test_validate_ecriture_comptable_unbalanced_raises():
    from app.core.exceptions import ValidationError
    lignes = [
        {"compte": "530", "debit": 1500.50, "credit": 0.00},
        {"compte": "411", "debit": 0.00, "credit": 1500.00},
    ]
    with pytest.raises(ValidationError, match="déséquilibrée"):
        SCFService.validate_ecriture_comptable(lignes)


def test_validate_ecriture_comptable_missing_account_or_lines():
    from app.core.exceptions import ValidationError
    with pytest.raises(ValidationError, match="au moins deux lignes"):
        SCFService.validate_ecriture_comptable([])

    with pytest.raises(ValidationError, match="numéro de compte"):
        SCFService.validate_ecriture_comptable([
            {"compte": "", "debit": 100, "credit": 0},
            {"compte": "530", "debit": 0, "credit": 100},
        ])


