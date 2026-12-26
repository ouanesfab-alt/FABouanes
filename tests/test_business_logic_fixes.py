from __future__ import annotations

import asyncio
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text

from app.core.database import db_manager
from app.core.exceptions import ValidationError
from app.modules.payments.service import PaymentsService


def test_cash_sale_trigger_is_neutral_in_client_history():
    """Regression: migration 0004 charged cash sales for named clients as debt in client_history."""
    eng = db_manager.get_database_engine(os.environ["DATABASE_URL"])
    with eng.begin() as conn:
        client_id = conn.execute(
            text("INSERT INTO clients (name, opening_credit) VALUES ('__test_cash_neutral__', 500.00) RETURNING id")
        ).scalar_one()
        fp_id = conn.execute(
            text(
                "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                "VALUES ('__test_fp_cash__', 'kg', 100.0, 10.0, 20.0) RETURNING id"
            )
        ).scalar_one()
        try:
            sale_id = conn.execute(
                text(
                    "INSERT INTO sales (client_id, finished_product_id, quantity, unit, unit_price, total, "
                    "amount_paid, balance_due, sale_type, sale_date) "
                    "VALUES (:cid, :fpid, 10, 'kg', 100, 1000, 1000, 0, 'cash', CURRENT_DATE) RETURNING id"
                ),
                {"cid": client_id, "fpid": fp_id},
            ).scalar_one()
            row = conn.execute(
                text(
                    "SELECT montant_achat, montant_verse, solde_cumule FROM client_history WHERE sale_id = :sid"
                ),
                {"sid": sale_id},
            ).one()
            assert Decimal(str(row[0])) == Decimal("1000.00")
            assert Decimal(str(row[1])) == Decimal("1000.00")
            assert Decimal(str(row[2])) == Decimal("500.00")

            # Updating opening_credit must immediately recalculate client_history.solde_cumule
            conn.execute(
                text("UPDATE clients SET opening_credit = 800.00 WHERE id = :cid"),
                {"cid": client_id},
            )
            new_solde = conn.execute(
                text("SELECT solde_cumule FROM client_history WHERE sale_id = :sid"),
                {"sid": sale_id},
            ).scalar_one()
            assert Decimal(str(new_solde)) == Decimal("800.00")
        finally:
            conn.execute(text("DELETE FROM client_history WHERE client_id = :cid"), {"cid": client_id})
            conn.execute(text("DELETE FROM sales WHERE client_id = :cid"), {"cid": client_id})
            conn.execute(text("DELETE FROM finished_products WHERE id = :fpid"), {"fpid": fp_id})
            conn.execute(text("DELETE FROM clients WHERE id = :cid"), {"cid": client_id})


def test_clients_with_stats_view_exposes_credit_limit():
    """Regression: list_clients_with_stats failed with UndefinedColumnError for credit_limit."""
    eng = db_manager.get_database_engine(os.environ["DATABASE_URL"])
    with eng.connect() as conn:
        cols = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'clients_with_stats'"
                )
            ).fetchall()
        }
    assert "credit_limit" in cols


def test_sales_edit_routes_call_existing_service_method():
    """Regression: web.py and api/v1/sales.py called non-existent edit_sale_from_form."""
    for rel in ("app/modules/sales/web.py", "app/api/v1/sales.py"):
        src = Path(rel).read_text(encoding="utf-8")
        assert ".edit_sale_from_form(" not in src, f"Broken call left in {rel}"
        assert ".edit_single_sale_from_form(" in src


def test_payment_create_rejects_invalid_sale_link_prefix():
    """Regression: invalid sale_link prefix silently fell through to raw_sales."""
    mock_session = AsyncMock()
    client_res = MagicMock()
    client_res.first.return_value = MagicMock()
    no_duplicate = MagicMock()
    no_duplicate.first.return_value = None
    mock_session.execute.side_effect = [client_res, no_duplicate]
    svc = PaymentsService(mock_session)
    with pytest.raises(ValidationError, match="Type de créance invalide"):
        asyncio.run(svc.create_payment_record(1, Decimal("100"), date.today(), "test", sale_link="other:5"))


def test_payment_create_rejects_non_integer_sale_link_id():
    mock_session = AsyncMock()
    client_res = MagicMock()
    client_res.first.return_value = MagicMock()
    no_duplicate = MagicMock()
    no_duplicate.first.return_value = None
    mock_session.execute.side_effect = [client_res, no_duplicate]
    svc = PaymentsService(mock_session)
    with pytest.raises(ValidationError, match="Identifiant de créance invalide"):
        asyncio.run(svc.create_payment_record(1, Decimal("100"), date.today(), "test", sale_link="finished:abc"))


def test_purchase_repository_does_not_invert_sac_quantity():
    """Regression: purchases/repository.py divided sac quantities by 50 and multiplied unit_price by 50."""
    src = Path("app/modules/purchases/repository.py").read_text(encoding="utf-8")
    assert "Purchase.quantity / sac_capacity_num" not in src
    assert "Purchase.unit_price * sac_capacity_num" not in src
    assert "Purchase.quantity," in src
    assert "Purchase.unit," in src
    assert "Purchase.unit_price," in src


def test_dashboard_repo_subtracts_avance_and_counts_cash_sales_once():
    """Regression: avance was added instead of subtracted, and auto-allocated payments were double-counted."""
    src = Path("app/modules/reports/dashboard_repo.py").read_text(encoding="utf-8")
    assert 'elif ptype == "avance":\n                p_map[d] -= Decimal(str(amt or 0))' in src
    assert 'elif ptype == "avance":\n                p_map[d] += Decimal' not in src
    assert 'Sale.sale_type == "cash"' in src
    assert 'RawSale.sale_type == "cash"' in src


def test_reports_export_uses_valid_client_debt_dto_fields():
    """Regression: /reports?format=csv|xlsx crashed with KeyError: 'over_threshold'."""
    src = Path("app/modules/reports/web.py").read_text(encoding="utf-8")
    assert "over_threshold" not in src
    assert "limit_exceeded" in src


def test_accounting_web_exports_use_decimal_accumulators():
    """Regression: /accounting/balance/export and export-excel crashed with float + Decimal TypeError."""
    src = Path("app/modules/accounting/web.py").read_text(encoding="utf-8")
    assert 'total_deb = Decimal("0.00")' in src
    assert 'tot_deb = Decimal("0.00")' in src
    assert "isinstance(val, (int, float, Decimal))" in src
    # No bare float accumulators left
    assert "total_deb = 0.0" not in src
    assert "tot_deb, tot_cred, tot_sdeb, tot_scred = 0.0" not in src


def test_reports_expenses_by_category_accepts_date_filter():
    from app.modules.reports.repository import ReportsRepository

    repo = ReportsRepository(MagicMock())
    import inspect

    sig = inspect.signature(repo.get_expenses_by_category)
    assert "date_from" in sig.parameters
    assert "date_to" in sig.parameters


def test_expense_service_rejects_invalid_amounts():
    from app.modules.expenses.service import add_expense

    for bad in (Decimal("0"), Decimal("-50"), Decimal("NaN"), Decimal("Infinity"), "not-a-number"):
        with pytest.raises(ValueError):
            asyncio.run(add_expense(AsyncMock(), date.today(), "general", "desc", bad))


def test_supplier_payment_rejects_nan_and_future_date():
    from datetime import timedelta
    from app.core.model_utils import algiers_today
    from app.modules.purchases.service import create_supplier_payment

    for bad_amt in (Decimal("0"), Decimal("-10"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ValidationError):
            asyncio.run(create_supplier_payment(1, bad_amt))

    future = (algiers_today() + timedelta(days=5)).isoformat()
    with pytest.raises(ValidationError, match="futur"):
        asyncio.run(create_supplier_payment(1, Decimal("100"), payment_date=future))


def test_admin_template_uses_assistant_ia_visible_labels():
    src = Path("templates/admin.html").read_text(encoding="utf-8")
    assert "Sabrina (IA)" not in src
    assert "Sabrina — Configuration de l'IA" not in src
    assert "Assistant IA — Configuration" in src
