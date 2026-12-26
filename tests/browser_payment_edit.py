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


@pytest.mark.parametrize("width", [360, 1280])
def test_payment_edit_in_chromium(erp_credentials, paid_document, local_server, width):
    endpoint = f"/operations/payments/{paid_document[2]}/edit"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.add_init_script("""
            window.layoutShifts = [];
            new PerformanceObserver(list => {
                for (const entry of list.getEntries()) {
                    if (!entry.hadRecentInput) window.layoutShifts.push(entry.value);
                }
            }).observe({type: 'layout-shift', buffered: true});
        """)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        page.goto(local_server + "/login")
        page.locator("#usernameInput").fill(erp_credentials["username"])
        page.locator("#passwordInput").fill(erp_credentials["password"])
        page.locator(".btn-login").click()
        page.wait_for_url(local_server + "/")
        assert page.goto(local_server + endpoint).status == 200
        form = page.locator(".payment-edit-grid")
        assert form.is_visible()
        assert form.locator("label").evaluate_all("labels => labels.every(label => label.control !== null)")
        page.evaluate("document.fonts.ready.then(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))")
        shifts = page.evaluate("window.layoutShifts")
        assert sum(shifts) <= 0.1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        form.get_by_label("Notes").fill("À conserver après refus")
        form.get_by_label("Montant").fill("12,345")
        with page.expect_response(lambda response: response.request.method == "POST" and endpoint in response.url) as reply:
            form.get_by_role("button", name="Enregistrer").click()
        assert reply.value.status == 422
        form.get_by_role("alert").wait_for()
        assert form.get_by_label("Notes").input_value() == "À conserver après refus"
        assert form.get_by_label("Montant").input_value() == "12,345"
        assert form.get_by_label("Montant").get_attribute("aria-invalid") == "true"
        assert "deux décimales" in form.get_by_role("alert").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        form.get_by_label("Montant").fill("12,50")
        with page.expect_response(lambda response: response.request.method == "POST" and endpoint in response.url) as reply:
            form.get_by_role("button", name="Enregistrer").click()
        assert reply.value.status == 303
        page.wait_for_url("**/operations?type=payment", wait_until="domcontentloaded")
        assert page.locator("body").is_visible()
        assert page.evaluate("performance.getEntriesByType('navigation')[0].responseStatus") == 200
        assert not errors
        browser.close()
