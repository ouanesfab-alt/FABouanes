from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.async_db import get_async_engine, get_async_sessionmaker
from app.core.exceptions import ConflictError
from app.core.models import FinishedProduct, Purchase, PurchaseDocument, RawMaterial, StockMovement, Supplier, SupplierPayment
from app.modules.catalog import stock_service
from app.modules.purchases.schemas import PurchaseFormSchema
from app.modules.purchases.service import PurchaseService


pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.mark.parametrize("kind", ["raw", "finished"])
@pytest.mark.parametrize("catalog", [False, True])
@pytest.mark.parametrize("stock,cost", [(1, "1.2345"), (10, "0"), (0, "4.25")])
async def test_cancel_restores_cost_before_rounding(kind, catalog, stock, cost):
    async with get_async_sessionmaker()() as session:
        model = FinishedProduct if kind == "finished" else RawMaterial
        item = model(name=uuid4().hex, stock_qty=stock, avg_cost=Decimal(cost))
        session.add(item)
        await session.flush()
        service = PurchaseService(session)
        with patch.object(stock_service, "emit"):
            if catalog:
                purchase = await stock_service.create_purchase_record(
                    None, kind, 1000, 10, date.today().isoformat(), "", item_id=item.id, db=session
                )
            else:
                purchase = await service.create_purchase_record(None, kind, item.id, 1000, "kg", 10, date.today(), "")
            await session.flush()
            await session.refresh(item)
            assert item.stock_qty == stock + 1000
            assert item.avg_cost == round((stock * Decimal(cost) + 10000) / (stock + 1000), 4)
            session.expire_all()
            if catalog:
                assert await stock_service.reverse_purchase(purchase, db=session)
            else:
                assert await service.reverse_purchase(purchase)
        await session.refresh(item)
        assert item.stock_qty == stock
        assert item.avg_cost == Decimal(cost)
        assert await session.get(Purchase, purchase) is None


@pytest.mark.parametrize("catalog", [False, True])
async def test_other_purchase_uses_recorded_unit_for_both_movements(catalog):
    async with get_async_sessionmaker()() as session:
        item = await session.scalar(select(RawMaterial).where(RawMaterial.name == "AUTRE").with_for_update())
        item.stock_qty = 3
        item.avg_cost = 4
        await session.flush()
        service = PurchaseService(session)
        with patch.object(stock_service, "emit"):
            if catalog:
                identifier = await stock_service.create_purchase_record(
                    None, "raw", 2, 9, date.today().isoformat(), "", unit="sac (50kg)",
                    custom_item_name="Carton", item_id=item.id, db=session
                )
            else:
                identifier = await service.create_purchase_record(
                    None, "raw", item.id, 2, "sac (50kg)", 9, date.today(), "", custom_item_name="Carton"
                )
            await session.flush()
            assert (await session.get(Purchase, identifier)).unit == "unite"
            assert item.stock_qty == 5
            if catalog:
                assert await stock_service.reverse_purchase(identifier, db=session)
            else:
                assert await service.reverse_purchase(identifier)
        await session.flush()
        assert item.stock_qty == 3 and item.avg_cost == 4
        rows = await session.execute(select(StockMovement.direction, StockMovement.quantity, StockMovement.unit)
                                     .where(StockMovement.reference_type == "purchase", StockMovement.reference_id == identifier)
                                     .order_by(StockMovement.id))
        assert rows.all() == [("in", 2, "unite"), ("out", 2, "unite")]


@pytest.mark.parametrize("operation", ["change_supplier", "reverse_service", "reverse_catalog"])
async def test_payment_on_document_protects_supplier_and_stock(operation):
    async with get_async_engine().connect() as connection:
        await connection.begin()
        async with get_async_sessionmaker()(bind=connection, join_transaction_mode="create_savepoint") as session:
            owner = Supplier(name=uuid4().hex)
            other = Supplier(name=uuid4().hex)
            item = RawMaterial(name=uuid4().hex, stock_qty=2, avg_cost=10)
            session.add_all([owner, other, item])
            await session.flush()
            service = PurchaseService(session)
            document_id = await service._insert_purchase_document(owner.id, date.today(), "Original")
            purchase_id = await service.create_purchase_record(
                owner.id, "raw", item.id, 2, "kg", 20, date.today(), "", document_id=document_id
            )
            payment = SupplierPayment(supplier_id=owner.id, purchase_document_id=document_id, amount=40, payment_date=date.today())
            session.add(payment)
            await session.flush()
            with pytest.raises(ConflictError, match="paiement"):
                if operation == "change_supplier":
                    replacement = PurchaseFormSchema(supplier_id=other.id, lines=[
                        {"raw_material_id": f"raw:{item.id}", "quantity": 3, "unit_price": 25}
                    ])
                    await service.edit_purchase_document_from_form(document_id, replacement)
                elif operation == "reverse_service":
                    await service.reverse_purchase(purchase_id)
                else:
                    await stock_service.reverse_purchase(purchase_id, db=session)
            await session.refresh(item)
            await session.refresh(payment)
            document = await session.get(PurchaseDocument, document_id)
            assert document.supplier_id == payment.supplier_id == owner.id
            assert document.total == payment.amount == 40
            assert (item.stock_qty, item.avg_cost) == (4, 15)
            movements = await session.scalars(select(StockMovement.direction).where(
                StockMovement.item_kind == "raw", StockMovement.item_id == item.id
            ))
            assert movements.all() == ["in"]


async def test_replacing_two_lines_uses_original_cost():
    async with get_async_engine().connect() as connection:
        await connection.begin()
        async with get_async_sessionmaker()(bind=connection, join_transaction_mode="create_savepoint") as session:
            await check_document_replacement(session)


async def check_document_replacement(session):
    with patch("app.modules.purchases.service.emit"):
        item = FinishedProduct(name=uuid4().hex, stock_qty=1, avg_cost=Decimal("1.2345"))
        session.add(item)
        await session.flush()
        service = PurchaseService(session)
        line = {"raw_material_id": f"finished:{item.id}", "quantity": 1000, "unit_price": 10}
        original = PurchaseFormSchema(lines=[line, {**line, "unit_price": 20}])
        replacement = PurchaseFormSchema(lines=[{**line, "quantity": 1, "unit_price": "2.3455"}])
        result = await service.create_purchase_from_form(original)
        await session.commit()
        await service.edit_purchase_document_from_form(result["document_id"], replacement)
        await session.refresh(item)
        assert (await session.get(PurchaseDocument, result["document_id"])).total == Decimal("2.35")
        assert item.stock_qty == 2
        assert item.avg_cost == Decimal("1.7900")
        moves = await session.execute(select(StockMovement.stock_before, StockMovement.stock_after)
                                      .where(StockMovement.item_id == item.id, StockMovement.item_kind == "finished")
                                      .order_by(StockMovement.id))
        assert moves.all() == [(1, 1001), (1001, 2001), (2001, 1001), (1001, 1), (1, 2)]
