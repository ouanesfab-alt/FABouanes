from __future__ import annotations

import os
import socket
import subprocess
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

import pytest
import uvicorn
from openpyxl import Workbook, load_workbook
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_register_erp_bridge import add_payment, cleanup, seed_sales
from test_register_integration import clean_client, seed_import

from app.core.models import Client, FinishedProduct
from app.core.uow import unit_of_work
from app.modules.admin.excel_import_service import parse_client_history_excel
from app.modules.workbooks.desktop import launch_excel
from app.modules.workbooks.folders import remember_folder
from app.modules.workbooks.sync import debt
from app.modules.workbooks.writer import check_package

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
        return client.id, product.id, product.name, client.name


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
    if width == 1024:
        workbook.create_sheet("Archives", 0).append(["Autre feuille"])
        workbook.active = 1
    recent = tmp_path / "Récent"
    recent.mkdir()
    client_id, product_id, name, client_name = erp_client.portal.call(_seed_order)
    path = recent / (client_name + ".xlsx")
    workbook.save(path)
    original = path.read_bytes()
    archive = tmp_path / path.name
    archive.write_bytes(original)
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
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
            expect(page.locator(".register-state")).to_be_hidden()
            page.locator("#register-state-filter").select_option("linked")
            expect(page.locator("#register-count")).to_have_text("0")
            page.locator("#register-state-filter").select_option("unlinked")
            expect(page.locator("#register-count")).to_have_text("1")
            page.locator("#register-state-filter").select_option("")
            expect(page.locator("#excel-mode, [name=register-mode]")).to_have_count(0)
            page.locator("#register-list a").first.click()
            expect(page.locator("#open-attach")).to_have_count(0)
            if width == 1024:
                sheet_choice = page.get_by_role("combobox", name="Feuille du registre")
                expect(sheet_choice).to_be_visible()
                expect(page.locator("#open-grid")).to_be_hidden()
                sheet_choice.select_option("Sheet")
            expect(page.locator(".register-grid tr[data-number]")).to_have_count(2)
            expect(page.locator("#client, [data-add]")).to_have_count(0)
            expect(page.locator("#excel-check, #directory-check, #open-check")).to_have_count(0)
            expect(page.locator("a[href^='/bons/registre/operations']")).to_have_count(0)
            expect(page.locator("#classeur")).not_to_contain_text("Contrôle")
            recent_url = local_server + page.locator("form.register-inline").get_attribute("action")
            expect(page.locator("form.register-inline")).to_be_visible()
            if width >= 1200:
                assert page.locator(".register-grid").evaluate("grid => grid.scrollWidth <= grid.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
            expect(page.locator("#grid-entry th")).to_have_text("3")
            if width == 360:
                assert page.locator(".register-grid").evaluate("grid => grid.scrollWidth <= grid.clientWidth + 1")
            if width == 1440:
                page.locator("[name=line_0_name]").fill("Inconnu")
                page.locator("[name=line_0_amount]").fill("42")
                page.locator("[name=line_0_amount]").press("Enter")
                expect(page.locator("[data-error]")).not_to_be_empty()
                expect(page.locator("[name=line_0_amount]")).to_have_value("42")
                assert path.read_bytes() == original
                page.locator("[data-remove]").first.click()
                page.locator("[name=line_0_name]").fill("1 bv 2400 et 3 croissance 12000")
                page.locator("[name=line_0_name]").press("Enter")
                expect(page.locator("[name=line_1_qty]")).to_have_value("3")
                expect(page.locator("[data-total]")).to_have_text("14 400,00 DA")
                page.locator("[data-remove]").last.click()
                page.locator("[data-remove]").first.click()
            page.locator("[name=line_0_name]").fill(name)
            page.locator("[name=line_0_qty]").fill("3")
            page.locator("[name=line_0_amount]").fill("12000")
            expect(page.locator("#grid-balance")).to_have_text("13 500,00")
            assert erp_client.portal.call(_read_order, client_id, product_id) == (500, 1500)
            assert path.read_bytes() == original
            with page.expect_response(lambda response: response.url == recent_url and response.request.method == "POST") as saved_sale:
                if width == 1440:
                    page.locator(".register-grid thead th").first.click()
                else:
                    page.locator("[name=line_0_amount]").press("Enter")
            assert saved_sale.value.status == 200, saved_sale.value.text()[:300]
            assert "application/json" in saved_sale.value.headers["content-type"]
            expect(page.locator(".register-grid tr[data-number]")).to_have_count(3)
            expect(page.locator("#grid-entry th")).to_have_text("4")
            transactions = page.locator("#register-operations").evaluate("link => link.href")
            assert page.request.get(transactions).text().count('data-row-key="') == 1
            assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13500)
            sheet = load_workbook(path, data_only=True).active
            assert sheet["C3"].value == 12000 and sheet["E3"].value == 13500
            if width == 1024:
                page.locator("tr[data-number='3'] td").nth(1).click()
                expect(page.locator("[data-field=name]")).to_have_value(name)
                expect(page.locator("[data-field=unit]")).to_have_value("50")
                page.locator("[data-field=qty]").fill("2")
                page.locator("[data-field=amount]").fill("8000")
                page.keyboard.press("Control+s")
                expect(page.locator("#grid-entry th")).to_have_text("6")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (400, 9500)
                sheet = load_workbook(path, data_only=True).active
                assert [sheet[cell].value for cell in ("C3", "C4", "C5", "E5")] == [12000, -12000, 8000, 9500]
                edited = load_workbook(path, data_only=True)
                assert sheet["B5"].value.endswith("sac (50kg) · " + name)
                edited.active["B5"] = "1 sac (50kg) · " + name
                edited.active["C5"] = 4000
                edited.active["E5"] = 5500
                edited.save(path)
                saved = path.read_bytes()
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("form:has([name=revision])")).to_contain_text("reste 450 kg")
                expect(page.locator("#classeur")).to_be_visible()
                assert erp_client.portal.call(_read_order, client_id, product_id) == (400, 9500)
                page.locator("button[value=revise]").click()
                expect(page.locator("#grid-balance")).to_have_text("5 500,00")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (450, 5500)
                assert path.read_bytes() == saved
                edited.active.append(["03/01/2026", "Versement", 0, 100, 5400])
                edited.save(path)
                saved = path.read_bytes()
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("#grid-entry th")).to_have_text("7", timeout=15000)
                expect(page.locator("#grid-balance")).to_have_text("5 400,00")
                expect(page.locator("#confirmation")).to_be_hidden()
                assert erp_client.portal.call(_read_order, client_id, product_id) == (450, 5400)
                assert path.read_bytes() == saved
                assert archive.read_bytes() == original
                assert not errors
                browser.close()
                return
            page.locator("[name=payment]").fill("500")
            expect(page.locator("#grid-balance")).to_have_text("13 000,00")
            page.locator("[name=payment]").blur()
            expect(page.locator("#grid-entry th")).to_have_text("5")
            assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13000)
            sheet = load_workbook(path, data_only=True).active
            assert sheet["D4"].value == 500 and sheet["E4"].value == 13000
            if width == 360:
                grid_url = page.url
                with monkeypatch.context() as paging:
                    paging.setattr("app.modules.reports.web.PAGE_SIZE", 3)
                    paging.setattr("app.modules.workbooks.reader.PAGE_SIZE", 3)
                    page.goto(grid_url.split("#")[0] + "&page=1")
                    expect(page.locator("#grid-entry")).to_be_hidden()
                    expect(page.locator("[data-edit-row='4']")).to_have_count(0)
                    page.locator("[data-edit-row='3']").click()
                    expect(page.locator("#grid-entry th")).to_have_text("3")
                    expect(page.locator("[name=line_0_name]")).to_have_value(name)
                    expect(page.locator(".register-toolbar")).to_be_visible()
                    page.get_by_text("Aller à la première ligne vide").click()
                    expect(page.locator("#grid-entry th")).to_have_text("5")
                page.goto(grid_url)
                page.locator("[data-edit-row='4']").click()
                expect(page.locator("#grid-entry th")).to_have_text("4")
                expect(page.locator("[name=payment]")).to_have_value("500.00")
                page.locator("[name=payment]").fill("750")
                expect(page.locator("#grid-balance")).to_have_text("12 750,00")
                page.locator("[name=payment]").press("Enter")
                expect(page.locator("#grid-entry th")).to_have_text("7")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 12750)
                sheet = load_workbook(path, data_only=True).active
                assert [sheet[cell].value for cell in ("D4", "D5", "D6", "E6")] == [500, -500, 750, 12750]
                page.locator("[data-edit-row='6']").click()
                page.locator("[data-cancel-event]").click()
                expect(page.locator("#classeur[open] #confirmation")).to_be_visible()
                expect(page.locator("#confirmation")).to_contain_text("13500.00 DA")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 12750)
                page.keyboard.press("Escape")
                expect(page.locator("#confirmation")).to_be_hidden()
                expect(page.locator("[name=payment]")).to_have_value("750.00")
                page.locator("[data-cancel-event]").click()
                page.locator("button[value=confirm]").click()
                expect(page.locator("#grid-entry th")).to_have_text("8")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13500)
                archive_row = page.locator("tr[data-number='2']")
                expect(archive_row.locator("input[data-cell]")).to_have_count(4)
                archived_amount = archive_row.locator("[data-cell=debit]")
                archived_amount.fill("1400")
                archived_amount.blur()
                expect(page.locator("#grid-sync")).to_have_text("Ligne 2 enregistrée")
                expect(page.locator("#grid-balance")).to_have_text("13 400,00")
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13400)
                sheet = load_workbook(path, data_only=True).active
                assert sheet["C2"].value == 1400 and sheet["E7"].value == 13400
                archive_row.locator("[data-cell=label]").fill("Report")
                archive_row.locator("[data-cell=label]").press("Enter")
                expect(page.locator(".history-row[data-dirty]")).to_have_count(0)
                assert load_workbook(path, data_only=True).active["B2"].value == "Report"
                page.locator("[name=payment]").fill("100")
                page.locator("#register-operations").click()
                page.wait_for_url(transactions)
                assert erp_client.portal.call(_read_order, client_id, product_id) == (350, 13300)
                assert load_workbook(path, data_only=True).active["D8"].value == 100
            if width in (768, 1440):
                if width == 768:
                    page.locator("#register-close").click()
                    expect(page.locator(".register-state")).to_be_hidden()
                    _open_excel(page, path, monkeypatch)
                    expect(page.locator("#excel-launch-status")).to_contain_text("En attente")
                    lock = path.with_name("~$" + path.name)
                    lock.touch()
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    expect(page.locator(".register-state")).to_have_text("Excel ouvert")
                    lock.unlink()

                    def include_unavailable_book(route):
                        payload = route.fetch().json()
                        payload["changes"].insert(0, {
                            "book": "offline", "name": "Indisponible.xlsx", "sheet": 0, "digest": "offline"
                        })
                        payload["states"]["offline"] = "review"
                        route.fulfill(json=payload)

                    page.route("**/registre/modifications", include_unavailable_book, times=1)
                    page.route("**/registre/synchroniser", lambda route: route.fulfill(status=503), times=1)
                if width == 1440:
                    page.locator("[name=line_0_name]").fill("Saisie en cours")
                excel = load_workbook(path, data_only=True)
                excel.active.append(["01/01/2026", name, 80, 0, 13080])
                excel.active.append(["01/01/2026", "Versement", 0, 250, 12830])
                excel.save(path)
                saved = path.read_bytes()
                if width == 1440:
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    expect(page.locator("#excel-watch")).to_contain_text(path.name + " (2)", timeout=15000)
                    expect(page.locator("[name=line_0_name]")).to_have_value("Saisie en cours")
                else:
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    expect(page.locator("#excel-watch")).to_contain_text("Indisponible.xlsx")
                    expect(page.locator("#excel-watch")).to_contain_text(path.name + " (2)", timeout=15000)
                    expect(page.locator("#excel-launch-status")).to_contain_text("Synchronisation terminée")
                    expect(page.locator(".register-state")).to_be_hidden()
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                    expect(page.locator("#excel-watch")).not_to_contain_text("Indisponible.xlsx")
                    expect(page.locator("#excel-watch")).to_contain_text(path.name + " (2)")
                    expect(page.get_by_role("link", name="Fiche FABouanes")).to_be_visible()
                    page.locator("#register-list a").first.click()
                    page.locator("#open-grid").click()
                    expect(page.locator("#grid-entry th")).to_have_text("7", timeout=15000)
                assert erp_client.portal.call(_read_order, client_id, product_id) == (349, 12830)
                assert path.read_bytes() == saved
                assert page.request.get(local_server + "/bons/registre/modifications").json()["changes"] == []
                if width == 768:
                    page.context.close()
                    excel.active.append(["03/01/2026", "Versement", 0, 50, 12780])
                    excel.save(path)
                    page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    _login(page, local_server, erp_credentials)
                    expect(page.locator("#excel-watch")).to_contain_text(path.name + " (1)", timeout=15000)
                    assert erp_client.portal.call(_read_order, client_id, product_id) == (349, 12780)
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
            assert not errors
            browser.close()
    finally:
        erp_client.portal.call(_clear_order, client_id, product_id)


@pytest.mark.parametrize("mixed", [False, True])
def test_existing_import_grid_and_native_excel(erp_credentials, erp_client, local_server, monkeypatch, mixed):
    setting = "FAB_REGISTER_MIXED_QA_FILE" if mixed else "FAB_REGISTER_RECOVERY_QA_FILE"
    if not os.getenv(setting):
        pytest.skip("Classeur de reprise Windows non fourni")
    source = Path(os.environ[setting])
    with ZipFile(source) as archive:
        check_package(archive)
        assert not any((member.endswith(".bin") and not member.startswith("xl/printerSettings/"))
                       or "externalLinks" in member or "connections" in member for member in archive.namelist())
    with TemporaryDirectory(prefix="fab-register-recovery-") as directory:
        path = Path(directory) / "Validation.xlsx"
        original = source.read_bytes()
        path.write_bytes(original)
        monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
        monkeypatch.setenv("FAB_REGISTER_DIR", directory)
        monkeypatch.setenv("FAB_DATA_DIR", str(path.parent / "settings"))
        data = parse_client_history_excel(str(path))
        assert (mixed or data["nb_dates_estimees"]) and data["rows"][-1]["montant_verse"] > 0
        day = date.fromisoformat(data["rows"][-1]["date"])
        client_id = erp_client.portal.call(seed_import, path.stem, data["rows"][:-1])
        identifiers = erp_client.portal.call(seed_sales, client_id, day) if mixed else ()
        expected = data["solde_final"] + (27000 + 4200 - 90000 if mixed else 0)
        verify = ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                  "-File", str(Path(__file__).with_name("verify_register_excel.ps1")), "-Path", str(path)]
        try:
            with sync_playwright() as driver:
                browser = driver.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _login(page, local_server, erp_credentials)
                page.goto(local_server + "/bons/registre")
                page.locator("#register-folder-open").click()
                page.locator("#register-folder-form button").first.click()
                expect(page.locator("#excel-watch")).to_contain_text("Validation.xlsx (1)", timeout=15000)
                page.locator("#register-list a").first.click()
                expect(page.locator("#grid-entry")).to_be_visible(timeout=12000)
                expect(page.locator("#classeur")).not_to_contain_text("Lecture seule")
                expect(page.locator(".history-row [data-cell=label]").last).to_be_editable()
                expect(page.locator("#excel-watch-status")).to_have_text("Synchronisation active")
                index = int(page.locator("#grid-entry th").inner_text())
                if mixed:
                    expect(page.locator("#grid-balance")).to_have_text("189 350,00")
                    assert index == 34
                label = page.locator(".history-row [data-cell=label]").last
                label.fill("Historique QA")
                label.press("Enter")
                expect(page.locator("#grid-sync")).to_contain_text("enregistrée", timeout=12000)
                last_imported = len(data["rows"]) - 2
                assert parse_client_history_excel(str(path))["rows"][last_imported]["designation"] == "Historique QA"
                page.locator("[name=payment]").fill("15")
                page.locator("[name=payment]").blur()
                expect(page.locator("#grid-entry th")).to_have_text(str(index + 1), timeout=12000)
                value = subprocess.check_output([*verify, "-Row", str(index), "-Verify"], text=True, timeout=20)
                assert Decimal(value.strip()) == expected - 15
                subprocess.run([*verify, "-Row", str(index + 1)], timeout=20, check=True)
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("#grid-entry th")).to_have_text(str(index + 2), timeout=15000)
                transactions = page.locator("#register-operations").evaluate("link => link.href")
                assert page.request.get(transactions).text().count('data-row-key="') == (6 if mixed else 3)
                assert parse_client_history_excel(str(path))["solde_final"] == expected - 25
                erp_client.portal.call(add_payment, client_id, date.today(), 123)
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(page.locator("#grid-entry th")).to_have_text(str(index + 3), timeout=15000)
                assert parse_client_history_excel(str(path))["solde_final"] == expected - 148
                assert source.read_bytes() == original
                assert not errors
                browser.close()
        finally:
            if mixed:
                erp_client.portal.call(cleanup, client_id, *identifiers)
            else:
                erp_client.portal.call(clean_client, client_id)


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
        expect(page.locator("#open-grid")).to_be_visible()
        page.locator("#open-excel").click()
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
