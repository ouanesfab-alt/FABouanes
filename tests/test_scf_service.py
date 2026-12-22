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


@pytest.mark.asyncio
async def test_get_balance_generale():
    def mock_query_db(sql: str, one: bool = True):
        if "supplier_payments" in sql:
            return {"total": 300.0}
        if "sale_type = 'cash'" in sql:
            return {"total": 0.0}
        if "sales" in sql and "raw_sales" not in sql:
            return {"total": 5000.0}
        if "raw_sales" in sql:
            return {"total": 2000.0}
        if "purchases" in sql:
            return {"total": 3000.0}
        if "payments" in sql:
            return {"total": 4000.0}
        if "expenses" in sql:
            return {"total": 500.0}
        if "clients_with_stats" in sql:
            return {"total_debt": 1500.0}
        if "raw_materials" in sql:
            return {"val": 1000.0}
        if "finished_products" in sql:
            return {"val": 2500.0}
        return {"total": 0.0, "val": 0.0, "total_debt": 0.0}

    with patch("app.modules.accounting.scf_service.query_db", side_effect=mock_query_db):
        balance = await SCFService.get_balance_generale()
        assert isinstance(balance, list)
        assert len(balance) == 9

        codes = {item["code"]: item for item in balance}
        assert codes["700"]["credit"] == 5000.0
        assert codes["707"]["credit"] == 2000.0
        assert codes["600"]["debit"] == 3000.0
        assert codes["401"]["credit"] == 2700.0  # 3000 achats - 300 paiements fournisseurs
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
async def test_get_balance_generale_orm():
    from unittest.mock import AsyncMock, MagicMock

    mock_session = AsyncMock()
    # Ordre des 11 requêtes de _get_balance_generale_orm:
    # 1: Sales, 2: RawSales, 3: Purchases, 4: Payments, 5: CashSales, 6: CashRaw,
    # 7: Expenses, 8: SupplierPayments, 9: Clients, 10: RawMats, 11: FinProds
    values = [5000.0, 2000.0, 3000.0, 4000.0, 800.0, 200.0, 500.0, 300.0, 1500.0, 1000.0, 2500.0]
    mock_results = []
    for v in values:
        m_res = MagicMock()
        m_res.scalar.return_value = v
        mock_results.append(m_res)

    mock_session.execute.side_effect = mock_results

    balance = await SCFService.get_balance_generale(db=mock_session)
    assert isinstance(balance, list)
    assert len(balance) == 9

    codes = {item["code"]: item for item in balance}
    assert codes["700"]["credit"] == 5000.0
    assert codes["707"]["credit"] == 2000.0
    assert codes["600"]["debit"] == 3000.0
    assert codes["629"]["debit"] == 500.0
    assert codes["401"]["credit"] == 2700.0  # 3000 achats - 300 paiements fournisseurs
    assert codes["530"]["debit"] == 4200.0  # (4000 + 800 + 200) - (500 + 300)
    assert codes["411"]["debit"] == 1500.0
    assert codes["300"]["debit"] == 1000.0
    assert codes["355"]["debit"] == 2500.0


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


