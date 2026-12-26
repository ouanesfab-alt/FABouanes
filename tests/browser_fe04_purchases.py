import json
import secrets
import socket
import time
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.core.models import Purchase, PurchaseDocument, RawMaterial, Supplier
from app.core.uow import unit_of_work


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


@pytest.fixture(scope="module")
def purchase_fixtures(erp_client):
    async def setup():
        async with unit_of_work() as session:
            rm = RawMaterial(
                name=f"FE04 Matiere {secrets.token_hex(3)}",
                unit="kg",
                stock_qty=Decimal("100.0000"),
                avg_cost=Decimal("10.0000"),
            )
            supplier = Supplier(name=f"FE04 Fournisseur {secrets.token_hex(3)}")
            session.add_all([rm, supplier])
            await session.flush()

            doc = PurchaseDocument(
                supplier_id=supplier.id,
                doc_number=f"FE04-{secrets.token_hex(4)}",
                total=Decimal("30.00"),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("30.00"),
                purchase_date=date(2026, 12, 20),
                notes="FE04 initial purchase",
            )
            session.add(doc)
            await session.flush()

            session.add_all([
                Purchase(
                    document_id=doc.id,
                    supplier_id=supplier.id,
                    raw_material_id=rm.id,
                    quantity=Decimal("2.000000"),
                    unit="kg",
                    unit_price=Decimal("10.000000"),
                    total=Decimal("20.00"),
                    purchase_date=date(2026, 12, 20),
                    amount_paid=Decimal("0.00"),
                    balance_due=Decimal("20.00"),
                ),
                Purchase(
                    document_id=doc.id,
                    supplier_id=supplier.id,
                    raw_material_id=rm.id,
                    quantity=Decimal("1.000000"),
                    unit="kg",
                    unit_price=Decimal("10.000000"),
                    total=Decimal("10.00"),
                    purchase_date=date(2026, 12, 20),
                    amount_paid=Decimal("0.00"),
                    balance_due=Decimal("10.00"),
                ),
            ])
            await session.flush()
            return {"rm_id": rm.id, "rm_key": f"raw:{rm.id}", "supplier_id": supplier.id, "doc_id": doc.id}

    return erp_client.portal.call(setup)


def _login(page, origin, credentials):
    page.goto(origin + "/login")
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + "/login"):
        page.locator(".btn-login").click()
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


def _norm_money(text: str) -> str:
    return text.replace("\u202f", " ").replace("\xa0", " ").strip()


def _select_raw_material(row, rm_key: str, rm_id: int):
    sel = row.locator(".purchase-material")
    options = sel.locator("option").evaluate_all("os => os.map(o => o.value)")
    if rm_key in options:
        sel.select_option(rm_key)
    else:
        sel.select_option(str(rm_id))


def test_fe04_purchases_mobile_and_rounding(erp_credentials, purchase_fixtures, local_server):
    rm_key = purchase_fixtures["rm_key"]
    rm_id = purchase_fixtures["rm_id"]
    report = {"create": {}, "edit": {}, "double_click": {}, "errors": {}}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 360, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        pageerrors = []
        ref_api_requests = []
        page.on("pageerror", lambda e: pageerrors.append(str(e)))
        page.on(
            "request",
            lambda req: ref_api_requests.append(f"{req.method} {req.url}")
            if any(x in req.url for x in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        # 1. Create purchase (/operations/new?mode=achat)
        page.goto(local_server + "/operations/new?mode=achat", wait_until="load")
        for w in [320, 360, 390, 768, 1280, 1920]:
            page.set_viewport_size({"width": w, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"overflow at {w}px on create"

        page.set_viewport_size({"width": 360, "height": 800})
        page.locator("#supplierSelect").select_option(str(purchase_fixtures["supplier_id"]))
        page.locator("#addPurchaseLine").click()
        r0 = page.locator("#purchaseLines .doc-line-card").nth(0)
        r1 = page.locator("#purchaseLines .doc-line-card").nth(1)
        _select_raw_material(r0, rm_key, rm_id)
        _select_raw_material(r1, rm_key, rm_id)

        # ROUND_HALF_EVEN per line: 2 x (1 x 5,004) == 10,00 DA
        r0.locator(".purchase-qty").fill("1")
        r0.locator(".purchase-price").fill("5,004")
        r1.locator(".purchase-qty").fill("1")
        r1.locator(".purchase-price").fill("5,004")
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "10,00 DA"

        # Remove line 2 -> 1 line of 5,004 == 5,00 DA
        r1.locator(".doc-line-remove").click()
        assert page.locator("#purchaseLines .doc-line-card").count() == 1
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "5,00 DA"

        # Tie checks on single line
        r0.locator(".purchase-price").fill("5,005")
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "5,00 DA"
        r0.locator(".purchase-price").fill("5,015")
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "5,02 DA"
        r0.locator(".purchase-qty").fill("2")
        r0.locator(".purchase-price").fill("5,004")
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "10,01 DA"

        # Removing the last remaining line keeps card and clears inputs
        r0.locator(".doc-line-remove").click()
        assert page.locator("#purchaseLines .doc-line-card").count() == 1
        assert r0.locator(".purchase-qty").input_value() == ""
        assert r0.locator(".purchase-price").input_value() == ""

        # Double-click submit lock sends only 1 POST
        post_count = 0

        def count_post(req):
            nonlocal post_count
            if req.method == "POST" and "/operations/purchases/new" in req.url:
                post_count += 1

        page.on("request", count_post)
        r0.locator(".purchase-qty").fill("2,5")
        r0.locator(".purchase-price").fill("10,00")
        page.locator("#purchasePrint").uncheck()
        page.evaluate("""() => {
            const btn = document.querySelector('#purchaseDocumentForm button:not([type=button])');
            if (btn) { btn.click(); btn.click(); }
        }""")
        page.wait_for_url("**/operations?type=purchase", wait_until="domcontentloaded")
        assert post_count == 1
        report["double_click"]["post_count"] = post_count
        page.remove_listener("request", count_post)

        # 2. Edit purchase (/operations/purchases/document/{id}/edit)
        edit_url = f"/operations/purchases/document/{purchase_fixtures['doc_id']}/edit"
        page.goto(local_server + edit_url, wait_until="load")
        for w in [320, 360, 390, 768, 1280, 1920]:
            page.set_viewport_size({"width": w, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"overflow at {w}px on edit"

        # All top labels linked
        assert page.locator("#purchaseDocumentEditForm > div > label").evaluate_all("ls => ls.every(l => l.control !== null)")

        er0 = page.locator("#purchaseLines .doc-line-card").nth(0)
        er1 = page.locator("#purchaseLines .doc-line-card").nth(1)
        _select_raw_material(er0, rm_key, rm_id)
        _select_raw_material(er1, rm_key, rm_id)
        er0.locator(".purchase-qty").fill("1")
        er0.locator(".purchase-price").fill("5,004")
        er1.locator(".purchase-qty").fill("1")
        er1.locator(".purchase-price").fill("5,004")
        assert _norm_money(page.locator("#purchaseDocumentTotal").inner_text()) == "10,00 DA"

        # Invalid negative qty submission
        er0.locator(".purchase-qty").fill("-1")
        with page.expect_response(lambda r: r.request.method == "POST" and edit_url in r.url) as rep:
            page.locator("#purchaseDocumentEditForm button:not([type=button])").click()
        report["edit"]["invalid_qty_status"] = rep.value.status
        report["edit"]["invalid_qty_location"] = rep.value.headers.get("location")
        page.wait_for_load_state("domcontentloaded")
        report["edit"]["after_invalid_url"] = page.url

        report["errors"] = {"pageerrors": pageerrors, "ref_api_requests": ref_api_requests}
        browser.close()

    print("\nFE04_RESULT::" + json.dumps(report, ensure_ascii=False))
    assert not report["errors"]["pageerrors"]
    assert not report["errors"]["ref_api_requests"]


def test_fe04_c_edit_purchase_422_preserves_lines_and_recovers(erp_credentials, purchase_fixtures, local_server):
    rm_key = purchase_fixtures["rm_key"]
    rm_id = purchase_fixtures["rm_id"]
    supplier_id = str(purchase_fixtures["supplier_id"])
    edit_url = f"/operations/purchases/document/{purchase_fixtures['doc_id']}/edit"

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 360, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        pageerrors = []
        ref_api_requests = []
        page.on("pageerror", lambda e: pageerrors.append(str(e)))
        page.on(
            "request",
            lambda req: ref_api_requests.append(f"{req.method} {req.url}")
            if any(x in req.url for x in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        page.goto(local_server + edit_url, wait_until="load")
        page.locator("#supplier_id").select_option(supplier_id)
        page.locator("#purchaseNotes").fill("FE04-C conservation test")

        er0 = page.locator("#purchaseLines .doc-line-card").nth(0)
        er1 = page.locator("#purchaseLines .doc-line-card").nth(1)
        _select_raw_material(er0, rm_key, rm_id)
        _select_raw_material(er1, rm_key, rm_id)
        er0.locator(".purchase-qty").fill("-1")
        er0.locator(".purchase-price").fill("10,00")
        er1.locator(".purchase-qty").fill("2,50")
        er1.locator(".purchase-price").fill("12,00")

        with page.expect_response(lambda r: r.request.method == "POST" and edit_url in r.url) as rep:
            page.locator("#purchaseDocumentEditForm button:not([type=button])").click()
        assert rep.value.status == 422, f"FE-04-C requires 422 on invalid purchase edit (got {rep.value.status})"
        page.wait_for_load_state("domcontentloaded")

        err_box = page.locator("#purchaseErrors")
        assert err_box.is_visible()
        assert err_box.get_attribute("role") == "alert"
        page.wait_for_function("() => document.activeElement && document.activeElement.id === 'purchaseErrors'")

        assert page.locator("#supplier_id").input_value() == supplier_id
        assert page.locator("#purchaseNotes").input_value() == "FE04-C conservation test"
        assert page.locator("#purchaseLines .doc-line-card").count() == 2
        pr0 = page.locator("#purchaseLines .doc-line-card").nth(0)
        pr1 = page.locator("#purchaseLines .doc-line-card").nth(1)
        assert pr0.locator(".purchase-qty").input_value() == "-1"
        assert pr1.locator(".purchase-qty").input_value() == "2,50"
        assert pr0.locator(".purchase-material").input_value() in (rm_key, str(rm_id))
        assert pr1.locator(".purchase-material").input_value() in (rm_key, str(rm_id))

        # Correct invalid quantity and resubmit -> 303 redirect
        pr0.locator(".purchase-qty").fill("2")
        with page.expect_response(lambda r: r.request.method == "POST" and edit_url in r.url) as ok_rep:
            page.locator("#purchaseDocumentEditForm button:not([type=button])").click()
        assert ok_rep.value.status == 303
        page.wait_for_url("**/operations?type=purchase", wait_until="domcontentloaded")

        browser.close()

    assert not pageerrors
    assert not ref_api_requests
