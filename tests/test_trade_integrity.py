import asyncio
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.async_db import get_async_sessionmaker
from app.core.exceptions import ValidationError
from app.core.models import FinishedProduct, Sale, StockMovement
from app.modules.accounting.service import reconcile_stock_balance
from app.modules.accounting.scf_service import SCFService
from app.modules.catalog import stock_service
from app.utils.pagination import api_pagination


@pytest.mark.parametrize("quantity,price", [
    ("NaN", 1), (1, "Infinity"), (0, 1), (-1, 1), ("1.2345678", 1), (1, "0.0000001"), (1, -1), ("abc", 1),
])
def test_unrepresentable_trade_lines_rejected(quantity, price):
    with pytest.raises(ValidationError):
        stock_service.trade_values(quantity, price)


@pytest.mark.parametrize("account,amount", [("411", 100), ("530", "NaN"), ("530", 0)])
def test_scf_requires_two_distinct_active_accounts(account, amount):
    with pytest.raises(ValidationError):
        SCFService.validate_journal_entry([
            {"compte": "411", "debit": amount},
            {"compte": account, "credit": amount},
        ])


def test_api_pagination_recovers_without_overflow():
    assert api_pagination({"page": "abc", "page_size": ""}) == (1, 50)
    assert api_pagination({"page": "-2", "page_size": "500"}) == (1, 100)
    assert api_pagination({"page": "9" * 60})[0] * 100 < 2**63


@pytest.mark.asyncio
@pytest.mark.integration
async def test_two_sales_compete_for_last_unit():
    maker = get_async_sessionmaker()
    async with maker.begin() as session:
        product = FinishedProduct(name=str(uuid4()), stock_qty=1, avg_cost=Decimal("3.25"))
        session.add(product)
        await session.flush()
        identifier = product.id

    async def sell():
        async with maker.begin() as session:
            return await stock_service.create_sale_record(
                None, "finished", identifier, 1, "kg", 5, "cash", "", "", db=session
            )

    try:
        with patch.object(stock_service, "emit"):
            results = await asyncio.wait_for(asyncio.gather(sell(), sell(), return_exceptions=True), timeout=10)
        assert sum(isinstance(result, ValidationError) for result in results) == 1
        assert sum(isinstance(result, tuple) for result in results) == 1
        async with maker() as observer:
            assert (await observer.get(FinishedProduct, identifier)).stock_qty == 0
    finally:
        async with maker.begin() as session:
            await session.execute(delete(Sale).where(Sale.finished_product_id == identifier))
            await session.execute(delete(StockMovement).where(
                StockMovement.item_kind == "finished", StockMovement.item_id == identifier
            ))
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == identifier))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sale_round_trip_preserves_original_units_and_stock():
    async with get_async_sessionmaker()() as session:
        product = FinishedProduct(name=str(uuid4()), stock_qty=10, avg_cost=5)
        session.add(product)
        await session.flush()
        with patch.object(stock_service, "emit"):
            kind, identifier = await stock_service.create_sale_record(
                None, "finished", product.id, Decimal("1.333333"), "kg", Decimal("10.5555"),
                "cash", "", "", db=session
            )
            sale = await session.get(Sale, identifier)
            await session.refresh(sale)
            assert sale.quantity == Decimal("1.333333")
            assert sale.unit_price == Decimal("10.5555")
            assert sale.total == Decimal("14.07")
            await session.refresh(product)
            assert product.stock_qty == Decimal("8.6667")
            assert await stock_service.reverse_sale(kind, identifier, db=session)
            await session.refresh(product)
            assert product.stock_qty == 10


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stock_audit_filters_valid_rows_and_reports_missing_cost():
    async with get_async_sessionmaker()() as session:
        product = FinishedProduct(name=str(uuid4()), stock_qty=2, avg_cost=5)
        session.add(product)
        await session.flush()
        report = await reconcile_stock_balance(session)
        assert not any(row["name"] == product.name for row in report["discrepancies"])
        product.avg_cost = None
        await session.flush()
        report = await reconcile_stock_balance(session)
        assert any(row["name"] == product.name and "PMP" in row["anomaly"] for row in report["discrepancies"])
