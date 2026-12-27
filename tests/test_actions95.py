from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import async_db, audit, config, events, uow
from app.core.models import Expense, FinishedProduct, RawMaterial, Sale
from app.core.models_pkg.production import ProductionBatch, SavedRecipe
from app.modules.assistant import tool_actions as actions
from app.modules.assistant import tool_actions_catalog, tool_actions_contacts
from app.modules.assistant.tool_actions_admin import handle_admin
from app.modules.clients.service import ClientService

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def sessions(monkeypatch, tmp_path):
    monkeypatch.setattr(actions, "_agent_log_dir", lambda: tmp_path)
    monkeypatch.setattr(events, "_trigger_local_handlers", lambda event: None)
    try:
        async with async_db.get_async_engine().connect() as connection:
            await connection.begin()
            factory = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(async_db, "get_async_sessionmaker", lambda: factory)
            monkeypatch.setattr(uow, "get_async_sessionmaker", lambda: factory)
            yield factory
    finally:
        await async_db.dispose_current_loop_engine()


async def run(action, **params):
    result = await actions.execute_tool_action(action, params)
    assert "error" not in result, result
    return result


async def product(category, stock=0):
    created = await run("add_product", category=category, name=uuid4().hex, stock_qty=stock, cost=5, price=20)
    return created["product_id"]


async def test_batch_expense_edit_and_partial_results(sessions):
    batch = await run(
        "batch_execute_actions",
        actions=[
            {"name": "add_expense", "args": {"category": "essence", "amount": "12,50", "payment_method": "ccp"}},
            {"name": "add_expense", "args": {"category": "general", "amount": 3}},
        ],
    )
    first, second = [entry["result"]["expense_id"] for entry in batch["results"]]
    edit = {"name": "modify_expense", "args": {"expense_id": first, "category": "gaz", "amount": 4}}
    remove = {"name": "delete_expense", "args": {"expense_id": second}}
    denied = await actions.execute_tool_action(
        "batch_execute_actions", {"actions": [edit, {"name": "delete_app_user"}, remove]}
    )
    assert len(denied["partial_results"]) == 1
    assert "delete_app_user" in denied["error"]
    failed = await actions.execute_tool_action("batch_execute_actions", {"actions": [{"name": "unknown"}, remove]})
    assert "Action inconnue" in failed["partial_results"][0]["result"]["error"]
    async with sessions() as session:
        expense = await session.get(Expense, first)
        assert (expense.amount, expense.category, expense.payment_method) == (4, "energie", "virement")
        assert (await session.get(Expense, second)).category == "general"


async def test_contact_partial_edit_and_partial_sale_payment(sessions):
    created = await run("add_client", name=uuid4().hex, address="Oran", notes="Initial", opening_credit=15)
    client_id = created["client_id"]
    await run("modify_client", client_id=client_id, phone="0550-123-456")
    async with sessions() as session:
        client = await ClientService(session).get_client(client_id)
        assert (client.address, client.notes, client.opening_credit) == ("Oran", "Initial", 15)
    finished = await product("finished", 8)
    sale = await run("add_sale", client_id=client_id, item_id=finished, quantity=2, unit_price=20, amount_paid=12)
    status = await run("get_payment_status", client_id=client_id)
    assert [payment["amount"] for payment in status["payments"]] == [12]
    async with sessions() as session:
        row = await session.get(Sale, sale["sale_id"])
        assert (row.amount_paid, row.balance_due) == (12, 28)
        assert (await session.get(FinishedProduct, finished)).stock_qty == 6
    payment = await run("add_payment", client_id=client_id, amount=8)
    async with sessions() as session:
        assert (await session.get(Sale, sale["sale_id"])).balance_due == 20
    await run("delete_operation", tx_kind="payment", tx_id=payment["payment_id"])
    async with sessions() as session:
        assert (await session.get(Sale, sale["sale_id"])).balance_due == 28


async def test_purchase_reversal_restores_valuation(sessions):
    raw = await product("raw", 10)
    purchase = await run("add_purchase", raw_material_id=raw, quantity=10, unit_price=9)
    async with sessions() as session:
        material = await session.get(RawMaterial, raw)
        assert (material.stock_qty, material.avg_cost) == (20, 7)
    await run("delete_operation", tx_kind="purchase", tx_id=purchase["purchase_id"])
    async with sessions() as session:
        material = await session.get(RawMaterial, raw)
        assert (material.stock_qty, material.avg_cost) == (10, 5)


async def test_recipe_stock_cost_and_reversal(sessions):
    finished = await product("finished")
    raw = await product("raw")
    params = {"finished_product_id": finished, "quantity": 3}
    missing = await actions.execute_tool_action("add_production_batch", {**params, "finished_product_id": -1})
    assert "introuvable" in missing["error"]
    assert "Aucune recette" in (await actions.execute_tool_action("add_production_batch", params))["error"]
    invalid = await actions.execute_tool_action("create_recipe", {"finished_product_id": finished, "items": []})
    assert "Impossible" in invalid["error"]
    async with sessions.begin() as session:
        session.add(SavedRecipe(finished_product_id=finished, name="Empty"))
    assert "aucune matière" in (await actions.execute_tool_action("add_production_batch", params))["error"]
    recipe = await run(
        "create_recipe", finished_product_id=finished, name="Blend", items=[{"raw_material_id": raw, "quantity": 4}]
    )
    saved = next(row for row in (await run("list_recipes"))["recipes"] if row["id"] == recipe["recipe_id"])
    assert saved["items"][0]["raw_material_id"] == raw
    assert "Stock insuffisant" in (await actions.execute_tool_action("add_production_batch", params))["error"]
    await run("modify_product", category="raw", product_id=raw, name=uuid4().hex, stock_qty=10, alert_threshold=2)
    batch_id = (await run("add_production_batch", **params))["batch_id"]
    async with sessions() as session:
        batch = await session.get(ProductionBatch, batch_id)
        assert (batch.production_cost, batch.waste_quantity, batch.yield_rate) == (20, 1, 75)
        material = await session.get(RawMaterial, raw)
        assert (material.stock_qty, material.alert_threshold) == (6, 2)
        assert (await session.get(FinishedProduct, finished)).stock_qty == 3
    await run("delete_production", batch_id=batch_id)
    async with sessions() as session:
        assert (await session.get(RawMaterial, raw)).stock_qty == 10
        assert (await session.get(FinishedProduct, finished)).stock_qty == 0
    assert "introuvable" in (await actions.execute_tool_action("delete_production", {"batch_id": batch_id}))["error"]


async def test_absent_records_and_admin_guard(sessions):
    assert "administrateurs" in (await handle_admin("delete_app_user", {}, sessions))["error"]
    for action in ("delete_app_user", "change_app_user_password"):
        args = {"username": uuid4().hex, "new_password": "8392"}
        assert "introuvable" in (await actions.execute_tool_action(action, args, "admin"))["error"]
    for action, category in (("modify_product", "finished"), ("modify_product", "raw"), ("delete_product", "raw")):
        result = await actions.execute_tool_action(action, {"product_id": -1, "category": category})
        assert "introuvable" in result["error"]
    assert "introuvable" in (await actions.execute_tool_action("modify_client", {"client_id": -1}))["error"]


async def test_import_mixed_workbooks(sessions, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_actions_catalog, "BASE_DIR", tmp_path)
    monkeypatch.setattr(tool_actions_contacts, "BASE_DIR", tmp_path)
    path = tmp_path / "import.xlsx"
    action = "import_bulk_products_excel"
    denied = await actions.execute_tool_action(action, {"filepath": str(tmp_path.parent / "outside.xlsx")})
    assert "interdit" in denied["error"]
    assert "lecture" in (await actions.execute_tool_action(action, {"filepath": str(path)}))["error"]
    name = uuid4().hex
    for target, column, invalid in ((action, "prix", 10**18), ("import_bulk_clients_excel", "solde", -2)):
        book = Workbook()
        book.active.append(["Nom", column])
        book.active.append([uuid4().hex, invalid])
        book.active.append([name, 12])
        book.active.append([name.upper(), 12])
        book.save(path)
        book.close()
        result = await run(target, filepath=str(path))
        assert "1/3" in result["message"] and "1 doublon" in result["message"]
    async with sessions() as session:
        row = await session.scalar(select(FinishedProduct).where(FinishedProduct.name == name))
        assert row.sale_price == Decimal("12")


async def test_failure_redaction_and_unwritable_audit_files(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("FAB_TESTING", raising=False)
    monkeypatch.setattr(config, "APP_DATA_DIR", tmp_path)

    def unavailable(payload):
        raise ValueError("unavailable")

    monkeypatch.setattr(audit, "sanitize_payload", unavailable)
    result = await actions.execute_tool_action("delete_product", {"product_id": "invalid", "token": "private"})
    assert "error" in result
    failures = tmp_path / "logs" / "agent_failures.jsonl"
    record = json.loads(failures.read_text(encoding="utf-8"))
    assert record["parameters"] == {"product_id": "invalid", "token": "***REDACTED***"}
    failures.unlink()
    failures.mkdir()
    (failures.parent / "agent_audit.jsonl").mkdir()
    assert "error" in await actions.execute_tool_action("unknown", {})
    assert (await run("get_print_link", doc_type="purchase", item_id=8))["print_url"] == "/print/purchase/8"


async def test_insight_http_results_and_failures(sessions, monkeypatch):
    marker = uuid4().hex

    async def get(client, url, **kwargs):
        if "offline" in url:
            raise httpx.ConnectError("offline")
        if "missing" in url:
            return httpx.Response(404)
        if "wttr.in" in url:
            return httpx.Response(200, text=" Sunny ")
        return httpx.Response(200, text="".join(
            f'<div class="result results_links results_links_deep web-result "><a class="result__a" '
            f'href="{link}">A &amp; B</a></div>'
            for link in ("//redirect/?uddg=https%3A%2F%2Fexample.org", "//example.net", "//[bad?uddg=x")
        ))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    weather = "get_current_weather"
    assert (await run(weather, location=marker))["weather"] == "Sunny"
    assert "404" in (await actions.execute_tool_action(weather, {"location": "missing" + marker}))["error"]
    results = (await run("search_web", query=marker))["results"]
    assert [row["url"] for row in results] == ["https://example.org", "https://example.net", "//[bad?uddg=x"]
    assert results[0]["title"] == "A & B"
    for action, key in ((weather, "location"), ("search_web", "query")):
        assert (await actions.execute_tool_action(action, {key: "offline" + marker}))["error"] == "offline"
