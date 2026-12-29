from __future__ import annotations

import re
import socket
import time
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
import uvicorn
from openpyxl import Workbook, load_workbook
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select, text

from app.core.models import Client, FinishedProduct, Sale
from app.core.uow import unit_of_work
from app.modules.workbooks.sync import debt, inspect_history

pytestmark = [pytest.mark.integration]


@pytest.fixture(scope="module")
def local_server(erp_client):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(erp_client.app, lifespan="off", log_level="warning"))
        task = erp_client.portal.start_task_soon(server.serve, [listener])
        try:
            deadline = time.monotonic() + 5
            while not server.started and not task.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            yield origin
        finally:
            server.should_exit = True
            task.result(timeout=10)


def _login(page, base_url: str, creds: dict[str, str]) -> None:
    page.goto(f"{base_url}/login", wait_until="domcontentloaded")
    page.fill('input[name="username"]', creds["username"])
    page.fill('input[name="password"]', creds["password"])
    with page.expect_response(lambda r: r.url.endswith("/login") and r.request.method == "POST"):
        page.click('button[type="submit"]')
    page.wait_for_url(f"{base_url}/", wait_until="domcontentloaded")


def _attach_watchers(page, js_errors: list[str], api_prefetches: list[str]) -> None:
    page.on("pageerror", lambda exc: js_errors.append(str(exc)))
    page.on(
        "request",
        lambda req: api_prefetches.append(req.url) if "/api/v1/" in req.url else None,
    )


def _assert_no_horizontal_overflow(page) -> None:
    overflow = page.evaluate(
        "({scroll: document.documentElement.scrollWidth, inner: window.innerWidth})"
    )
    assert overflow["scroll"] <= overflow["inner"] + 1, f"Horizontal overflow detected: {overflow}"


async def _seed_client_and_two_products():
    async with unit_of_work() as db:
        key = uuid4().hex[:10]
        client = Client(name=f"Ferme recovery {key}")
        product_a = FinishedProduct(
            name=f"Aliment Bovin {key}",
            stock_qty=Decimal("500"),
            sale_price=Decimal("60"),
        )
        product_b = FinishedProduct(
            name=f"Aliment Croissance {key}",
            stock_qty=Decimal("400"),
            sale_price=Decimal("80"),
        )
        db.add_all([client, product_a, product_b])
        await db.flush()
        return (
            client.id,
            (product_a.id, product_a.name),
            (product_b.id, product_b.name),
        )


async def _read_erp_state(client_id: int, prod_a_id: int, prod_b_id: int):
    async with unit_of_work() as db:
        prod_a = await db.get(FinishedProduct, prod_a_id)
        prod_b = await db.get(FinishedProduct, prod_b_id)
        sales = (
            await db.execute(
                select(Sale)
                .where(Sale.client_id == client_id)
                .order_by(Sale.finished_product_id, Sale.id)
            )
        ).scalars().all()
        counts = {prod_a_id: 0, prod_b_id: 0}
        totals = {}
        doc_ids = set()
        for sale in sales:
            counts[sale.finished_product_id] = counts.get(sale.finished_product_id, 0) + 1
            totals[sale.finished_product_id] = sale.total
            doc_ids.add(sale.document_id)
        current_debt = await debt(db, client_id)
        return {
            "stock_a": prod_a.stock_qty,
            "stock_b": prod_b.stock_qty,
            "debt": current_debt,
            "sale_counts": counts,
            "sale_totals": totals,
            "doc_ids": doc_ids,
            "total_sales": len(sales),
        }


async def _read_event_statuses(client_id: int):
    async with unit_of_work() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT id, synced_at FROM register_events "
                    "WHERE book_key IN (SELECT book_key FROM register_links WHERE client_id=:client) "
                    "ORDER BY id"
                ),
                {"client": client_id},
            )
        ).mappings().all()
        return [dict(r) for r in rows]


async def _clear_seed(client_id: int, prod_a_id: int, prod_b_id: int):
    async with unit_of_work() as db:
        params = {"client": client_id, "pa": prod_a_id, "pb": prod_b_id}
        for statement in (
            "DELETE FROM register_events WHERE book_key IN (SELECT book_key FROM register_links WHERE client_id=:client)",
            "DELETE FROM register_links WHERE client_id=:client",
            "DELETE FROM sales WHERE client_id=:client",
            "DELETE FROM sale_documents WHERE client_id=:client",
            "DELETE FROM stock_movements WHERE item_kind='finished' AND item_id IN (:pa, :pb)",
            "DELETE FROM client_history WHERE client_id=:client",
            "DELETE FROM clients WHERE id=:client",
            "DELETE FROM finished_products WHERE id IN (:pa, :pb)",
        ):
            await db.execute(text(statement), params)


@pytest.mark.parametrize("from_grid", [False, True])
def test_two_item_sale_locked_excel_retry_and_reopen(
    erp_credentials,
    erp_client,
    local_server,
    tmp_path,
    monkeypatch,
    from_grid,
):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    sheet.append(["01/01/2025", "Ancien solde", 1500, 0, 1500])
    path = tmp_path / "Ferme_Multi.xlsx"
    workbook.save(path)
    original_bytes = path.read_bytes()
    book_key = sha256(path.name.encode()).hexdigest()
    ops_url = f"{local_server}/bons/registre/operations?book={book_key}"

    client_id, (prod_a_id, prod_a_name), (prod_b_id, prod_b_name) = erp_client.portal.call(
        _seed_client_and_two_products
    )
    js_errors: list[str] = []
    api_prefetches: list[str] = []
    lock_file = tmp_path / f"~${path.name}"

    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1280, "height": 900},
                service_workers="block",
            )
            page = context.new_page()
            page.set_default_timeout(8000)
            _attach_watchers(page, js_errors, api_prefetches)

            _login(page, local_server, erp_credentials)
            page.goto(ops_url, wait_until="domcontentloaded")
            _assert_no_horizontal_overflow(page)

            # Attach synthetic client to temporary workbook
            page.locator("#client").select_option(str(client_id))
            page.locator("form:has(#client) input[type=checkbox]").check()
            page.locator("button[value=attach]").click()
            expect(page.locator("main")).to_contain_text("Solde ERP : 1500.00 DA")

            # Build a 2-item credit sale (2x40kg @ 60 = 4800 + 3x50kg @ 80 = 12000 => 16800 DA)
            if from_grid:
                page.goto(f"{local_server}/bons/registre?book={book_key}")
                expect(page.locator("#grid-entry")).to_be_visible()
            rows = page.locator(".order-row")
            expect(rows).to_have_count(1)
            rows.nth(0).locator("[data-field=name]").fill(prod_a_name)
            rows.nth(0).locator("[data-field=qty]").fill("2")
            if from_grid:
                rows.first.locator("[data-field=unit]").select_option("40")
                expect(rows.first.locator("[data-field=amount]")).to_have_value("4800")
                rows.first.locator("[data-field=amount]").fill("")
                expect(rows.first.locator("[data-field=amount]")).to_have_value("")
                rows.first.locator("[data-field=amount]").fill("4800")
                expect(page.locator("#grid-balance")).to_have_text("6 300,00")
                page.locator(".blank-line tr").click()
                expect(page.locator("[name=payment]")).to_be_disabled()
                rows.first.locator("[data-remove]").click()
                expect(page.locator("#grid-entry th")).to_have_text("3")
                expect(page.locator("[name=payment]")).to_be_enabled()
                rows.first.locator("[data-field=name]").fill(prod_a_name)
                rows.first.locator("[data-field=qty]").fill("2")
                rows.first.locator("[data-field=unit]").select_option("40")
                expect(rows.first.locator("[data-field=amount]")).to_have_value("4800")
            else:
                rows.nth(0).locator("[data-field=amount]").fill("4800")

            if from_grid:
                rows.first.locator("[data-field=amount]").press("Shift+Enter")
            else:
                page.locator("[data-add]").click()
            expect(rows).to_have_count(2)
            rows.nth(1).locator("[data-field=name]").fill(prod_b_name)
            rows.nth(1).locator("[data-field=qty]").fill("3")
            rows.nth(1).locator("[data-field=amount]").fill("12000")
            if from_grid:
                expect(rows.last.locator("[data-balance-output]")).to_have_text("18 300,00")
                rows.last.locator("[data-field=unit]").select_option("40")
                expect(rows.last.locator("[data-field=amount]")).to_have_value("12000")
                rows.last.locator("[data-field=unit]").select_option("50")
                page.locator("[name=kind]").select_option("cash")
                expect(rows.last.locator("[data-balance-output]")).to_have_text("1 500,00")
                page.locator("[name=kind]").select_option("credit")

            expect(page.locator("[data-weight]")).to_contain_text("2 lignes · 230 kg")
            expect(page.locator("[data-total]")).to_have_text("16 800,00 DA")

            if not from_grid:
                page.locator("button[value=review]").click()
                confirmation = page.locator("#confirmation")
                expect(confirmation).to_contain_text(prod_a_name)
                expect(confirmation).to_contain_text("reste 420 kg")
                expect(confirmation).to_contain_text(prod_b_name)
                expect(confirmation).to_contain_text("reste 250 kg")
                expect(confirmation).to_contain_text("1500.00 DA")
                expect(confirmation).to_contain_text("18300.00 DA")

            before_confirm = erp_client.portal.call(_read_erp_state, client_id, prod_a_id, prod_b_id)
            assert before_confirm["total_sales"] == 0
            assert before_confirm["stock_a"] == Decimal("500")
            assert before_confirm["stock_b"] == Decimal("400")
            assert before_confirm["debt"] == Decimal("1500")
            assert path.read_bytes() == original_bytes

            # Lock Excel and confirm: ERP commits, workbook write is queued
            lock_file.touch()
            if from_grid:
                rows.last.locator("[data-field=amount]").press("Enter")
            else:
                page.locator("button[value=confirm]").click()
            if from_grid:
                expect(page.locator("#classeur")).to_contain_text("Synchronisation Excel en attente")
                page.goto(ops_url)
            expect(page.locator("main")).to_contain_text("Solde ERP : 18300.00 DA")
            expect(page.locator("main")).to_contain_text("1 opération(s) ERP en attente dans Excel")
            assert path.read_bytes() == original_bytes

            queued_state = erp_client.portal.call(_read_erp_state, client_id, prod_a_id, prod_b_id)
            assert queued_state["total_sales"] == 2
            assert queued_state["sale_counts"] == {prod_a_id: 1, prod_b_id: 1}
            assert queued_state["sale_totals"] == {
                prod_a_id: Decimal("4800.00"),
                prod_b_id: Decimal("12000.00"),
            }
            assert len(queued_state["doc_ids"]) == 1 and None not in queued_state["doc_ids"]
            assert queued_state["stock_a"] == Decimal("420")
            assert queued_state["stock_b"] == Decimal("250")
            assert queued_state["debt"] == Decimal("18300.00")

            # Check mobile viewport while operation is queued (zero overflow)
            page.set_viewport_size({"width": 360, "height": 800})
            page.wait_for_timeout(100)
            _assert_no_horizontal_overflow(page)

            # Close browser context and reopen on mobile to verify persistence of queued state
            context.close()
            reopened_ctx = browser.new_context(
                viewport={"width": 360, "height": 800},
                service_workers="block",
            )
            reopened = reopened_ctx.new_page()
            reopened.set_default_timeout(8000)
            _attach_watchers(reopened, js_errors, api_prefetches)

            _login(reopened, local_server, erp_credentials)
            reopened.goto(ops_url, wait_until="domcontentloaded")
            expect(reopened.locator("main")).to_contain_text("Solde ERP : 18300.00 DA")
            expect(reopened.locator("main")).to_contain_text("1 opération(s) ERP en attente dans Excel")
            _assert_no_horizontal_overflow(reopened)

            # Capture CSRF token for idempotent second retry POST after queue drains
            csrf_token = reopened.locator("form:has(button[value=retry]) input[name=csrf_token]").input_value()

            lock_file.unlink()
            assert not lock_file.exists()
            if from_grid:
                reopened_ctx.close()
                reopened_ctx = browser.new_context(viewport={"width": 360, "height": 800}, service_workers="block")
                reopened = reopened_ctx.new_page()
                _login(reopened, local_server, erp_credentials)
                expect(reopened.locator("#excel-watch")).to_contain_text("ERP → Excel", timeout=8000)
                reopened.goto(ops_url)
                csrf_token = reopened.locator('input[name=csrf_token]').first.input_value()
            else:
                with reopened.expect_response(
                    lambda r: "/bons/registre/operations" in r.url and r.request.method == "POST"
                ) as retry_post:
                    reopened.locator("button[value=retry]").click()
                assert retry_post.value.status == 303
            reopened.wait_for_load_state("domcontentloaded")
            expect(reopened.locator("main")).not_to_contain_text("ERP en attente")
            expect(reopened.locator(".revision-row")).to_have_count(0)
            expect(reopened.locator("main")).to_contain_text("Solde ERP : 18300.00 DA")
            _assert_no_horizontal_overflow(reopened)

            # Trigger a second retry POST with the same CSRF token to confirm idempotency
            retry_resp = reopened_ctx.request.post(
                ops_url,
                form={"csrf_token": csrf_token, "action": "retry"},
                max_redirects=0,
            )
            assert retry_resp.status == 303

            # Close and reopen browser on desktop to confirm final state
            reopened_ctx.close()
            desktop_ctx = browser.new_context(
                viewport={"width": 1280, "height": 900},
                service_workers="block",
            )
            desktop = desktop_ctx.new_page()
            desktop.set_default_timeout(8000)
            _attach_watchers(desktop, js_errors, api_prefetches)

            _login(desktop, local_server, erp_credentials)
            desktop.goto(ops_url, wait_until="domcontentloaded")
            expect(desktop.locator("main")).not_to_contain_text("ERP en attente")
            expect(desktop.locator(".revision-row")).to_have_count(0)
            expect(desktop.locator("main")).to_contain_text("Solde ERP : 18300.00 DA")
            if from_grid:
                desktop.goto(f"{local_server}/bons/registre?book={book_key}")
                desktop.locator("tr[data-number='4'] td").nth(2).click()
                expect(desktop.locator("[name=line_1_amount]")).to_be_focused()
                expect(desktop.locator("[name=line_0_name]")).to_have_value(prod_a_name)
                expect(desktop.locator("[name=line_1_name]")).to_have_value(prod_b_name)
            _assert_no_horizontal_overflow(desktop)
            desktop_ctx.close()
            browser.close()

        # Verify DB invariants: exactly 1 sale per product, exact stocks & debt, 1 synced event
        final_state = erp_client.portal.call(_read_erp_state, client_id, prod_a_id, prod_b_id)
        final_events = erp_client.portal.call(_read_event_statuses, client_id)
        assert len(final_events) == 1 and final_events[0]["synced_at"] is not None
        assert final_state["total_sales"] == 2
        assert final_state["sale_counts"] == {prod_a_id: 1, prod_b_id: 1}
        assert final_state["sale_totals"] == {
            prod_a_id: Decimal("4800.00"),
            prod_b_id: Decimal("12000.00"),
        }
        assert final_state["stock_a"] == Decimal("420")
        assert final_state["stock_b"] == Decimal("250")
        assert final_state["debt"] == Decimal("18300.00")

        # Close and reopen workbook via openpyxl and verify exact rows & running balance
        reopened_wb = load_workbook(path, data_only=True)
        try:
            ws = reopened_wb.active
            assert ws.max_row == 4
            assert ws["C2"].value == 1500 and ws["E2"].value == 1500
            assert prod_a_name in str(ws["B3"].value)
            assert ws["C3"].value == 4800 and ws["E3"].value == 6300
            assert prod_b_name in str(ws["B4"].value)
            assert ws["C4"].value == 12000 and ws["E4"].value == 18300
        finally:
            reopened_wb.close()

        assert inspect_history(path, "Sheet").balance == Decimal("18300.00")
        if from_grid:
            edited = load_workbook(path, data_only=True)
            edited.active["B3"] = "1 sac (40kg) · " + prod_a_name
            edited.active["C3"], edited.active["E3"], edited.active["E4"] = 2400, 3900, 15900
            edited.save(path)
            saved = path.read_bytes()
            review = erp_client.get("/bons/registre/operations?book=" + book_key)
            signature = re.search(r'name="revision" value="([^"]+)"', review.text)
            assert signature
            token = re.search(r'name="csrf_token" value="([^"]+)"', review.text)[1]
            result = erp_client.post("/bons/registre/operations?book=" + book_key, data={
                "csrf_token": token, "action": "revise", "revision": signature[1]
            })
            assert result.status_code == 303
            state = erp_client.portal.call(_read_erp_state, client_id, prod_a_id, prod_b_id)
            assert state["debt"] == 15900 and state["stock_a"] == 460 and state["stock_b"] == 250
            assert state["total_sales"] == 2
            assert len(erp_client.portal.call(_read_event_statuses, client_id)) == 3
            assert path.read_bytes() == saved
        assert not js_errors, f"Unexpected JS errors: {js_errors}"
        assert not api_prefetches, f"Unexpected /api/v1/ requests: {api_prefetches}"
    finally:
        if lock_file.exists():
            lock_file.unlink()
        erp_client.portal.call(_clear_seed, client_id, prod_a_id, prod_b_id)
