from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.async_db import get_async_sessionmaker
from app.core.exceptions import ValidationError
from app.core.models import FinishedProduct, Purchase, RawMaterial, RawSale, Sale, StockMovement
from app.core.uow import unit_of_work
from app.modules.purchases.service import PurchaseService
from app.modules.sales.commands import SalesCommands


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["finished", "raw"])
@pytest.mark.parametrize("operation", ["sale", "reverse_sale", "purchase", "reverse_purchase"])
async def test_trade_after_another_session_sells_stock(kind, operation):
    product, sale_model, item_column = (
        (FinishedProduct, Sale, "finished_product_id") if kind == "finished"
        else (RawMaterial, RawSale, "raw_material_id")
    )
    async with unit_of_work() as setup:
        item = product(name=str(uuid4()), stock_qty=3 if operation == "reverse_purchase" else 10, avg_cost=3)
        setup.add(item)
        await setup.flush()
        item_id = item.id
        if operation == "reverse_purchase":
            purchase_id = await PurchaseService(setup).create_purchase_record(
                None, kind, item_id, 7, "kg", 3, date.today(), ""
            )

    movements = (StockMovement.item_id == item_id, StockMovement.item_kind == kind)
    try:
        async with unit_of_work() as reader:
            cached = await reader.get(product, item_id)
            assert cached.stock_qty == 10
            async with unit_of_work() as writer:
                _, sale_id = await SalesCommands(writer).create_sale_record(
                    None, kind, item_id, 7, "kg", 6, "cash", date.today(), ""
                )
            if operation == "sale":
                with pytest.raises(ValidationError, match="insuffisant"):
                    await SalesCommands(reader).create_sale_record(
                        None, kind, item_id, 4, "kg", 6, "cash", date.today(), ""
                    )
            elif operation == "reverse_sale":
                assert await SalesCommands(reader).reverse_sale(kind, sale_id)
                assert not await SalesCommands(reader).reverse_sale(kind, sale_id)
            elif operation == "purchase":
                await PurchaseService(reader).create_purchase_record(None, kind, item_id, 2, "kg", 3, date.today(), "")
            else:
                assert not await PurchaseService(reader).reverse_purchase(purchase_id)

        history = [(10, 3)]
        if operation == "reverse_purchase":
            history.insert(0, (3, 10))
        elif operation == "reverse_sale":
            history.append((3, 10))
        elif operation == "purchase":
            history.append((3, 5))
        async with unit_of_work() as observer:
            assert (await observer.get(product, item_id)).stock_qty == history[-1][1]
            rows = await observer.execute(select(StockMovement.stock_before, StockMovement.stock_after)
                                          .where(*movements).order_by(StockMovement.id))
            assert rows.all() == history
            assert (await observer.get(sale_model, sale_id) is None) == (operation == "reverse_sale")
    finally:
        async with unit_of_work() as cleanup:
            await cleanup.execute(delete(StockMovement).where(*movements))
            for model in (sale_model, Purchase):
                await cleanup.execute(delete(model).where(getattr(model, item_column) == item_id))
            await cleanup.execute(delete(product).where(product.id == item_id))


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("operation", ["sale", "purchase"])
async def test_movement_failure_rolls_back_trade(operation):
    name = str(uuid4())
    async with get_async_sessionmaker()() as observer:
        with pytest.raises(RuntimeError, match="movement unavailable"):
            async with unit_of_work() as session:
                item = FinishedProduct(name=name, stock_qty=10, avg_cost=Decimal("3.50"))
                session.add(item)
                await session.flush()
                item_id = item.id
                original_add = session.add

                def add_or_fail(entity):
                    if isinstance(entity, StockMovement):
                        assert entity.item_id == item_id
                        assert entity.quantity == 2
                        raise RuntimeError("movement unavailable")
                    original_add(entity)

                with patch.object(session, "add", side_effect=add_or_fail):
                    if operation == "sale":
                        await SalesCommands(session).create_sale_record(
                            None, "finished", item_id, 2, "kg", 6, "cash", date.today(), ""
                        )
                    else:
                        await PurchaseService(session).create_purchase_record(
                            None, "finished", item_id, 2, "kg", 4, date.today(), ""
                        )
        assert await observer.get(FinishedProduct, item_id) is None
        for model in (Sale, Purchase):
            assert await observer.scalar(select(model.id).where(model.finished_product_id == item_id)) is None
        assert await observer.scalar(select(StockMovement.id).where(
            StockMovement.item_id == item_id, StockMovement.item_kind == "finished"
        )) is None
