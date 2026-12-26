"""
Tests unitaires complets pour le module Achats (app/modules/purchases).
Conforme à la Règle 4 de GEMINI.md.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.async_db import get_async_engine, get_async_sessionmaker
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.models import FinishedProduct, Purchase, PurchaseDocument, RawMaterial, StockMovement, Supplier, SupplierPayment
from app.core.uow import unit_of_work
from app.modules.assistant.tool_actions_operations import handle_operations
from app.modules.catalog import stock_service
from app.modules.purchases.schemas import (
    PurchaseFormSchema,
    PurchaseLineSchema,
    SupplierValidationSchema,
)
from app.modules.purchases.service import PurchaseService, create_supplier_payment


# ── Schemas Tests ─────────────────────────────────────────────────────────────


def test_supplier_validation_schema_valid():
    schema = SupplierValidationSchema(name="Fournisseur Test", phone="0555123456", address="Alger", notes="Fournisseur blé")
    assert schema.name == "Fournisseur Test"
    assert schema.phone == "0555123456"


def test_supplier_validation_schema_empty_name():
    with pytest.raises(ValueError, match="Le nom du fournisseur ne peut pas être vide"):
        SupplierValidationSchema(name="   ")


def test_purchase_line_schema_decimal_coercion():
    line = PurchaseLineSchema(
        raw_material_id="raw:3",
        quantity="15.5",
        unit="kg",
        unit_price=120.75,
        custom_item_name="",
    )
    assert isinstance(line.quantity, Decimal)
    assert line.quantity == Decimal("15.5")
    assert isinstance(line.unit_price, Decimal)
    assert line.unit_price == Decimal("120.75")


def test_purchase_line_schema_invalid_id():
    with pytest.raises(ValueError, match="L'article sélectionné est invalide"):
        PurchaseLineSchema(raw_material_id="invalid_format", quantity=10, unit="kg", unit_price=100)


def test_purchase_form_schema_future_date_rejected():
    tomorrow = date.today() + timedelta(days=1)
    with pytest.raises(ValueError, match="futur"):
        PurchaseFormSchema(
            supplier_id=1,
            purchase_date=tomorrow,
            lines=[PurchaseLineSchema(raw_material_id="raw:1", quantity=1, unit_price=10)],
        )


@pytest.mark.parametrize("supplier_id", ["inconnu", "0", "-1", "9223372036854775808", True, 1.5])
def test_invalid_supplier_is_not_treated_as_anonymous_purchase(supplier_id):
    with pytest.raises(ValueError, match="supplier_id"):
        PurchaseFormSchema.model_validate({"supplier_id": supplier_id})


@pytest.mark.parametrize("supplier_id", ["", None])
def test_optional_supplier_can_be_cleared(supplier_id):
    assert PurchaseFormSchema.model_validate({"supplier_id": supplier_id}).supplier_id is None


def test_purchase_form_schema_multipart_parsing():
    form_data = {
        "supplier_id": "5",
        "purchase_date": date.today().isoformat(),
        "notes": "Commande matières",
        "raw_material_id[]": ["raw:1", "raw:2"],
        "quantity[]": ["10", "20.5"],
        "unit[]": ["kg", "sac (50kg)"],
        "unit_price[]": ["100", "4500"],
        "custom_item_name[]": ["", ""],
    }
    schema = PurchaseFormSchema.model_validate(form_data)
    assert schema.supplier_id == 5
    assert len(schema.lines) == 2
    assert schema.lines[0].quantity == Decimal("10")
    assert schema.lines[1].quantity == Decimal("20.5")
    assert schema.lines[1].unit_price == Decimal("4500")


# ── Service Tests ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_purchase_record_raw_material():
    session = mock.AsyncMock()
    session.add = MagicMock()
    service = PurchaseService(session)

    # Mock RawMaterial
    material = RawMaterial(id=1, name="Semoule", stock_qty=Decimal("50.00"), avg_cost=Decimal("40.00"), sale_price=Decimal("60.00"))
    mock_res = MagicMock()
    mock_res.scalar_one_or_none.return_value = material
    session.execute.return_value = mock_res

    with mock.patch.object(service, "record_stock_movement", return_value=None), \
         mock.patch.object(service, "recalc_purchase_document_totals", return_value=None):

        purchase_id = await service.create_purchase_record(
            supplier_id=1,
            item_kind="raw",
            item_id=1,
            qty=Decimal("10.00"),
            unit="kg",
            unit_price=Decimal("50.00"),
            purchase_date=date.today(),
            notes="Achat test",
        )

        assert session.add.called
        # Check that stock was updated
        assert material.stock_qty == Decimal("60.00")
        assert material.avg_cost > Decimal("40.00")


@pytest.mark.asyncio
async def test_create_purchase_record_validation():
    session = mock.AsyncMock()
    service = PurchaseService(session)

    with pytest.raises(ValidationError, match="quantité"):
        await service.create_purchase_record(
            supplier_id=1,
            item_kind="raw",
            item_id=1,
            qty=Decimal("0"),
            unit="kg",
            unit_price=Decimal("50"),
            purchase_date=date.today(),
            notes="",
        )

    with pytest.raises(ValidationError, match="prix unitaire"):
        await service.create_purchase_record(
            supplier_id=1,
            item_kind="raw",
            item_id=1,
            qty=Decimal("10"),
            unit="kg",
            unit_price=Decimal("-5"),
            purchase_date=date.today(),
            notes="",
        )


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["raw", "finished"])
async def test_reverse_purchase_checks_remaining_stock_and_prevents_replay(kind):
    async with get_async_sessionmaker()() as session:
        model = FinishedProduct if kind == "finished" else RawMaterial
        item = model(name=uuid4().hex, stock_qty=2, avg_cost=10)
        session.add(item)
        await session.flush()
        service = PurchaseService(session)
        purchase_id = await service.create_purchase_record(None, kind, item.id, 5, "kg", 20, date.today(), "")
        item.stock_qty = 4
        await session.flush()
        assert not await service.reverse_purchase(purchase_id)
        assert await session.get(Purchase, purchase_id) is not None
        item.stock_qty = 7
        await session.flush()
        assert await service.reverse_purchase(purchase_id)
        assert not await service.reverse_purchase(purchase_id)
        await session.refresh(item)
        assert (item.stock_qty, item.avg_cost) == (2, 10)
        directions = await session.scalars(select(StockMovement.direction).where(
            StockMovement.item_kind == kind, StockMovement.item_id == item.id
        ).order_by(StockMovement.id))
        assert directions.all() == ["in", "out"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_two_sessions_reversing_one_purchase_restore_stock_once():
    maker = get_async_sessionmaker()
    async with maker.begin() as writer:
        material = RawMaterial(name=uuid4().hex, stock_qty=3, avg_cost=Decimal("10.1234"))
        writer.add(material)
        await writer.flush()
        material_id = material.id
        purchase_id = await PurchaseService(writer).create_purchase_record(
            None, "raw", material_id, 7, "kg", 20, date.today(), ""
        )

    ready = asyncio.Barrier(2)
    movement_filter = (StockMovement.item_kind == "raw", StockMovement.item_id == material_id)

    async def cancel():
        async with maker.begin() as session:
            cached = await session.get(Purchase, purchase_id)
            assert cached.quantity == 7
            await ready.wait()
            return await PurchaseService(session).reverse_purchase(purchase_id)

    try:
        results = await asyncio.wait_for(asyncio.gather(cancel(), cancel(), return_exceptions=True), timeout=15)
        assert results.count(True) == results.count(False) == 1, results
        async with maker() as reader:
            item = await reader.get(RawMaterial, material_id)
            assert (item.stock_qty, item.avg_cost) == (3, Decimal("10.1234"))
            assert await reader.get(Purchase, purchase_id) is None
            movements = await reader.execute(select(
                StockMovement.direction, StockMovement.stock_before, StockMovement.stock_after
            ).where(*movement_filter).order_by(StockMovement.id))
            assert movements.all() == [("in", 3, 10), ("out", 10, 3)]
    finally:
        async with maker.begin() as cleanup:
            await cleanup.execute(delete(StockMovement).where(*movement_filter))
            await cleanup.execute(delete(Purchase).where(Purchase.id == purchase_id))
            await cleanup.execute(delete(RawMaterial).where(RawMaterial.id == material_id))


@pytest.mark.integration
@pytest.mark.parametrize("prefix", ["/operations/purchases", "/purchases"])
def test_invalid_purchase_edit_preserves_both_lines(erp_client, prefix):
    async def setup():
        async with unit_of_work() as session:
            material = RawMaterial(name=uuid4().hex, stock_qty=3, avg_cost=10)
            document = PurchaseDocument(doc_number=uuid4().hex, total=30, purchase_date=date.today(), notes="Initial")
            session.add_all([material, document])
            await session.flush()
            session.add(Purchase(document_id=document.id, raw_material_id=material.id, quantity=3,
                                 unit_price=10, total=30, purchase_date=date.today()))
            return document.id, material.id

    document_id, material_id = erp_client.portal.call(setup)

    async def check_and_cleanup():
        async with unit_of_work() as session:
            document = await session.get(PurchaseDocument, document_id)
            item = await session.get(RawMaterial, material_id)
            state = document.total, document.notes, item.stock_qty, item.avg_cost
            await session.execute(delete(Purchase).where(Purchase.document_id == document_id))
            await session.delete(document)
            await session.delete(item)
            return state

    try:
        path = f"/document/{document_id}/edit"
        page = erp_client.get("/operations/purchases" + path)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert csrf
        response = erp_client.post(prefix + path, data={
            "csrf_token": csrf.group(1), "purchase_date": date.today().isoformat(), "notes": "Deux lignes à corriger",
            "raw_material_id[]": [f"raw:{material_id}", f"raw:{material_id}"],
            "quantity[]": ["-1", "2,50"], "unit[]": ["kg", "kg"],
            "unit_price[]": ["12,30", "5,004"], "custom_item_name[]": ["", ""],
        })
        assert response.status_code == 422
        assert "Deux lignes à corriger" in response.text
        values = re.search(r"const initialLines = (.*?);\s*\n", response.text)
        assert values
        lines = json.loads(values.group(1))
        assert [(line["raw_material_id"], line["quantity"], line["unit_price"]) for line in lines] == [
            (str(material_id), "-1", "12,30"), (str(material_id), "2,50", "5,004")
        ]
    finally:
        state = erp_client.portal.call(check_and_cleanup)
    assert state == (30, "Initial", 3, 10)


@pytest.mark.asyncio
async def test_create_supplier_payment_negative_amount():
    with pytest.raises(ValidationError, match="supérieur à 0"):
        await create_supplier_payment(supplier_id=1, amount=0)


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("scenario", ["valid", "other_supplier", "precision", "unknown_type"])
async def test_supplier_payment_and_purchase_reversal(scenario):
    async with get_async_engine().connect() as connection:
        await connection.begin()
        maker = get_async_sessionmaker()

        def session_factory():
            return maker(bind=connection, join_transaction_mode="create_savepoint")

        async with session_factory() as session:
            owner = Supplier(name=uuid4().hex)
            other = Supplier(name=uuid4().hex)
            material = RawMaterial(name=uuid4().hex, stock_qty=2, avg_cost=10)
            session.add_all([owner, other, material])
            await session.flush()
            purchase_id = await PurchaseService(session).create_purchase_record(
                owner.id, "raw", material.id, 2, "kg", 20, date.today(), ""
            )
            owner_id, other_id, material_id = owner.id, other.id, material.id
            await session.commit()

        result = await handle_operations("add_supplier_payment", {
            "supplier_id": other_id if scenario == "other_supplier" else owner_id,
            "purchase_id": purchase_id,
            "amount": "0.001" if scenario == "precision" else "15.01",
            "payment_type": "unknown" if scenario == "unknown_type" else "versement",
            "notes": "Acompte orge",
        }, session_factory)

        async with session_factory() as observer:
            payments = (await observer.scalars(select(SupplierPayment).where(
                SupplierPayment.supplier_id.in_([owner_id, other_id])
            ))).all()
            if scenario != "valid":
                assert "error" in result, result
                assert payments == []
                return

            payment, = payments
            assert result["success"] and result["payment_id"] == payment.id
            assert (payment.supplier_id, payment.purchase_id, payment.amount) == (owner_id, purchase_id, Decimal("15.01"))
            assert payment.notes == "Acompte orge"
            item = await observer.get(RawMaterial, material_id)
            assert (item.stock_qty, item.avg_cost) == (4, 15)
            purchases = PurchaseService(observer)
            with pytest.raises(ConflictError, match="paiement"):
                await purchases.reverse_purchase(purchase_id)
            with pytest.raises(ConflictError, match="paiement"):
                await stock_service.reverse_purchase(purchase_id, db=observer)
            await observer.refresh(item)
            await observer.refresh(payment)
            assert (item.stock_qty, item.avg_cost) == (4, 15)
            assert payment.purchase_id == purchase_id and payment.amount == Decimal("15.01")
            directions = await observer.scalars(select(StockMovement.direction).where(
                StockMovement.item_kind == "raw", StockMovement.item_id == material_id
            ).order_by(StockMovement.id))
            assert directions.all() == ["in"]


@pytest.mark.asyncio
async def test_create_supplier_payment_supplier_not_found():
    mock_session = mock.AsyncMock()

    mock_supplier_check = MagicMock()
    mock_supplier_check.fetchone.return_value = None

    mock_session.execute.return_value = mock_supplier_check

    with pytest.raises(NotFoundError):
        await create_supplier_payment(
            supplier_id=999,
            amount=Decimal("500.00"),
            db=mock_session,
        )
