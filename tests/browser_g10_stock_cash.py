"""Chromium G-10 verification: stock lifecycle & cash/partial-payment lifecycle at 320, 390, and 1280 px."""

from __future__ import annotations

import socket
import time
from datetime import date
from decimal import Decimal
from urllib.parse import parse_qs
from uuid import uuid4

import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from sqlalchemy import delete, select

from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    Purchase,
    PurchaseDocument,
    RawMaterial,
    Sale,
    SaleDocument,
    StockMovement,
    Supplier,
)
from app.core.uow import unit_of_work
from app.modules.sales.commands import SalesCommands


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


def _login(page, base_url: str, credentials: dict[str, str]) -> None:
    endpoint = base_url + "/login"
    page.goto(endpoint, wait_until="domcontentloaded")
    page.fill('input[name="username"]', credentials["username"])
    page.fill('input[name="password"]', credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == endpoint) as reply:
        page.click('button[type="submit"]')
    assert reply.value.status == 303 and reply.value.headers["location"] == "/"
    page.wait_for_url(base_url + "/", wait_until="domcontentloaded", timeout=10000)


def _assert_no_overflow(page, width: int, context: str) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.wait_for_timeout(120)
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, f"Horizontal overflow on {context} at {width}px: {overflow}px"


def _attach_monitors(page, page_errors: list[str], api_calls: list[str], posts: list[dict]) -> None:
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "request",
        lambda req: (
            api_calls.append(req.url)
            if any(
                s in req.url
                for s in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials")
            )
            else posts.append({"url": req.url, "form": parse_qs(req.post_data or "", keep_blank_values=True)})
            if req.method == "POST"
            else None
        ),
    )


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_g10_stock_movement_edit_cancel_and_reload(erp_credentials, erp_client, local_server, width):
    marker = f"G10S-{uuid4().hex[:6]}"
    page_errors: list[str] = []
    api_calls: list[str] = []
    posts: list[dict] = []

    async def seed():
        async with unit_of_work() as session:
            sup = Supplier(name=f"{marker}-SUP")
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=Decimal("5.00"), avg_cost=Decimal("10.00"))
            session.add_all([sup, raw])
            await session.flush()
            return sup.id, raw.id

    sup_id, raw_id = erp_client.portal.call(seed)

    async def get_stock():
        async with unit_of_work() as session:
            row = await session.get(RawMaterial, raw_id)
            return Decimal(str(row.stock_qty))

    async def get_purchase_id():
        async with unit_of_work() as session:
            return (
                await session.execute(select(Purchase.id).where(Purchase.supplier_id == sup_id).order_by(Purchase.id.desc()))
            ).scalar_one()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
            page.set_default_timeout(10000)
            _attach_monitors(page, page_errors, api_calls, posts)
            page.route(
                "**/*",
                lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort(),
            )
            _login(page, local_server, erp_credentials)

            # 1. Create purchase (+10 kg -> 15 kg) with double-click protection
            page.goto(f"{local_server}/operations/new?mode=achat", wait_until="domcontentloaded")
            page.locator("#section-purchase").wait_for(state="visible")
            _assert_no_overflow(page, width, "/operations/new?mode=achat")

            page.select_option("#supplierSelect", str(sup_id))
            row = page.locator("#purchaseLines .doc-line-card").first
            row.locator(".purchase-material").select_option(f"raw:{raw_id}")
            row.locator(".purchase-qty").fill("10")
            row.locator(".purchase-price").fill("12.00")
            page.fill("#purchaseNotes", f"{marker}-IN")
            if page.locator("#purchasePrint").is_checked():
                page.uncheck("#purchasePrint")

            before_posts = len(posts)
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/operations/purchases/new")
            ) as create_resp:
                page.eval_on_selector("#purchaseDocumentForm button.btn-indigo", "b => { b.click(); b.click(); }")
                page.wait_for_timeout(300)
            assert create_resp.value.status == 303
            create_posts = [x for x in posts[before_posts:] if x["url"].endswith("/operations/purchases/new")]
            assert len(create_posts) == 1, f"Expected 1 POST on purchase double-click, got {len(create_posts)}"
            assert erp_client.portal.call(get_stock) == Decimal("15.00")

            # Verify /catalog displays 15 kg after reload
            page.goto(f"{local_server}/catalog", wait_until="domcontentloaded")
            _assert_no_overflow(page, width, "/catalog (after in)")
            page.reload(wait_until="domcontentloaded")
            assert f"{marker}-RAW" in page.locator("body").inner_text()
            assert "15" in page.locator("body").inner_text()

            # 2. Edit purchase (10 -> 14 kg => total stock 19 kg)
            pur_id = erp_client.portal.call(get_purchase_id)
            edit_url = f"{local_server}/operations/purchases/{pur_id}/edit"
            page.goto(edit_url, wait_until="domcontentloaded")
            page.locator("#purchaseDocumentEditForm").wait_for(state="visible")
            _assert_no_overflow(page, width, f"/operations/purchases/{pur_id}/edit")

            edit_row = page.locator("#purchaseLines .doc-line-card").first
            edit_row.locator(".purchase-qty").fill("14")
            edit_row.locator(".purchase-price").fill("11.00")
            before_edit = len(posts)
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith(f"/operations/purchases/{pur_id}/edit")
            ) as edit_resp:
                page.eval_on_selector("#purchaseDocumentEditForm button.btn-indigo", "b => { b.click(); b.click(); }")
                page.wait_for_timeout(300)
            assert edit_resp.value.status == 303
            edit_posts = [
                x for x in posts[before_edit:] if x["url"].endswith(f"/operations/purchases/{pur_id}/edit")
            ]
            assert len(edit_posts) == 1, f"Expected 1 POST on purchase edit double-click, got {len(edit_posts)}"
            assert erp_client.portal.call(get_stock) == Decimal("19.00")

            # Re-read Purchase.id in case editing replaced the row
            pur_id = erp_client.portal.call(get_purchase_id)

            # 3. Cancel/delete purchase via transactions row delete URL -> stock restored to 5 kg
            page.goto(f"{local_server}/operations?type=purchase&name={marker}", wait_until="domcontentloaded")
            _assert_no_overflow(page, width, "/operations?type=purchase")
            delete_path = f"/operations/purchases/{pur_id}/delete"
            delete_el = page.locator(f'[data-delete-url$="{delete_path}"]')
            assert delete_el.count() >= 1, f"Missing delete action for {delete_path}"

            csrf_token = page.locator('meta[name="csrf-token"]').get_attribute("content") or ""
            del_resp = page.request.post(
                f"{local_server}{delete_path}",
                form={"csrf_token": csrf_token},
                headers={"X-CSRF-Token": csrf_token},
            )
            assert del_resp.status in (200, 303)
            assert erp_client.portal.call(get_stock) == Decimal("5.00")

            # Reload /operations?type=purchase&name={marker} and confirm purchase is gone
            page.reload(wait_until="domcontentloaded")
            assert delete_path not in page.content()

            browser.close()

        assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
        assert api_calls == [], f"Unexpected /api/v1 prefetch calls at {width}px: {api_calls}"
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                await session.execute(delete(Purchase).where(Purchase.supplier_id == sup_id))
                await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == sup_id))
                await session.execute(
                    delete(StockMovement).where(StockMovement.item_kind == "raw", StockMovement.item_id == raw_id)
                )
                await session.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))
                await session.execute(delete(Supplier).where(Supplier.id == sup_id))

        erp_client.portal.call(cleanup)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_g10_cash_partial_payment_balance_error_and_reload(erp_credentials, erp_client, local_server, width):
    marker = f"G10C-{uuid4().hex[:6]}"
    page_errors: list[str] = []
    api_calls: list[str] = []
    posts: list[dict] = []

    async def seed():
        async with unit_of_work() as session:
            client = Client(name=marker, opening_credit=Decimal("0.00"))
            prod = FinishedProduct(
                name=f"{marker}-PRD",
                default_unit="kg",
                stock_qty=Decimal("20"),
                avg_cost=Decimal("40"),
                sale_price=Decimal("100"),
            )
            session.add_all([client, prod])
            await session.flush()
            await SalesCommands(session).create_sale_record(
                client.id, "finished", prod.id, 1, "kg", Decimal("100.00"), "credit", date.today(), marker
            )
            sale_id = (await session.execute(select(Sale.id).where(Sale.client_id == client.id))).scalar_one()
            return client.id, prod.id, sale_id

    client_id, prod_id, sale_id = erp_client.portal.call(seed)

    async def get_balances():
        async with unit_of_work() as session:
            sale = await session.get(Sale, sale_id)
            pay = (
                await session.execute(select(Payment).where(Payment.client_id == client_id).order_by(Payment.id.desc()))
            ).scalars().first()
            return (
                Decimal(str(sale.amount_paid)),
                Decimal(str(sale.balance_due)),
                pay.id if pay else None,
                Decimal(str(pay.amount)) if pay else Decimal("0"),
            )

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
            page.set_default_timeout(10000)
            _attach_monitors(page, page_errors, api_calls, posts)
            page.route(
                "**/*",
                lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort(),
            )
            _login(page, local_server, erp_credentials)

            # 1. Partial payment 35.50 DA against 100.00 DA sale with double-click protection
            page.goto(f"{local_server}/operations/new?mode=versement", wait_until="domcontentloaded")
            page.locator("#section-payment").wait_for(state="visible")
            _assert_no_overflow(page, width, "/operations/new?mode=versement")

            page.select_option("#paymentClientSelect", str(client_id))
            page.fill("#paymentAmount", "35.50")
            page.select_option("#paymentSaleLink", f"finished:{sale_id}")
            page.fill("#paymentNotes", f"{marker}-PART")
            if page.locator("#paymentPrint").is_checked():
                page.uncheck("#paymentPrint")

            before_posts = len(posts)
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/operations/payments/new")
            ) as pay_resp:
                page.eval_on_selector("#paymentSubmitBtn", "b => { b.click(); b.click(); }")
                page.wait_for_timeout(300)
            assert pay_resp.value.status == 303
            pay_posts = [x for x in posts[before_posts:] if x["url"].endswith("/operations/payments/new")]
            assert len(pay_posts) == 1, f"Expected 1 POST on payment double-click, got {len(pay_posts)}"
            assert pay_posts[0]["form"].get("amount") == ["35.50"]

            paid, due, pay_id, pay_amt = erp_client.portal.call(get_balances)
            assert (paid, due, pay_amt) == (Decimal("35.50"), Decimal("64.50"), Decimal("35.50"))
            assert pay_id is not None

            # Verify client detail page displays updated balance 64,50 DA after reload
            page.goto(f"{local_server}/contacts/clients/{client_id}", wait_until="domcontentloaded")
            _assert_no_overflow(page, width, f"/contacts/clients/{client_id}")
            page.reload(wait_until="domcontentloaded")
            detail_text = page.locator("body").inner_text()
            assert "64,50" in detail_text or "64.50" in detail_text

            # 2. Invalid payment edit (-10) -> 422 error visible & focused, notes preserved, balance unchanged
            edit_path = f"/operations/payments/{pay_id}/edit"
            page.goto(f"{local_server}{edit_path}", wait_until="domcontentloaded")
            page.locator(".payment-edit-grid").wait_for(state="visible")
            _assert_no_overflow(page, width, edit_path)

            page.fill("#paymentAmount", "-10")
            page.fill("#paymentNotes", f"{marker}-KEEP")
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith(edit_path)
            ) as err_resp:
                page.click('button[type="submit"].btn-indigo')
            assert err_resp.value.status == 422
            page.locator("#paymentErrors").wait_for(state="visible")
            assert page.evaluate("() => document.activeElement && document.activeElement.id") == "paymentErrors"
            assert page.locator("#paymentNotes").input_value() == f"{marker}-KEEP"

            paid_err, due_err, _, amt_err = erp_client.portal.call(get_balances)
            assert (paid_err, due_err, amt_err) == (Decimal("35.50"), Decimal("64.50"), Decimal("35.50"))

            # 3. Valid edit to 50.25 DA -> reload client detail -> remaining balance 49.75 DA
            page.fill("#paymentAmount", "50.25")
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith(edit_path)
            ) as ok_resp:
                page.click('button[type="submit"].btn-indigo')
            assert ok_resp.value.status == 303

            paid_final, due_final, _, amt_final = erp_client.portal.call(get_balances)
            assert (paid_final, due_final, amt_final) == (Decimal("50.25"), Decimal("49.75"), Decimal("50.25"))

            page.goto(f"{local_server}/contacts/clients/{client_id}", wait_until="domcontentloaded")
            page.reload(wait_until="domcontentloaded")
            final_text = page.locator("body").inner_text()
            assert "49,75" in final_text or "49.75" in final_text
            assert "50,25" in final_text or "50.25" in final_text

            browser.close()

        assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
        assert api_calls == [], f"Unexpected /api/v1 prefetch calls at {width}px: {api_calls}"
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                await session.execute(delete(Payment).where(Payment.client_id == client_id))
                await session.execute(delete(Sale).where(Sale.client_id == client_id))
                await session.execute(delete(SaleDocument).where(SaleDocument.client_id == client_id))
                await session.execute(
                    delete(StockMovement).where(StockMovement.item_kind == "finished", StockMovement.item_id == prod_id)
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == prod_id))
                await session.execute(delete(Client).where(Client.id == client_id))

        erp_client.portal.call(cleanup)
