from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update

from app.core.async_db import get_async_sessionmaker
from app.core.models import FinishedProduct, ProductionBatch, RawMaterial, StockMovement
from app.modules.accounting.service import reconcile_stock_balance
from app.modules.catalog.stock_service import (
    apply_finished_production,
    apply_raw_material_consumption,
    reverse_production,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def material_id():
    factory = get_async_sessionmaker()
    async with factory() as setup:
        material = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=4)
        setup.add(material)
        await setup.commit()
        identifier = material.id
    try:
        yield identifier
    finally:
        async with factory() as cleanup:
            await cleanup.execute(delete(StockMovement).where(
                StockMovement.item_kind == "raw", StockMovement.item_id == identifier
            ))
            await cleanup.execute(delete(RawMaterial).where(RawMaterial.id == identifier))
            await cleanup.commit()


async def movements(session, kind, identifier):
    return (await session.execute(
        select(StockMovement.direction, StockMovement.quantity, StockMovement.stock_before, StockMovement.stock_after)
        .where(StockMovement.item_kind == kind, StockMovement.item_id == identifier)
        .order_by(StockMovement.id)
    )).all()


@pytest.mark.parametrize("requested", [3, 7])
async def test_consumption_rechecks_stock_after_another_transaction(material_id, requested):
    factory = get_async_sessionmaker()
    async with factory() as first, factory() as second:
        stale = await first.get(RawMaterial, material_id)
        assert stale.stock_qty == 10
        await apply_raw_material_consumption(material_id, 4, "production", 1, db=second)
        await second.commit()
        if requested == 7:
            with pytest.raises(ValueError, match="insuffisant"):
                await apply_raw_material_consumption(stale, requested, "production", 2, db=first)
            await first.rollback()
        else:
            await apply_raw_material_consumption(stale, requested, "production", 2, db=first)
            await first.commit()
    async with factory() as check:
        assert (await check.get(RawMaterial, material_id)).stock_qty == (3 if requested == 3 else 6)
        expected = [("out", 4, 10, 6)]
        if requested == 3:
            expected.append(("out", 3, 6, 3))
        assert await movements(check, "raw", material_id) == expected


async def test_reconciliation_compares_current_stock_not_cached_object(material_id):
    factory = get_async_sessionmaker()
    async with factory() as audit, factory() as writer:
        stale = await audit.get(RawMaterial, material_id)
        await writer.execute(update(RawMaterial).where(RawMaterial.id == material_id).values(avg_cost=0))
        await writer.commit()
        assert stale.avg_cost == 4
        report = await reconcile_stock_balance(audit)
        assert not report.get("error")
        matching = [item for item in report["discrepancies"]
                    if item["item_kind"] == "raw" and item["item_id"] == material_id]
        assert len(matching) == 1
        assert matching[0]["avg_cost"] == 0 and "PMP" in matching[0]["anomaly"]


@pytest.mark.parametrize("qty", [0, -1, Decimal("0.00001")])
async def test_invalid_movements_are_refused_before_mutation(qty):
    async with get_async_sessionmaker()() as session:
        raw = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=5)
        product = FinishedProduct(name=uuid4().hex, stock_qty=10, avg_cost=5)
        session.add_all([raw, product])
        await session.flush()
        with pytest.raises(ValueError):
            await apply_raw_material_consumption(raw, qty, "production", 1, db=session)
        with pytest.raises(ValueError):
            await apply_finished_production(product, qty, 10, 1, db=session)
        assert raw.stock_qty == product.stock_qty == 10
        assert not await movements(session, "raw", raw.id)
        assert not await movements(session, "finished", product.id)


async def test_replayed_batch_cannot_double_output_or_replace_cost_snapshot():
    async with get_async_sessionmaker()() as session:
        product = FinishedProduct(name=uuid4().hex, stock_qty=10, avg_cost=5)
        session.add(product)
        await session.flush()
        batch = ProductionBatch(finished_product_id=product.id, production_date=date.today(),
                                output_quantity=2, production_cost=22)
        session.add(batch)
        await session.flush()
        await apply_finished_production(product, 2, 22, batch.id, db=session, batch=batch)
        assert (product.stock_qty, product.avg_cost) == (12, 6)
        with pytest.raises(ValueError):
            await apply_finished_production(product, 2, 22, batch.id, db=session, batch=batch)
        assert (batch.stock_qty_before, batch.avg_cost_before) == (10, 5)
        assert await reverse_production(batch.id, db=session)
        assert not await reverse_production(batch.id, db=session)
        assert (product.stock_qty, product.avg_cost) == (10, 5)
        assert await movements(session, "finished", product.id) == [("in", 2, 10, 12), ("out", 2, 12, 10)]
