"""Real PostgreSQL tests for purchases/service.py, catalog/service.py, and reports/dashboard_web.py."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.core.models import (
    Client,
    FinishedProduct,
    Purchase,
    PurchaseDocument,
    RawMaterial,
    RawSale,
    Sale,
    StockMovement,
    Supplier,
)


def _eng():
    return create_async_engine(async_database_url, future=True)


def test_catalog_service_crud_and_context_real_db():
    from app.modules.catalog.schemas import (
        FinishedProductCreateSchema,
        FinishedProductUpdateSchema,
        RawMaterialCreateSchema,
        RawMaterialUpdateSchema,
    )
    from app.modules.catalog.service import CatalogService

    async def _run():
        eng = _eng()
        rm_id = None
        fp_id = None
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                svc = CatalogService(session)
                suffix = uuid.uuid4().hex[:8]

                rm = await svc.create_raw_material(
                    RawMaterialCreateSchema(
                        name=f"RM_Cat_{suffix}",
                        unit="kg",
                        stock_qty=Decimal("100"),
                        avg_cost=Decimal("40"),
                        sale_price=Decimal("55"),
                        alert_threshold=Decimal("150"),
                    )
                )
                rm_id = rm.id
                rm_upd = await svc.update_raw_material(
                    rm_id,
                    RawMaterialUpdateSchema(
                        name=f"RM_Cat_U_{suffix}",
                        unit="kg",
                        stock_qty=Decimal("120"),
                        avg_cost=Decimal("42"),
                        sale_price=Decimal("60"),
                        alert_threshold=Decimal("150"),
                    ),
                )
                assert rm_upd is not None
                assert Decimal(str(rm_upd.stock_qty)) == Decimal("120")
                assert await svc.update_raw_material(99999999, RawMaterialUpdateSchema(
                    name="X", unit="kg", stock_qty=Decimal("1"), avg_cost=Decimal("1"),
                    sale_price=Decimal("1"), alert_threshold=Decimal("0"),
                )) is None

                fp = await svc.create_finished_product(
                    FinishedProductCreateSchema(
                        name=f"FP_Cat_{suffix}",
                        default_unit="kg",
                        stock_qty=Decimal("500"),
                        sale_price=Decimal("80"),
                        avg_cost=Decimal("55"),
                    )
                )
                fp_id = fp.id
                fp_upd = await svc.update_finished_product(
                    fp_id,
                    FinishedProductUpdateSchema(
                        name=f"FP_Cat_U_{suffix}",
                        default_unit="kg",
                        stock_qty=Decimal("600"),
                        sale_price=Decimal("85"),
                        avg_cost=Decimal("56"),
                    ),
                )
                assert fp_upd is not None
                assert Decimal(str(fp_upd.stock_qty)) == Decimal("600")
                assert await svc.update_finished_product(99999999, FinishedProductUpdateSchema(
                    name="Y", default_unit="kg", stock_qty=Decimal("1"),
                    sale_price=Decimal("1"), avg_cost=Decimal("1"),
                )) is None

                ctx = await svc._build_catalog_context()
                rm_entry = next(r for r in ctx["raw_items"] if r["id"] == rm_id)
                assert rm_entry["is_low"] is True
                assert rm_entry["autonomy_status"] == "CRITICAL"
                fp_entry = next(f for f in ctx["finished_items"] if f["id"] == fp_id)
                assert fp_entry["row_kind"] == "finished"

                assert await svc.delete_raw_material(rm_id) is True
                rm_id = None
                assert await svc.delete_raw_material(99999999) is False
                assert await svc.delete_finished_product(fp_id) is True
                fp_id = None
                assert await svc.delete_finished_product(99999999) is False
        finally:
            async with AsyncSession(eng, expire_on_commit=False) as cleanup:
                if rm_id:
                    await cleanup.execute(delete(RawMaterial).where(RawMaterial.id == rm_id))
                if fp_id:
                    await cleanup.execute(delete(FinishedProduct).where(FinishedProduct.id == fp_id))
                await cleanup.commit()
            await eng.dispose()

    asyncio.run(_run())


def test_purchase_service_single_doc_edit_promote_and_delete_real_db():
    from app.core.exceptions import NotFoundError
    from app.modules.purchases.schemas import PurchaseFormSchema, PurchaseLineSchema
    from app.modules.purchases.service import PurchaseService

    async def _run():
        eng = _eng()
        sup_id = rm_id = fp_id = None
        doc_ids: list[int] = []
        purchase_ids: list[int] = []
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                suffix = uuid.uuid4().hex[:8]
                sup = Supplier(name=f"SupPur_{suffix}", phone="", address="", notes="")
                rm = RawMaterial(
                    name=f"RM_Pur_{suffix}",
                    unit="kg",
                    stock_qty=Decimal("1000"),
                    avg_cost=Decimal("40"),
                    sale_price=Decimal("55"),
                    alert_threshold=Decimal("0"),
                    threshold_qty=Decimal("0"),
                )
                fp = FinishedProduct(
                    name=f"FP_Pur_{suffix}",
                    default_unit="kg",
                    stock_qty=Decimal("500"),
                    avg_cost=Decimal("60"),
                    sale_price=Decimal("80"),
                )
                session.add_all([sup, rm, fp])
                await session.commit()
                sup_id, rm_id, fp_id = sup.id, rm.id, fp.id

                svc = PurchaseService(session)

                # 1. Multi-line document creation
                multi = await svc.create_purchase_from_form(
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="doc initial",
                        lines=[
                            PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="100", unit="kg", unit_price="50"),
                            PurchaseLineSchema(raw_material_id=f"finished:{fp_id}", quantity="50", unit="kg", unit_price="70"),
                        ],
                    )
                )
                assert multi["mode"] == "document"
                assert multi["line_count"] == 2
                doc_id = multi["document_id"]
                doc_ids.append(doc_id)

                # 2. Edit multi-line document
                edited_doc = await svc.edit_purchase_document_from_form(
                    doc_id,
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="doc edited",
                        lines=[
                            PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="120", unit="kg", unit_price="48"),
                        ],
                    ),
                )
                assert edited_doc["mode"] == "document"
                assert edited_doc["line_count"] == 1

                with pytest.raises(NotFoundError):
                    await svc.edit_purchase_document_from_form(
                        99999999,
                        PurchaseFormSchema(
                            supplier_id=sup_id,
                            purchase_date=date.today(),
                            notes="",
                            lines=[PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="10", unit="kg", unit_price="40")],
                        ),
                    )

                # 3. Single-line creation -> edit single -> promote to multi-line
                single = await svc.create_purchase_from_form(
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="single",
                        lines=[PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="20", unit="kg", unit_price="45")],
                    )
                )
                assert single["mode"] == "line"
                p1 = single["first_purchase_id"]
                purchase_ids.append(p1)

                edited_single = await svc.edit_purchase_from_form(
                    p1,
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="single updated",
                        lines=[PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="25", unit="kg", unit_price="46")],
                    ),
                )
                assert edited_single["mode"] == "line"
                p2 = edited_single["first_purchase_id"]
                purchase_ids.append(p2)

                promoted = await svc.edit_purchase_from_form(
                    p2,
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="promoted",
                        lines=[
                            PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="30", unit="kg", unit_price="46"),
                            PurchaseLineSchema(raw_material_id=f"finished:{fp_id}", quantity="10", unit="kg", unit_price="65"),
                        ],
                    ),
                )
                assert promoted["mode"] == "document"
                doc_ids.append(promoted["document_id"])

                # 4. Delete single purchase
                single_del = await svc.create_purchase_from_form(
                    PurchaseFormSchema(
                        supplier_id=sup_id,
                        purchase_date=date.today(),
                        notes="to delete",
                        lines=[PurchaseLineSchema(raw_material_id=f"raw:{rm_id}", quantity="10", unit="kg", unit_price="40")],
                    )
                )
                assert await svc.delete_purchase_by_id(single_del["first_purchase_id"]) is True
                assert await svc.delete_purchase_by_id(99999999) is False
        finally:
            async with AsyncSession(eng, expire_on_commit=False) as cleanup:
                if doc_ids:
                    await cleanup.execute(delete(Purchase).where(Purchase.document_id.in_(doc_ids)))
                    await cleanup.execute(delete(PurchaseDocument).where(PurchaseDocument.id.in_(doc_ids)))
                if purchase_ids:
                    await cleanup.execute(delete(Purchase).where(Purchase.id.in_(purchase_ids)))
                if rm_id:
                    await cleanup.execute(delete(StockMovement).where(StockMovement.item_kind == "raw", StockMovement.item_id == rm_id))
                    await cleanup.execute(delete(Purchase).where(Purchase.raw_material_id == rm_id))
                    await cleanup.execute(delete(RawMaterial).where(RawMaterial.id == rm_id))
                if fp_id:
                    await cleanup.execute(delete(StockMovement).where(StockMovement.item_kind == "finished", StockMovement.item_id == fp_id))
                    await cleanup.execute(delete(Purchase).where(Purchase.finished_product_id == fp_id))
                    await cleanup.execute(delete(FinishedProduct).where(FinishedProduct.id == fp_id))
                if sup_id:
                    await cleanup.execute(delete(Supplier).where(Supplier.id == sup_id))
                await cleanup.commit()
            await eng.dispose()

    asyncio.run(_run())


def test_dashboard_web_smart_summary_tonne_and_raw_sales_real_db():
    from starlette.requests import Request
    from app.modules.reports import dashboard_web as dw

    assert dw._money(12345) == "12 345 DA"
    assert dw._money("12345.50") == "12 345,50 DA"
    assert dw._money("-0.01") == "-0,01 DA"
    assert dw._money("bad") == "0 DA"

    def _make_req(path: str, qs: str = "") -> Request:
        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": path,
                "query_string": qs.encode("utf-8"),
                "headers": [],
            }
        )

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                suffix = uuid.uuid4().hex[:8]
                cli = Client(name=f"CliDash_{suffix}", phone="", address="", notes="", opening_credit=Decimal("0"))
                fp = FinishedProduct(
                    name=f"FPDash_{suffix}",
                    default_unit="kg",
                    stock_qty=Decimal("100"),
                    avg_cost=Decimal("50"),
                    sale_price=Decimal("70"),
                )
                rm = RawMaterial(
                    name=f"RMDash_{suffix}",
                    unit="kg",
                    stock_qty=Decimal("500"),
                    avg_cost=Decimal("40"),
                    sale_price=Decimal("55"),
                    alert_threshold=Decimal("0"),
                    threshold_qty=Decimal("0"),
                )
                session.add_all([cli, fp, rm])
                await session.flush()

                yesterday = date.today() - timedelta(days=1)
                # 1 tonne = 1000 kg -> daily_rate = 33.33 kg/day -> 100 / 33.33 = ~3 days (<= 7!)
                sale_fp = Sale(
                    client_id=cli.id,
                    finished_product_id=fp.id,
                    quantity=Decimal("1"),
                    unit="tonne",
                    unit_price=Decimal("70000"),
                    total=Decimal("70000"),
                    amount_paid=Decimal("0"),
                    balance_due=Decimal("70000"),
                    sale_type="credit",
                    sale_date=yesterday,
                    cost_price_snapshot=Decimal("50"),
                    profit_amount=Decimal("20000"),
                )
                sale_rm = RawSale(
                    client_id=cli.id,
                    raw_material_id=rm.id,
                    quantity=Decimal("100"),
                    unit="kg",
                    unit_price=Decimal("55"),
                    total=Decimal("5500"),
                    amount_paid=Decimal("0"),
                    balance_due=Decimal("5500"),
                    sale_type="credit",
                    sale_date=yesterday,
                    cost_price_snapshot=Decimal("40"),
                    profit_amount=Decimal("1500"),
                )
                session.add_all([sale_fp, sale_rm])
                await session.flush()

                with patch.object(dw, "get_current_user", return_value={"id": 1, "username": "admin", "role": "admin"}):
                    resp = await dw.api_sabrina_smart_summary(_make_req("/api/sabrina/smart-summary"), db=session)
                    data = json.loads(resp.body)
                    assert data["success"] is True
                    # Must include BOTH Sale (70000) and RawSale (5500)
                    assert data["yesterday_sales"] >= 75500.0
                    # Must detect tonne depletion (100 kg stock / ~33.3 kg/day = ~3 days)
                    assert any(f"FPDash_{suffix}" in a for a in data["alerts"])

                    r_date = await dw.api_kpi_date(_make_req("/api/kpi-date", f"date={yesterday.isoformat()}"), db=session)
                    assert r_date.status_code == 200
                    r_at = await dw.api_kpi_at_date(_make_req("/api/kpi-at-date", f"date={yesterday.isoformat()}&metric=sales"), db=session)
                    assert r_at.status_code == 200
                    r_bad_at = await dw.api_kpi_at_date(_make_req("/api/kpi-at-date", "metric=unknown"), db=session)
                    assert r_bad_at.status_code == 400
                    r_period = await dw.api_kpi_period(_make_req("/api/kpi-period", "period=week"), db=session)
                    assert r_period.status_code == 200
                    r_bad_p = await dw.api_kpi_period(_make_req("/api/kpi-period", "period=decade"), db=session)
                    assert r_bad_p.status_code == 400
                    r_bad_h = await dw.api_kpi_history(_make_req("/api/kpi-history", "metric=nope"))
                    assert r_bad_h.status_code == 400

                with patch.object(dw, "get_current_user", return_value=None):
                    assert (await dw.api_sabrina_smart_summary(_make_req("/api/sabrina/smart-summary"), db=session)).status_code == 401
                    assert (await dw.api_kpi_date(_make_req("/api/kpi-date"), db=session)).status_code == 401
                    assert (await dw.api_kpi_at_date(_make_req("/api/kpi-at-date"), db=session)).status_code == 401
                    assert (await dw.api_kpi_period(_make_req("/api/kpi-period"), db=session)).status_code == 401
                    assert (await dw.api_kpi_history(_make_req("/api/kpi-history"))).status_code == 401

                await session.execute(text("SELECT 1"))
                await session.rollback()
        finally:
            await eng.dispose()

    asyncio.run(_run())
