from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.async_db import dispose_current_loop_engine, get_async_engine
from app.core.exceptions import ConflictError, ValidationError
from app.core.models import Client, FinishedProduct, Payment, RawMaterial, RawSale, Sale, SaleDocument, User
from app.core.models_pkg.sales import SaleType
from app.modules.payments import repository, service
from app.modules.payments.schemas import PaymentFormSchema

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]
DAY = date(2024, 2, 29)


@pytest_asyncio.fixture
async def ledger(monkeypatch):
    for target, names in (
        (
            service,
            (
                "audit_event",
                "audit_delete_event",
                "mark_backup_needed",
                "log_activity",
                "emit",
                "invalidate_cache_domains",
            ),
        ),
        (service.events, ("emit",)),
        (service.perf_cache, ("invalidate_cache_domains",)),
    ):
        for name in names:
            monkeypatch.setattr(target, name, Mock())
    try:
        async with get_async_engine().connect() as connection:
            await connection.begin()
            sessions = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(repository, "get_async_sessionmaker", lambda: sessions)
            async with sessions() as session:
                marker = uuid4().hex
                client = Client(name=marker, opening_credit=Decimal("10"))
                other = Client(name="other" + marker)
                product = FinishedProduct(name=marker)
                material = RawMaterial(name=marker)
                actor = User(username=marker, password_hash="disabled")
                session.add_all([client, other, product, material, actor])
                await session.flush()
                document = SaleDocument(
                    client_id=client.id, doc_number=marker, sale_type=SaleType.CREDIT, sale_date=DAY
                )
                session.add(document)
                await session.flush()
                common = dict(
                    client_id=client.id,
                    document_id=document.id,
                    quantity=Decimal(1),
                    unit="kg",
                    sale_type=SaleType.CREDIT,
                )
                finished = Sale(
                    **common,
                    sale_date=DAY,
                    finished_product_id=product.id,
                    unit_price=Decimal(30),
                    total=Decimal(30),
                    balance_due=Decimal(30),
                )
                raw = RawSale(
                    **common,
                    sale_date=date(2024, 3, 1),
                    raw_material_id=material.id,
                    custom_item_name="Bran",
                    unit_price=Decimal(20),
                    total=Decimal(20),
                    balance_due=Decimal(20),
                )
                session.add_all([finished, raw])
                await session.flush()
                payments = service.PaymentsService(session)
                await service.SalesService(session).recalc_sale_document_totals(document.id)
                yield SimpleNamespace(
                    db=session,
                    payments=payments,
                    client=client.id,
                    other=other.id,
                    marker=marker,
                    actor=actor.id,
                    document=document,
                    finished=finished,
                    raw=raw,
                )
    finally:
        await dispose_current_loop_engine()


async def check_account(ledger, paid, debt):
    await ledger.db.flush()
    await ledger.db.refresh(ledger.document)
    assert (ledger.document.total, ledger.document.amount_paid, ledger.document.balance_due) == (50, paid, 50 - paid)
    assert await service.client_balance(ledger.client, db=ledger.db) == debt


async def test_fifo_reversal_then_advance_and_opening_debt(ledger):
    db = ledger.db
    entries = await service.get_open_credit_entries(ledger.client, db=db)
    assert [entry["item_name"] for entry in entries] == [ledger.marker, "Bran"]
    await check_account(ledger, 0, 60)
    payment_id, kind = await service.create_payment_from_form(
        {"client_id": ledger.client, "amount": "35.25", "payment_date": DAY}, db=db
    )
    assert kind == "versement"
    payment = await repository.get_payment(payment_id, db=db)
    assert json.loads(payment["allocation_meta"]) == [
        {"kind": "finished", "id": ledger.finished.id, "amount": "30.00"},
        {"kind": "raw", "id": ledger.raw.id, "amount": "5.25"},
    ]
    await check_account(ledger, Decimal("35.25"), 24.75)
    assert await service.delete_payment_by_id(payment_id, db=db)
    assert not await service.delete_payment_by_id(payment_id, db=db)
    await check_account(ledger, 0, 60)
    assert (ledger.finished.balance_due, ledger.raw.balance_due) == (30, 20)
    advance = await service.create_payment_record(ledger.client, 7, DAY, payment_type="avance", db=db)
    assert (await repository.get_payment(advance))["allocation_meta"] is None
    await check_account(ledger, 0, 53)
    await ledger.payments.create_payment_record(ledger.client, 50, DAY, "invoice")
    await check_account(ledger, 50, 3)
    last = await ledger.payments.create_payment_record(ledger.client, 3, DAY, "opening")
    assert (await repository.get_payment(last, db=db))["allocation_meta"] is None
    await check_account(ledger, 50, 0)
    with pytest.raises(ValueError, match="dette ouverte"):
        await service.create_payment_record(ledger.client, 1, db=db)
    assert await ledger.payments.delete_payment_by_id(advance)
    assert not await ledger.payments.delete_payment_by_id(advance)
    await check_account(ledger, 50, 7)


@pytest.mark.parametrize("kind,total,label", [("finished", 30, "Produit"), ("raw", 20, "Matière")])
async def test_settled_sale_appears_in_edit_and_initial_flag_survives_replacement(ledger, kind, total, label):
    db = ledger.db
    sale = getattr(ledger, kind)
    link = f"{kind}:{sale.id}"
    payment_id = await ledger.payments.create_payment_record(ledger.client, total, DAY.isoformat(), "", link)
    payment = await db.get(Payment, payment_id)
    payment.is_initial_payment = True
    await db.flush()
    assert (await ledger.payments.payment_repo.get_by_id(payment_id))["sale_ref"] == f"{label} #{sale.id}"
    form = PaymentFormSchema(client_id=ledger.client, amount=Decimal(5), sale_link=link, notes=None)
    for expected in (total, 5):
        for context in (
            await ledger.payments.get_edit_payment_context(payment_id),
            await service.get_edit_payment_context(payment_id, db=db),
        ):
            assert context["current_link"] == link
            matching = [row for row in context["open_sales"] if row["item_kind"] == kind and row["id"] == sale.id]
            assert len(matching) == 1
            assert matching[0]["balance_due"] == total
        await check_account(ledger, expected, 60 - expected)
        old_id = payment_id
        if expected == total:
            payment_id = await ledger.payments.edit_payment_from_form(old_id, form)
        else:
            payment_id = await service.edit_payment_from_form(
                old_id, form.model_copy(update={"amount": Decimal(9)}), db=db
            )
        assert await repository.get_payment(old_id, db=db) is None
        assert (await repository.get_payment(payment_id, db=db))["is_initial_payment"]
    await check_account(ledger, 9, 51)
    assert await ledger.payments.delete_payment_by_id(payment_id)
    await check_account(ledger, 0, 60)


async def test_invalid_targets_duplicate_and_empty_results(ledger):
    payments = ledger.payments
    missing = 2147483647
    for link in ("raw", "bad:5", "raw:0", "finished:9223372036854775807", "raw:１２", f"raw:{missing}"):
        with pytest.raises(ValidationError):
            await payments.create_payment_record(ledger.client, 5, DAY, "", link)
    with pytest.raises(ValidationError, match="supérieur"):
        await payments.create_payment_record(ledger.client, 0, DAY, "")
    with pytest.raises(ValidationError, match="Client introuvable"):
        await payments.create_payment_record(missing, 1, DAY, "")
    link = f"raw:{ledger.raw.id}"
    with pytest.raises(ValidationError, match="correspond pas"):
        await payments.create_payment_record(ledger.other, 5, DAY, "", link)
    with pytest.raises(ValidationError, match="dépasse"):
        await payments.create_payment_record(ledger.client, 21, DAY, "", link)
    assert await payments.get_edit_payment_context(missing) is None
    assert await service.get_edit_payment_context(missing, db=ledger.db) is None
    schema = PaymentFormSchema(client_id=ledger.client, amount=Decimal("5"), sale_link=None)
    with pytest.raises(ValidationError, match="introuvable"):
        await payments.edit_payment_from_form(missing, schema)
    with pytest.raises(ValueError, match="introuvable"):
        await service.edit_payment_from_form(missing, schema, db=ledger.db)
    await payments.create_payment_from_form(schema, commit=False)
    with pytest.raises(ValidationError, match="identique"):
        await payments.create_payment_from_form(schema)
    await check_account(ledger, 5, 55)
    assert ledger.raw.amount_paid == 0


async def test_reversal_prevalidates_every_line_and_handles_legacy_rows(ledger):
    db = ledger.db
    await service.reverse_payment_allocations(None, db=db)
    assert await service.apply_payment_to_entry("raw", ledger.raw.id, -1, db=db) == 0
    assert await service.apply_payment_to_entry("finished", ledger.finished.id, 40, db=db) == 30
    assert await service.apply_payment_to_entry("raw", ledger.raw.id, 5, db=db) == 5
    lines = [
        {"kind": "finished", "id": ledger.finished.id, "amount": "30"},
        {"kind": "raw", "id": ledger.raw.id, "amount": "6"},
    ]
    for meta in (
        "invalid",
        "[]",
        json.dumps(lines),
        json.dumps([dict(lines[0], amount="0.001")]),
        json.dumps([dict(lines[0], kind="other")]),
        json.dumps([dict(lines[0], amount="101")]),
    ):
        with pytest.raises(ConflictError):
            await service.reverse_payment_allocations(
                {"client_id": ledger.client, "amount": 100, "allocation_meta": meta}, db=db
            )
    assert ledger.finished.amount_paid == 30
    assert ledger.raw.amount_paid == 5
    legacy = dict(payment_type="versement", sale_kind="raw", raw_sale_id=ledger.raw.id, amount=5)
    with pytest.raises(ConflictError, match="même client"):
        await service.reverse_payment_allocations(dict(legacy, client_id=ledger.other), db=db)
    await service.reverse_payment_allocations(legacy, db=db)
    lines = [dict(lines[0], amount="15")] * 2
    await service.reverse_payment_allocations({"amount": 30, "allocation_meta": json.dumps(lines)}, db=db)
    await check_account(ledger, 0, 60)


async def test_unknown_entry_kind_cannot_allocate_to_raw_sale(ledger):
    with pytest.raises(ValidationError):
        await service.apply_payment_to_entry("typo", ledger.raw.id, 5, db=ledger.db)
    await check_account(ledger, 0, 60)


async def test_search_filters_pagination_and_form_balances(ledger):
    payments = ledger.payments
    for amount in (2, 4):
        await payments.create_payment_record(ledger.client, amount, DAY, "", payment_type="avance")
    await payments.create_payment_record(ledger.client, 8, date(2024, 3, 1), "memo-" + ledger.marker)
    rows, total = await repository.list_payments(
        ledger.marker.upper(), DAY.isoformat(), DAY.isoformat(), "avance", 0, 1
    )
    assert total == 2 and len(rows) == 1 and rows[0]["amount"] == 4
    assert rows[0]["client_name"] == ledger.marker and rows[0]["sale_ref"] == "-"
    repo = payments.payment_repo
    assert await repo.list_payments_paginated(ledger.marker, DAY, datetime(2024, 2, 29), page=3, page_size=1) == ([], 2)
    assert await repo.list_payments_paginated(ledger.marker, " ", "bad", "unknown", page=6, page_size=1) == ([], 3)
    assert await repo.list_payments_paginated(ledger.marker, date_to="2024-02-28") == ([], 0)
    rows, count = await repository.list_payments("MEMO-" + ledger.marker, kind="versement")
    assert count == 1 and rows[0]["amount"] == 8
    for context in (await service.new_payment_context(), await service.new_payment_context(db=ledger.db)):
        client = next(row for row in context["clients"] if row["id"] == ledger.client)
        assert client["current_balance"] == 46
        assert sum(row["balance_due"] for row in context["open_sales"] if row["client_id"] == ledger.client) == 42


async def test_balance_adapter_fallback_and_savepoint_recovery(ledger, monkeypatch):
    db = ledger.db
    assert await repository.attach_client_balances(db, []) == []
    clients = [{"id": ledger.client}, {"id": ledger.other}]
    execute = db.execute
    result = Mock()
    result.fetchall.return_value = [(ledger.client, Decimal("2.50"))]
    with monkeypatch.context() as patch:
        patch.setattr(db, "execute", AsyncMock(return_value=result))
        assert await repository.attach_client_balances(db, clients) == [
            {"id": ledger.client, "current_balance": 2.5},
            {"id": ledger.other, "current_balance": 0},
        ]
    with monkeypatch.context() as patch:
        patch.setattr(db, "execute", lambda stmt: execute(text("SELECT 1 / 0")))
        assert await repository.attach_client_balances(db, clients) is clients
    assert clients[0]["current_balance"] == 2.5
    assert await ledger.payments.get_client_balance(ledger.client) == 60
    assert service._to_decimal(" 2.40 ") == Decimal("2.40")
    assert service._to_decimal("bad", "3") == 3


async def test_mobile_actor_resolution_and_lookup_outages(ledger, monkeypatch):
    db = ledger.db
    payments = ledger.payments
    await payments.create_mobile_payment(ledger.client, 2, DAY, "one", ledger.actor)
    assert service.emit.call_args.args[0].extra["actor"]["username"] == ledger.marker
    await service.create_mobile_payment(ledger.client, 3, DAY.isoformat(), "two", ledger.actor, db=db)
    assert service.audit_event.call_args.kwargs["actor"]["username"] == ledger.marker
    monkeypatch.setattr(service, "get_user_by_id", AsyncMock(side_effect=ConnectionError))
    await service.create_mobile_payment(ledger.client, 4, "", "three", ledger.actor, db=db)
    assert service.audit_event.call_args.kwargs["actor"]["username"] == f"user_{ledger.actor}"
    execute = db.execute

    async def unavailable_user(stmt, *args, **kwargs):
        if "users.username" in str(stmt):
            raise ConnectionError
        return await execute(stmt, *args, **kwargs)

    monkeypatch.setattr(db, "execute", unavailable_user)
    result = await payments.create_mobile_payment(ledger.client, 5, DAY, "four", ledger.actor)
    assert result["ok"] and result["payment"]["amount"] == 5
    assert service.emit.call_args.args[0].extra["actor"]["username"] == f"user_{ledger.actor}"
    await check_account(ledger, 14, 46)
