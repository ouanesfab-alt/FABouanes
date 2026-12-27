import socket
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from test_payment_reversal_integration import paid_document as paid_document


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


CLS_INIT_SCRIPT = """
    window.layoutShiftEntries = [];
    window.computeSessionWindowCLS = () => {
        let maxVal = 0;
        let sessionVal = 0;
        let sessionStart = 0;
        let prevStart = 0;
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
                startTime: entry.startTime,
                value: entry.value,
                hadRecentInput: entry.hadRecentInput
            });
        }
    }).observe({type: 'layout-shift', buffered: true});
"""


def login_in_browser(page, origin, credentials):
    endpoint = origin + "/login"
    assert page.goto(endpoint).status == 200
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("label").evaluate_all("labels => labels.every(label => label.control !== null)")
    toggle = page.locator("#togglePassword")
    assert toggle.get_attribute("aria-label") == "Afficher le mot de passe"
    assert toggle.get_attribute("aria-pressed") == "false"
    toggle.click()
    assert page.locator("#passwordInput").get_attribute("type") == "text"
    assert toggle.get_attribute("aria-pressed") == "true"
    assert toggle.get_attribute("aria-label") == "Masquer le mot de passe"
    toggle.click()
    assert page.locator("#passwordInput").get_attribute("type") == "password"
    assert toggle.get_attribute("aria-pressed") == "false"
    assert toggle.get_attribute("aria-label") == "Afficher le mot de passe"
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url == endpoint
    ) as reply:
        page.locator(".btn-login").click()
    assert reply.value.status == 303
    assert reply.value.headers["location"] == "/"
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


@pytest.mark.parametrize("width", [320, 360, 390, 768, 1024, 1280, 1920])
def test_payment_edit_in_chromium(erp_credentials, paid_document, local_server, width):
    endpoint = f"/operations/payments/{paid_document[2]}/edit"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.add_init_script(CLS_INIT_SCRIPT)
        errors = []
        ref_api_requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "request",
            lambda request: ref_api_requests.append(f"{request.method} {request.url}")
            if any(
                part in request.url
                for part in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials")
            )
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        login_in_browser(page, local_server, erp_credentials)
        assert page.goto(local_server + endpoint).status == 200
        form = page.locator(".payment-edit-grid")
        assert form.is_visible()
        assert form.locator("label").evaluate_all("labels => labels.every(label => label.control !== null)")
        page.evaluate("document.fonts.ready.then(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))")
        shift_sum = page.evaluate("window.layoutShiftEntries.filter(e => !e.hadRecentInput).reduce((a, e) => a + e.value, 0)")
        session_cls = page.evaluate("window.computeSessionWindowCLS()")
        assert shift_sum <= 0.1
        assert session_cls <= 0.1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        form.get_by_label("Notes").fill("À conserver après refus")
        form.get_by_label("Montant").fill("12,345")
        with page.expect_response(lambda response: response.request.method == "POST" and endpoint in response.url) as reply:
            form.get_by_role("button", name="Enregistrer").click()
        assert reply.value.status == 422
        form.get_by_role("alert").wait_for()
        assert page.evaluate("document.activeElement && document.activeElement.id") == "paymentErrors"
        assert form.get_by_label("Notes").input_value() == "À conserver après refus"
        assert form.get_by_label("Montant").input_value() == "12,345"
        assert form.get_by_label("Montant").get_attribute("aria-invalid") == "true"
        assert form.get_by_label("Montant").get_attribute("aria-describedby") == "paymentErrors"
        assert "deux décimales" in form.get_by_role("alert").inner_text()
        assert not form.get_by_role("button", name="Enregistrer").is_disabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        form.get_by_label("Montant").fill("12,50")
        with page.expect_response(lambda response: response.request.method == "POST" and endpoint in response.url) as reply:
            form.get_by_role("button", name="Enregistrer").click()
        assert reply.value.status == 303
        page.wait_for_url("**/operations?type=payment", wait_until="domcontentloaded")
        badge = page.locator(".tx-type.payment:visible").filter(has_text="Versement").first
        badge.wait_for(timeout=5000)
        assert badge.evaluate("""element => {
            const range = document.createRange();
            range.selectNodeContents(element);
            const lines = [...range.getClientRects()].filter(rect => rect.width > 0);
            return getComputedStyle(element).whiteSpace === 'nowrap' && lines.length === 1;
        }""")
        assert page.locator("body").is_visible()
        assert page.evaluate("performance.getEntriesByType('navigation')[0].responseStatus") == 200
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        client_path = f"/contacts/clients/{paid_document[0]}"
        assert page.goto(local_server + client_path).status == 200
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator(f'a[href$="{client_path}/history"]').first.click()
        page.wait_for_url("**" + client_path + "/history")
        assert page.locator(".hist-balance-value").is_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.go_back()
        page.wait_for_url("**" + client_path)
        print_link = page.locator(f'a[href$="{client_path}/print-history"]').first
        assert print_link.is_visible()
        assert page.goto(print_link.evaluate("link => link.href")).status == 200
        page.emulate_media(media="print")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        summary = page.locator(".print-doc-summary")
        assert summary.is_visible()
        assert "avances" in summary.inner_text().casefold()
        assert "12,50 DA" in summary.inner_text()
        assert summary.locator("tr").last.locator("td").last.inner_text() == "37,50 DA"
        assert page.pdf(format="A4").startswith(b"%PDF")
        assert not ref_api_requests
        assert not errors
        browser.close()


def test_sale_credit_badge_follows_price_and_line_removal(erp_client, erp_credentials, paid_document, local_server):
    from app.core.models import Client
    from app.core.uow import unit_of_work

    async def set_limit():
        async with unit_of_work() as session:
            customer = await session.get(Client, paid_document[0])
            customer.credit_limit = 25

    erp_client.portal.call(set_limit)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 768, "height": 900}, service_workers="block")
        page.set_default_timeout(5000)
        errors = []
        ref_api_requests = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "request",
            lambda request: ref_api_requests.append(f"{request.method} {request.url}")
            if any(
                part in request.url
                for part in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials")
            )
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        login_in_browser(page, local_server, erp_credentials)
        page.goto(local_server + "/operations/new?mode=vente")
        page.locator("#clientSelect").select_option(str(paid_document[0]))
        page.locator("#saleTypeSelect").select_option("credit")
        badge = page.locator("#clientCreditBadge")
        assert badge.is_visible()
        page.locator("#saleLines .sale-qty").fill("2")
        price = page.locator("#saleLines .sale-price")
        price.fill("5")
        assert "alert-danger" not in badge.get_attribute("class")
        price.fill("5,01")
        assert "25,02" in badge.inner_text()
        assert badge.locator("[name=allow_overlimit]").is_visible()
        page.locator("#saleLines .doc-line-remove").click()
        assert not badge.locator("[name=allow_overlimit]").count()
        assert not ref_api_requests
        assert not errors
        browser.close()
