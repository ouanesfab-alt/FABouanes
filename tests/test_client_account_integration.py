import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio

from app.core.async_db import get_async_sessionmaker
from app.core.exceptions import ConflictError
from app.core.models import Client, FinishedProduct, Payment, RawMaterial, RawSale, Sale, SaleDocument
from app.modules.payments.service import (
    apply_payment_to_entry,
    client_balance,
    create_payment_record,
    get_open_credit_entries,
    reverse_payment_allocations,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def mixed_credit():
    key = uuid4().hex
    async with get_async_sessionmaker()() as session:
        try:
            client = Client(name="Client-" + key)
            product = FinishedProduct(name="Produit-" + key)
            material = RawMaterial(name="Matière-" + key)
            session.add_all([client, product, material])
            await session.flush()
            base = dict(client_id=client.id, sale_type="credit", sale_date=date.today())
            document = SaleDocument(**base, doc_number=key, total=Decimal(6500), balance_due=Decimal(6500))
            session.add(document)
            await session.flush()
            base.update(document_id=document.id, quantity=Decimal(1), unit="kg")
            finished = Sale(**base, finished_product_id=product.id, unit_price=Decimal(5000),
                            total=Decimal(5000), balance_due=Decimal(5000))
            raw = RawSale(**base, raw_material_id=material.id, unit_price=Decimal(1500),
                          total=Decimal(1500), balance_due=Decimal(1500))
            session.add_all([finished, raw])
            await session.flush()
            yield session, document, finished, raw
        finally:
            await session.rollback()


async def test_client_balance(mixed_credit):
    session, document, *_ = mixed_credit
    assert await client_balance(document.client_id, db=session) == 6500
    await create_payment_record(document.client_id, 2000, date.today(), "Test", db=session)
    assert await client_balance(document.client_id, db=session) == 4500


async def test_get_open_credit_entries(mixed_credit):
    session, document, finished, raw = mixed_credit
    entries = await get_open_credit_entries(document.client_id, db=session)
    assert {(entry["item_kind"], entry["id"], entry["balance_due"]) for entry in entries} == {
        ("finished", finished.id, 5000), ("raw", raw.id, 1500),
    }
    await apply_payment_to_entry("finished", finished.id, 5000, db=session)
    remaining = await get_open_credit_entries(document.client_id, db=session)
    assert [entry["item_kind"] for entry in remaining] == ["raw"]


async def test_apply_payment_to_entry(mixed_credit):
    session, document, finished, _ = mixed_credit
    assert await apply_payment_to_entry("finished", finished.id, 3000, db=session) == 3000
    await session.flush()
    await session.refresh(finished)
    await session.refresh(document)
    assert (finished.amount_paid, finished.balance_due) == (3000, 2000)
    assert (document.amount_paid, document.balance_due) == (3000, 3500)
    assert await apply_payment_to_entry("finished", finished.id, 3000, db=session) == 2000
    await session.flush()
    await session.refresh(document)
    assert (document.amount_paid, document.balance_due) == (5000, 1500)


async def test_reverse_payment_allocations(mixed_credit):
    session, document, finished, raw = mixed_credit
    await apply_payment_to_entry("finished", finished.id, 2000, db=session)
    await apply_payment_to_entry("raw", raw.id, 1000, db=session)
    await session.flush()
    allocations = [{"kind": "finished", "id": finished.id, "amount": 2000},
                   {"kind": "raw", "id": raw.id, "amount": 1001}]
    payment = dict(payment_type="versement", client_id=document.client_id, amount=3001)
    with pytest.raises(ConflictError, match="montant payé"):
        await reverse_payment_allocations(dict(payment, allocation_meta=json.dumps(allocations)), db=session)
    await session.flush()
    await session.refresh(finished)
    await session.refresh(document)
    assert (finished.amount_paid, document.amount_paid) == (2000, 3000)
    allocations[1]["amount"] = 1000
    payment.update(amount=3000, allocation_meta=json.dumps(allocations))
    await reverse_payment_allocations(payment, db=session)
    await session.flush()
    for entry in (finished, raw, document):
        await session.refresh(entry)
        assert entry.amount_paid == 0 and entry.balance_due == entry.total
    assert document.balance_due == 6500


async def test_create_payment_record_validation(mixed_credit):
    session, *_ = mixed_credit
    savepoint = await session.begin_nested()
    missing = Client(name="Absent-" + uuid4().hex)
    session.add(missing)
    await session.flush()
    client_id = missing.id
    await savepoint.rollback()
    with pytest.raises(ValueError, match="Client introuvable") as error:
        await create_payment_record(client_id, 5000, date.today(), "Test", db=session)
    assert type(error.value) is ValueError


async def test_create_payment_record_avance(mixed_credit):
    session, document, *_ = mixed_credit
    payment_id = await create_payment_record(document.client_id, 10000, date.today(), "Avance client",
                                             payment_type="avance", db=session)
    payment = await session.get(Payment, payment_id)
    assert payment.client_id == document.client_id and payment.amount == 10000
    assert payment.payment_type == "avance" and payment.allocation_meta is None
    assert payment.sale_id is None and payment.raw_sale_id is None
    assert await client_balance(document.client_id, db=session) == -3500
