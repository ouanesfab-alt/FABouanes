import asyncio
import json
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.exceptions import ValidationError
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


@pytest.fixture(scope="module")
def mobile_headers(erp_client, erp_credentials):
    login = erp_client.post("/api/mobile/v1/auth/token", json=erp_credentials)
    assert login.status_code == 200
    return {"Authorization": "Bearer " + login.json()["access_token"]}


@pytest.mark.parametrize("invalid", [
    {"amount": "5.125"}, {"payment_date": "2026-02-30"}, {"payment_date": "2999-01-01"},
    {"sale_id": 1, "raw_sale_id": 2}, {"sale_kind": "raw", "sale_id": 1},
    {"payment_type": "avance", "sale_id": 1},
])
def test_mobile_invalid_payment_never_reallocates_debt(erp_client, paid_document, mobile_headers, invalid):
    client_id, document_id, _ = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    response = erp_client.post("/api/mobile/v1/payments", headers=mobile_headers, json={
        "client_id": client_id, "payment_date": date.today().isoformat(), "amount": "5.00", **invalid,
    })
    assert response.status_code == 422
    assert erp_client.portal.call(balances, client_id, document_id) == before


def test_mobile_advance_keeps_invoice_allocation_unchanged(erp_client, paid_document, mobile_headers):
    client_id, document_id, _ = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    response = erp_client.post("/api/mobile/v1/payments", headers=mobile_headers, json={
        "client_id": client_id, "payment_date": date.today().isoformat(), "amount": "5", "payment_type": "avance",
    })
    assert response.status_code == 200
    assert response.json()["payment"]["payment_type"] == "avance"
    totals, lines, payments = erp_client.portal.call(balances, client_id, document_id)
    assert (totals, lines) == before[:2]
    assert (response.json()["payment_id"], 5) in payments


def test_mobile_missing_target_does_not_fall_back_to_fifo(erp_client, paid_document, mobile_headers):
    client_id, document_id, _ = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    response = erp_client.post("/api/mobile/v1/payments", headers=mobile_headers, json={
        "client_id": client_id, "payment_date": date.today().isoformat(), "amount": "5", "sale_id": 2147483647,
    })
    assert response.status_code == 400
    assert erp_client.portal.call(balances, client_id, document_id) == before


@pytest.mark.parametrize("fmt", ["csv", "xlsx", ""])
def test_invalid_operation_date_never_returns_unfiltered_history(erp_client, fmt):
    response = erp_client.get("/operations", params={"date": "2026-02-30", "format": fmt})
    assert response.status_code == 422
    assert "content-disposition" not in response.headers


def test_csv_and_excel_reconcile_invoice_zeros_and_amounts(erp_client, paid_document):
    import csv
    import io
    from openpyxl import load_workbook

    client_id, _, _ = paid_document

    async def client_name():
        async with unit_of_work() as session:
            return await session.scalar(select(Client.name).where(Client.id == client_id))

    filters = {"name": erp_client.portal.call(client_name), "type": "sale", "page_size": "1"}
    csv_response = erp_client.get("/operations", params={**filters, "format": "csv"})
    assert csv_response.status_code == 200
    csv_rows = list(csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")), delimiter=";"))
    expected = [(20, 20, 0), (30, 15, 15)]
    assert sorted(tuple(Decimal(row[key]) for key in ("TOTAL", "PAID", "DUE")) for row in csv_rows) == expected

    excel = erp_client.get("/operations", params={**filters, "format": "xlsx"})
    assert excel.status_code == 200
    workbook = load_workbook(io.BytesIO(excel.content))
    rows = list(workbook.active.iter_rows(min_row=2, values_only=True))
    assert sorted(row[7:10] for row in rows) == expected
    assert sum(row[7] for row in rows) == sum(row[8] + row[9] for row in rows)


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


@pytest.mark.parametrize("fail_recalc", [True, False])
def test_direct_allocation_reports_only_committed_amount(erp_client, paid_document, monkeypatch, fail_recalc):
    from app.modules.payments.service import apply_payment_to_entry
    from app.modules.sales.service import SalesService

    client_id, document_id, _ = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)

    async def allocate():
        async with unit_of_work() as session:
            row_id = await session.scalar(select(Sale.id).where(Sale.document_id == document_id, Sale.balance_due > 0))
            return await apply_payment_to_entry("finished", row_id, 30, db=session)

    async def interrupted(self, document_id):
        raise TypeError("recalculation failed")

    if fail_recalc:
        monkeypatch.setattr(SalesService, "recalc_sale_document_totals", interrupted)
        with pytest.raises(TypeError, match="recalculation failed"):
            erp_client.portal.call(allocate)
        assert erp_client.portal.call(balances, client_id, document_id) == before
    else:
        assert erp_client.portal.call(allocate) == 15
        assert erp_client.portal.call(balances, client_id, document_id)[:2] == ((50, 50, 0), [(20, 0), (30, 0)])


async def balances(client_id, document_id):
    async with unit_of_work() as session:
        document = await session.get(SaleDocument, document_id)
        lines = await session.execute(select(Sale.amount_paid, Sale.balance_due)
                                      .where(Sale.document_id == document_id).order_by(Sale.id))
        payments = await session.execute(select(Payment.id, Payment.amount).where(Payment.client_id == client_id))
        return (document.total, document.amount_paid, document.balance_due), lines.all(), payments.all()


@pytest.mark.parametrize("reference", ["finished", "finished:invalid"])
def test_refused_edit_preserves_payment_and_allocations(erp_client, paid_document, reference):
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
        "sale_link": reference,
    })
    assert response.status_code == 422
    assert "Identifiant de créance invalide" in response.text
    assert erp_client.portal.call(balances, client_id, document_id) == before


@pytest.mark.parametrize("method", ["post", "put"])
def test_missing_link_separator_never_triggers_fifo(erp_client, paid_document, method):
    client_id, document_id, payment_id = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    endpoint = "/api/v1/payments" + (f"/{payment_id}" if method == "put" else "")
    response = erp_client.request(method, endpoint, json={
        "client_id": client_id, "amount": "5.01", "sale_link": "finished",
    })
    assert response.status_code == 400
    assert erp_client.portal.call(balances, client_id, document_id) == before


@pytest.mark.parametrize("endpoint", ["/operations/sales/new", "/sales/new"])
def test_credit_refusal_preserves_submitted_lines_without_stock_change(erp_client, paid_document, endpoint, monkeypatch):
    from app.modules.sales import web

    client_id, document_id, payment_id = paid_document

    async def set_limit():
        async with unit_of_work() as session:
            customer = await session.get(Client, client_id)
            customer.credit_limit = Decimal("25.00")
            return await session.scalar(select(Sale.finished_product_id).where(Sale.document_id == document_id))

    product_id = erp_client.portal.call(set_limit)

    async def persisted_state():
        async with unit_of_work() as session:
            product = await session.get(FinishedProduct, product_id)
            movements = await session.scalars(select(StockMovement.id).where(
                StockMovement.item_kind == "finished", StockMovement.item_id == product_id
            ).order_by(StockMovement.id))
            sales = await session.scalars(select(Sale.id).where(Sale.client_id == client_id).order_by(Sale.id))
            return product.stock_qty, movements.all(), sales.all(), await PaymentsService(session).get_client_balance(client_id)

    before = erp_client.portal.call(persisted_state)
    assert before[-1] == 15
    page = erp_client.get("/operations/new?mode=vente")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert csrf is not None
    fields = {
        "client_id": str(client_id), "sale_type": "credit", "sale_date": date.today().isoformat(),
        "notes": "Bon d'essai & devis", "print_after": "1",
    }
    key = f"finished:{product_id}"
    rendered = {}
    build_context = web.template_context

    def observe_context(request, **context):
        rendered.update(context)
        return build_context(request, **context)

    monkeypatch.setattr(web, "template_context", observe_context)
    response = erp_client.post(endpoint, data={
        **fields, "csrf_token": csrf.group(1), "item_key[]": [key, key], "unit[]": ["kg", "kg"],
        "unit_price[]": ["5,00", "5,01"], "quantity[]": ["1", "1"], "custom_item_name[]": ["", ""],
    })
    assert erp_client.portal.call(persisted_state) == before
    assert response.status_code == 422
    assert rendered["mode"] == "vente"
    assert "Plafond" in rendered["errors"]["form"]
    assert rendered["submitted"] == {
        **fields, "mode": "vente", "allow_overlimit": "",
        "lines": [
            {"item_key": key, "quantity": "1", "unit": "kg", "unit_price": price, "custom_item_name": ""}
            for price in ["5,00", "5,01"]
        ],
    }


def test_equal_payments_on_distinct_sales_are_not_duplicates(erp_client, paid_document, monkeypatch):
    from app.modules.payments import service

    client_id, document_id, payment_id = paid_document
    assert erp_client.delete(f"/api/v1/payments/{payment_id}").status_code == 200

    async def sale_ids():
        async with unit_of_work() as session:
            return (await session.scalars(select(Sale.id).where(Sale.document_id == document_id).order_by(Sale.id))).all()

    first, second = erp_client.portal.call(sale_ids)
    instant = service._now()
    monkeypatch.setattr(service, "_now", lambda: instant)
    payload = {"client_id": client_id, "amount": "5", "sale_link": f"finished:{first}"}
    endpoint = "/api/v1/payments"
    assert erp_client.post(endpoint, json=payload).status_code == 201
    assert erp_client.post(endpoint, json=payload).status_code == 400
    payload["sale_link"] = f"finished:{second}"
    assert erp_client.post(endpoint, json=payload).status_code == 201
    totals, lines, payments = erp_client.portal.call(balances, client_id, document_id)
    assert totals == (50, 10, 40)
    assert lines == [(5, 15), (5, 25)]
    assert len(payments) == 2


def test_opening_credit_reconciles_with_history_after_edit_and_cancellation(erp_client, paid_document):
    client_id, document_id, payment_id = paid_document
    contact = f"/api/v1/clients/{client_id}"
    name = uuid4().hex
    assert erp_client.put(contact, json={"name": name, "opening_credit": "7,03", "notes": "Solde"}).status_code == 200
    assert erp_client.put(contact, json={"name": name + " bis"}).status_code == 200

    async def read_account():
        async with unit_of_work() as session:
            client = await session.get(Client, client_id)
            return client.opening_credit, client.notes, await PaymentsService(session).get_client_balance(client_id)

    def reconcile(expected, count):
        opening, notes, balance = erp_client.portal.call(read_account)
        assert (opening, notes) == (Decimal("7.03"), "Solde")
        totals, lines, payments = erp_client.portal.call(balances, client_id, document_id)
        assert len(payments) == count
        assert totals[1] == sum(paid for paid, due in lines) == sum(amount for identifier, amount in payments)
        assert totals[2] == sum(due for paid, due in lines) == Decimal(expected) - opening
        assert Decimal(str(balance)) == Decimal(expected)
        summary = erp_client.get(contact).json()["data"]["summary"]
        assert Decimal(str(summary["current_balance"])) == Decimal(expected)
        rows = erp_client.get(contact + "/history").json()["data"]["rows"]
        assert Decimal(str(rows[-1]["solde_cumule"])) == Decimal(expected)
        assert sum(Decimal(str(row["montant_verse"])) for row in rows) == totals[1]

    reconcile("22.03", 1)
    edited = erp_client.put(f"/api/v1/payments/{payment_id}", json={"client_id": client_id, "amount": "12,51"})
    assert edited.status_code == 200
    reconcile("44.52", 1)
    endpoint = f"/api/v1/payments/{edited.json()['data']['id']}"
    assert erp_client.delete(endpoint).status_code == 200
    assert erp_client.delete(endpoint).status_code == 404
    reconcile("57.03", 0)


def test_concurrent_duplicate_payment_applies_only_once(erp_client, paid_document):
    client_id, document_id, payment_id = paid_document

    async def submit_twice():
        ready = asyncio.Barrier(2)

        async def submit():
            async with unit_of_work() as session:
                await session.connection()
                await ready.wait()
                return await PaymentsService(session).create_payment_record(client_id, 5, date.today(), "simultaneous")

        return await asyncio.wait_for(asyncio.gather(submit(), submit(), return_exceptions=True), timeout=10)

    results = erp_client.portal.call(submit_twice)
    assert sum(isinstance(result, int) for result in results) == 1, results
    assert sum(isinstance(result, ValidationError) and "identique" in str(result) for result in results) == 1, results
    totals, lines, payments = erp_client.portal.call(balances, client_id, document_id)
    assert totals == (50, 40, 10)
    assert lines == [(20, 0), (20, 10)]
    assert (payment_id, 35) in payments
    assert sorted(amount for identifier, amount in payments) == [5, 35]


@pytest.mark.parametrize("interrupt", [True, False])
def test_edit_publication_follows_transaction(erp_client, paid_document, monkeypatch, interrupt):
    from app.modules.payments import service

    client_id, document_id, payment_id = paid_document
    before = erp_client.portal.call(balances, client_id, document_id)
    publications = []
    for channel in ("emit", "log_activity", "audit_event", "mark_backup_needed", "invalidate_cache_domains"):
        monkeypatch.setattr(service, channel, lambda *args, name=channel, **kwargs: publications.append(name))

    async def edit():
        async with unit_of_work() as session:
            replacement = await service.edit_payment_from_form(
                payment_id, {"client_id": client_id, "amount": "12.50"}, db=session
            )
            if interrupt:
                raise RuntimeError("interruption avant commit")
            assert publications == []
            return replacement

    if interrupt:
        with pytest.raises(RuntimeError, match="interruption avant commit"):
            erp_client.portal.call(edit)
        assert erp_client.portal.call(balances, client_id, document_id) == before
        assert publications == []
    else:
        replacement = erp_client.portal.call(edit)
        assert sorted(publications) == ["audit_event", "emit", "invalidate_cache_domains", "log_activity", "mark_backup_needed"]
        totals, lines, payments = erp_client.portal.call(balances, client_id, document_id)
        assert totals == (50, 12.5, 37.5)
        assert lines == [(12.5, 7.5), (0, 30)]
        assert payments == [(replacement, 12.5)]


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
