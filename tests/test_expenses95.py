from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import Request
from pydantic import ValidationError

from app.core import events
from app.core.async_db import get_async_sessionmaker
from app.core.database import query_db
from app.core.models import Expense
from app.modules.expenses import repository, service, web
from app.modules.expenses.schemas import ExpenseCreateSchema
from app.web.deps import format_money

API = "/api/v1/expenses"


@pytest.fixture
def form(erp_client):
    page = erp_client.get("/expenses/new")
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert token
    return {
        "csrf_token": token.group(1),
        "date": "2026-03-15",
        "category": "transport",
        "description": f"Taxi-{uuid4().hex}",
        "amount": "1 234,50",
        "payment_method": "cash",
    }


@pytest.fixture
def expense_id(erp_client, form):
    response = erp_client.post(API, json=form)
    assert response.status_code == 201
    identifier = response.json()["data"]["id"]
    try:
        yield identifier
    finally:
        erp_client.delete(f"{API}/{identifier}")


def test_correct_expense_and_trace_changes(erp_client, form, expense_id):
    changes = []
    events.on("*.expense", changes.append)
    try:
        created = erp_client.post("/expenses/new", data={**form, "amount": "5,75"})
        assert created.status_code == 303
        assert changes[0].action == "create"
        second_id = changes[0].entity_id
        try:
            page = erp_client.get("/expenses", params={"q": form["description"]})
            assert page.status_code == 200
            assert page.text.count(format_money("1240.25")) == 2
            path = f"/expenses/{second_id}/edit"
            assert form["description"] in erp_client.get(path).text
            corrected = {**form, "category": "maintenance", "payment_method": "cheque", "amount": "15,25"}
            result = erp_client.post(path, data=corrected)
            assert result.status_code == 303 and result.headers["location"] == "/expenses"
            saved = erp_client.get(f"{API}/{second_id}").json()["data"]
            assert (saved["amount"], saved["category"], saved["payment_method"]) == (15.25, "maintenance", "cheque")
            assert erp_client.get(f"{API}/{expense_id}").json()["data"]["amount"] == 1234.5
        finally:
            deleted = erp_client.post(f"/expenses/{second_id}/delete", data=form)
        assert deleted.status_code == 303
        assert erp_client.get(f"{API}/{second_id}").status_code == 404
        assert [event.action for event in changes] == ["create", "update", "delete"]
        assert changes[1].before["amount"] == Decimal("5.75")
        assert changes[1].after["amount"] == changes[2].before["amount"] == Decimal("15.25")
        logs = query_db(
            "SELECT action, details FROM activity_logs WHERE entity_type = 'expense' AND entity_id = %s ORDER BY id",
            (second_id,),
        )
        assert [row["action"] for row in logs] == ["create_expense", "update_expense", "delete_expense"]
        assert logs[1]["details"] == f"maintenance: {form['description']} (15.25)"
    finally:
        events.off("*.expense", changes.append)


def test_bad_amount_keeps_form_and_original_record(erp_client, form, expense_id):
    invalid = {**form, "amount": "12,3,4"}
    for path in ("/expenses/new", f"/expenses/{expense_id}/edit"):
        page = erp_client.post(path, data=invalid)
        assert page.status_code == 200
        assert "Le montant doit être un nombre valide" in page.text
        assert 'value="12,3,4"' in page.text
        assert f'{path}"' in page.text
    rows = erp_client.get(API, params={"q": form["description"]}).json()["data"]
    assert [(row["id"], row["amount"]) for row in rows] == [(expense_id, 1234.5)]


@pytest.mark.parametrize("editing", [False, True])
def test_failed_save_rolls_back_and_logs(erp_client, form, expense_id, editing, monkeypatch, app_caplog):
    def fail_publish(event):
        raise RuntimeError("internal failure")

    monkeypatch.setattr(service, "emit", fail_publish)
    path = f"/expenses/{expense_id}/edit" if editing else "/expenses/new"
    response = erp_client.post(path, data={**form, "amount": "99.25"})
    assert response.status_code == 200
    assert 'value="99.25"' in response.text and f'{path}"' in response.text
    assert "internal failure" not in response.text
    expected = f"Expense correction failed: id={expense_id}" if editing else "Expense creation failed"
    assert expected in app_caplog.messages
    rows = erp_client.get(API, params={"q": form["description"]}).json()["data"]
    assert [(row["id"], row["amount"]) for row in rows] == [(expense_id, 1234.5)]


def test_missing_correction(erp_client, form, expense_id, monkeypatch):
    path = f"/expenses/{expense_id}/edit"
    with monkeypatch.context() as scoped:

        async def disappeared(*args, **kwargs):
            return False

        scoped.setattr(web, "modify_expense", disappeared)
        assert erp_client.post(path, data=form).status_code == 303
        assert "Dépense introuvable" in erp_client.get("/expenses").text
    assert erp_client.delete(f"{API}/{expense_id}").status_code == 200
    response = erp_client.post(path, data=form)
    assert response.status_code == 303 and response.headers["location"] == "/expenses"
    assert erp_client.put(f"{API}/{expense_id}", json=form).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "arguments"),
    [
        (web.expenses_page, ()),
        (web.new_expense_page, ()),
        (web.new_expense_submit, ()),
        (web.edit_expense_page, (1,)),
        (web.edit_expense_submit, (1,)),
        (web.delete_expense_route, (1,)),
    ],
)
async def test_anonymous_expense_routes_redirect_before_db_access(route, arguments):
    response = await route(Request({"type": "http", "session": {}, "headers": []}), *arguments)
    assert response.status_code == 303 and response.headers["location"] == "/login"


@pytest.mark.asyncio
async def test_unassigned_id_prevents_creation_event(monkeypatch):
    async def missing_id(repo, entity):
        return entity

    monkeypatch.setattr(repository.ExpenseRepository, "create", missing_id)
    async with get_async_sessionmaker()() as session:
        with pytest.raises(RuntimeError, match="sans identifiant"):
            await service.add_expense(session, datetime.now(), "general", None, 10)


@pytest.mark.asyncio
async def test_correct_date_moves_expense_between_reporting_periods():
    marker = uuid4().hex
    async with get_async_sessionmaker()() as session:
        original = datetime(2026, 3, 31, 23, 59)
        corrected = datetime(2026, 4, 1, 9)
        identifier = await repository.create_expense(session, None, "general", marker, 10)
        entry = await repository.get_expense_by_id(session, identifier)
        assert entry.date == date.today()
        await repository.update_expense(session, identifier, original, "general", marker, 10)
        filters = {"q": marker, "date_from": original, "date_to": original.date()}
        assert await service.list_expenses(session, filters) == [entry]
        await repository.update_expense(session, identifier, corrected, "general", marker, 10)
        assert await service.list_expenses(session, filters) == []
        unbounded = {"q": marker, "date_from": "  ", "date_to": "invalid"}
        assert await service.list_expenses(session, unbounded) == [entry]
        assert entry.date == corrected.date()


def test_optional_description_and_decimal_inputs():
    for amount in ("10.25", Decimal("10.25")):
        entry = Expense.model_validate({"date": date.today(), "amount": amount})
        payload = ExpenseCreateSchema.model_validate(entry.model_dump())
        assert payload.amount == Decimal("10.25") and payload.description is None
    for fields in ({}, {"amount": ""}):
        with pytest.raises(ValidationError, match="amount"):
            ExpenseCreateSchema.model_validate({"date": date.today(), **fields})
