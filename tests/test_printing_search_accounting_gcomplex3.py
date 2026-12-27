"""Deep PostgreSQL integration tests for report_printer, catalog/search_web, and accounting/web."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    ProductionBatch,
    Purchase,
    RawMaterial,
    RawSale,
    Sale,
    SaleDocument,
    StockMovement,
    Supplier,
)
from app.core.uow import unit_of_work
from app.infra.printing import build_print_payload
from app.infra.printing.report_printer import (
    _build_payment_payload,
    _build_sale_document_payload,
    _build_sale_finished_payload,
    _build_sale_raw_payload,
    _sale_document_subtitle,
)
from app.modules.catalog import search_web
from app.modules.payments.service import PaymentsService
from app.modules.sales.commands import SalesCommands


pytestmark = pytest.mark.integration


def test_report_printer_payloads_finished_raw_document_and_payments(erp_client):
    assert _sale_document_subtitle([{"kind": "finished"}]) == "Vente produit final"
    assert _sale_document_subtitle([{"kind": "raw"}]) == "Vente matière première"
    assert _sale_document_subtitle([{"kind": "finished"}, {"kind": "raw"}]) == "Vente multi-produits"

    marker = f"Rpt{uuid4().hex[:6]}"

    async def seed_and_verify():
        async with unit_of_work() as session:
            client = Client(name=marker, phone="0555", address="Alger")
            prod = FinishedProduct(name=f"{marker}-FP", stock_qty=20, avg_cost=10)
            raw = RawMaterial(name=f"{marker}-RM", unit="kg", stock_qty=20, avg_cost=5)
            session.add_all([client, prod, raw])
            await session.flush()
            cid, pid, rid = client.id, prod.id, raw.id

            # Standalone finished sale
            await SalesCommands(session).create_sale_record(
                cid, "finished", pid, 1, "kg", Decimal("25"), "cash", date.today(), marker
            )
            fin_sale_id = (await session.execute(select(Sale.id).where(Sale.client_id == cid))).scalar_one()

            # Standalone raw sale
            await SalesCommands(session).create_sale_record(
                cid, "raw", rid, 2, "kg", Decimal("15"), "credit", date.today(), marker
            )
            raw_sale_id = (await session.execute(select(RawSale.id).where(RawSale.client_id == cid))).scalar_one()

            # Mixed grouped document (finished + raw)
            doc = SaleDocument(client_id=cid, doc_number=marker, sale_type="credit", sale_date=date.today())
            session.add(doc)
            await session.flush()
            doc_id = doc.id
            await SalesCommands(session).create_sale_record(
                cid, "finished", pid, 1, "kg", Decimal("20"), "credit", date.today(), marker, document_id=doc_id
            )
            await SalesCommands(session).create_sale_record(
                cid, "raw", rid, 1, "kg", Decimal("10"), "credit", date.today(), marker, document_id=doc_id
            )
            doc_fin_id = (
                await session.execute(select(Sale.id).where(Sale.document_id == doc_id))
            ).scalar_one()
            doc_raw_id = (
                await session.execute(select(RawSale.id).where(RawSale.document_id == doc_id))
            ).scalar_one()

            # Empty document
            empty_doc = SaleDocument(client_id=cid, doc_number=f"{marker}-EMPTY", sale_type="credit", sale_date=date.today())
            session.add(empty_doc)
            await session.flush()
            empty_doc_id = empty_doc.id

            # Payments (versement + avance)
            pay_v_id = await PaymentsService(session).create_payment_record(
                cid, Decimal("12"), date.today(), marker, payment_type="versement"
            )
            pay_a_id = await PaymentsService(session).create_payment_record(
                cid, Decimal("8"), date.today(), marker, payment_type="avance"
            )

        try:
            # Call without db argument (covers session opener wrappers too)
            p_fin = await _build_sale_finished_payload(fin_sale_id, _build_print_payload=build_print_payload)
            assert p_fin and p_fin["number"].startswith("VPF-")

            p_fin_redirect = await _build_sale_finished_payload(doc_fin_id, _build_print_payload=build_print_payload)
            assert p_fin_redirect and p_fin_redirect["number"].startswith("FAC-")

            assert await _build_sale_finished_payload(99999999, _build_print_payload=build_print_payload) is None

            p_raw = await _build_sale_raw_payload(raw_sale_id, _build_print_payload=build_print_payload)
            assert p_raw and p_raw["number"].startswith("VMP-")

            p_raw_redirect = await _build_sale_raw_payload(doc_raw_id, _build_print_payload=build_print_payload)
            assert p_raw_redirect and p_raw_redirect["number"].startswith("FAC-")

            assert await _build_sale_raw_payload(99999999, _build_print_payload=build_print_payload) is None

            p_doc = await _build_sale_document_payload(doc_id)
            assert p_doc and p_doc["subtitle"] == "Vente multi-produits" and len(p_doc["lines"]) == 2
            assert await _build_sale_document_payload(empty_doc_id) is None
            assert await _build_sale_document_payload(99999999) is None

            p_v = await _build_payment_payload(pay_v_id)
            p_a = await _build_payment_payload(pay_a_id)
            assert p_v and p_v["subtitle"] == "Versement client"
            assert p_a and p_a["subtitle"] == "Avance client"
            assert await _build_payment_payload(99999999) is None
        finally:
            async with unit_of_work() as session:
                await session.execute(delete(Payment).where(Payment.client_id == cid))
                await session.execute(delete(Sale).where(Sale.client_id == cid))
                await session.execute(delete(RawSale).where(RawSale.client_id == cid))
                await session.execute(delete(SaleDocument).where(SaleDocument.client_id == cid))
                await session.execute(
                    delete(StockMovement).where(
                        ((StockMovement.item_kind == "finished") & (StockMovement.item_id == pid))
                        | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == rid))
                    )
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == pid))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == rid))
                await session.execute(delete(Client).where(Client.id == cid))

    erp_client.portal.call(seed_and_verify)


def test_search_web_helpers_and_global_search_modes(erp_client):
    today = date.today()
    assert search_web._parse_date_query("2026-05-17") == "2026-05-17"
    assert search_web._parse_date_query("2026-02-30") is None
    assert search_web._parse_date_query("17/05/2026") == "2026-05-17"
    assert search_web._parse_date_query("31/02/2026") is None
    assert search_web._parse_date_query("17/05/26") == "2026-05-17"
    assert search_web._parse_date_query("31/02/26") is None
    assert search_web._parse_date_query("17/05") == f"{today.year}-05-17"
    assert search_web._parse_date_query("31/02") is None
    assert search_web._parse_date_query("hello") is None
    assert search_web._partial_date_like("05/2026") == "2026-05-%"
    assert search_web._partial_date_like("2026") == "2026-%"
    assert search_web._partial_date_like("abc") is None
    assert search_web._escape_like("a%b_c\\d") == "a\\%b\\_c\\\\d"

    # Short query returns empty
    assert erp_client.get("/api/search?q=a").json() == {"data": []}
    # Unauthenticated returns 401
    with patch.object(search_web, "get_current_user", return_value=None):
        assert erp_client.get("/api/search?q=test").status_code == 401

    marker = f"Srch{uuid4().hex[:6]}"

    async def seed():
        async with unit_of_work() as session:
            client = Client(name=marker, phone="0551234567")
            sup = Supplier(name=f"{marker}-SUP", phone="0771234567")
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=10, avg_cost=10)
            prod = FinishedProduct(name=f"{marker}-PRD", stock_qty=10, avg_cost=15)
            session.add_all([client, sup, raw, prod])
            await session.flush()
            cid, sid, rid, pid = client.id, sup.id, raw.id, prod.id
            await SalesCommands(session).create_sale_record(
                cid, "finished", pid, 1, "kg", Decimal("1234.00"), "credit", today, marker
            )
            pur = Purchase(
                raw_material_id=rid,
                supplier_id=sid,
                quantity=1,
                unit="kg",
                unit_price=Decimal("1234.00"),
                total=Decimal("1234.00"),
                purchase_date=today,
            )
            pay = Payment(
                client_id=cid,
                amount=Decimal("1234.00"),
                payment_type="versement",
                payment_date=today,
                notes=marker,
            )
            batch = ProductionBatch(
                finished_product_id=pid,
                output_quantity=Decimal("1234"),
                production_date=today,
                notes=marker,
            )
            session.add_all([pur, pay, batch])
            await session.flush()
            return cid, sid, rid, pid, pur.id, pay.id, batch.id

    cid, sid, rid, pid, pur_id, pay_id, batch_id = erp_client.portal.call(seed)
    try:
        # Numeric search matches sale, purchase, payment, production
        num_data = erp_client.get("/api/search?q=1234").json()["data"]
        num_types = {r["type"] for r in num_data}
        assert {"Vente", "Achat", "Paiement", "Production"}.issubset(num_types)

        # Exact date & partial date searches
        date_data = erp_client.get(f"/api/search?q={today.isoformat()}").json()["data"]
        assert any(r["type"] == "Vente" for r in date_data)
        partial_data = erp_client.get(f"/api/search?q={today.month:02d}/{today.year}").json()["data"]
        assert any(r["type"] == "Achat" for r in partial_data)

        # Text search matches all entity types
        txt_data = erp_client.get(f"/api/search?q={marker}").json()["data"]
        txt_types = {r["type"] for r in txt_data}
        assert {"Client", "Fournisseur", "Matière", "Produit", "Vente", "Achat", "Production", "Paiement"}.issubset(
            txt_types
        )
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                await session.execute(delete(Payment).where(Payment.id == pay_id))
                await session.execute(delete(ProductionBatch).where(ProductionBatch.id == batch_id))
                await session.execute(delete(Purchase).where(Purchase.id == pur_id))
                await session.execute(delete(Sale).where(Sale.client_id == cid))
                await session.execute(
                    delete(StockMovement).where(
                        ((StockMovement.item_kind == "finished") & (StockMovement.item_id == pid))
                        | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == rid))
                    )
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == pid))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == rid))
                await session.execute(delete(Supplier).where(Supplier.id == sid))
                await session.execute(delete(Client).where(Client.id == cid))

        erp_client.portal.call(cleanup)


def test_accounting_web_exports_and_print_routes(erp_client):
    assert erp_client.get("/accounting/scf").status_code == 200

    # Balance CSV export
    csv_bal = erp_client.get("/accounting/balance/export")
    assert csv_bal.status_code == 200 and "text/csv" in csv_bal.headers["content-type"]

    # SCF Excel export
    xlsx_scf = erp_client.get("/accounting/scf/export-excel")
    assert xlsx_scf.status_code == 200 and xlsx_scf.content[:2] == b"PK"

    # Operations CSV & XLSX exports + new operation page
    tx_csv = erp_client.get("/operations?format=csv")
    assert tx_csv.status_code == 200 and "text/csv" in tx_csv.headers["content-type"]
    tx_xlsx = erp_client.get("/operations?format=xlsx")
    assert tx_xlsx.status_code == 200 and tx_xlsx.content[:2] == b"PK"
    assert erp_client.get("/operations/new?mode=versement").status_code == 200

    # Print missing document returns 404 HTML
    assert erp_client.get("/print/sale_finished/99999999").status_code == 404

    # Print PDF fallback to HTML when generate_invoice_pdf returns None
    fake_payload = {
        "title": "Facture",
        "subtitle": "Test",
        "number": "TST-000001",
        "date": str(date.today()),
        "partner_label": "Client",
        "partner_name": "Test Client",
        "partner_phone": "",
        "partner_address": "",
        "payment_mode": "Espèces",
        "item_label": "Article",
        "item_name": "Prod",
        "quantity": 1,
        "unit": "kg",
        "unit_price": 10,
        "total": 10,
        "paid": 10,
        "due": 0,
        "notes": "",
        "lines": [{"item_name": "Prod", "quantity": 1, "unit": "kg", "unit_price": 10, "total": 10}],
    }
    with (
        patch("app.modules.accounting.web.build_print_payload", return_value=fake_payload),
        patch("app.modules.accounting.web.generate_invoice_pdf", return_value=None),
    ):
        resp_html = erp_client.get("/print/sale_finished/1?format=pdf")
        assert resp_html.status_code == 200 and "TST-000001" in resp_html.text

    # Print PDF happy path
    with (
        patch("app.modules.accounting.web.build_print_payload", return_value=fake_payload),
        patch("app.modules.accounting.web.generate_invoice_pdf", return_value=io.BytesIO(b"%PDF-1.4 ok")),
    ):
        resp_pdf = erp_client.get("/print/sale_finished/1?format=pdf")
        assert resp_pdf.status_code == 200 and resp_pdf.content.startswith(b"%PDF-1.4")
