import asyncio
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.async_db import get_async_sessionmaker
from app.core.exceptions import ValidationError
from app.core.models import (
    Client, FinishedProduct, Purchase, RawMaterial, RawSale, Sale, StockMovement, Supplier, SupplierPayment,
)
from app.core.uow import unit_of_work
from app.modules.catalog import stock_service
from app.modules.clients.directory_service import _build_contacts_context
from app.modules.purchases.service import PurchaseService
from app.modules.reports.dashboard_repo import _build_kpi_history, _build_kpis_for_date, _build_kpis_for_period
from app.modules.sales.commands import SalesCommands


pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.mark.parametrize("kind,model,sale_model", [("finished", FinishedProduct, Sale), ("raw", RawMaterial, RawSale)])
@pytest.mark.parametrize("catalog", [False, True])
async def test_return_after_restock_restores_sold_value(kind, model, sale_model, catalog):
    async with get_async_sessionmaker()() as session:
        item = model(name=uuid4().hex, stock_qty=10, avg_cost=Decimal("2.3456"))
        session.add(item)
        await session.flush()
        sales = SalesCommands(session)
        _, identifier = await sales.create_sale_record(None, kind, item.id, 5, "kg", 12, "cash", date.today(), "")
        await PurchaseService(session).create_purchase_record(None, kind, item.id, 5, "kg", 8, date.today(), "")
        await session.flush()
        await session.refresh(item)
        assert item.avg_cost == Decimal("5.1728")
        sale = await session.get(sale_model, identifier)
        snapshot = sale.cost_price_snapshot
        if catalog:
            assert await stock_service.reverse_sale(kind, identifier, db=session)
            assert not await stock_service.reverse_sale(kind, identifier, db=session)
        else:
            assert await sales.reverse_sale(kind, identifier)
            assert not await sales.reverse_sale(kind, identifier)
        await session.flush()
        await session.refresh(item)
        assert item.stock_qty == 15
        assert item.avg_cost == round((10 * Decimal("2.3456") + 5 * 8) / 15, 4)
        assert snapshot == Decimal("2.3456")
        movements = await session.scalars(select(StockMovement.stock_after).where(
            StockMovement.item_kind == kind, StockMovement.item_id == item.id
        ).order_by(StockMovement.id))
        assert movements.all() == [5, 10, 15]


async def test_opening_credit_uses_algiers_midnight_in_daily_and_history():
    async with get_async_sessionmaker()() as session:
        today = date.today()
        yesterday = today - timedelta(days=1)
        midnight_utc = datetime.combine(yesterday, time(23))
        prior = await _build_kpis_for_date(yesterday.isoformat(), session)
        _, before = await _build_kpi_history("receivables", session, days=2)
        session.add_all([
            Client(name=uuid4().hex, opening_credit=7, created_at=midnight_utc - timedelta(seconds=1)),
            Client(name=uuid4().hex, opening_credit=20, created_at=midnight_utc),
        ])
        await session.flush()
        daily = await _build_kpis_for_date(yesterday.isoformat(), session)
        _, history = await _build_kpi_history("receivables", session, days=2)
        assert daily["receivables"] - prior["receivables"] == 7
        assert history == [before[0] + 7, before[1] + 27]


async def test_trade_totals_reconcile_without_materialized_refresh():
    async with get_async_sessionmaker()() as session:
        today = date.today()
        yesterday = (today - timedelta(days=1)).isoformat()
        prior = await _build_kpis_for_date(yesterday, session)
        before = await _build_kpis_for_date(today.isoformat(), session)
        customer = Client(name=uuid4().hex, opening_credit=20)
        supplier = Supplier(name=uuid4().hex)
        item = RawMaterial(name=uuid4().hex)
        session.add_all([customer, supplier, item])
        await session.flush()
        await PurchaseService(session).create_purchase_record(supplier.id, "raw", item.id, 10, "kg", 4, today, "")
        session.add(SupplierPayment(supplier_id=supplier.id, payment_date=today, amount=15))
        sales = SalesCommands(session)
        await sales.create_sale_record(customer.id, "raw", item.id, 4, "kg", 10, "credit", today, "", 12)
        await sales.create_sale_record(customer.id, "raw", item.id, 2, "kg", 10, "cash", today, "")
        await session.flush()
        contacts = await _build_contacts_context("supplier", supplier.name, supplier.name, session)
        assert contacts["contacts"][0]["current_balance"] == 40 - 15
        daily = await _build_kpis_for_date(today.isoformat(), session)
        period = await _build_kpis_for_period("today", session)
        for key, delta in {"sales": 60, "cash": 32, "profit": 36, "receivables": 48}.items():
            assert daily[key] == before[key] + delta
            assert period[key] == daily[key], key
        _, balances = await _build_kpi_history("receivables", session, days=2)
        assert balances == [float(prior["receivables"]), float(daily["receivables"])]
        assert await _build_kpis_for_date(yesterday, session) == prior


@pytest.mark.parametrize("kind,model,sale_model", [("finished", FinishedProduct, Sale), ("raw", RawMaterial, RawSale)])
async def test_concurrent_catalog_sales_cannot_both_consume_last_units(kind, model, sale_model):
    async with unit_of_work() as setup:
        item = model(name=uuid4().hex, stock_qty=10, avg_cost=2)
        setup.add(item)
        await setup.flush()
        identifier = item.id
    gate = asyncio.Barrier(2)
    column = sale_model.finished_product_id if kind == "finished" else sale_model.raw_material_id
    movements = (StockMovement.item_id == identifier, StockMovement.item_kind == kind)

    async def sell():
        try:
            async with unit_of_work() as session:
                cached = await session.get(model, identifier)
                await gate.wait()
                await stock_service.create_sale_record(
                    None, kind, cached.id, 7, "kg", 6, "cash", date.today().isoformat(), "", db=session
                )
            return True
        except ValidationError as error:
            assert "insuffisant" in str(error)
            return False

    try:
        outcomes = await asyncio.wait_for(asyncio.gather(sell(), sell()), timeout=10)
        assert sorted(outcomes) == [False, True]
        async with get_async_sessionmaker()() as observer:
            assert (await observer.get(model, identifier)).stock_qty == 3
            assert (await observer.scalars(select(sale_model.quantity).where(column == identifier))).all() == [7]
            assert (await observer.scalars(select(StockMovement.stock_after).where(*movements))).all() == [3]
    finally:
        async with unit_of_work() as cleanup:
            await cleanup.execute(delete(sale_model).where(column == identifier))
            await cleanup.execute(delete(StockMovement).where(*movements))
            await cleanup.execute(delete(model).where(model.id == identifier))


async def test_cancelled_transaction_discards_flushed_purchase_and_movement():
    with pytest.raises(asyncio.CancelledError):
        async with unit_of_work() as session:
            item = RawMaterial(name=uuid4().hex)
            session.add(item)
            await session.flush()
            identifier = item.id
            purchase = await PurchaseService(session).create_purchase_record(
                None, "raw", identifier, 5, "kg", 8, date.today(), ""
            )
            await session.flush()
            assert item.stock_qty == 5
            raise asyncio.CancelledError
    async with get_async_sessionmaker()() as session:
        assert await session.get(RawMaterial, identifier) is None
        assert await session.get(Purchase, purchase) is None
        assert await session.scalar(select(StockMovement.id).where(
            StockMovement.item_kind == "raw", StockMovement.item_id == identifier
        )) is None
