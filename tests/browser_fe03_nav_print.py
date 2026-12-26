import json
import re
import secrets
import socket
import time
from datetime import date, timedelta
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
def multipage_fixtures(erp_client):
    async def setup():
        async with unit_of_work() as session:
            prod = (await session.execute(select(FinishedProduct).limit(1))).scalar_one_or_none()
            if prod is None:
                prod = FinishedProduct(
                    name="FE03 Produit Multi",
                    unit="unite",
                    stock_qty=Decimal("5000"),
                    sale_price=Decimal("10.00"),
                    avg_cost=Decimal("5.00"),
                )
                session.add(prod)
                await session.flush()

            client = Client(name="FE03 Client Multipage", opening_credit=Decimal("100.00"))
            session.add(client)
            await session.flush()

            # 55 synthetic sales -> guaranteed pagination + multi-page A4 PDF
            doc = SaleDocument(
                client_id=client.id,
                doc_number=f"FE03-{secrets.token_hex(4)}",
                sale_type="credit",
                total=Decimal("550.00"),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("550.00"),
                sale_date=date(2026, 12, 1),
                notes="FE03 multipage document",
            )
            session.add(doc)
            await session.flush()

            base_date = date(2026, 10, 1)
            sales = []
            for i in range(55):
                sales.append(
                    Sale(
                        document_id=doc.id,
                        client_id=client.id,
                        finished_product_id=prod.id,
                        quantity=Decimal("1.000000"),
                        unit="unite",
                        unit_price=Decimal("10.000000"),
                        total=Decimal("10.00"),
                        sale_type="credit",
                        sale_date=base_date + timedelta(days=i),
                        amount_paid=Decimal("0.00"),
                        balance_due=Decimal("10.00"),
                        cost_price_snapshot=Decimal("5.0000"),
                        profit_amount=Decimal("5.00"),
                        notes=f"Ligne synthétique {i + 1}",
                    )
                )
            session.add_all(sales)
            await session.flush()
            return {"client_id": client.id, "doc_id": doc.id, "expected_balance": "650,00 DA"}

    return erp_client.portal.call(setup)


def _login(page, origin, credentials):
    page.goto(origin + "/login")
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + "/login"):
        page.locator(".btn-login").click()
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


def _count_pdf_pages(pdf_bytes: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page(?!s)\b", pdf_bytes))


def test_fe03_navigation_tables_and_multipage_print(erp_credentials, multipage_fixtures, local_server):
    report = {"nav": {}, "bfcache": {}, "tables": {}, "history": {}, "print_history": {}, "print_doc": {}, "errors": {}}

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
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

        # 1. Desktop keyboard search overlay (Ctrl+K / Escape)
        page.wait_for_timeout(600)  # search overlay has 500ms load guard
        page.keyboard.press("Control+k")
        search_hidden_open = page.locator("#searchOverlay").evaluate("el => el.hidden")
        page.keyboard.press("Escape")
        search_hidden_closed = page.locator("#searchOverlay").evaluate("el => el.hidden")
        report["nav"]["desktop_search"] = {"opened": not search_hidden_open, "closed": search_hidden_closed}

        # Desktop navbar dropdown toggle
        dd_btn = page.locator(".nav-links .dropdown-toggle").first
        dd_exists = dd_btn.count() > 0
        dd_opened = False
        dd_closed = False
        if dd_exists:
            dd_btn.click()
            dd_opened = dd_btn.get_attribute("aria-expanded") == "true" or page.locator(".nav-links .dropdown-menu.show").count() > 0
            page.keyboard.press("Escape")
            dd_closed = page.locator(".nav-links .dropdown-menu.show").count() == 0
        report["nav"]["desktop_dropdown"] = {"exists": dd_exists, "opened": dd_opened, "closed": dd_closed}

        # 2. Back / forward visibility & bfcache
        page.goto(local_server + "/operations?type=payment", wait_until="load")
        page.goto(local_server + "/contacts?type=client", wait_until="load")
        page.go_back(wait_until="load")
        back_url = page.url
        back_opacity = page.locator(".app-content").evaluate("el => getComputedStyle(el).opacity")
        back_hidden_cls = page.locator(".app-content").evaluate("el => el.classList.contains('page-hidden')")
        page.go_forward(wait_until="load")
        fwd_url = page.url
        report["bfcache"] = {"back_url": back_url, "back_opacity": back_opacity, "back_hidden_cls": back_hidden_cls, "fwd_url": fwd_url}

        # 3. Mobile drawer menu at 360px
        page.set_viewport_size({"width": 360, "height": 800})
        page.goto(local_server + "/", wait_until="load")
        drawer_btn = page.locator("#drawerBtn")
        drawer_info = {"btn_count": drawer_btn.count(), "btn_visible": drawer_btn.is_visible()}
        if drawer_btn.count() > 0 and drawer_btn.is_visible():
            drawer_btn.click()
            page.wait_for_timeout(150)
            drawer_info["open_class"] = page.locator("#navDrawer").evaluate("el => el.className")
            drawer_tools = page.locator("#drawerToolsToggle")
            if drawer_tools.is_visible():
                drawer_tools.click()
                drawer_info["tools_expanded"] = drawer_tools.get_attribute("aria-expanded")
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
            drawer_info["after_esc_class"] = page.locator("#navDrawer").evaluate("el => el.className")
            # Re-open and close explicitly via #drawerClose button
            drawer_btn.click()
            page.wait_for_timeout(300)
            page.locator("#drawerClose").click()
            page.wait_for_timeout(300)
            drawer_info["after_close_class"] = page.locator("#navDrawer").evaluate("el => el.className")
        report["nav"]["mobile_drawer"] = drawer_info

        # 4. Tables scroll chaining & horizontal overflow across 320, 360, 768, 1280, 1920
        table_checks = {}
        for w in [320, 360, 768, 1280, 1920]:
            page.set_viewport_size({"width": w, "height": 800})
            page.goto(local_server + "/operations?type=payment", wait_until="load")
            table_checks[str(w)] = page.evaluate("""() => {
                const wraps = Array.from(document.querySelectorAll('.table-responsive'));
                return {
                    root_overflow: document.documentElement.scrollWidth > window.innerWidth,
                    wraps: wraps.map(el => ({
                        overscrollY: getComputedStyle(el).overscrollBehaviorY,
                        maxHeight: getComputedStyle(el).maxHeight
                    }))
                };
            }""")
        report["tables"] = table_checks

        # 5. Client history pagination (55 sales)
        cid = multipage_fixtures["client_id"]
        page.set_viewport_size({"width": 1280, "height": 800})
        page.goto(local_server + f"/contacts/clients/{cid}/history", wait_until="load")
        bal_txt = page.locator(".hist-balance-value").inner_text().replace("\u202f", " ").replace("\xa0", " ")
        hist_overscroll = page.locator(".table-responsive").first.evaluate("el => getComputedStyle(el).overscrollBehaviorY")
        hist_max_h = page.locator(".table-responsive").first.evaluate("el => getComputedStyle(el).maxHeight")
        has_page2 = page.locator("a.page-link[href*='page=2']").count() > 0
        page2_ok = False
        if has_page2:
            page.locator("a.page-link[href*='page=2']").first.click()
            page.wait_for_url("**page=2**")
            page2_ok = page.locator(".hist-balance-value").is_visible()
        report["history"] = {
            "balance": bal_txt,
            "overscrollY": hist_overscroll,
            "maxHeight": hist_max_h,
            "has_page2": has_page2,
            "page2_ok": page2_ok,
        }

        # 6. Multi-page print history (client_history_print.html)
        page.goto(local_server + f"/contacts/clients/{cid}/print-history", wait_until="load")
        page.emulate_media(media="print")
        thead_display = page.locator(".print-doc-table thead").evaluate("el => getComputedStyle(el).display")
        tr_break = page.locator(".print-doc-table tbody tr").first.evaluate("el => getComputedStyle(el).breakInside")
        sum_last = page.locator(".print-doc-summary tr").last.locator("td").last.inner_text().replace("\u202f", " ").replace("\xa0", " ")
        pdf_bytes = page.pdf(format="A4")
        pdf_pages = _count_pdf_pages(pdf_bytes)
        overflows_print = {}
        for w in [320, 360, 768, 1280]:
            page.set_viewport_size({"width": w, "height": 800})
            overflows_print[str(w)] = page.evaluate("({sw: document.documentElement.scrollWidth, iw: window.innerWidth, ov: document.documentElement.scrollWidth > window.innerWidth})")
        report["print_history"] = {
            "thead_display": thead_display,
            "tr_break_inside": tr_break,
            "summary_last": sum_last,
            "pdf_ok": pdf_bytes.startswith(b"%PDF"),
            "pdf_pages": pdf_pages,
            "pdf_bytes": len(pdf_bytes),
            "overflows_print": overflows_print,
        }

        # 7. print_document.html (/print/sale_document/{doc_id})
        doc_id = multipage_fixtures["doc_id"]
        page.emulate_media(media="screen")
        resp_doc = page.goto(local_server + f"/print/sale_document/{doc_id}", wait_until="load")
        page.emulate_media(media="print")
        doc_pdf = page.pdf(format="A4")
        doc_overflows = {}
        for w in [320, 360, 390, 768, 1280]:
            page.set_viewport_size({"width": w, "height": 800})
            doc_overflows[str(w)] = page.evaluate("({sw: document.documentElement.scrollWidth, iw: window.innerWidth, ov: document.documentElement.scrollWidth > window.innerWidth})")
        report["print_doc"] = {
            "status": resp_doc.status,
            "pdf_ok": doc_pdf.startswith(b"%PDF"),
            "pdf_pages": _count_pdf_pages(doc_pdf),
            "pdf_bytes": len(doc_pdf),
            "overflows_print": doc_overflows,
        }

        report["errors"] = {"pageerrors": pageerrors, "ref_api_requests": ref_api_requests}
        browser.close()

    print("\nFE03_AUDIT::" + json.dumps(report, ensure_ascii=False))
    assert report["nav"]["desktop_search"] == {"opened": True, "closed": True}
    assert report["nav"]["desktop_dropdown"] == {"exists": True, "opened": True, "closed": True}
    assert "open" in report["nav"]["mobile_drawer"].get("open_class", "")
    assert "open" not in report["nav"]["mobile_drawer"].get("after_esc_class", "open")
    assert "open" not in report["nav"]["mobile_drawer"].get("after_close_class", "open")
    assert report["nav"]["mobile_drawer"].get("tools_expanded") == "true"
    assert report["bfcache"]["back_opacity"] == "1"
    assert report["bfcache"]["back_hidden_cls"] is False
    assert report["history"]["has_page2"] is True and report["history"]["page2_ok"] is True
    assert report["history"]["overscrollY"] == "auto"
    assert report["print_history"]["pdf_ok"] is True and report["print_history"]["pdf_pages"] >= 2
    assert report["print_history"]["summary_last"] == multipage_fixtures["expected_balance"].replace(",00 ", " ")
    assert all(not v["ov"] for v in report["print_history"]["overflows_print"].values())
    assert report["print_doc"]["pdf_ok"] is True and report["print_doc"]["pdf_pages"] >= 2
    assert all(not v["ov"] for v in report["print_doc"]["overflows_print"].values())
    assert not report["errors"]["pageerrors"]
    assert not report["errors"]["ref_api_requests"]
