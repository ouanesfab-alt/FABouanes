from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlmodel import col, select

from app.core.async_db import async_database_url, get_async_session
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.models import FinishedProduct, Purchase, PurchaseDocument, RawMaterial, StockMovement, Supplier, SupplierPayment
from app.core.request_state import push_request_state, reset_request_state, set_state_value
from app.modules.purchases import service, web
from app.modules.purchases.schemas import PurchaseFormSchema
from app.modules.purchases.service import PurchaseService

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]
DAY = date(2024, 5, 6)


@pytest_asyncio.fixture
async def db(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(async_database_url)
    token = push_request_state()
    monkeypatch.setattr(service, "next_doc_number", lambda kind, year: f"{kind}-{year}-{uuid4().hex}")
    try:
        async with engine.connect() as connection:
            outer = await connection.begin()
            try:
                async with AsyncSession(connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as session:
                    yield session
            finally:
                await outer.rollback()
    finally:
        reset_request_state(token)
        await engine.dispose()


@pytest_asyncio.fixture
async def items(db: AsyncSession) -> tuple[int, int, int]:
    supplier = Supplier(name=uuid4().hex)
    raw = RawMaterial(name=uuid4().hex, stock_qty=Decimal(50), avg_cost=Decimal(10))
    finished = FinishedProduct(name=uuid4().hex)
    db.add_all([supplier, raw, finished])
    await db.commit()
    assert supplier.id and raw.id and finished.id
    return supplier.id, raw.id, finished.id


@pytest_asyncio.fixture
async def client(db: AsyncSession) -> AsyncIterator[AsyncClient]:
    from app.main import app

    routes = FastAPI()
    routes.include_router(web.router)
    routes.dependency_overrides[get_async_session] = lambda: db

    @routes.middleware("http")
    async def session_context(request: Request, call_next: Any) -> Any:
        request.scope["app"] = app
        request.scope["session"] = {"csrf_token": "purchase-test"}
        user = {"role": request.headers.get("role", "admin"), "username": "buyer"}
        request.state.user = user
        token = push_request_state(request=request, user=user)
        try:
            response = await call_next(request)
            if request.session.get("_flashes"):
                response.headers["X-Test-Flash"] = request.session["_flashes"][-1][0]
            await db.commit()
            return response
        finally:
            reset_request_state(token)

    async with AsyncClient(transport=ASGITransport(app=routes), base_url="http://test",
                           headers={"X-CSRF-Token": "purchase-test"}) as browser:
        yield browser


def form(items: tuple[int, int, int], multi: bool = False) -> dict[str, Any]:
    supplier, raw, finished = items
    return {
        "supplier_id": str(supplier),
        "purchase_date": DAY.isoformat(),
        "raw_material_id[]": [f"raw:{raw}", f"finished:{finished}"] if multi else [f"raw:{raw}"],
        "quantity[]": ["2", "3"] if multi else ["2"],
        "unit[]": ["sac (25kg)", "kg"] if multi else ["sac (25kg)"],
        "unit_price[]": ["500", "15"] if multi else ["500"],
        "notes": "Lot printemps",
    }


async def stock(db: AsyncSession, model: type[RawMaterial] | type[FinishedProduct], item_id: int) -> tuple[Decimal, Decimal]:
    row = await db.get(model, item_id, populate_existing=True)
    assert isinstance(row, (RawMaterial, FinishedProduct))
    return row.stock_qty, row.avg_cost


async def test_purchase_repository_does_not_invert_sac_quantity(db: AsyncSession, items: tuple[int, int, int]) -> None:
    purchases = PurchaseService(db)
    tag = uuid4().hex
    before, _ = await stock(db, RawMaterial, items[1])
    await purchases.create_purchase_record(items[0], "raw", items[1], 3, "sac (25kg)", 1250, DAY, tag)
    rows, total = await purchases.list_purchases(tag, DAY.isoformat(), DAY.isoformat())
    assert total == len(rows) == 1
    purchase = rows[0]
    assert purchase["quantity"] == purchase["display_quantity"] == 3
    assert purchase["unit_price"] == purchase["display_unit_price"] == 1250
    assert purchase["unit"] == "sac (25kg)"
    assert purchase["total"] == 3750
    after, _ = await stock(db, RawMaterial, items[1])
    assert after - before == 75


async def test_filters_preserve_display_units_and_counts(db: AsyncSession, items: tuple[int, int, int]) -> None:
    purchases = PurchaseService(db)
    tag = uuid4().hex
    for offset in (-1, 0, 1):
        await purchases.create_purchase_record(items[0], "raw", items[1], 2, "Qt", 1500, DAY + timedelta(days=offset), tag)
    rows, total = await purchases.list_purchases(tag, DAY.isoformat(), DAY.isoformat())
    assert total == len(rows) == 1
    assert (rows[0]["display_quantity"], rows[0]["material_unit"], rows[0]["display_unit_price"]) == (2, "Qt", 1500)
    assert rows[0]["total"] == 3000
    assert await purchases.purchase_repo.list_purchases_paginated(
        tag, datetime(2024, 5, 6, 12), DAY, page=2, page_size=1
    ) == ([], 1)
    rows, total = await purchases.list_purchases(tag, "bad", "   ", page_size=2)
    assert total == 3 and [row["purchase_date"] for row in rows] == [DAY + timedelta(days=1), DAY]
    assert await purchases.list_purchases(tag, "2025-01-01") == ([], 0)


async def test_payment_links_debt_and_prevents_cancellation(
    db: AsyncSession, items: tuple[int, int, int], client: AsyncClient
) -> None:
    supplier, raw, _ = items
    purchases = PurchaseService(db)
    purchase = await purchases.create_purchase_record(supplier, "raw", raw, 50, "kg", 20, DAY, "Supply")
    other = Supplier(name=uuid4().hex)
    db.add(other)
    await db.flush()
    assert other.id
    with pytest.raises(ValidationError, match="correspond"):
        await purchases.create_supplier_payment(other.id, 100, purchase_id=purchase, db=db)
    with pytest.raises(NotFoundError):
        await purchases.create_supplier_payment(supplier, 100, purchase_id=-1, db=db)
    with pytest.raises(NotFoundError):
        await purchases.create_supplier_payment(-1, 100, db=db)
    payment = await purchases.create_supplier_payment(supplier, "300.25", purchase_id=purchase,
                                                      payment_date=DAY.isoformat(), db=db)
    await purchases.create_supplier_payment(supplier, 100, "avance", db=db)
    await db.commit()
    saved = await db.get(SupplierPayment, payment)
    assert saved and saved.purchase_id == purchase and saved.payment_date == DAY
    with pytest.raises(ConflictError):
        await purchases.reverse_purchase(purchase)
    response = await client.post(f"/purchases/{purchase}/delete")
    assert response.status_code == 303 and response.headers["location"] == web.PURCHASES_FILTER_URL
    assert response.headers["X-Test-Flash"] == "danger"
    balance = await db.scalar(text("""
        SELECT (SELECT sum(total) FROM purchases WHERE supplier_id = :supplier)
             - (SELECT sum(amount) FROM supplier_payments WHERE supplier_id = :supplier)
    """), {"supplier": supplier})
    assert balance == Decimal("599.75")
    assert await stock(db, RawMaterial, raw) == (100, 15)


@pytest.mark.parametrize(("amount", "kind", "day"), [
    ("invalid", "avance", None), ("NaN", "avance", None), (0, "avance", None),
    ("0.001", "avance", None), ("1e13", "avance", None), (1, "other", None),
    (1, "versement", "2024-02-31"), (1, "versement", "9999-12-31"),
])
async def test_invalid_payments(amount: object, kind: str, day: str | None) -> None:
    with pytest.raises(ValidationError):
        await PurchaseService.create_supplier_payment(1, amount, kind, payment_date=day)


async def test_validation_and_custom_inventory(db: AsyncSession, items: tuple[int, int, int]) -> None:
    supplier, raw, finished = items
    purchases = PurchaseService(db)
    for quantity, price in [(0, 5), (1, 0)]:
        with pytest.raises(ValidationError):
            await purchases.create_purchase_record(supplier, "raw", raw, quantity, "kg", price, DAY, "")
    with pytest.raises(ValidationError):
        await purchases.create_purchase_record(supplier, "unknown", finished, 1, "kg", 5, DAY, "")
    with pytest.raises(NotFoundError):
        await purchases.create_purchase_record(supplier, "finished", -1, 1, "kg", 5, DAY, "")
    other = RawMaterial(name="  AUTRE  ")
    db.add(other)
    await db.flush()
    assert other.id
    with pytest.raises(ValidationError, match="AUTRE"):
        await purchases.create_purchase_record(supplier, "raw", other.id, 1, "Qt", 5, DAY, "")
    set_state_value("user", SimpleNamespace(username="warehouse"))
    purchase = await purchases.create_purchase_record(supplier, "raw", other.id, 2, "Qt", 5, DAY, "",
                                                      custom_item_name="  Palette  ")
    row = await purchases.purchase_repo.get_by_id(purchase)
    assert row and row["material_name"] == "Palette" and row["display_unit"] == "unite"
    assert await stock(db, RawMaterial, other.id) == (2, 5)
    assert await purchases.reverse_purchase(purchase)
    await db.flush()
    assert not await purchases.reverse_purchase(purchase)
    movements = (await db.scalars(select(StockMovement).where(
        StockMovement.item_id == other.id, StockMovement.reference_id == purchase
    ).order_by(col(StockMovement.id)))).all()
    assert [(move.direction, move.unit, move.stock_after, move.created_by_username) for move in movements] == [
        ("in", "unite", 2, "warehouse"), ("out", "unite", 0, "warehouse")
    ]


async def test_document_edit_cancel_and_remove_empty_header(
    db: AsyncSession, items: tuple[int, int, int], client: AsyncClient
) -> None:
    _, raw, finished = items
    purchases = PurchaseService(db)
    data = form(items, True)
    response = await client.post(web.NEW_PURCHASE_URL, data={**data, "print_after": "1"})
    assert response.headers["location"].startswith("/print/purchase_document/")
    document = int(response.headers["location"].split("/")[-1])
    path = f"/operations/purchases/document/{document}/edit"
    page = await client.get(path)
    assert page.status_code == 200 and "Lot printemps" in page.text
    original = await purchases.doc_repo.list_lines(document)
    first = original[0]["row_id"]
    assert (await client.get(f"/operations/purchases/{first}/edit")).headers["location"] == path
    with pytest.raises(ConflictError):
        await purchases.edit_purchase_from_form(first, PurchaseFormSchema.model_validate(data))
    with pytest.raises(ValidationError):
        await purchases.edit_purchase_document_from_form(document, PurchaseFormSchema())
    invalid = await client.post(path, data={**data, "quantity[]": ["4", "-1"], "notes": "Revoir"})
    assert invalid.status_code == 422 and "Revoir" in invalid.text
    assert await purchases.doc_repo.list_lines(document) == original
    assert await stock(db, RawMaterial, raw) == (100, 15)
    assert await stock(db, FinishedProduct, finished) == (3, 15)
    updated = await client.post(path, data={**data, "quantity[]": ["1", "5"]})
    assert updated.headers["location"] == web.PURCHASES_FILTER_URL
    header = await db.get(PurchaseDocument, document)
    assert header and header.total == 575
    lines = await purchases.doc_repo.list_lines(document)
    assert [row["total"] for row in lines] == [500, 75]
    assert await purchases.delete_purchase_by_id(lines[1]["row_id"])
    await db.refresh(header)
    assert header.total == 500
    assert await stock(db, FinishedProduct, finished) == (0, 0)
    assert await purchases.delete_purchase_by_id(lines[0]["row_id"])
    assert await db.get(PurchaseDocument, document) is None
    assert await stock(db, RawMaterial, raw) == (50, 10)


async def test_single_edit_promote_and_reject_consumed_inventory(
    db: AsyncSession, items: tuple[int, int, int], client: AsyncClient
) -> None:
    _, raw, finished = items
    data = form(items)
    created = await client.post("/purchases", data={**data, "print_after": "on"})
    assert created.headers["location"].startswith("/print/purchase/")
    purchase = int(created.headers["location"].split("/")[-1])
    path = f"/operations/purchases/{purchase}/edit"
    page = await client.get(path)
    assert page.status_code == 200 and "Lot printemps" in page.text
    invalid = await client.post(path, data={**data, "supplier_id": "invalid"})
    assert invalid.headers["location"].endswith(path)
    changed = await client.post(path, data={**data, "quantity[]": ["4"]})
    assert changed.headers["location"] == web.PURCHASES_FILTER_URL
    assert await db.get(Purchase, purchase) is None
    assert await stock(db, RawMaterial, raw) == (150, Decimal("16.6667"))
    replacement = await db.scalar(select(Purchase).where(Purchase.raw_material_id == raw))
    assert replacement and replacement.id
    replacement_id = replacement.id
    material = await db.get(RawMaterial, raw)
    assert material
    material.stock_qty = Decimal(99)
    await db.commit()
    path = f"/purchases/{replacement_id}/edit"
    for multi in (False, True):
        blocked = await client.post(path, data=form(items, multi))
        assert blocked.headers["location"].endswith(path)
        assert await stock(db, RawMaterial, raw) == (99, Decimal("16.6667"))
    assert await stock(db, FinishedProduct, finished) == (0, 0)
    await db.refresh(material)
    material.stock_qty = Decimal(150)
    await db.commit()
    promoted = await client.post(path, data=form(items, True))
    assert promoted.headers["location"] == web.PURCHASES_FILTER_URL
    assert await db.get(Purchase, replacement_id) is None
    assert await stock(db, RawMaterial, raw) == (100, 15)
    assert await stock(db, FinishedProduct, finished) == (3, 15)


async def test_document_reversal_rolls_back_partial_progress(
    db: AsyncSession, items: tuple[int, int, int], client: AsyncClient
) -> None:
    _, raw, finished = items
    purchases = PurchaseService(db)
    data = form(items, True)
    created = await purchases.create_purchase_from_form(PurchaseFormSchema.model_validate(data))
    document = created["document_id"]
    original = await purchases.doc_repo.list_lines(document)
    material = await db.get(RawMaterial, raw)
    assert material
    material.stock_qty = Decimal(49)
    await db.commit()
    path = f"/purchases/document/{document}/edit"
    blocked = await client.post(path, data=data)
    assert blocked.headers["location"].endswith(path)
    assert await purchases.doc_repo.list_lines(document) == original
    assert await stock(db, FinishedProduct, finished) == (3, 15)
    assert await stock(db, RawMaterial, raw) == (49, 15)


async def test_legacy_redirects_and_missing_records(
    db: AsyncSession, items: tuple[int, int, int], client: AsyncClient
) -> None:
    for source, target in [
        ("/purchases", web.PURCHASES_FILTER_URL), ("/purchases/new", web.NEW_PURCHASE_URL),
        (web.NEW_PURCHASE_URL, "/operations/new?mode=achat"),
        ("/purchases/1/edit", "/operations/purchases/1/edit"),
        ("/purchases/document/1/edit", "/operations/purchases/document/1/edit"),
        ("/operations/purchases/-1/edit", web.PURCHASES_FILTER_URL),
        ("/operations/purchases/document/-1/edit", web.PURCHASES_FILTER_URL),
    ]:
        response = await client.get(source)
        assert response.status_code == 303 and response.headers["location"] == target
    for path, target in [
        ("/purchases", web.PURCHASES_FILTER_URL), ("/purchases/new", web.NEW_PURCHASE_URL),
        ("/purchases/document/-1/edit", web.PURCHASES_FILTER_URL), ("/purchases/-1/delete", web.PURCHASES_FILTER_URL)
    ]:
        response = await client.post(path, data={"supplier_id": "bad"})
        assert response.headers["location"] == target
    purchases = PurchaseService(db)
    with pytest.raises(NotFoundError):
        await purchases.edit_purchase_from_form(-1, PurchaseFormSchema())
    with pytest.raises(NotFoundError):
        await purchases.edit_purchase_document_from_form(-1, PurchaseFormSchema())
    with pytest.raises(ValidationError):
        await purchases.create_purchase_from_form(PurchaseFormSchema())
    data = form(items)
    data["custom_item_name[]"] = [None]
    data["notes"] = None
    created = await purchases.create_purchase_from_form(PurchaseFormSchema.model_validate(data))
    await db.commit()
    purchase = created["first_purchase_id"]
    with pytest.raises(ValidationError):
        await purchases.edit_purchase_from_form(purchase, PurchaseFormSchema())
    response = await client.post(f"/purchases/{purchase}/delete")
    assert response.headers["location"] == web.PURCHASES_FILTER_URL
    assert await db.get(Purchase, purchase) is None
    response = await client.post(web.NEW_PURCHASE_URL, data=form(items))
    assert response.headers["location"] == web.PURCHASES_FILTER_URL


async def test_permission_denied_before_csrf_or_writes(client: AsyncClient) -> None:
    for path in ["/purchases", "/purchases/new", web.NEW_PURCHASE_URL, "/purchases/1/edit",
                 "/operations/purchases/1/edit", "/purchases/document/1/edit", "/operations/purchases/document/1/edit",
                 "/purchases/1/delete"]:
        for method in (["POST"] if path.endswith("delete") else ["GET", "POST"]):
            response = await client.request(method, path, headers={"role": "guest", "X-CSRF-Token": ""})
            assert response.status_code == 303 and response.headers["location"] == "/"


async def test_inventory_and_flush_faults(db: AsyncSession, items: tuple[int, int, int], monkeypatch: pytest.MonkeyPatch) -> None:
    supplier, raw, _ = items
    purchases = PurchaseService(db)
    purchase = await purchases.create_purchase_record(supplier, "raw", raw, 1, "kg", 10, DAY, "")
    await db.commit()
    with monkeypatch.context() as fault:
        fault.setattr(service, "lock_purchase_item", AsyncMock(return_value=None))
        assert not await purchases.reverse_purchase(purchase)
    assert await stock(db, RawMaterial, raw) == (51, 10)
    with monkeypatch.context() as fault:
        add = db.add

        def reject_movement(row: object) -> None:
            if isinstance(row, StockMovement):
                raise RuntimeError("movement failure")
            add(row)

        fault.setattr(db, "add", reject_movement)
        with pytest.raises(RuntimeError, match="movement failure"):
            await purchases.reverse_purchase(purchase)
        await db.rollback()
    assert await db.get(Purchase, purchase) is not None
    assert await stock(db, RawMaterial, raw) == (51, 10)
    monkeypatch.setattr(db, "flush", AsyncMock())
    with pytest.raises(RuntimeError, match="identifiant"):
        await purchases.create_supplier_payment(supplier, 10, db=db)
    await db.rollback()
    with pytest.raises(RuntimeError, match="identifiant"):
        await purchases.create_purchase_from_form(PurchaseFormSchema.model_validate(form(items, True)))
    await db.rollback()
    assert await db.scalar(select(func.count()).select_from(SupplierPayment).where(SupplierPayment.supplier_id == supplier)) == 0
