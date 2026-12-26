import json
import re
import secrets
import socket
import time
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from sqlalchemy import select

from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    ProductionBatch,
    RawMaterial,
    Sale,
    Supplier,
)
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
def fe05_fixtures(erp_client):
    async def setup():
        tag = secrets.token_hex(3)
        async with unit_of_work() as session:
            rm = RawMaterial(
                name=f"FE05 Matiere {tag}",
                unit="kg",
                stock_qty=Decimal("10.0000"),
                avg_cost=Decimal("50.0000"),
            )
            fp = FinishedProduct(
                name=f"FE05 Produit {tag}",
                default_unit="kg",
                stock_qty=Decimal("5.0000"),
                avg_cost=Decimal("80.0000"),
                sale_price=Decimal("100.0000"),
            )
            supplier = Supplier(name=f"FE05 Fournisseur {tag}")
            client = Client(
                name=f"FE05 Client {tag}",
                opening_credit=Decimal("0.00"),
                credit_limit=Decimal("500.00"),
            )
            session.add_all([rm, fp, supplier, client])
            await session.flush()

            sale = Sale(
                client_id=client.id,
                finished_product_id=fp.id,
                quantity=Decimal("1.000000"),
                unit="kg",
                unit_price=Decimal("100.000000"),
                total=Decimal("100.00"),
                amount_paid=Decimal("0.00"),
                balance_due=Decimal("100.00"),
                sale_type="credit",
                sale_date=date(2026, 12, 20),
                notes="FE05 vente credit 100 DA",
            )
            session.add(sale)
            fp.stock_qty = Decimal("4.0000")
            await session.flush()
            return {
                "rm_id": rm.id,
                "rm_name": rm.name,
                "fp_id": fp.id,
                "fp_name": fp.name,
                "supplier_id": supplier.id,
                "client_id": client.id,
                "client_name": client.name,
                "sale_id": sale.id,
            }

    return erp_client.portal.call(setup)


def _login(page, origin, credentials):
    page.goto(origin + "/login")
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + "/login"):
        page.locator(".btn-login").click()
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


def _get_csrf(page) -> str:
    token = page.evaluate(
        "() => document.querySelector('meta[name=\"csrf-token\"]')?.content || document.querySelector('input[name=\"csrf_token\"]')?.value || ''"
    )
    assert token, "Missing CSRF token"
    return token


def _parse_money(text: str) -> Decimal:
    cleaned = text.replace("\u202f", "").replace("\xa0", "").replace(" ", "").replace("DA", "").replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    assert match, f"Cannot parse money from {text!r}"
    return Decimal(match.group(0))


def test_fe05_acompte_annulation_stock_print_and_mobile_keyboard(erp_client, erp_credentials, fe05_fixtures, local_server):
    report = {
        "acompte_annulation": {},
        "purchase_production": {},
        "stock_after_return": {},
        "print_and_scf": {},
        "mobile_keyboard": {},
        "findings": [],
    }
    pageerrors = []
    ref_api_requests = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 360, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.on("pageerror", lambda e: pageerrors.append(str(e)))
        page.on(
            "request",
            lambda req: ref_api_requests.append(f"{req.method} {req.url}")
            if any(x in req.url for x in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        # ------------------------------------------------------------------
        # 1. Acompte (40 DA) + trop-percu (80 DA -> -20 DA) + annulation
        # ------------------------------------------------------------------
        cid = fe05_fixtures["client_id"]
        page.goto(local_server + "/operations/new?mode=avance", wait_until="load")
        assert page.locator("#paymentAmount").get_attribute("inputmode") == "decimal"
        page.locator("#paymentClientSelect").select_option(str(cid))
        page.locator("#paymentAmount").fill("40.00")
        if page.locator("#paymentPrint").count():
            page.locator("#paymentPrint").uncheck()
        with page.expect_response(lambda r: r.request.method == "POST" and "/operations/payments/new" in r.url) as rep:
            page.locator("#paymentSubmitBtn").click()
        assert rep.value.status == 303
        page.wait_for_load_state("domcontentloaded")

        page.goto(local_server + f"/contacts/clients/{cid}", wait_until="load")
        bal_after_40 = page.locator(".detail-ref-row").nth(1).locator(".detail-ref-value").inner_text()
        assert _parse_money(bal_after_40) == Decimal("60.00"), f"Expected 60.00 after 40 DA acompte, got {bal_after_40!r}"
        report["acompte_annulation"]["after_40_acompte"] = bal_after_40.strip()

        # Second payment 80 DA -> client credit balance -20.00 DA (avance client)
        page.goto(local_server + "/operations/new?mode=versement", wait_until="load")
        page.locator("#paymentClientSelect").select_option(str(cid))
        page.locator("#paymentAmount").fill("80.00")
        if page.locator("#paymentPrint").count():
            page.locator("#paymentPrint").uncheck()
        with page.expect_response(lambda r: r.request.method == "POST" and "/operations/payments/new" in r.url) as rep2:
            page.locator("#paymentSubmitBtn").click()
        assert rep2.value.status == 303
        page.wait_for_load_state("domcontentloaded")

        page.goto(local_server + f"/contacts/clients/{cid}", wait_until="load")
        bal_after_80 = page.locator(".detail-ref-row").nth(1).locator(".detail-ref-value").inner_text()
        report["acompte_annulation"]["after_80_payment"] = bal_after_80.strip()
        assert _parse_money(bal_after_80) == Decimal("-20.00"), f"Expected -20.00 after 40+80 on 100 DA, got {bal_after_80!r}"

        # Check SCF balance sheet while client has -20.00 DA (avance client)
        page.goto(local_server + "/accounting/scf#bilan", wait_until="load")
        bilan_tab = page.locator("#bilan-tab")
        bilan_tab.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(150)
        assert page.locator("#bilanPane").is_visible()
        actif_text = page.locator("#bilanPane .col-lg-6").nth(0).inner_text()
        passif_text = page.locator("#bilanPane .col-lg-6").nth(1).inner_text()
        assert "Avances Fournisseurs" in actif_text
        assert "Avances Clients" in passif_text
        assert "Découvert Caisse" in passif_text
        report["print_and_scf"]["scf_bilan_actif_text"] = actif_text
        report["print_and_scf"]["scf_bilan_passif_text"] = passif_text

        # Compare sum of displayed rows vs displayed total on Actif & Passif
        def _extract_bilan_rows(col_locator):
            rows = col_locator.locator(".d-flex.justify-content-between.py-2")
            return [_parse_money(rows.nth(i).locator("span").nth(1).inner_text()) for i in range(rows.count())]

        actif_vals = _extract_bilan_rows(page.locator("#bilanPane .col-lg-6").nth(0))
        passif_vals = _extract_bilan_rows(page.locator("#bilanPane .col-lg-6").nth(1))
        actif_total = _parse_money(page.locator("#bilanPane .col-lg-6").nth(0).locator(".fs-5.fw-bold.font-monospace").inner_text())
        passif_total = _parse_money(page.locator("#bilanPane .col-lg-6").nth(1).locator(".fs-5.fw-bold.font-monospace").inner_text())
        report["print_and_scf"]["actif_rows_sum"] = str(sum(actif_vals))
        report["print_and_scf"]["actif_total"] = str(actif_total)
        report["print_and_scf"]["passif_rows_sum"] = str(sum(passif_vals))
        report["print_and_scf"]["passif_total"] = str(passif_total)
        if sum(actif_vals) != actif_total:
            report["findings"].append(f"SCF_ACTIF_MISMATCH: sum={sum(actif_vals)} vs total={actif_total}")
        if sum(passif_vals) != passif_total:
            report["findings"].append(f"SCF_PASSIF_MISMATCH: sum={sum(passif_vals)} vs total={passif_total}")

        # Print overflow & PDF check on /accounting/scf
        for w in (320, 360, 390, 768, 1280):
            page.set_viewport_size({"width": w, "height": 800})
            page.emulate_media(media="print")
            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            report["print_and_scf"][f"scf_print_overflow_{w}"] = overflow
            if overflow:
                report["findings"].append(f"SCF_PRINT_OVERFLOW_{w}")
        page.emulate_media(media="print")
        scf_pdf = page.pdf(format="A4", print_background=True)
        assert scf_pdf.startswith(b"%PDF")
        report["print_and_scf"]["scf_pdf_bytes"] = len(scf_pdf)
        page.emulate_media(media="screen")
        page.set_viewport_size({"width": 360, "height": 800})

        # Cancel the 80 DA payment (via real POST with CSRF) -> balance returns to 60.00 DA
        async def _find_80_payment():
            async with unit_of_work() as s:
                res = await s.execute(select(Payment).where(Payment.client_id == cid, Payment.amount == Decimal("80.00")))
                return res.scalars().first().id

        pay80_id = erp_client.portal.call(_find_80_payment)
        page.goto(local_server + f"/contacts/clients/{cid}", wait_until="load")
        csrf = _get_csrf(page)
        del_status = page.evaluate(
            """async ({url, csrf}) => {
                const fd = new FormData();
                fd.append('csrf_token', csrf);
                const r = await fetch(url, { method: 'POST', body: fd });
                return r.status;
            }""",
            {"url": f"/operations/payments/{pay80_id}/delete", "csrf": csrf},
        )
        assert del_status in (200, 303)
        page.goto(local_server + f"/contacts/clients/{cid}", wait_until="load")
        bal_after_cancel = page.locator(".detail-ref-row").nth(1).locator(".detail-ref-value").inner_text()
        assert _parse_money(bal_after_cancel) == Decimal("60.00"), f"Expected 60.00 after cancelling 80 DA, got {bal_after_cancel!r}"
        report["acompte_annulation"]["after_cancel_80"] = bal_after_cancel.strip()

        # Check client history print shows 60 DA balance
        page.goto(local_server + f"/contacts/clients/{cid}/print-history", wait_until="load")
        hist_text = page.locator("body").inner_text()
        assert "60" in hist_text
        hist_pdf = page.pdf(format="A4", print_background=True)
        assert hist_pdf.startswith(b"%PDF")
        report["print_and_scf"]["client_history_pdf_bytes"] = len(hist_pdf)

        # ------------------------------------------------------------------
        # 2. Achats (10 kg) + Production (4,5 kg) + mobile keyboard checks
        # ------------------------------------------------------------------
        rm_id = fe05_fixtures["rm_id"]
        fp_id = fe05_fixtures["fp_id"]
        page.goto(local_server + "/operations/new?mode=achat", wait_until="load")
        page.locator("#supplierSelect").select_option(str(fe05_fixtures["supplier_id"]))
        p_row = page.locator("#purchaseLines .doc-line-card").nth(0)
        p_row.locator(".purchase-material").select_option(f"raw:{rm_id}")
        p_row.locator(".purchase-qty").fill("10")
        p_row.locator(".purchase-price").fill("50,00")
        page.locator("#purchasePrint").uncheck()
        with page.expect_response(lambda r: r.request.method == "POST" and "/operations/purchases/new" in r.url) as prep:
            page.locator("#purchaseDocumentForm button:not([type=button])").click()
        assert prep.value.status == 303
        page.wait_for_url("**/operations?type=purchase", wait_until="domcontentloaded")

        # Raw material stock should now be 10 + 10 = 20 kg
        async def _stock_snapshot():
            async with unit_of_work() as s:
                rm = (await s.execute(select(RawMaterial).where(RawMaterial.id == rm_id))).scalar_one()
                fp = (await s.execute(select(FinishedProduct).where(FinishedProduct.id == fp_id))).scalar_one()
                return str(rm.stock_qty), str(fp.stock_qty)

        rm_after_buy, fp_after_buy = erp_client.portal.call(_stock_snapshot)
        assert Decimal(rm_after_buy) == Decimal("20.0000")
        report["purchase_production"]["stock_after_purchase"] = {"raw": rm_after_buy, "finished": fp_after_buy}

        # Open /production/new at 360px and verify mobile keyboard + overflow + labels
        page.goto(local_server + "/production/new", wait_until="load")
        assert page.locator("#outputQty").get_attribute("inputmode") == "decimal"
        assert page.locator(".qty-input").nth(0).get_attribute("inputmode") == "decimal"
        unlinked_prod = page.locator("#productionForm label.form-label").evaluate_all(
            "ls => ls.filter(l => !l.control).map(l => l.textContent.trim())"
        )
        report["mobile_keyboard"]["production_unlinked_labels"] = unlinked_prod
        assert not unlinked_prod, f"Unlinked labels on production_new: {unlinked_prod}"

        for w in (320, 360, 390, 768, 1280):
            page.set_viewport_size({"width": w, "height": 800})
            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            assert not overflow, f"Overflow on /production/new at {w}px"
        page.set_viewport_size({"width": 360, "height": 800})

        page.locator("#finishedProduct").select_option(str(fp_id))
        page.locator("#outputQty").fill("4.5")
        ing_row = page.locator("#ingredientRows .ingredient-row").nth(0)
        ing_row.locator(".material-select").select_option(str(rm_id))
        ing_row.locator(".qty-input").fill("4.5")
        page.locator("#recipeName").fill("FE05 Recette")
        page.locator("#saveRecipe").uncheck()
        page.locator("#prodPrint").uncheck()
        assert "Recette équilibrée" in page.locator("#recipeStatus").inner_text()
        with page.expect_response(lambda r: r.request.method == "POST" and "/production/new" in r.url) as prod_rep:
            page.locator("#btnSubmit").click()
        assert prod_rep.value.status == 303
        page.wait_for_url("**/production", wait_until="domcontentloaded")

        rm_after_prod, fp_after_prod = erp_client.portal.call(_stock_snapshot)
        assert Decimal(rm_after_prod) == Decimal("15.5000")
        assert Decimal(fp_after_prod) == Decimal("8.5000")
        report["purchase_production"]["stock_after_production"] = {"raw": rm_after_prod, "finished": fp_after_prod}

        # Print production document PDF check
        async def _find_batch_id():
            async with unit_of_work() as s:
                return (
                    await s.execute(
                        select(ProductionBatch)
                        .where(ProductionBatch.finished_product_id == fp_id)
                        .order_by(ProductionBatch.id.desc())
                    )
                ).scalars().first().id

        batch_id = erp_client.portal.call(_find_batch_id)
        page.goto(local_server + f"/print/production/{batch_id}", wait_until="load")
        page.emulate_media(media="print")
        for w in (320, 360, 390, 768, 1280):
            page.set_viewport_size({"width": w, "height": 800})
            assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), (
                f"Print overflow on production bon at {w}px"
            )
        prod_pdf = page.pdf(format="A4", print_background=True)
        assert prod_pdf.startswith(b"%PDF")
        report["print_and_scf"]["production_pdf_bytes"] = len(prod_pdf)
        page.emulate_media(media="screen")
        page.set_viewport_size({"width": 360, "height": 800})

        # ------------------------------------------------------------------
        # 3. Stock apres retour / annulation (production + vente credit)
        # ------------------------------------------------------------------
        page.goto(local_server + "/production", wait_until="load")
        csrf_prod = _get_csrf(page)
        del_prod_status = page.evaluate(
            """async ({url, csrf}) => {
                const fd = new FormData();
                fd.append('csrf_token', csrf);
                const r = await fetch(url, { method: 'POST', body: fd });
                return r.status;
            }""",
            {"url": f"/production/{batch_id}/delete", "csrf": csrf_prod},
        )
        assert del_prod_status in (200, 303)
        rm_after_prod_del, fp_after_prod_del = erp_client.portal.call(_stock_snapshot)
        assert Decimal(rm_after_prod_del) == Decimal("20.0000"), f"Raw expected 20.0000, got {rm_after_prod_del}"
        assert Decimal(fp_after_prod_del) == Decimal("4.0000"), f"Finished expected 4.0000, got {fp_after_prod_del}"
        report["stock_after_return"]["after_production_delete"] = {"raw": rm_after_prod_del, "finished": fp_after_prod_del}

        # Delete the credit sale (1 kg finished) -> finished returns to 5.0000 kg
        sale_id = fe05_fixtures["sale_id"]
        del_sale_status = page.evaluate(
            """async ({url, csrf}) => {
                const fd = new FormData();
                fd.append('csrf_token', csrf);
                const r = await fetch(url, { method: 'POST', body: fd });
                return r.status;
            }""",
            {"url": f"/operations/sales/finished/{sale_id}/delete", "csrf": csrf_prod},
        )
        assert del_sale_status in (200, 303)
        rm_after_sale_del, fp_after_sale_del = erp_client.portal.call(_stock_snapshot)
        assert Decimal(fp_after_sale_del) == Decimal("5.0000"), f"Finished expected 5.0000 after sale return, got {fp_after_sale_del}"
        report["stock_after_return"]["after_sale_delete"] = {"raw": rm_after_sale_del, "finished": fp_after_sale_del}

        browser.close()

    report["errors"] = {"pageerrors": pageerrors, "ref_api_requests": ref_api_requests}
    print("\nFE05_RESULT::" + json.dumps(report, ensure_ascii=False))
    assert not pageerrors, f"Unexpected pageerrors: {pageerrors}"
    assert not ref_api_requests, f"Unexpected /api/v1 requests: {ref_api_requests}"
