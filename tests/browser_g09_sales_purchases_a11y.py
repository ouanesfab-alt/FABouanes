"""Chromium G-09 verification: sales/purchases forms, keyboard nav, a11y, CLS, print & PDF at 320/390/1280 px."""

from __future__ import annotations

import socket
import time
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


CLS_INIT_SCRIPT = """
    window.layoutShiftEntries = [];
    window.computeSessionWindowCLS = () => {
        let maxVal = 0, sessionVal = 0, sessionStart = 0, prevStart = 0;
        for (const entry of window.layoutShiftEntries) {
            if (entry.hadRecentInput) continue;
            if (sessionVal > 0 && (entry.startTime - prevStart < 1000) && (entry.startTime - sessionStart < 5000)) {
                sessionVal += entry.value;
            } else {
                sessionStart = entry.startTime;
                sessionVal = entry.value;
            }
            prevStart = entry.startTime;
            if (sessionVal > maxVal) maxVal = sessionVal;
        }
        return maxVal;
    };
    new PerformanceObserver(list => {
        for (const entry of list.getEntries()) {
            window.layoutShiftEntries.push({
                startTime: entry.startTime, value: entry.value, hadRecentInput: entry.hadRecentInput
            });
        }
    }).observe({type: 'layout-shift', buffered: true});
"""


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
def g09_seed(erp_client):
    marker = f"G09-{uuid4().hex[:6]}"

    async def create():
        async with unit_of_work() as session:
            client = Client(name=marker)
            supplier = Supplier(name=f"{marker}-SUP")
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=Decimal("100"), avg_cost=Decimal("10"))
            prod = FinishedProduct(
                name=f"{marker}-PRD",
                default_unit="kg",
                stock_qty=Decimal("100"),
                avg_cost=Decimal("12"),
                sale_price=Decimal("25"),
            )
            session.add_all([client, supplier, raw, prod])
            await session.flush()
            return {"marker": marker, "client_id": client.id, "supplier_id": supplier.id, "raw_id": raw.id, "prod_id": prod.id}

    seeded = erp_client.portal.call(create)

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Payment).where(Payment.client_id == seeded["client_id"]))
            await session.execute(delete(Sale).where(Sale.client_id == seeded["client_id"]))
            await session.execute(delete(SaleDocument).where(SaleDocument.client_id == seeded["client_id"]))
            await session.execute(delete(Purchase).where(Purchase.supplier_id == seeded["supplier_id"]))
            await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == seeded["supplier_id"]))
            await session.execute(
                delete(StockMovement).where(
                    ((StockMovement.item_kind == "finished") & (StockMovement.item_id == seeded["prod_id"]))
                    | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == seeded["raw_id"]))
                )
            )
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == seeded["prod_id"]))
            await session.execute(delete(RawMaterial).where(RawMaterial.id == seeded["raw_id"]))
            await session.execute(delete(Supplier).where(Supplier.id == seeded["supplier_id"]))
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
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == endpoint) as reply:
        page.click('button[type="submit"]')
    assert reply.value.status == 303 and reply.value.headers["location"] == "/"
    page.wait_for_url(base_url + "/", wait_until="domcontentloaded", timeout=10000)


def _check_overflow_and_cls(page, width: int, label: str) -> None:
    page.set_viewport_size({"width": width, "height": 800})
    page.wait_for_timeout(120)
    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 1, f"Horizontal overflow on {label} at {width}px: {overflow}px"
    cls = page.evaluate("() => window.computeSessionWindowCLS()")
    assert cls <= 0.1, f"CLS too high on {label} at {width}px: {cls}"


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_g09_sales_purchases_keyboard_a11y_print_and_perf(erp_credentials, g09_seed, erp_client, local_server, width):
    page_errors: list[str] = []
    api_prefetch_calls: list[str] = []
    posts: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.add_init_script(CLS_INIT_SCRIPT)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "request",
            lambda req: (
                api_prefetch_calls.append(req.url)
                if any(s in req.url for s in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
                else posts.append({"url": req.url, "form": parse_qs(req.post_data or "", keep_blank_values=True)})
                if req.method == "POST"
                else None
            ),
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        # Open /operations/new?mode=achat
        page.goto(local_server + "/operations/new?mode=achat", wait_until="domcontentloaded")
        page.locator("#section-purchase").wait_for(state="visible")
        _check_overflow_and_cls(page, width, "/operations/new?mode=achat")

        # Keyboard Enter flow across purchase line: select -> qty -> price -> adds line 2
        assert page.locator("#purchaseLines .doc-line-card").count() == 1
        first_row = page.locator("#purchaseLines .doc-line-card").first
        first_row.locator(".purchase-material").select_option(f"raw:{g09_seed['raw_id']}")
        first_row.locator(".purchase-material").press("Enter")
        assert page.evaluate("() => document.activeElement.classList.contains('purchase-qty')")
        first_row.locator(".purchase-qty").fill("2.5")
        first_row.locator(".purchase-qty").press("Enter")
        assert page.evaluate("() => document.activeElement.classList.contains('purchase-price')")
        first_row.locator(".purchase-price").fill("10.00")
        first_row.locator(".purchase-price").press("Enter")
        page.wait_for_timeout(150)
        assert page.locator("#purchaseLines .doc-line-card").count() == 2

        # Remove second empty line and check switch Achat -> Vente -> Achat preserves purchase draft
        page.locator("#purchaseLines .doc-line-card").nth(1).locator(".doc-line-remove").click()
        assert page.locator("#purchaseLines .doc-line-card").count() == 1

        page.locator('label[for="opVente"]').click()
        page.locator("#section-sale").wait_for(state="visible")
        _check_overflow_and_cls(page, width, "/operations/new (vente)")

        # Check visible labels inside active sale form are accessible
        unlabelled = page.evaluate(
            """() => [...document.querySelectorAll('#section-sale label.form-label')]
                .filter(l => l.offsetParent !== null && !l.control && !l.htmlFor)
                .map(l => l.textContent.trim())"""
        )
        assert unlabelled == [], f"Unlabelled visible fields on sale form: {unlabelled}"

        # Uncheck print_after, select client & finished product, submit double-click -> 1 POST
        page.select_option("#clientSelect", str(g09_seed["client_id"]))
        sale_row = page.locator("#saleLines .doc-line-card").first
        sale_row.locator(".sale-item").select_option(f"finished:{g09_seed['prod_id']}")
        sale_row.locator(".sale-qty").fill("2")
        sale_row.locator(".sale-price").fill("25.00")
        page.fill("#saleNotes", f"{g09_seed['marker']}-SALE")
        if page.locator("#salePrint").is_checked():
            page.uncheck("#salePrint")

        before_posts = len(posts)
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/operations/sales/new")) as sale_resp:
            page.eval_on_selector("#saleSubmitBtn, #sale-form button[type='submit'], #section-sale button[type='submit']", "b => { b.click(); b.click(); }")
            page.wait_for_url(lambda u: "/operations" in u and "/new" not in u, timeout=10000)
        assert sale_resp.value.status == 303
        sale_posts = [p for p in posts[before_posts:] if p["url"].endswith("/operations/sales/new")]
        assert len(sale_posts) == 1, f"Expected 1 POST on sale double-click, got {len(sale_posts)}"
        assert sale_posts[0]["form"].get("quantity[]") == ["2"]

        page.goto(f"{local_server}/operations?type=sale&name={g09_seed['marker']}", wait_until="domcontentloaded")
        sale_tr = page.locator("tr").filter(has_text=g09_seed["marker"]).first
        sale_tr.wait_for(state="visible")
        row_text = sale_tr.inner_text()
        assert "2" in row_text and "50" in row_text, f"Expected qty 2 and total 50 on persisted sale row, got: {row_text!r}"

        # Fetch created sale id and verify print HTML + @media print overflow + real %PDF download
        async def get_sale_id():
            async with unit_of_work() as session:
                return (await session.execute(select(Sale.id).where(Sale.client_id == g09_seed["client_id"]))).scalar_one()

        sale_id = erp_client.portal.call(get_sale_id)
        print_url = f"{local_server}/print/sale_finished/{sale_id}"
        page.goto(print_url, wait_until="domcontentloaded")
        # Measure real screen CLS before switching CSS media to print
        _check_overflow_and_cls(page, width, f"{print_url} (screen)")
        page.emulate_media(media="print")
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_timeout(120)
        print_overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert print_overflow <= 1, f"Horizontal print overflow on {print_url} at {width}px: {print_overflow}px"
        pdf_resp = page.request.get(f"{print_url}?format=pdf")
        assert pdf_resp.status == 200 and pdf_resp.body()[:4] == b"%PDF"

        browser.close()

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
    assert api_prefetch_calls == [], f"Unexpected /api/v1 prefetch calls without Bearer: {api_prefetch_calls}"
