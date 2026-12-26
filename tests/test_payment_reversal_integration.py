import json
import re
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.models import Client, FinishedProduct, Payment, Sale, SaleDocument, StockMovement
from app.core.uow import unit_of_work
from app.modules.payments.service import PaymentsService, delete_payment_by_id
from app.modules.sales.commands import SalesCommands


pytestmark = pytest.mark.integration


@pytest.mark.parametrize("query", ["date_from=2026-02-30", "date_from=2026-02-02&date_to=2026-02-01", "kind=unknown"])
def test_invalid_payment_filter_never_returns_unfiltered_list(erp_client, query):
    response = erp_client.get("/api/v1/payments?" + query)
    assert response.status_code == 422
    assert "data" not in response.json()


@pytest.mark.parametrize("invalid", [
    {"amount": "12.345"}, {"payment_type": "unknown"}, {"payment_date": "2999-01-01"},
])
def test_invalid_payment_edit_does_not_change_balances(erp_client, paid_document, invalid):
    client_id, document_id, payment_id = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    response = erp_client.put(f"/api/v1/payments/{payment_id}", json={
        "client_id": client_id, "payment_type": "versement", "amount": "12", **invalid,
    })
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    detail, = error["details"]
    assert detail["loc"] == ["body", next(iter(invalid))]
    assert set(detail) == {"type", "msg", "loc"}
    assert erp_client.portal.call(balances, client_id, document_id) == before


@pytest.fixture
def paid_document(erp_client):
    async def create():
        async with unit_of_work() as session:
            marker = uuid4().hex
            customer = Client(name=marker)
            item = FinishedProduct(name=marker, stock_qty=10, avg_cost=3)
            session.add_all([customer, item])
            await session.flush()
            document = SaleDocument(client_id=customer.id, doc_number=marker, sale_type="credit", sale_date=date.today())
            session.add(document)
            await session.flush()
            for price in (20, 30):
                await SalesCommands(session).create_sale_record(
                    customer.id, "finished", item.id, 1, "kg", price, "credit", date.today(), "", document_id=document.id
                )
            payment_id = await PaymentsService(session).create_payment_record(customer.id, 35, date.today(), marker)
            return customer.id, item.id, document.id, payment_id

    client_id, product_id, document_id, payment_id = erp_client.portal.call(create)

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Payment).where(Payment.client_id == client_id))
            await session.execute(delete(Sale).where(Sale.document_id == document_id))
            await session.execute(delete(SaleDocument).where(SaleDocument.id == document_id))
            await session.execute(delete(StockMovement).where(
                StockMovement.item_kind == "finished", StockMovement.item_id == product_id
            ))
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == product_id))
            await session.execute(delete(Client).where(Client.id == client_id))

    try:
        yield client_id, document_id, payment_id
    finally:
        erp_client.portal.call(cleanup)


async def balances(client_id, document_id):
    async with unit_of_work() as session:
        document = await session.get(SaleDocument, document_id)
        lines = await session.execute(select(Sale.amount_paid, Sale.balance_due)
                                      .where(Sale.document_id == document_id).order_by(Sale.id))
        payments = await session.execute(select(Payment.id, Payment.amount).where(Payment.client_id == client_id))
        return (document.total, document.amount_paid, document.balance_due), lines.all(), payments.all()


def test_refused_edit_preserves_payment_and_allocations(erp_client, paid_document):
    client_id, document_id, payment_id = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    assert before == ((50, 35, 15), [(20, 0), (15, 15)], [(payment_id, 35)])
    endpoint = f"/operations/payments/{payment_id}/edit"
    page = erp_client.get(endpoint)
    assert page.status_code == 200
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert csrf is not None
    response = erp_client.post(endpoint, data={
        "csrf_token": csrf.group(1), "client_id": client_id, "payment_type": "versement", "amount": "5",
        "sale_link": "finished:invalid",
    })
    assert response.status_code == 422
    assert "Identifiant de créance invalide" in response.text
    assert erp_client.portal.call(balances, client_id, document_id) == before


def test_edit_then_cancel_payment_via_api(erp_client, paid_document):
    client_id, document_id, payment_id = paid_document
    response = erp_client.put(f"/api/v1/payments/{payment_id}", json={
        "client_id": client_id, "payment_type": "versement", "amount": "12", "payment_date": date.today().isoformat(),
    })
    assert response.status_code == 200
    replacement = response.json()["data"]["id"]
    assert erp_client.portal.call(balances, client_id, document_id) == ((50, 12, 38), [(12, 8), (0, 30)], [(replacement, 12)])
    endpoint = f"/api/v1/payments/{replacement}"
    assert erp_client.delete(endpoint).status_code == 200
    assert erp_client.delete(endpoint).status_code == 404
    assert erp_client.portal.call(balances, client_id, document_id) == ((50, 0, 50), [(0, 20), (0, 30)], [])


def test_repeated_cancellation_does_not_restore_debt_twice(erp_client, paid_document):
    client_id, document_id, payment_id = paid_document

    async def cancel_twice():
        async with unit_of_work() as reader:
            cached = await reader.get(Payment, payment_id)
            assert cached.amount == 35
            async with unit_of_work() as writer:
                assert await PaymentsService(writer).delete_payment_by_id(payment_id)
            return await PaymentsService(reader).delete_payment_by_id(payment_id)

    repeated = erp_client.portal.call(cancel_twice)
    assert erp_client.portal.call(balances, client_id, document_id) == ((50, 0, 50), [(0, 20), (0, 30)], [])
    assert repeated is False


@pytest.mark.parametrize("via_api_service", [False, True])
def test_cancellation_keeps_later_payment(erp_client, paid_document, via_api_service):
    client_id, document_id, payment_id = paid_document

    async def cancel_after_payment():
        async with unit_of_work() as reader:
            cached_lines = (await reader.scalars(select(Sale).where(Sale.document_id == document_id))).all()
            assert sum(line.amount_paid for line in cached_lines) == 35
            async with unit_of_work() as writer:
                later = await PaymentsService(writer).create_payment_record(client_id, 10, date.today(), "second")
            if via_api_service:
                assert await delete_payment_by_id(payment_id, db=reader)
            else:
                assert await PaymentsService(reader).delete_payment_by_id(payment_id)
            return later

    later_id = erp_client.portal.call(cancel_after_payment)
    assert erp_client.portal.call(balances, client_id, document_id) == ((50, 10, 40), [(0, 20), (10, 20)], [(later_id, 10)])


@pytest.mark.parametrize("damage", ["unreadable", "excess"])
def test_inconsistent_allocation_blocks_deletion(erp_client, paid_document, damage):
    client_id, document_id, payment_id = paid_document

    async def damage_allocation():
        async with unit_of_work() as session:
            payment = await session.get(Payment, payment_id)
            allocations = json.loads(payment.allocation_meta)
            allocations[0]["amount"] = "19"
            allocations[1]["amount"] = "16"
            payment.allocation_meta = "invalid-json{" if damage == "unreadable" else json.dumps(allocations)

    erp_client.portal.call(damage_allocation)
    before = erp_client.portal.call(balances, client_id, document_id)
    response = erp_client.delete(f"/api/v1/payments/{payment_id}")
    assert response.status_code == 409
    assert erp_client.portal.call(balances, client_id, document_id) == before
