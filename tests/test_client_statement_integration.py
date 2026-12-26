from datetime import date, timedelta
from html import unescape
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.api.v1.clients import _fetch_client_history
from app.core.async_db import get_async_sessionmaker
from app.core.models import Client, ClientHistory, FinishedProduct, Payment, RawMaterial
from app.core.uow import unit_of_work
from app.modules.clients.service import ClientService
from app.modules.payments.service import PaymentsService
from app.modules.sales.commands import SalesCommands
from app.web.deps import templates


pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def statement(erp_client):
    async def read_statement():
        async with get_async_sessionmaker()() as session:
            marker = uuid4().hex
            customer = Client(name=marker, opening_credit=40)
            product = FinishedProduct(name=marker, stock_qty=10, avg_cost=3)
            session.add_all([customer, product])
            await session.flush()
            today = date.today()
            for position, amount in enumerate([25, 15]):
                session.add(ClientHistory(
                    client_id=customer.id, operation_date=today - timedelta(days=position),
                    designation=f"Archive {position}", montant_achat=amount,
                    solde_cumule=25 if position == 0 else 40, ordre_import=position, source="import_excel",
                ))
            await session.flush()
            sales = SalesCommands(session)
            yesterday = today - timedelta(days=2)
            await sales.create_sale_record(
                customer.id, "finished", product.id, 2, "kg", 30, "credit", yesterday, "", amount_paid_input=10
            )
            await sales.create_sale_record(customer.id, "finished", product.id, 1, "kg", 12, "cash", today, "")
            await session.flush()
            service = ClientService(session)
            detail = await service.get_client_detail_context(customer.id)
            pages = [await service.get_history_page_context(customer.id, page, 2) for page in (1, 2, 3)]
            api = [await _fetch_client_history(customer.id, page, 2, session) for page in (1, 2, 3)]
            return detail, pages, api

    return erp_client.portal.call(read_statement)


def test_balance_includes_unrefreshed_sales_and_partial_payment(statement):
    detail, pages, _ = statement
    assert detail["client_balance"] == 40 + 60 - 10
    assert [page["client_balance"] for page in pages] == [90, 90, 90]


def test_opening_precedes_backdated_operations(statement):
    detail, _, _ = statement
    assert [row["running_balance"] for row in detail["timeline"]] == [40, 100, 90, 90]


def test_web_and_api_preserve_archive_order_across_pages(statement):
    _, pages, api = statement
    expected = [25, 40, 100, 90, 90]
    assert [row["solde_cumule"] for rows, _ in api for row in rows] == expected
    assert [row["solde_cumule"] for page in pages for row in page["history"]] == expected


def test_printed_statement_preserves_payment_between_same_day_sales(erp_client):
    async def read_statement():
        async with get_async_sessionmaker()() as session:
            marker = uuid4().hex
            customer = Client(name=marker)
            product = FinishedProduct(name=marker, stock_qty=10, avg_cost=3)
            session.add_all([customer, product])
            await session.flush()
            sales = SalesCommands(session)
            for price, paid in [(60, 10), (25, 0)]:
                await sales.create_sale_record(
                    customer.id, "finished", product.id, 1, "kg", price, "credit", date.today(), "",
                    amount_paid_input=paid,
                )
            await session.flush()
            detail = await ClientService(session).get_client_detail_context(customer.id)
            history, _ = await _fetch_client_history(customer.id, 1, 10, session)
            return history, detail["timeline"]

    history, timeline = erp_client.portal.call(read_statement)
    assert [row["solde_cumule"] for row in history] == [60, 50, 75]
    assert [row["running_balance"] for row in timeline] == [60, 50, 75]


def test_advance_precedes_raw_sale_and_can_leave_a_credit(erp_client):
    async def read_statement():
        async with get_async_sessionmaker()() as session:
            marker = uuid4().hex
            customer = Client(name=marker)
            material = RawMaterial(name=marker, stock_qty=10, avg_cost=3)
            session.add_all([customer, material])
            await session.flush()
            await PaymentsService(session).create_payment_record(
                customer.id, 50, date.today(), marker, payment_type="avance"
            )
            await SalesCommands(session).create_sale_record(
                customer.id, "raw", material.id, 2, "kg", 15, "credit", date.today(), ""
            )
            await session.flush()
            service = ClientService(session)
            detail = await service.get_client_detail_context(customer.id)
            page = await service.get_history_page_context(customer.id)
            return detail, page

    detail, page = erp_client.portal.call(read_statement)
    assert [row["event_type"] for row in detail["timeline"]] == ["advance", "sale_raw"]
    assert [row["running_balance"] for row in detail["timeline"]] == [-50, -20]
    assert [row["solde_cumule"] for row in page["history"]] == [-50, -20]
    assert page["client_balance"] == detail["client_balance"] == -20


def test_print_and_share_separate_opening_purchases_and_advances(erp_client):
    async def create():
        async with unit_of_work() as session:
            customer = Client(name=uuid4().hex, opening_credit=40)
            session.add(customer)
            await session.flush()
            session.add(Payment(client_id=customer.id, payment_type="avance", amount=15, payment_date=date.today()))
            return customer.id

    async def cleanup(client_id):
        async with unit_of_work() as session:
            await session.execute(delete(Payment).where(Payment.client_id == client_id))
            await session.execute(delete(Client).where(Client.id == client_id))

    client_id = erp_client.portal.call(create)
    try:
        response = erp_client.get(f"/contacts/clients/{client_id}/print-history")
        assert response.status_code == 200
        rendered = unescape(response.text)
        for label, amount in [("Crédit initial", 40), ("Achats à crédit", 0), ("Avances", 15), ("Solde actuel", 25)]:
            formatted = templates.env.filters["money"](amount)
            assert f"<td>{label}</td><td>{formatted}</td>" in rendered
            assert f"'{label} : ' + \"{formatted}\"" in rendered
    finally:
        erp_client.portal.call(cleanup, client_id)
