import json
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlencode
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_engine
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.models import Client, FinishedProduct, Payment, RawMaterial, RawSale, Sale, SaleDocument, StockMovement
from app.core.request_state import push_request_state, reset_request_state
from app.modules.sales import commands, repository, web
from app.modules.sales.commands import SalesCommands
from app.modules.sales.schemas import SaleFormSchema

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def shop(monkeypatch):
    marker = uuid4().hex
    monkeypatch.setattr(commands, "next_doc_number", lambda prefix, year: prefix + uuid4().hex)
    events: list[commands.DomainEvent] = []
    monkeypatch.setattr(commands, "emit", events.append)
    token = push_request_state(user=SimpleNamespace(username="cashier"))
    try:
        async with get_async_engine().connect() as connection:
            transaction = await connection.begin()
            try:
                async with AsyncSession(connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as db:
                    customer = Client(name=marker, credit_limit=500)
                    product = FinishedProduct(name="product" + marker, stock_qty=100, avg_cost=4, sale_price=12)
                    material = RawMaterial(name="raw" + marker, stock_qty=50, avg_cost=2, sale_price=8)
                    db.add_all([customer, product, material])
                    await db.commit()
                    yield SimpleNamespace(
                        db=db, sales=SalesCommands(db), customer=customer.id, product=product.id, material=material.id,
                        marker=marker, events=events,
                    )
            finally:
                await transaction.rollback()
    finally:
        reset_request_state(token)


def form(shop, *, mixed=True, **changes):
    values = {
        "client_id": str(shop.customer),
        "sale_type": "credit",
        "item_key[]": [f"finished:{shop.product}", f"raw:{shop.material}"] if mixed else [f"finished:{shop.product}"],
        "quantity[]": ["2", "3"] if mixed else ["2"],
        "unit_price[]": ["12", "8"] if mixed else ["12"],
        "notes": shop.marker,
    }
    return {**values, **changes}


def request(path="/sales", data=None, *, admin=True):
    from app.main import app

    body = urlencode(data or {}, doseq=True).encode()
    return Request(
        {
            "type": "http",
            "method": "POST" if data is not None else "GET",
            "path": path,
            "query_string": b"",
            "scheme": "http",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/x-www-form-urlencoded"),
                        (b"x-csrf-token", b"test")],
            "session": {"csrf_token": "test"},
            "state": {"user": {"id": 1, "username": "cashier", "role": "admin" if admin else "none"}},
            "app": app,
            "router": app.router,
        },
        AsyncMock(return_value={"type": "http.request", "body": body}),
    )


async def ledger(shop, product, material, balance):
    await shop.db.flush()
    shop.db.expire_all()
    assert (await shop.db.get(FinishedProduct, shop.product)).stock_qty == product
    assert (await shop.db.get(RawMaterial, shop.material)).stock_qty == material
    amount = await shop.db.scalar(text("SELECT current_balance FROM clients_with_stats WHERE id=:id"), {"id": shop.customer})
    assert amount == balance


async def test_partial_payment_survives_conversion_and_cancellation(shop):
    sales = shop.sales
    _, original = await sales.create_sale_record(shop.customer, "finished", shop.product, 4, "kg", 12, "credit",
                                                  date.today(), shop.marker, 30)
    await ledger(shop, 96, 50, 18)
    sale = await sales.sale_repo.get_by_id(original)
    assert sale.client.name == shop.marker and sale.finished_product.id == shop.product
    assert sale.profit_amount == 32
    converted = await sales.edit_single_sale_from_form("finished", original, SaleFormSchema.model_validate(form(shop)))
    document = converted["document_id"]
    assert await sales.sale_repo.get_by_id(original) is None
    await ledger(shop, 98, 47, 18)
    header = await sales.doc_repo.get_by_id(document)
    assert (header.total, header.amount_paid, header.balance_due) == (48, 30, 18)
    lines = {line["row_kind"]: line for line in await sales.doc_repo.list_lines(document)}
    finished = lines["finished"]["row_id"]
    raw = lines["raw"]["row_id"]
    assert lines["finished"]["amount_paid"] == 24
    raw_sale = await sales.raw_sale_repo.get_by_id(raw)
    assert raw_sale.client.id == shop.customer and raw_sale.raw_material.id == shop.material
    assert (raw_sale.amount_paid, raw_sale.balance_due, raw_sale.profit_amount) == (6, 18, 18)
    with pytest.raises(ConflictError):
        await sales.edit_single_sale_from_form("raw", raw, SaleFormSchema())
    assert await sales.delete_sale_by_id("raw", raw)
    await ledger(shop, 98, 50, 0)
    header = await sales.doc_repo.get_by_id(document)
    assert (header.total, header.amount_paid, header.balance_due) == (24, 24, 0)
    assert await sales.delete_sale_by_id("finished", finished)
    await ledger(shop, 100, 50, 0)
    assert not await sales.doc_repo.get_by_id(document)
    assert not await shop.db.scalar(select(Payment).where(Payment.client_id == shop.customer))
    moves = (await shop.db.scalars(select(StockMovement).where(
        StockMovement.item_kind == "finished", StockMovement.item_id == shop.product
    ).order_by(StockMovement.id))).all()
    assert [(move.direction, move.stock_before, move.stock_after) for move in moves] == [
        ("out", 100, 96), ("in", 96, 100), ("out", 100, 98), ("in", 98, 100)
    ]
    assert {move.created_by_username for move in moves} == {"cashier"}
    assert [(event.action, event.entity_type) for event in shop.events] == [
        ("update", "sale_document"), ("delete", "sale"), ("delete", "sale")
    ]
    assert not await sales.delete_sale_by_id("finished", finished)
    assert not await sales.reverse_sale("raw", raw)
    assert not await sales.reverse_sale("finished", finished)


async def test_web_document_edit_and_insufficient_stock_rollback(shop):
    data = form(shop, print_after="on")
    response = await web.sales_submit(request(data=data), shop.db)
    assert response.headers["location"].startswith("/print/sale_document/")
    document = int(response.headers["location"].split("/")[-1])
    await shop.db.commit()
    await ledger(shop, 98, 47, 48)
    path = f"/operations/sales/document/{document}/edit"
    assert (await web.compat_edit_sale_document_page(request(), document)).headers["location"] == path
    page = await web.edit_sale_document_page(request(path), document, shop.db)
    assert page.status_code == 200 and shop.marker in page.body.decode()
    original = await shop.sales.doc_repo.list_lines(document)
    line = original[0]
    redirect = await web.edit_sale_page(request(), line["row_kind"], line["row_id"], shop.db)
    assert redirect.headers["location"] == path
    data["quantity[]"] = ["5", "70"]
    failed = await web.edit_sale_document_submit(request(path, data), document, shop.db)
    assert failed.headers["location"] == "http://testserver" + path
    assert await shop.sales.doc_repo.list_lines(document) == original
    await ledger(shop, 98, 47, 48)
    data["quantity[]"] = ["5", "2"]
    updated = await web.edit_sale_document_submit(request(path, data), document, shop.db)
    assert updated.headers["location"] == web.SALES_FILTER_URL
    await ledger(shop, 95, 48, 76)
    assert (await shop.sales.doc_repo.get_by_id(document)).total == 76
    data["sale_type"] = "cash"
    await shop.sales.edit_sale_document_from_form(document, SaleFormSchema.model_validate(data))
    await ledger(shop, 95, 48, 0)
    assert (await shop.sales.doc_repo.get_by_id(document)).amount_paid == 76


async def test_linked_payment_blocks_edits_and_cancellation(shop):
    sales = shop.sales
    schema = SaleFormSchema.model_validate(form(shop))
    document = (await sales.create_sale_from_form(schema))["document_id"]
    lines = await sales.doc_repo.list_lines(document)
    raw = next(line["row_id"] for line in lines if line["row_kind"] == "raw")
    _, single = await sales.create_sale_record(shop.customer, "finished", shop.product, 1, "kg", 10, "credit",
                                                date.today(), "")
    payment = Payment(client_id=shop.customer, payment_date=date.today(), amount=5, raw_sale_id=raw)
    shop.db.add(payment)
    await shop.db.flush()
    assert await sales.sale_repo.line_has_linked_payments("raw", raw, shop.customer)
    with pytest.raises(ConflictError):
        await sales.edit_sale_document_from_form(document, schema)
    with pytest.raises(ConflictError):
        await sales.delete_sale_by_id("raw", raw)
    payment.raw_sale_id = None
    payment.sale_id = single
    await shop.db.flush()
    assert await sales.sale_repo.line_has_linked_payments("finished", single, shop.customer)
    payment.sale_id = None
    payment.allocation_meta = json.dumps([{"id": "bad"}, {"kind": "finished", "id": single}])
    await shop.db.flush()
    assert not await sales.sale_repo.line_has_linked_payments("raw", raw, shop.customer)
    with pytest.raises(ConflictError):
        await sales.edit_single_sale_from_form("finished", single, schema)
    assert len(await sales.doc_repo.list_lines(document)) == 2
    await ledger(shop, 97, 47, 53)


async def test_listing_dates_status_page_totals_and_catalog(shop):
    sales = shop.sales
    await sales.create_sale_from_form(SaleFormSchema.model_validate(form(shop)))
    await sales.create_sale_from_form(SaleFormSchema.model_validate(form(shop, mixed=False, sale_type="cash")))
    listing = sales.sale_repo.list_sales_paginated
    today = date.today()
    rows, count = await listing(search=shop.marker, date_from=datetime.combine(today, datetime.min.time()), date_to=today)
    assert len(rows) == count == 3
    for status, expected in [("due", 2), ("credit", 2), ("paid", 1), ("cash", 1)]:
        rows, count = await listing(search=shop.marker, date_from=today.isoformat(), status=status)
        assert count == len(rows) == expected
        assert all((row["balance_due"] > 0) == (expected == 2) for row in rows)
    assert await listing(search=shop.marker, kind="raw", page=2, date_from=" ", date_to="bad") == ([], 1)
    assert await listing(search=shop.marker, kind="raw", status="paid") == ([], 0)
    repository.invalidate_sellable_items_cache()
    try:
        items = {item["key"]: item for item in await repository.build_sellable_items(shop.db)}
        assert items[f"finished:{shop.product}"]["stock_qty"] == 96
        assert items[f"raw:{shop.material}"]["avg_cost"] == 2
    finally:
        repository.invalidate_sellable_items_cache()


async def test_invalid_kind_cannot_cancel_raw_sale(shop):
    _, raw = await shop.sales.create_sale_record(None, "raw", shop.material, 3, "kg", 8, "cash", date.today(), "")
    assert not await shop.sales.delete_sale_by_id("typo", raw)
    assert not await shop.sales.reverse_sale("typo", raw)
    await ledger(shop, 100, 47, 0)


async def test_single_edit_cash_and_delete(shop):
    data = form(shop, mixed=False, sale_type="cash")
    response = await web.new_sale_submit(request(data=data), shop.db)
    assert response.headers["location"] == web.SALES_FILTER_URL
    identifier = await shop.db.scalar(select(Sale.id).where(Sale.client_id == shop.customer))
    await shop.db.commit()
    path = f"/operations/sales/finished/{identifier}/edit"
    assert (await web.compat_edit_sale_page(request(), "finished", identifier)).headers["location"] == path
    page = await web.edit_sale_page(request(path), "finished", identifier, shop.db)
    assert shop.marker in page.body.decode()
    data["quantity[]"] = ["4"]
    edited = await web.edit_sale_submit(request(path, data), "finished", identifier, shop.db)
    assert edited.headers["location"] == web.SALES_FILTER_URL
    await ledger(shop, 96, 50, 0)
    replacement = await shop.db.scalar(select(Sale.id).where(Sale.client_id == shop.customer))
    assert replacement != identifier
    for category in ("success", "danger"):
        submitted = request(data={})
        result = await web.delete_sale(submitted, "finished", replacement, shop.db)
        assert result.headers["location"] == web.SALES_FILTER_URL
        assert submitted.session["_flashes"][-1][0] == category
    await ledger(shop, 100, 50, 0)


@pytest.mark.parametrize(
    "endpoint,args",
    [
        (web.sales_page, ()), (web.sales_submit, ()), (web.compat_new_sale_page, ()), (web.new_sale_page, ()),
        (web.new_sale_submit, ()), (web.compat_edit_sale_document_page, (7,)), (web.edit_sale_document_page, (7,)),
        (web.edit_sale_document_submit, (7,)), (web.compat_edit_sale_page, ("raw", 7)),
        (web.edit_sale_page, ("raw", 7)), (web.edit_sale_submit, ("raw", 7)), (web.delete_sale, ("raw", 7)),
    ],
)
async def test_denied_before_processing(endpoint, args):
    denied = request(admin=False)
    response = await endpoint(denied, *args)
    assert response.status_code == 303 and response.headers["location"] == "/"
    assert denied.session["_flashes"][0][0] == "danger"


async def test_navigation_missing_records_and_invalid_forms(shop):
    assert (await web.sales_page(request())).headers["location"] == web.SALES_FILTER_URL
    assert (await web.compat_new_sale_page(request())).headers["location"] == web.NEW_SALE_URL
    assert (await web.new_sale_page(request())).headers["location"] == "/operations/new?mode=vente"
    assert (await web.edit_sale_page(request(), "raw", -1, shop.db)).headers["location"] == web.SALES_FILTER_URL
    assert (await web.edit_sale_document_page(request(), -1, shop.db)).headers["location"] == web.SALES_FILTER_URL
    invalid = {"item_key": "unknown", "quantity": "9", "unit_price": "1"}
    for endpoint, args in [(web.sales_submit, ()), (web.edit_sale_submit, ("finished", -1)),
                           (web.edit_sale_document_submit, (-1,))]:
        submitted = request(data=invalid)
        response = await endpoint(submitted, *args, shop.db)
        assert response.status_code == 303 and submitted.session["_flashes"][0][0] == "danger"
    response = await web.new_sale_submit(request(data=invalid), shop.db)
    assert response.status_code == 422
    assert response.context["submitted"]["lines"][0]["quantity"] == "9"
    assert response.context["errors"]["form"]


async def test_new_sale_fault_rolls_back_first_line(shop, monkeypatch):
    original = SalesCommands.record_stock_movement

    async def movement(self, kind, *args):
        if kind == "raw":
            raise RuntimeError("movement failure")
        return await original(self, kind, *args)

    monkeypatch.setattr(SalesCommands, "record_stock_movement", movement)
    submitted = request(data=form(shop))
    response = await web.new_sale_submit(submitted, shop.db)
    assert response.headers["location"] == web.NEW_SALE_URL
    assert submitted.session["_flashes"][-1][0] == "danger"
    await ledger(shop, 100, 50, 0)
    assert not await shop.db.scalar(select(SaleDocument).where(SaleDocument.client_id == shop.customer))


async def test_custom_material_and_print(shop):
    other = RawMaterial(name=" Autre ", stock_qty=10, avg_cost=1)
    shop.db.add(other)
    await shop.db.flush()
    data = {"item_key": f"raw:{other.id}", "quantity": "2", "unit": "qt", "unit_price": "4",
            "custom_item_name": "  Packaging  ", "print_after": "yes"}
    response = await web.new_sale_submit(request(data=data), shop.db)
    assert response.headers["location"].startswith("/print/sale_raw/")
    identifier = int(response.headers["location"].split("/")[-1])
    sale = await shop.db.get(RawSale, identifier)
    assert (sale.custom_item_name, sale.unit, sale.total, other.stock_qty) == ("Packaging", "unite", 8, 8)
    assert await shop.sales.reverse_sale("raw", identifier)
    assert other.stock_qty == 10


async def test_validation_and_lost_reversals(shop, monkeypatch):
    sales = shop.sales
    assert commands.normalize_sale_type("legacy", shop.customer) == "credit"
    assert commands.normalize_sale_type(None) == "cash"
    schema = SaleFormSchema.model_validate(form(shop))
    with pytest.raises(NotFoundError):
        await sales.edit_sale_document_from_form(-1, schema)
    with pytest.raises(NotFoundError):
        await sales.edit_single_sale_from_form("raw", -1, schema)
    single = SaleFormSchema.model_validate(form(shop, mixed=False))
    identifier = (await sales.create_sale_from_form(single))["first_line_id"]
    document = (await sales.create_sale_from_form(schema))["document_id"]
    for action, args in [(sales.create_sale_from_form, ()), (sales.edit_sale_document_from_form, (document,)),
                         (sales.edit_single_sale_from_form, ("finished", identifier))]:
        with pytest.raises(ValidationError, match="client"):
            await action(*args, SaleFormSchema(sale_type="credit"))
        with pytest.raises(ValidationError, match="au moins"):
            await action(*args, SaleFormSchema())
    monkeypatch.setattr(sales, "reverse_sale", AsyncMock(return_value=False))
    with pytest.raises(ValueError, match="modifier"):
        await sales.edit_sale_document_from_form(document, schema)
    for replacement in [single, schema]:
        with pytest.raises(ValueError, match="modifier"):
            await sales.edit_single_sale_from_form("finished", identifier, replacement)
    await ledger(shop, 96, 47, 72)


async def test_driver_and_aggregate_boundaries():
    db = AsyncMock()
    sales = SalesCommands(db)
    with pytest.raises(ValueError, match="not allowed"):
        await sales._sum_document_lines("payments", 1)
    db.execute.assert_not_awaited()
    db.execute.return_value = Mock()
    db.execute.return_value.first.return_value = None
    assert (await sales._sum_document_lines("sales", 1))["line_count"] == 0
    db.add.side_effect = RuntimeError("stock unavailable")
    with pytest.raises(RuntimeError, match="stock unavailable"):
        await sales.record_stock_movement("raw", 1, "in", 1, "kg", 0, 1, "reverse_sale", "raw_sale", 2)
    result = AsyncMock()
    result.fetchall.return_value = [{"allocation_meta": "bad"}, {}, {"sale_id": 12}]
    db.execute.return_value = AsyncMock(return_value=result)()
    assert await sales.doc_repo.document_has_linked_payments(1, 2, {("finished", 12)})
    result.fetchall.return_value = None
    db.execute.return_value = result
    assert not await sales.doc_repo.document_has_linked_payments(1, 2, {("finished", 12)})


async def test_damaged_allocation_does_not_hide_valid_reference():
    meta = json.dumps([None, {"kind": "raw", "id": 8}])
    assert repository._payment_references_sale({"allocation_meta": meta}, {("raw", 8)})
    assert not repository._payment_references_sale({"allocation_meta": "42"}, {("raw", 8)})


async def test_credit_sale_converted_to_cash_invoice_clears_debt(shop):
    sales = shop.sales
    _, identifier = await sales.create_sale_record(
        shop.customer, "raw", shop.material, 4, "kg", 8, "credit", date.today(), shop.marker, 10
    )
    await ledger(shop, 100, 46, 22)
    token = push_request_state(user={"username": "supervisor"})
    try:
        changed = await sales.edit_single_sale_from_form(
            "raw", identifier, SaleFormSchema.model_validate(form(shop, sale_type="cash"))
        )
    finally:
        reset_request_state(token)
    await ledger(shop, 98, 47, 0)
    document = await sales.doc_repo.get_by_id(changed["document_id"])
    assert (document.total, document.amount_paid, document.balance_due) == (48, 48, 0)
    assert not await shop.db.get(RawSale, identifier)
    assert not await shop.db.scalar(select(Payment).where(Payment.client_id == shop.customer))
    reversal = await shop.db.scalar(select(StockMovement).where(
        StockMovement.reference_type == "raw_sale", StockMovement.reference_id == identifier,
        StockMovement.reason == "reverse_sale",
    ))
    assert (reversal.created_by_username, reversal.quantity) == ("supervisor", 4)
    assert shop.events[-1].before["balance_due"] == 22
    assert shop.events[-1].after["amount_paid"] == 48
