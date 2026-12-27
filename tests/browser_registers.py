from __future__ import annotations

import socket
import time
from uuid import uuid4

import pytest
import uvicorn
from openpyxl import Workbook, load_workbook
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text

from app.core.models import Client, FinishedProduct
from app.core.uow import unit_of_work
from app.modules.workbooks.desktop import launch_excel
from app.modules.workbooks.folders import remember_folder
from app.modules.workbooks.sync import debt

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


@pytest.mark.parametrize("width", [360, 1280])
def test_register_workspace(erp_credentials, local_server, tmp_path, monkeypatch, width):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "0")
    workbook = Workbook()
    workbook.active.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    workbook.active.append(["01/01/2026", "Ancien solde", 1500, 0, 1500])
    path = tmp_path / "Ferme des Oliviers.xlsx"
    workbook.save(path)
    original = path.read_bytes()
    errors = []
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        page.set_default_timeout(6000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        _login(page, local_server, erp_credentials)
        page.goto(local_server + "/bons")
        expect(page.locator("a[href='/bons/saisie']")).to_have_count(0)
        page.locator(".book-head a").first.click()
        page.locator("#register-search").fill("oliviers")
        page.locator("#register-list a").first.click()
        expect(page.locator("dialog#classeur")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#register-list a.active")).to_be_focused()
        expect(page.locator("#register-search")).to_have_value("oliviers")
        page.locator("#register-list a.active").click()
        page.get_by_text("Nouvelle opération · aperçu").click()
        page.locator(".order-editor summary").click()
        page.locator("[data-paste]").fill("1 bv 2400 et 3 croissance 12000")
        page.locator("[data-parse]").click()
        expect(page.locator(".order-row")).to_have_count(2)
        expect(page.locator("[data-total]")).to_have_text("14 400,00 DA")
        page.locator("[data-field=unit]").first.select_option("40")
        page.locator("[data-field=unit]").last.select_option("50")
        page.get_by_text("Vérifier le calcul").click()
        expect(page.locator("[data-result]")).to_contain_text("14400.00 DA")
        expect(page.locator("[data-result]")).to_contain_text("190 kg")
        expect(page.locator("[data-field=name]").last).to_have_value("croissance")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.screenshot(path=tmp_path / "register.png")
        page.locator("[data-remove]").last.click()
        expect(page.locator("[data-result]")).to_have_count(0)
        expect(page.locator("[data-total]")).to_have_text("2 400,00 DA")
        page.locator("[data-field=name]").fill("3 croissance")
        page.locator("[data-field=unit]").select_option("50")
        page.locator("[data-field=amount]").fill("12000")
        expect(page.locator("[data-field=qty]")).to_have_value("3")
        expect(page.locator("[data-weight]")).to_contain_text("150 kg")
        page.locator(".order-editor summary").click()
        page.locator("[data-paste]").fill("2 sacs de 40 kg BV 4900 DA + 1 qtvl 6000")
        page.locator("[data-parse]").click()
        expect(page.locator(".order-row")).to_have_count(3)
        expect(page.locator("[data-weight]")).to_contain_text("330 kg")
        expect(page.locator("[data-total]")).to_have_text("22 900,00 DA")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#register-close").click()
        page.locator(".book-head a").last.click()
        expect(page.locator("#bonsTableBody")).to_be_attached()
        assert not errors
        assert path.read_bytes() == original
        browser.close()


async def _seed_order():
    async with unit_of_work() as db:
        key = uuid4().hex
        client = Client(name="Ferme " + key)
        product = FinishedProduct(name="Aliment test " + key, stock_qty=500, sale_price=80)
        db.add_all([client, product])
        await db.flush()
        return client.id, product.id, product.name


async def _read_order(client_id, product_id):
    async with unit_of_work() as db:
        product = await db.get(FinishedProduct, product_id)
        return product.stock_qty, await debt(db, client_id)


async def _clear_order(client_id, product_id):
    async with unit_of_work() as db:
        for statement in (
            "DELETE FROM register_events WHERE book_key IN (SELECT book_key FROM register_links WHERE client_id=:client)",
            "DELETE FROM register_links WHERE client_id=:client",
            "DELETE FROM payments WHERE client_id=:client",
            "DELETE FROM sales WHERE client_id=:client AND finished_product_id=:product",
            "DELETE FROM stock_movements WHERE item_kind='finished' AND item_id=:product",
            "DELETE FROM client_history WHERE client_id=:client",
            "DELETE FROM clients WHERE id=:client",
            "DELETE FROM finished_products WHERE id=:product",
        ):
            await db.execute(text(statement), {"client": client_id, "product": product_id})


@pytest.mark.parametrize("width", [360, 768, 1024, 1440])
def test_sale_stock_and_balance_from_browser(erp_credentials, erp_client, local_server, tmp_path, monkeypatch, width):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    workbook = Workbook()
    workbook.active.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    workbook.active.append(["01/01/2025", "Ancien solde", 1500, 0, 1500])
    recent = tmp_path / "Récent"
    recent.mkdir()
    path = recent / "Ferme.xlsx"
    workbook.save(path)
    original = path.read_bytes()
    archive = tmp_path / path.name
    archive.write_bytes(original)
    client_id, product_id, name = erp_client.portal.call(_seed_order)
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
            page.set_default_timeout(6000)
            _login(page, local_server, erp_credentials)
            page.goto(local_server + "/bons/registre")
            page.evaluate("token => window.pywebview = {api:{choose_register_folder: async () => ({token})}}",
                          remember_folder(str(recent)))
            page.locator("#register-folder-open").click()
            expect(page.locator("#register-folder-dialog")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#register-folder-open")).to_be_focused()
            page.locator("#register-folder-open").click()
            page.locator("#register-choose").click()
            expect(page.locator(".register-folders strong")).to_contain_text("Récent")
            expect(page.locator(".register-state")).to_have_text("À associer")
            page.locator("#register-state-filter").select_option("linked")
            expect(page.locator("#register-count")).to_have_text("0")
            page.locator("#register-state-filter").select_option("unlinked")
            expect(page.locator("#register-count")).to_have_text("1")
            page.locator("#register-state-filter").select_option("")
            if width == 1440:
                _open_excel(page, path, monkeypatch)
                page.get_by_role("link", name="Associer le client").click()
            else:
                page.locator("#register-list a").first.click()
            page.get_by_text("Ajouter à la fin de cette feuille").click()
            recent_url = page.url
            page.locator("#client").select_option(str(client_id))
            page.locator("form:has(#client) input[type=checkbox]").check()
            page.locator("button[value=attach]").click()
            expect(page.locator(".register-grid tbody tr")).to_have_count(2)
            expect(page.locator("form.register-inline")).to_be_visible()
            if width >= 1200:
                assert page.locator(".register-grid").evaluate("grid => grid.scrollWidth <= grid.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            expect(page.locator("#grid-entry th")).to_have_text("3")
            page.locator("[name=line_0_name]").fill(name)
            page.locator("[name=line_0_qty]").fill("3")
            page.locator("[name=line_0_amount]").fill("12000")
            expect(page.locator("#grid-balance")).to_have_text("13 500,00")
            page.locator("button[value=review]").click()
            check = page.locator("#confirmation")
            expect(check).to_contain_text("reste 350 kg")
            expect(check).to_contain_text("13500.00 DA")
            assert erp_client.portal.call(_read_order, client_id, product_id) == (500, 1500)
            assert path.read_bytes() == original
            page.locator("button[value=confirm]").click()
            expect(page.locator(".register-grid tbody tr")).to_have_count(3)
            expect(page.locator("#grid-entry th")).to_have_text("4")
            assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13500)
            sheet = load_workbook(path, data_only=True).active
            assert sheet["C3"].value == 12000 and sheet["E3"].value == 13500
            if width == 1024:
                page.locator("#register-edit").click()
                expect(page.locator("[data-field=name]")).to_have_value(name)
                expect(page.locator("[data-field=unit]")).to_have_value("50")
                page.locator("[data-field=qty]").fill("2")
                page.locator("[data-field=amount]").fill("8000")
                page.locator("button[value=review]").click()
                expect(page.locator("#confirmation")).to_contain_text("9500.00 DA")
                page.locator("button[value=confirm]").click()
                expect(page.locator("#grid-entry th")).to_have_text("6")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (400, 9500)
                sheet = load_workbook(path, data_only=True).active
                assert [sheet[cell].value for cell in ("C3", "C4", "C5", "E5")] == [12000, -12000, 8000, 9500]
                assert archive.read_bytes() == original
                browser.close()
                return
            page.locator("[name=payment]").fill("500")
            expect(page.locator("#grid-balance")).to_have_text("13 000,00")
            page.locator("button[value=review]").click()
            expect(page.locator("#confirmation")).to_contain_text("13000.00 DA")
            page.locator("button[value=confirm]").click()
            expect(page.locator("#grid-entry th")).to_have_text("5")
            assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13000)
            sheet = load_workbook(path, data_only=True).active
            assert sheet["D4"].value == 500 and sheet["E4"].value == 13000
            if width == 360:
                page.locator("#register-edit").click()
                expect(page.locator("#amount")).to_have_value("500.00")
                page.locator("#amount").fill("750")
                page.locator("button[value=review]").click()
                expect(page.locator("#confirmation")).to_contain_text("12750.00 DA")
                page.locator("button[value=confirm]").click()
                expect(page.locator("#grid-entry th")).to_have_text("7")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 12750)
                sheet = load_workbook(path, data_only=True).active
                assert [sheet[cell].value for cell in ("D4", "D5", "D6", "E6")] == [500, -500, 750, 12750]
            if width in (768, 1440):
                if width == 768:
                    page.locator("#register-close").click()
                    expect(page.locator(".register-state")).to_have_text("Associé")
                    _open_excel(page, path, monkeypatch)
                    expect(page.locator("#excel-launch-status")).to_contain_text("fermez Excel")
                    lock = path.with_name("~$" + path.name)
                    lock.touch()
                    page.locator("#directory-check").click()
                    expect(page.locator(".register-state")).to_have_text("Excel ouvert")
                    lock.unlink()
                if width == 1440:
                    page.locator("[name=line_0_name]").fill("Saisie en cours")
                excel = load_workbook(path, data_only=True)
                excel.active.append(["01/01/2026", name, 80, 0, 13080])
                excel.active.append(["01/01/2026", "Versement", 0, 250, 12830])
                excel.save(path)
                saved = path.read_bytes()
                if width == 1440:
                    page.locator("#excel-check").click()
                    expect(page.locator("#excel-watch")).to_contain_text("Ferme.xlsx (2)", timeout=15000)
                    expect(page.locator("[name=line_0_name]")).to_have_value("Saisie en cours")
                else:
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    expect(page.locator("#excel-watch")).to_contain_text("Ferme.xlsx (2)", timeout=15000)
                    expect(page.locator("#excel-launch-status")).to_contain_text("Synchronisation terminée")
                    expect(page.locator(".register-state")).to_have_text("Associé")
                    page.get_by_role("link", name="Fiche FABouanes").click()
                    expect(page.locator("#grid-entry th")).to_have_text("7", timeout=15000)
                assert erp_client.portal.call(_read_order, client_id, product_id) == (349, 12830)
                assert path.read_bytes() == saved
                assert page.request.get(local_server + "/bons/registre/modifications").json()["changes"] == []
            assert archive.read_bytes() == original
            page.goto(local_server + "/bons/registre")
            page.locator("#register-folder-open").click()
            page.locator('[name=folder]').select_option('default')
            page.locator('#register-folder-form button').first.click()
            expect(page.locator(".register-folders strong")).to_contain_text(tmp_path.name)
            page.locator("#register-list a").first.click()
            expect(page.locator("form.register-inline")).to_have_count(0)
            assert page.request.get(recent_url).status == 409
            browser.close()
    finally:
        erp_client.portal.call(_clear_order, client_id, product_id)


def _open_excel(page, path, monkeypatch):
    page.evaluate("""() => {
        window.pywebview = {api: {open_register_excel: async ticket => {
            window.excelTicket = ticket;
            return true;
        }}};
        window.dispatchEvent(new Event('pywebviewready'));
    }""")
    with page.expect_response(lambda response: response.url.endswith("/registre/excel")) as opened:
        page.locator("#register-list a").first.click()
    assert opened.value.status == 200 and str(path) not in opened.value.text()
    page.wait_for_function("() => !!window.excelTicket")
    ticket = page.evaluate("window.excelTicket")
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr("app.modules.workbooks.desktop.excel_executable", lambda: "EXCEL.EXE")
        patch.setattr("app.modules.workbooks.desktop.subprocess.Popen", lambda args, **kwargs: calls.append(args))
        assert launch_excel(ticket)
        assert not launch_excel(ticket)
    assert calls == [["EXCEL.EXE", str(path)]]
    expect(page.locator("dialog#classeur")).not_to_be_visible()
