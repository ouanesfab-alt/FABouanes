"""Chromium verification for G-FE-08: payment creation/editing flows at 320, 390, and 1280 px."""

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

from app.core.models import Client, FinishedProduct, Payment, Sale, SaleDocument, StockMovement
from app.core.uow import unit_of_work
from app.modules.payments.service import PaymentsService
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


@pytest.fixture
def targeted_payment(erp_client):
    async def create():
        async with unit_of_work() as session:
            marker = f"FE08-{uuid4().hex[:8]}"
            customer = Client(name=marker)
            item = FinishedProduct(name=f"{marker}-PROD", stock_qty=20, avg_cost=10)
            session.add_all([customer, item])
            await session.flush()
            document = SaleDocument(
                client_id=customer.id,
                doc_number=marker,
                sale_type="credit",
                sale_date=date.today(),
            )
            session.add(document)
            await session.flush()
            await SalesCommands(session).create_sale_record(
                customer.id,
                "finished",
                item.id,
                1,
                "kg",
                Decimal("100.00"),
                "credit",
                date.today(),
                marker,
                document_id=document.id,
            )
            sale_id = (
                await session.execute(select(Sale.id).where(Sale.document_id == document.id))
            ).scalar_one()
            payment_id = await PaymentsService(session).create_payment_record(
                customer.id,
                Decimal("30.25"),
                date.today(),
                f"{marker}-INIT",
                sale_link=f"finished:{sale_id}",
                payment_type="versement",
            )
            return {
                "marker": marker,
                "client_id": customer.id,
                "product_id": item.id,
                "document_id": document.id,
                "sale_id": sale_id,
                "sale_link": f"finished:{sale_id}",
                "payment_id": payment_id,
            }

    seeded = erp_client.portal.call(create)

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Payment).where(Payment.client_id == seeded["client_id"]))
            await session.execute(delete(Sale).where(Sale.document_id == seeded["document_id"]))
            await session.execute(delete(SaleDocument).where(SaleDocument.id == seeded["document_id"]))
            await session.execute(
                delete(StockMovement).where(
                    StockMovement.item_kind == "finished",
                    StockMovement.item_id == seeded["product_id"],
                )
            )
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == seeded["product_id"]))
            await session.execute(delete(Client).where(Client.id == seeded["client_id"]))

    try:
        yield seeded
    finally:
        erp_client.portal.call(cleanup)


def _login(page, base_url: str, credentials: dict[str, str]) -> None:
    endpoint = base_url + "/login"
    page.goto(endpoint, wait_until="domcontentloaded")
    page.fill('input[name="username"]', credentials["username"])
    page.fill('input[name="password"]', credentials["password"])
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url == endpoint
    ) as reply:
        page.click('button[type="submit"]')
    assert reply.value.status == 303
    assert reply.value.headers["location"] == "/"
    page.wait_for_url(base_url + "/", wait_until="domcontentloaded", timeout=10000)


def _assert_no_overflow(page, width: int, context: str) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.wait_for_timeout(120)
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"Horizontal overflow on {context} at {width}px: {overflow}px"


def _click_twice_and_capture(page, submit_selector: str, url_suffix: str, requests_log: list[dict]) -> list[dict]:
    before = len(requests_log)
    # Trigger two back-to-back submit attempts via DOM click before navigation completes
    page.eval_on_selector(
        submit_selector,
        """btn => {
            btn.click();
            btn.click();
        }""",
    )
    page.wait_for_timeout(400)
    emitted = [r for r in requests_log[before:] if r["method"] == "POST" and r["url"].endswith(url_suffix)]
    return emitted


def _start_request_recorder(page, captured: list[dict]) -> None:
    def on_request(req):
        if req.method == "POST":
            captured.append(
                {
                    "method": req.method,
                    "url": req.url,
                    "post_data": req.post_data or "",
                    "form": parse_qs(req.post_data or "", keep_blank_values=True),
                }
            )

    page.on("request", on_request)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_fe08_operation_new_payment_switch_and_double_submit(
    erp_credentials, targeted_payment, local_server, width
):
    page_errors: list[str] = []
    posts: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        _start_request_recorder(page, posts)
        page.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort(),
        )
        _login(page, local_server, erp_credentials)

        page.goto(local_server + "/operations/new?mode=versement", wait_until="load")
        page.locator("#section-payment").wait_for(state="visible")
        _assert_no_overflow(page, width, "/operations/new?mode=versement")

        # Fill targeted versement with decimal amount
        page.select_option("#paymentClientSelect", str(targeted_payment["client_id"]))
        page.fill("#paymentAmount", "12.50")
        page.select_option("#paymentSaleLink", targeted_payment["sale_link"])
        page.fill("#paymentNotes", f"{targeted_payment['marker']}-NEW")
        if page.locator("#paymentPrint").is_checked():
            page.uncheck("#paymentPrint")

        # Switch versement -> avance: sale_link cleared & wrapper hidden, decimal amount preserved
        page.locator('label[for="opAvance"]').click()
        page.locator("#paymentSaleLinkWrapper").wait_for(state="hidden")
        assert page.locator("#paymentSaleLink").input_value() == ""
        assert page.locator("#paymentAmount").input_value() == "12.50"
        assert page.locator("#paymentTypeInput").input_value() == "avance"
        _assert_no_overflow(page, width, "/operations/new (avance)")

        # Switch avance -> versement: wrapper visible, no residual sale_link, decimal amount preserved
        page.locator('label[for="opVersement"]').click()
        page.locator("#paymentSaleLinkWrapper").wait_for(state="visible")
        assert page.locator("#paymentSaleLink").input_value() == ""
        assert page.locator("#paymentAmount").input_value() == "12.50"
        assert page.locator("#paymentTypeInput").input_value() == "versement"

        # Switch back to avance and double-click submit -> exactly 1 POST, empty sale_link
        page.locator('label[for="opAvance"]').click()
        page.locator("#paymentSaleLinkWrapper").wait_for(state="hidden")
        with page.expect_response(
            lambda resp: resp.request.method == "POST" and resp.url.endswith("/operations/payments/new")
        ) as resp_info:
            emitted = _click_twice_and_capture(page, "#paymentSubmitBtn", "/operations/payments/new", posts)
        assert resp_info.value.status == 303
        page.wait_for_url(lambda url: "/operations" in url, timeout=10000)

        assert len(emitted) == 1, f"Expected 1 POST on double-click, got {len(emitted)}: {emitted}"
        form = emitted[0]["form"]
        assert form.get("payment_type") == ["avance"], form
        assert form.get("sale_link", [""]) == [""], form
        assert form.get("amount") == ["12.50"], form

        body_text = page.locator("body").inner_text()
        assert targeted_payment["marker"] in body_text
        assert "12,50" in body_text or "12.50" in body_text
        _assert_no_overflow(page, width, "/operations?type=payment")

        browser.close()

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_fe08_payment_edit_switch_error_and_double_submit(
    erp_credentials, targeted_payment, local_server, width
):
    page_errors: list[str] = []
    posts: list[dict] = []
    edit_path = f"/operations/payments/{targeted_payment['payment_id']}/edit"

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        _start_request_recorder(page, posts)
        page.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort(),
        )
        _login(page, local_server, erp_credentials)

        page.goto(local_server + edit_path, wait_until="load")
        page.locator(".payment-edit-grid").wait_for(state="visible")
        _assert_no_overflow(page, width, edit_path)

        # Starts as targeted versement with pre-selected sale_link and decimal amount
        assert page.locator("#paymentType").input_value() == "versement"
        assert page.locator("#paymentSaleWrapper").is_visible()
        assert page.locator("#paymentSale").input_value() == targeted_payment["sale_link"]
        assert page.locator("#paymentAmount").input_value() in ("30.25", "30,25")

        # Switch versement -> avance: hides wrapper & clears sale_link, preserves decimal amount
        page.select_option("#paymentType", "avance")
        page.locator("#paymentSaleWrapper").wait_for(state="hidden")
        assert page.locator("#paymentSale").input_value() == ""
        assert page.locator("#paymentAmount").input_value() in ("30.25", "30,25")
        _assert_no_overflow(page, width, f"{edit_path} (avance)")

        # Switch avance -> versement: shows wrapper, no residual sale_link, preserves amount
        page.select_option("#paymentType", "versement")
        page.locator("#paymentSaleWrapper").wait_for(state="visible")
        assert page.locator("#paymentSale").input_value() == ""
        assert page.locator("#paymentAmount").input_value() in ("30.25", "30,25")

        # Back to avance, submit invalid amount (0) -> 422, error visible & focused, sale_link stays hidden & empty
        page.select_option("#paymentType", "avance")
        page.locator("#paymentSaleWrapper").wait_for(state="hidden")
        page.fill("#paymentAmount", "0")
        page.fill("#paymentNotes", f"{targeted_payment['marker']}-EDITED")
        with page.expect_response(
            lambda resp: resp.request.method == "POST" and resp.url.endswith(edit_path)
        ) as err_resp:
            page.click('button[type="submit"].btn-indigo')
        assert err_resp.value.status == 422
        page.locator("#paymentErrors").wait_for(state="visible")
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "paymentErrors"
        assert page.locator("#paymentSaleWrapper").is_hidden()
        assert page.locator("#paymentSale").input_value() == ""
        assert page.locator("#paymentNotes").input_value() == f"{targeted_payment['marker']}-EDITED"
        assert posts[-1]["form"].get("payment_type") == ["avance"]
        assert posts[-1]["form"].get("sale_link", [""]) == [""]
        _assert_no_overflow(page, width, f"{edit_path} (422)")

        # Fix amount with decimal and double-click submit -> exactly 1 POST, 303 redirect, updated display
        page.fill("#paymentAmount", "18.75")
        with page.expect_response(
            lambda resp: resp.request.method == "POST" and resp.url.endswith(edit_path)
        ) as ok_resp:
            emitted = _click_twice_and_capture(page, 'button[type="submit"].btn-indigo', edit_path, posts)
        assert ok_resp.value.status == 303
        page.wait_for_url(lambda url: "/operations" in url, timeout=10000)

        assert len(emitted) == 1, f"Expected 1 POST on double-click, got {len(emitted)}: {emitted}"
        form = emitted[0]["form"]
        assert form.get("payment_type") == ["avance"], form
        assert form.get("sale_link", [""]) == [""], form
        assert form.get("amount") == ["18.75"], form

        body_text = page.locator("body").inner_text()
        assert targeted_payment["marker"] in body_text
        assert "18,75" in body_text or "18.75" in body_text
        _assert_no_overflow(page, width, "/operations?type=payment (after edit)")

        browser.close()

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
