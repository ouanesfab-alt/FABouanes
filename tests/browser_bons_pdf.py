"""Browser E2E tests for G-13 Bons et PDF tab (360/768/1440 px, dark/light, keyboard & print)."""

from __future__ import annotations

import os
import socket
import time
from datetime import date
from uuid import uuid4

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text

from app.core.models import Client, Payment
from app.core.uow import unit_of_work

pytestmark = [pytest.mark.integration]

VIEWPORTS = [360, 768, 1440]
SCREENSHOT_DIR = r"C:\Users\massi\.gemini\antigravity\brain\3360432d-e143-4f71-ba85-83cc9b17ea1a\scratch"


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


async def _seed_payment_doc():
    async with unit_of_work() as db:
        marker = f"G13_{uuid4().hex[:6]}"
        cli = Client(name=f"Client {marker}", opening_credit=100)
        db.add(cli)
        await db.flush()
        pay = Payment(client_id=cli.id, amount=40, payment_type="versement", payment_date=date.today(), notes=marker)
        db.add(pay)
        await db.flush()
        return cli.id, pay.id, marker


async def _cleanup_payment_doc(client_id: int, payment_id: int):
    async with unit_of_work() as db:
        await db.execute(text("DELETE FROM payments WHERE id=:pid"), {"pid": payment_id})
        await db.execute(text("DELETE FROM clients WHERE id=:cid"), {"cid": client_id})


@pytest.mark.parametrize("width", VIEWPORTS)
def test_bons_pdf_responsive_keyboard_theme_and_print(erp_credentials, erp_client, local_server, width):
    client_id, payment_id, marker = erp_client.portal.call(_seed_payment_doc)
    page_errors: list[str] = []
    api_prefetch_calls: list[str] = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": width, "height": 860}, service_workers="block")
            page = context.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("request", lambda req: api_prefetch_calls.append(req.url) if "/api/v1/" in req.url else None)

            _login(page, local_server, erp_credentials)
            page.goto(f"{local_server}/bons", wait_until="domcontentloaded")

            # No horizontal overflow on list view
            overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 1, f"Horizontal overflow on /bons at {width}px: {overflow}px"

            # Table wrapper preserves scroll chaining rule
            overscroll = page.evaluate("() => getComputedStyle(document.querySelector('.bons-table-wrap')).overscrollBehaviorY")
            assert overscroll == "auto", f"Expected overscroll-behavior-y: auto, got {overscroll}"

            # Filter by Versements tab -> aria-selected updates & seeded row visible
            pay_tab = page.locator('.category-tab[data-category="payment"]')
            pay_tab.click()
            expect(pay_tab).to_have_attribute("aria-selected", "true")

            # Search with marker + clear button flow
            search_input = page.locator("#bonsSearchInput")
            search_input.fill(marker)
            page.locator("#bonsSearchForm button[type='submit']").click()
            row = page.locator("#bonsTableBody .bon-row", has_text=marker).first
            expect(row).to_be_visible()
            expect(page.locator("#bonsSearchClearBtn")).to_be_visible()
            # Regression guard: clear button must stay pinned inside the right edge of the search input
            clear_pos = page.evaluate(
                "() => { const inp = document.getElementById('bonsSearchInput').getBoundingClientRect();"
                " const btn = document.getElementById('bonsSearchClearBtn').getBoundingClientRect();"
                " const pos = getComputedStyle(document.getElementById('bonsSearchClearBtn')).position;"
                " return { pos, inside: btn.right <= inp.right + 1 && btn.left > inp.left + inp.width / 2 && Math.abs((btn.top + btn.height/2) - (inp.top + inp.height/2)) < 4 }; }"
            )
            assert clear_pos["pos"] == "absolute" and clear_pos["inside"] is True, f"Misplaced clear button at {width}px: {clear_pos}"

            if width == 1440:
                os.makedirs(SCREENSHOT_DIR, exist_ok=True)
                page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'light'); document.documentElement.setAttribute('data-bs-theme', 'light'); }")
                page.wait_for_timeout(400)
                page.screenshot(path=os.path.join(SCREENSHOT_DIR, "bons_pdf_light_1440.png"))
                page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'dark'); document.documentElement.setAttribute('data-bs-theme', 'dark'); }")
                page.wait_for_timeout(400)
                page.screenshot(path=os.path.join(SCREENSHOT_DIR, "bons_pdf_dark_1440.png"))
            elif width == 360:
                os.makedirs(SCREENSHOT_DIR, exist_ok=True)
                page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'dark'); document.documentElement.setAttribute('data-bs-theme', 'dark'); }")
                page.wait_for_timeout(400)
                page.screenshot(path=os.path.join(SCREENSHOT_DIR, "bons_pdf_dark_360.png"))

            # @media print on list view MUST keep .bons-table-card visible (no blank page!)
            page.emulate_media(media="print")
            list_print_visible = page.evaluate("() => getComputedStyle(document.querySelector('.bons-table-card')).display !== 'none'")
            assert list_print_visible is True
            print_overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert print_overflow <= 1, f"Print overflow on /bons at {width}px: {print_overflow}px"
            page.emulate_media(media="screen")

            # Keyboard open (Enter on focused row) -> modal dialog opens, focus moves to close btn
            row.focus()
            page.keyboard.press("Enter")
            modal = page.locator("#pdfPreviewModal")
            expect(modal).to_have_class("mac-modal-overlay open")
            expect(modal).to_have_attribute("aria-hidden", "false")
            expect(page.locator("#modalPreviewCloseBtn")).to_be_focused()

            modal_overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert modal_overflow <= 1, f"Modal overflow at {width}px: {modal_overflow}px"

            # @media print with preview open hides .bons-page and shows modal overlay
            page.emulate_media(media="print")
            preview_print_ok = page.evaluate(
                "() => getComputedStyle(document.querySelector('.bons-page')).display === 'none' "
                "&& getComputedStyle(document.querySelector('#pdfPreviewModal')).display !== 'none'"
            )
            assert preview_print_ok is True
            page.emulate_media(media="screen")

            # Escape closes modal and restores focus to row
            page.keyboard.press("Escape")
            expect(modal).to_have_attribute("aria-hidden", "true")
            expect(row).to_be_focused()

            # Clear search restores full payment list
            page.locator("#bonsSearchClearBtn").click()
            expect(search_input).to_have_value("")

            browser.close()
    finally:
        erp_client.portal.call(_cleanup_payment_doc, client_id, payment_id)

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
    assert api_prefetch_calls == [], f"Unexpected /api/v1 prefetch calls: {api_prefetch_calls}"
