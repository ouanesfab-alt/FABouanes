import secrets
import socket
import time
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from sqlalchemy import select

from app.core.models import Client, FinishedProduct, Sale, SaleDocument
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
def credit_fixtures(erp_client):
    async def setup():
        async with unit_of_work() as session:
            prod = (await session.execute(select(FinishedProduct).limit(1))).scalar_one_or_none()
            if prod is None:
                prod = FinishedProduct(
                    name="FE02 Produit Test",
                    unit="unite",
                    stock_qty=Decimal("1000"),
                    sale_price=Decimal("10.00"),
                    avg_cost=Decimal("5.00"),
                )
                session.add(prod)
                await session.flush()
            else:
                prod.stock_qty = max(Decimal(str(prod.stock_qty or 0)), Decimal("1000"))
                await session.flush()

            c_limited = Client(name="FE02 Client Limite", opening_credit=Decimal("15.00"), credit_limit=Decimal("25.00"))
            c_none = Client(name="FE02 Client SansPlafond", opening_credit=Decimal("15.00"), credit_limit=None)
            c_zero = Client(name="FE02 Client Zero", opening_credit=Decimal("0.00"), credit_limit=Decimal("0.00"))
            c_edit = Client(name="FE02 Client Edition", opening_credit=Decimal("15.00"), credit_limit=Decimal("25.00"))
            session.add_all([c_limited, c_none, c_zero, c_edit])
            await session.flush()

            doc = SaleDocument(
                client_id=c_edit.id,
                doc_number=f"FE02-{secrets.token_hex(4)}",
                sale_type="credit",
                total=Decimal("8.00"),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("8.00"),
                sale_date=date(2026, 12, 20),
                notes="FE02 initial doc",
            )
            session.add(doc)
            await session.flush()

            session.add_all([
                Sale(
                    document_id=doc.id,
                    client_id=c_edit.id,
                    finished_product_id=prod.id,
                    quantity=Decimal("1.000000"),
                    unit="unite",
                    unit_price=Decimal("5.000000"),
                    total=Decimal("5.00"),
                    sale_type="credit",
                    sale_date=date(2026, 12, 20),
                    amount_paid=Decimal("0.00"),
                    balance_due=Decimal("5.00"),
                    cost_price_snapshot=Decimal("5.0000"),
                    profit_amount=Decimal("0.00"),
                ),
                Sale(
                    document_id=doc.id,
                    client_id=c_edit.id,
                    finished_product_id=prod.id,
                    quantity=Decimal("1.000000"),
                    unit="unite",
                    unit_price=Decimal("3.000000"),
                    total=Decimal("3.00"),
                    sale_type="credit",
                    sale_date=date(2026, 12, 20),
                    amount_paid=Decimal("0.00"),
                    balance_due=Decimal("3.00"),
                    cost_price_snapshot=Decimal("5.0000"),
                    profit_amount=Decimal("-2.00"),
                ),
            ])
            await session.flush()
            return {
                "item_key": f"finished:{prod.id}",
                "c_limited": c_limited.id,
                "c_none": c_none.id,
                "c_zero": c_zero.id,
                "c_edit": c_edit.id,
                "doc_id": doc.id,
            }

    return erp_client.portal.call(setup)


def _login(page, origin, credentials):
    page.goto(origin + "/login")
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + "/login"):
        page.locator(".btn-login").click()
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


def test_sales_credit_create_and_edit(erp_credentials, credit_fixtures, local_server):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900}, service_workers="block")
        page.set_default_timeout(10000)
        pageerrors = []
        ref_api_requests = []
        page.on("pageerror", lambda e: pageerrors.append(str(e)))
        page.on(
            "request",
            lambda request: ref_api_requests.append(f"{request.method} {request.url}")
            if any(x in request.url for x in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        # Creation: exact limit, +1 cent, disabled limits (None / 0), remove line
        page.goto(local_server + "/operations/new?mode=vente", wait_until="load")
        badge = page.locator("#clientCreditBadge")
        page.locator("#clientSelect").select_option(str(credit_fixtures["c_limited"]))
        page.locator("#saleTypeSelect").select_option("credit")
        row0 = page.locator("#saleLines .doc-line-card").first
        row0.locator(".sale-item").select_option(credit_fixtures["item_key"])

        # Exact limit: 15.00 + 10.00 == 25.00
        row0.locator(".sale-qty").fill("2")
        row0.locator(".sale-price").fill("5,00")
        assert badge.is_visible()
        assert "alert-danger" not in badge.get_attribute("class")
        assert "0,00 DA" in badge.inner_text()
        assert not badge.locator("[name=allow_overlimit]").count()

        # Exceed by 1 cent: 15.00 + 10.01 == 25.01 > 25.00
        row0.locator(".sale-qty").fill("1")
        row0.locator(".sale-price").fill("10,01")
        assert "alert-danger" in badge.get_attribute("class")
        assert "25,01 DA" in badge.inner_text()
        assert badge.locator("[name=allow_overlimit]").is_visible()

        # FE-02-C ROUND_HALF_EVEN per line (4 Codex contract examples from API_CONTRACTS.md)
        # 1) 1 x 5,005 -> 5,00 DA (tie to even)
        row0.locator(".sale-qty").fill("1")
        row0.locator(".sale-price").fill("5,005")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "5,00 DA"
        assert row0.locator(".sale-total").input_value().replace("\u202f", " ").replace("\xa0", " ") == "5,00 DA"
        # 2) 1 x 5,015 -> 5,02 DA (tie to even)
        row0.locator(".sale-price").fill("5,015")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "5,02 DA"
        # 3) 1 line 2 x 5,004 -> 10,01 DA -> 15,00 + 10,01 = 25,01 > 25,00 (OVER)
        row0.locator(".sale-qty").fill("2")
        row0.locator(".sale-price").fill("5,004")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "10,01 DA"
        assert "alert-danger" in badge.get_attribute("class")
        assert badge.locator("[name=allow_overlimit]").is_visible()
        # 4) 2 lines 1 x 5,004 -> 5,00 + 5,00 = 10,00 DA -> 15,00 + 10,00 == 25,00 (NOT OVER)
        page.locator("#addSaleLine").click()
        row1 = page.locator("#saleLines .doc-line-card").nth(1)
        row1.locator(".sale-item").select_option(credit_fixtures["item_key"])
        row0.locator(".sale-qty").fill("1")
        row0.locator(".sale-price").fill("5,004")
        row1.locator(".sale-qty").fill("1")
        row1.locator(".sale-price").fill("5,004")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "10,00 DA"
        assert "alert-danger" not in badge.get_attribute("class")
        assert not badge.locator("[name=allow_overlimit]").count()
        # Remove line 2 back to 1 line before continuing
        row1.locator(".doc-line-remove").click()

        # Disabled limits (None and 0.00)
        page.locator("#clientSelect").select_option(str(credit_fixtures["c_none"]))
        row0.locator(".sale-qty").fill("10")
        row0.locator(".sale-price").fill("100")
        assert "Plafond illimité" in badge.inner_text()
        assert not badge.locator("[name=allow_overlimit]").count()

        page.locator("#clientSelect").select_option(str(credit_fixtures["c_zero"]))
        assert "Plafond illimité" in badge.inner_text()
        assert not badge.locator("[name=allow_overlimit]").count()

        # FE-02-D integrated: 2-line over-limit credit sale returns 422 preserving header, notes, lines & alert focus
        page.locator("#clientSelect").select_option(str(credit_fixtures["c_limited"]))
        page.locator("#saleNotes").fill("À conserver après refus vente")
        row0.locator(".sale-qty").fill("1")
        row0.locator(".sale-price").fill("6,00")
        page.locator("#addSaleLine").click()
        row1 = page.locator("#saleLines .doc-line-card").nth(1)
        row1.locator(".sale-item").select_option(credit_fixtures["item_key"])
        row1.locator(".sale-qty").fill("1")
        row1.locator(".sale-price").fill("4,01")
        page.locator("#salePrint").uncheck()
        with page.expect_response(lambda r: r.request.method == "POST" and "/operations/sales/new" in r.url) as rep:
            page.locator("#sale-form button[type=submit]").click()
        assert rep.value.status == 422
        alert = page.locator("#saleErrors")
        alert.wait_for()
        assert "Plafond" in alert.inner_text()
        assert page.evaluate("document.activeElement && document.activeElement.id") == "saleErrors"
        assert page.locator("#clientSelect").input_value() == str(credit_fixtures["c_limited"])
        assert page.locator("#saleTypeSelect").input_value() == "credit"
        assert page.locator("#saleNotes").input_value() == "À conserver après refus vente"
        assert not page.locator("#salePrint").is_checked()
        assert page.locator("#saleLines .doc-line-card").count() == 2
        assert page.locator("#saleLines .doc-line-card").nth(0).locator(".sale-price").input_value() == "6,00"
        assert page.locator("#saleLines .doc-line-card").nth(1).locator(".sale-price").input_value() == "4,01"
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "10,01 DA"
        # Correct line 2 by 1 cent -> 6,00 + 4,00 == 10,00 -> accepted 303
        page.locator("#saleLines .doc-line-card").nth(1).locator(".sale-price").fill("4,00")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "10,00 DA"
        with page.expect_response(lambda r: r.request.method == "POST" and "/operations/sales/new" in r.url) as rep_ok:
            page.locator("#sale-form button[type=submit]").click()
        assert rep_ok.value.status == 303
        assert rep_ok.value.headers["location"] == "/operations?type=sale"

        # Edition: badge MUST appear on initial load, all top labels MUST be linked
        edit_url = f"/operations/sales/document/{credit_fixtures['doc_id']}/edit"
        page.goto(local_server + edit_url, wait_until="load")
        edit_badge = page.locator("#saleEditClientCreditBadge")
        assert edit_badge.is_visible()
        assert "15,00 DA" in edit_badge.inner_text()
        assert "25,00 DA" in edit_badge.inner_text()
        assert page.locator("#saleDocumentEditForm > div > label").evaluate_all("ls => ls.every(l => l.control !== null)")

        # Price change to exact limit (7 + 3 = 10 -> 15 + 10 = 25)
        er0 = page.locator("#saleLines .doc-line-card").nth(0)
        er0.locator(".sale-price").fill("7,00")
        assert "alert-danger" not in edit_badge.get_attribute("class")
        assert not edit_badge.locator("[name=allow_overlimit]").count()

        # Price change to +1 cent (7.01 + 3 = 10.01 -> 25.01)
        er0.locator(".sale-price").fill("7,01")
        assert "alert-danger" in edit_badge.get_attribute("class")
        assert edit_badge.locator("[name=allow_overlimit]").is_visible()

        # FE-02-C in edition: 2 lines of 1 x 5,004 -> 10,00 DA (exact limit, NOT OVER)
        er1 = page.locator("#saleLines .doc-line-card").nth(1)
        er0.locator(".sale-qty").fill("1")
        er0.locator(".sale-price").fill("5,004")
        er1.locator(".sale-qty").fill("1")
        er1.locator(".sale-price").fill("5,004")
        assert page.locator("#saleDocumentTotal").inner_text().replace("\u202f", " ").replace("\xa0", " ") == "10,00 DA"
        assert "alert-danger" not in edit_badge.get_attribute("class")
        assert not edit_badge.locator("[name=allow_overlimit]").count()

        # Restore er0 to 7,01 for the switch/remove assertions
        er0.locator(".sale-price").fill("7,01")
        assert "alert-danger" in edit_badge.get_attribute("class")

        # Switch client to unlimited -> no overlimit warning
        page.locator("#saleEditClientSelect").select_option(str(credit_fixtures["c_none"]))
        assert "Plafond illimité" in edit_badge.inner_text()
        assert not edit_badge.locator("[name=allow_overlimit]").count()

        # Switch back and remove line 2 -> projected 15 + 7.01 = 22.01 <= 25
        page.locator("#saleEditClientSelect").select_option(str(credit_fixtures["c_edit"]))
        page.locator("#saleLines .doc-line-card").nth(1).locator(".doc-line-remove").click()
        assert "alert-danger" not in edit_badge.get_attribute("class")
        assert "2,99 DA" in edit_badge.inner_text()
        assert not edit_badge.locator("[name=allow_overlimit]").count()

        # Mobile 320px overflow check
        page.set_viewport_size({"width": 320, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        assert not ref_api_requests
        assert not pageerrors
        browser.close()
