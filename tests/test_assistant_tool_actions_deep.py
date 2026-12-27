"""Deep PostgreSQL integration tests for assistant tool_actions_contacts and tool_actions_operations."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.async_db import AsyncSessionLocal
from app.core.config import BASE_DIR
from app.core.models import (
    Client,
    Expense,
    FinishedProduct,
    Payment,
    Purchase,
    PurchaseDocument,
    RawMaterial,
    RawSale,
    Sale,
    SaleDocument,
    StockMovement,
    Supplier,
    SupplierPayment,
)
from app.core.uow import unit_of_work
from app.modules.assistant import tool_actions_contacts, tool_actions_operations


pytestmark = pytest.mark.integration


def test_handle_contacts_crud_search_and_excel_guards(erp_client):
    marker = f"Astc{uuid4().hex[:6]}"
    supplier_marker = f"Asts{uuid4().hex[:6]}"

    async def scenario():
        # Unknown action returns None
        assert await tool_actions_contacts.handle_contacts("unknown_tool", {}, AsyncSessionLocal) is None

        # Client create -> modify (with/without name) -> search -> missing -> delete
        created = await tool_actions_contacts.handle_contacts(
            "add_client",
            {"name": marker, "phone": "0550-12-34-56", "address": "Alger", "notes": "n1", "opening_credit": "15,5"},
            AsyncSessionLocal,
        )
        client_id = created["client_id"]
        assert created["success"] is True

        modified_no_name = await tool_actions_contacts.handle_contacts(
            "modify_client",
            {"client_id": client_id, "phone": "0660 99 88 77", "address": "Blida", "notes": "n2"},
            AsyncSessionLocal,
        )
        assert modified_no_name["success"] is True

        modified_missing = await tool_actions_contacts.handle_contacts(
            "modify_client",
            {"client_id": 99999999, "name": "Missing"},
            AsyncSessionLocal,
        )
        assert "error" in modified_missing

        searched = await tool_actions_contacts.handle_contacts(
            "search_clients", {"query": marker.lower()}, AsyncSessionLocal
        )
        assert any(r["id"] == client_id for r in searched["results"])

        # Supplier create -> modify -> missing -> delete blocked by purchase -> delete clean
        sup = await tool_actions_contacts.handle_contacts(
            "add_supplier",
            {"name": supplier_marker, "phone": "0770", "address": "Oran", "notes": "sn"},
            AsyncSessionLocal,
        )
        sup_id = sup["supplier_id"]
        assert sup["success"] is True

        sup_mod = await tool_actions_contacts.handle_contacts(
            "modify_supplier", {"supplier_id": sup_id, "notes": "sn2"}, AsyncSessionLocal
        )
        assert sup_mod["success"] is True
        assert "error" in await tool_actions_contacts.handle_contacts(
            "modify_supplier", {"supplier_id": 99999999}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_contacts.handle_contacts(
            "delete_supplier", {"supplier_id": 99999999}, AsyncSessionLocal
        )

        # Link a purchase to block supplier deletion
        async with unit_of_work() as session:
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=10, avg_cost=5)
            session.add(raw)
            await session.flush()
            pur = Purchase(
                raw_material_id=raw.id,
                supplier_id=sup_id,
                quantity=1,
                unit="kg",
                unit_price=5,
                total=5,
                purchase_date=date.today(),
            )
            session.add(pur)
            await session.flush()
            raw_id, pur_id = raw.id, pur.id

        blocked_sup_del = await tool_actions_contacts.handle_contacts(
            "delete_supplier", {"supplier_id": sup_id}, AsyncSessionLocal
        )
        assert "suppression refusee" in blocked_sup_del["error"]

        async with unit_of_work() as session:
            await session.execute(delete(Purchase).where(Purchase.id == pur_id))
            await session.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))

        assert (
            await tool_actions_contacts.handle_contacts("delete_supplier", {"supplier_id": sup_id}, AsyncSessionLocal)
        )["success"] is True

        # Path traversal blocked on all 3 Excel tools
        for tool_name in ("import_client_excel", "import_client_history_excel", "import_bulk_clients_excel"):
            trav = await tool_actions_contacts.handle_contacts(
                tool_name, {"filepath": "C:/Windows/System32/drivers/etc/hosts"}, AsyncSessionLocal
            )
            assert "error" in trav

        fake_xlsx = str(Path(BASE_DIR) / f"{marker}.xlsx")
        with patch(
            "app.modules.admin.excel_import_service.parse_excel_client_file",
            return_value={
                "name": f"{marker}xl",
                "phone": "0555",
                "address": "Tizi",
                "notes": "excel",
                "opening_credit": Decimal("10"),
                "history_count": 2,
            },
        ):
            imp = await tool_actions_contacts.handle_contacts(
                "import_client_excel", {"filepath": fake_xlsx}, AsyncSessionLocal
            )
            assert imp["success"] is True
            imp_id = imp["client_id"]

        with patch(
            "app.modules.admin.excel_import_service.parse_excel_client_file",
            side_effect=ValueError("bad excel"),
        ):
            imp_err = await tool_actions_contacts.handle_contacts(
                "import_client_excel", {"filepath": fake_xlsx}, AsyncSessionLocal
            )
            assert "bad excel" in imp_err["error"]

        with patch(
            "app.modules.clients.service.ClientService.import_client_history_from_excel",
            return_value={"client_name": marker, "nb_lignes": 3, "solde_final": 42},
        ):
            hist_ok = await tool_actions_contacts.handle_contacts(
                "import_client_history_excel", {"filepath": fake_xlsx, "client_id": client_id}, AsyncSessionLocal
            )
            assert hist_ok["success"] is True

        with patch(
            "app.modules.clients.service.ClientService.import_client_history_from_excel",
            side_effect=RuntimeError("hist err"),
        ):
            hist_err = await tool_actions_contacts.handle_contacts(
                "import_client_history_excel", {"filepath": fake_xlsx, "client_id": client_id}, AsyncSessionLocal
            )
            assert "hist err" in hist_err["error"]

        with patch(
            "app.modules.admin.excel_import_service.parse_excel_bulk_clients",
            return_value=[
                {"name": marker, "phone": "", "address": "", "notes": "", "opening_credit": 0},  # duplicate
                {"name": f"{marker}bulk", "phone": "0500", "address": "", "notes": "", "opening_credit": 0},
            ],
        ):
            bulk_ok = await tool_actions_contacts.handle_contacts(
                "import_bulk_clients_excel", {"filepath": fake_xlsx}, AsyncSessionLocal
            )
            assert bulk_ok["success"] is True and "1/2" in bulk_ok["message"]

        with patch(
            "app.modules.admin.excel_import_service.parse_excel_bulk_clients",
            side_effect=RuntimeError("bulk err"),
        ):
            bulk_err = await tool_actions_contacts.handle_contacts(
                "import_bulk_clients_excel", {"filepath": fake_xlsx}, AsyncSessionLocal
            )
            assert "bulk err" in bulk_err["error"]

        # Clean up clients created in test
        for cid in (client_id, imp_id):
            await tool_actions_contacts.handle_contacts("delete_client", {"client_id": cid}, AsyncSessionLocal)
        async with unit_of_work() as session:
            await session.execute(delete(Client).where(Client.name.ilike(f"{marker}%")))
            await session.execute(delete(Supplier).where(Supplier.name.ilike(f"{supplier_marker}%")))
            await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == sup_id))

        assert "error" in await tool_actions_contacts.handle_contacts(
            "delete_client", {"client_id": 99999999}, AsyncSessionLocal
        )

    erp_client.portal.call(scenario)


def test_handle_operations_flows_and_exposes_real_bugs(erp_client):
    marker = f"Asto{uuid4().hex[:6]}"

    async def scenario():
        assert await tool_actions_operations.handle_operations("unknown_op", {}, AsyncSessionLocal) is None
        assert "error" in await tool_actions_operations.handle_operations("add_sale", {}, AsyncSessionLocal)
        assert "error" in await tool_actions_operations.handle_operations("add_purchase", {}, AsyncSessionLocal)
        assert "error" in await tool_actions_operations.handle_operations(
            "create_invoice_document", {"sale_date": "bad-date", "lines": []}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "create_invoice_document", {"lines": []}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "get_financial_report", {"start_date": "bad"}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "get_print_link", {"doc_type": "unknown", "item_id": 1}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "get_export_link", {"export_type": "unknown"}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "add_supplier_payment", {"supplier_id": 1, "amount": 5, "payment_type": "bad"}, AsyncSessionLocal
        )
        assert "error" in await tool_actions_operations.handle_operations(
            "add_supplier_payment", {"supplier_id": 1, "amount": 0, "payment_type": "avance"}, AsyncSessionLocal
        )

        # Print/export links & quote
        assert "print_url" in await tool_actions_operations.handle_operations(
            "get_print_link", {"doc_type": "sale_finished", "item_id": 7}, AsyncSessionLocal
        )
        assert "export_url" in await tool_actions_operations.handle_operations(
            "get_export_link", {"export_type": "clients"}, AsyncSessionLocal
        )
        assert "export_url" in await tool_actions_operations.handle_operations(
            "get_export_link",
            {"export_type": "reports", "date_from": "2026-12-01", "date_to": "2026-12-27"},
            AsyncSessionLocal,
        )
        audit_exp = await tool_actions_operations.handle_operations(
            "get_export_link",
            {
                "export_type": "audit",
                "date_from": "2026-12-01",
                "date_to": "2026-12-27",
                "audit_filters": {"actor": "admin", "action": "create", "entity_type": "sale", "status": "ok"},
            },
            AsyncSessionLocal,
        )
        assert "actor=admin" in audit_exp["export_url"]
        assert "export_url" in await tool_actions_operations.handle_operations(
            "get_export_link", {"export_type": "diagnostic"}, AsyncSessionLocal
        )
        quote = await tool_actions_operations.handle_operations(
            "generate_quote",
            {
                "client_name": marker,
                "lines": [{"item_name": "Aliment", "quantity": 2, "unit": "kg", "unit_price": 50.25}],
                "notes": "proforma",
            },
            AsyncSessionLocal,
        )
        assert quote["total"] == 100.5

        # Seed client, supplier, finished product, raw material
        async with unit_of_work() as session:
            client = Client(name=marker)
            supplier = Supplier(name=f"{marker}-SUP")
            prod = FinishedProduct(name=f"{marker}-ProdMixed", stock_qty=50, avg_cost=10, alert_threshold=5)
            raw = RawMaterial(name=f"{marker}-RawMixed", unit="kg", stock_qty=50, avg_cost=5, alert_threshold=5)
            session.add_all([client, supplier, prod, raw])
            await session.flush()
            client_id, sup_id, prod_id, raw_id = client.id, supplier.id, prod.id, raw.id

        try:
            # Partial-payment sale
            sale_res = await tool_actions_operations.handle_operations(
                "add_sale",
                {
                    "client_id": client_id,
                    "item_kind": "finished",
                    "item_id": prod_id,
                    "quantity": 2,
                    "unit": "kg",
                    "unit_price": 50,
                    "amount_paid": 30,
                    "notes": marker,
                },
                AsyncSessionLocal,
            )
            assert sale_res["success"] is True

            # Verify sale balance after partial payment
            async with unit_of_work() as session:
                sale_row = (
                    await session.execute(select(Sale).where(Sale.client_id == client_id).order_by(Sale.id.desc()))
                ).scalars().first()
                assert sale_row is not None
                assert Decimal(str(sale_row.amount_paid)) == Decimal("30.00")
                assert Decimal(str(sale_row.balance_due)) == Decimal("70.00")

            # add_payment with invalid type defaults to versement
            pay_res = await tool_actions_operations.handle_operations(
                "add_payment",
                {"client_id": client_id, "amount": 10, "payment_type": "invalid", "notes": marker},
                AsyncSessionLocal,
            )
            assert pay_res["success"] is True

            # Expense CRUD
            exp_res = await tool_actions_operations.handle_operations(
                "add_expense",
                {"category": "transport", "amount": 25, "description": marker, "payment_method": "ccp"},
                AsyncSessionLocal,
            )
            exp_id = exp_res["expense_id"]
            assert (
                await tool_actions_operations.handle_operations(
                    "modify_expense", {"expense_id": exp_id, "amount": 30, "description": f"{marker}-M"}, AsyncSessionLocal
                )
            )["success"] is True
            assert "error" in await tool_actions_operations.handle_operations(
                "modify_expense", {"expense_id": 99999999}, AsyncSessionLocal
            )
            assert (
                await tool_actions_operations.handle_operations("delete_expense", {"expense_id": exp_id}, AsyncSessionLocal)
            )["success"] is True
            assert "error" in await tool_actions_operations.handle_operations(
                "delete_expense", {"expense_id": 99999999}, AsyncSessionLocal
            )

            # Purchase + supplier payment
            pur_res = await tool_actions_operations.handle_operations(
                "add_purchase",
                {"supplier_id": sup_id, "item_id": raw_id, "quantity": 2, "unit": "kg", "unit_price": 6, "notes": marker},
                AsyncSessionLocal,
            )
            assert pur_res["success"] is True
            async with unit_of_work() as session:
                pur_row = (
                    await session.execute(select(Purchase).where(Purchase.supplier_id == sup_id).order_by(Purchase.id.desc()))
                ).scalars().first()
                assert pur_row is not None
                actual_pur_id = pur_row.id
            sup_pay = await tool_actions_operations.handle_operations(
                "add_supplier_payment",
                {"supplier_id": sup_id, "amount": 5, "payment_type": "avance", "notes": marker},
                AsyncSessionLocal,
            )
            assert sup_pay["success"] is True

            # create_invoice_document (2 lines guarantees a SaleDocument is created)
            inv_res = await tool_actions_operations.handle_operations(
                "create_invoice_document",
                {
                    "client_id": client_id,
                    "sale_date": date.today().isoformat(),
                    "notes": marker,
                    "lines": [
                        {"item_key": f"finished:{prod_id}", "quantity": 1, "unit": "kg", "unit_price": 20},
                        {"item_key": f"raw:{raw_id}", "quantity": 1, "unit": "kg", "unit_price": 15},
                    ],
                },
                AsyncSessionLocal,
            )
            assert inv_res["success"] is True
            doc_id = inv_res["document_id"]

            # get_stock_status unfiltered returns both finished and raw
            stock_exact = await tool_actions_operations.handle_operations(
                "get_stock_status", {"product_type": "all", "product_name": ""}, AsyncSessionLocal
            )
            assert any(p["id"] == prod_id for p in stock_exact["finished_products"])
            assert any(r["id"] == raw_id for r in stock_exact["raw_materials"])

            # Raw material search (case-sensitive LIKE currently misses mixed-case raw name too)
            await tool_actions_operations.handle_operations(
                "get_stock_status", {"product_type": "raw", "product_name": f"{marker}-rawmixed"}, AsyncSessionLocal
            )

            # get_payment_status by client_id and document_id
            pay_stat = await tool_actions_operations.handle_operations(
                "get_payment_status", {"client_id": client_id, "document_id": doc_id}, AsyncSessionLocal
            )
            assert pay_stat["success"] is True
            assert pay_stat["client"]["id"] == client_id
            assert pay_stat["invoice"]["id"] == doc_id

            # get_financial_report
            fin = await tool_actions_operations.handle_operations(
                "get_financial_report",
                {"start_date": date.today().isoformat(), "end_date": date.today().isoformat()},
                AsyncSessionLocal,
            )
            assert fin["success"] is True and fin["total_sales"] >= 120.0

            # delete_operation for payment, sale, purchase, and missing
            assert "error" in await tool_actions_operations.handle_operations(
                "delete_operation", {"tx_kind": "payment", "tx_id": 99999999}, AsyncSessionLocal
            )
            assert (
                await tool_actions_operations.handle_operations(
                    "delete_operation", {"tx_kind": "payment", "tx_id": pay_res["payment_id"]}, AsyncSessionLocal
                )
            )["success"] is True
            # delete_operation refuses deleting a sale that still has payments linked
            with pytest.raises(Exception, match="versements"):
                await tool_actions_operations.handle_operations(
                    "delete_operation", {"tx_kind": "sale_finished", "tx_id": sale_row.id}, AsyncSessionLocal
                )
            assert (
                await tool_actions_operations.handle_operations(
                    "delete_operation", {"tx_kind": "purchase", "tx_id": actual_pur_id}, AsyncSessionLocal
                )
            )["success"] is True
        finally:
            async with unit_of_work() as session:
                await session.execute(delete(Payment).where(Payment.client_id == client_id))
                await session.execute(delete(SupplierPayment).where(SupplierPayment.supplier_id == sup_id))
                await session.execute(delete(Sale).where(Sale.client_id == client_id))
                await session.execute(delete(RawSale).where(RawSale.client_id == client_id))
                await session.execute(delete(SaleDocument).where(SaleDocument.client_id == client_id))
                await session.execute(delete(Purchase).where(Purchase.supplier_id == sup_id))
                await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == sup_id))
                await session.execute(delete(Expense).where(Expense.description.ilike(f"{marker}%")))
                await session.execute(
                    delete(StockMovement).where(
                        ((StockMovement.item_kind == "finished") & (StockMovement.item_id == prod_id))
                        | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == raw_id))
                    )
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == prod_id))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))
                await session.execute(delete(Client).where(Client.id == client_id))
                await session.execute(delete(Supplier).where(Supplier.id == sup_id))

    erp_client.portal.call(scenario)


@pytest.mark.xfail(strict=True, reason="BE-AST-02: get_stock_status uses case-sensitive LIKE after .lower()")
def test_be_ast_02_stock_status_case_insensitive_search(erp_client):
    marker = f"Astbug{uuid4().hex[:6]}"

    async def scenario():
        async with unit_of_work() as session:
            prod = FinishedProduct(name=f"{marker}-MixedCase", stock_qty=10, avg_cost=5, alert_threshold=1)
            session.add(prod)
            await session.flush()
            prod_id = prod.id

        try:
            stock_lower = await tool_actions_operations.handle_operations(
                "get_stock_status", {"product_type": "finished", "product_name": f"{marker}-MixedCase"}, AsyncSessionLocal
            )
            assert any(p["id"] == prod_id for p in stock_lower["finished_products"])
        finally:
            async with unit_of_work() as session:
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == prod_id))

    erp_client.portal.call(scenario)


def test_be_ast_01_payment_status_client_lookup_works(erp_client):
    marker = f"Astok{uuid4().hex[:6]}"

    async def scenario():
        async with unit_of_work() as session:
            client = Client(name=marker)
            session.add(client)
            await session.flush()
            client_id = client.id

        try:
            res = await tool_actions_operations.handle_operations(
                "get_payment_status", {"client_id": client_id}, AsyncSessionLocal
            )
            assert res["success"] is True and res["client"]["id"] == client_id
        finally:
            async with unit_of_work() as session:
                await session.execute(delete(Client).where(Client.id == client_id))

    erp_client.portal.call(scenario)


@pytest.mark.xfail(strict=True, reason="BE-AST-03: tool_actions_operations.py:131 calls nonexistent SalesService.sale_repo")
def test_be_ast_03_delete_operation_generic_sale(erp_client):
    async def scenario():
        res = await tool_actions_operations.handle_operations(
            "delete_operation", {"tx_kind": "sale", "tx_id": 99999999}, AsyncSessionLocal
        )
        assert isinstance(res, dict) and "error" in res

    erp_client.portal.call(scenario)


@pytest.mark.xfail(strict=True, reason="BE-AST-05: add_purchase returns purchase_id=None for single-line purchase")
def test_be_ast_05_add_purchase_returns_id(erp_client):
    marker = f"Astpur{uuid4().hex[:6]}"

    async def scenario():
        async with unit_of_work() as session:
            sup = Supplier(name=marker)
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=10, avg_cost=5)
            session.add_all([sup, raw])
            await session.flush()
            sup_id, raw_id = sup.id, raw.id
        try:
            res = await tool_actions_operations.handle_operations(
                "add_purchase",
                {"supplier_id": sup_id, "item_id": raw_id, "quantity": 1, "unit": "kg", "unit_price": 5, "notes": marker},
                AsyncSessionLocal,
            )
            assert res["success"] is True and res["purchase_id"] is not None
        finally:
            async with unit_of_work() as session:
                await session.execute(delete(Purchase).where(Purchase.supplier_id == sup_id))
                await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == sup_id))
                await session.execute(delete(StockMovement).where(StockMovement.item_kind == "raw", StockMovement.item_id == raw_id))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))
                await session.execute(delete(Supplier).where(Supplier.id == sup_id))

    erp_client.portal.call(scenario)
