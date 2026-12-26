from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.async_db import get_async_sessionmaker
from app.core.models import FinishedProduct, ProductionBatch, RawMaterial, Sale, StockMovement
from app.modules.catalog import stock_service
from app.modules.production import service


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.slow
async def test_stock_month_with_returns_and_batch_reversals():
    async with get_async_sessionmaker()() as session:
        raw = RawMaterial(name=str(uuid4()))
        product = FinishedProduct(name=str(uuid4()))
        session.add_all([raw, product])
        await session.flush()
        with (
            patch.object(stock_service, "emit"),
            patch.object(service, "log_activity"),
            patch.object(service, "audit_event"),
            patch.object(service, "mark_backup_needed"),
        ):
            for day in range(1, 31):
                business_date = (date.today() - timedelta(days=30 - day)).isoformat()
                for delivery in range(4):
                    await stock_service.create_purchase_record(
                        None, "raw", 20, 10, business_date, f"Livraison {delivery}", item_id=raw.id, db=session
                    )
                for batch in range(7):
                    result = await service.create_production_from_form({
                        "finished_product_id": product.id,
                        "output_quantity": "9.50",
                        "production_date": business_date,
                        "items": [{"raw_material_id": raw.id, "quantity": "10"}],
                    }, db=session)
                    if batch == 6:
                        assert await service.delete_production_by_id(result["batch_id"], db=session)
                for sale in range(22):
                    kind, identifier = await stock_service.create_sale_record(
                        None, "finished", product.id, 2, "kg", 20, "cash", business_date, "", db=session
                    )
                    if sale == 21:
                        assert await stock_service.reverse_sale(kind, identifier, db=session)
                await session.flush()
                await session.refresh(raw)
                await session.refresh(product)
                assert raw.stock_qty == 20 * day
                assert product.stock_qty == 15 * day
                assert raw.avg_cost == 10
                revenue = await session.scalar(select(func.sum(Sale.total)).where(Sale.finished_product_id == product.id))
                assert revenue == Decimal("840") * day
        batches = await session.scalar(select(func.count()).select_from(ProductionBatch).where(
            ProductionBatch.finished_product_id == product.id
        ))
        assert batches == 180
        for kind, item, expected in (("finished", product, 31), ("raw", raw, 12)):
            count = await session.scalar(select(func.count()).select_from(StockMovement).where(
                StockMovement.item_kind == kind, StockMovement.item_id == item.id
            ))
            assert count == expected * 30
