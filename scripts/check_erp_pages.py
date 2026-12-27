"""Run read-only navigation checks against a disposable local ERP server."""

import os
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright


PAGES = (
    "/", "/contacts", "/catalog", "/operations", "/expenses", "/reports", "/accounting/scf",
    "/production", "/agenda", "/bons", "/mobile-connect", "/quick-add", "/admin", "/change-password",
    "/operations/new", "/contacts/new", "/catalog/new", "/operations/sales/new",
    "/operations/payments/new", "/operations/purchases/new", "/production/new",
)

REDIRECTS = {
    "/operations/sales/new": "/operations/new?mode=vente",
    "/operations/payments/new": "/operations/new?mode=versement",
    "/operations/purchases/new": "/operations/new?mode=achat",
}

OBSERVERS = """
window.sample = {shift: 0, lcp: null};
new PerformanceObserver(list => {
    for (const entry of list.getEntries()) {
        if (!entry.hadRecentInput) window.sample.shift += entry.value;
    }
}).observe({type:'layout-shift', buffered:true});
new PerformanceObserver(list => {
    window.sample.lcp = list.getEntries().at(-1).startTime;
}).observe({type:'largest-contentful-paint', buffered:true});
"""


def main():
    port = int(os.environ["FAB_TEST_PORT"])
    base = f"http://127.0.0.1:{port}"
    failures = []
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(viewport={"width": 375, "height": 812}, service_workers="block")
        page.on("pageerror", lambda error: failures.append((urlsplit(page.url).path, str(error))))
        page.add_init_script(OBSERVERS)
        page.goto(base + "/login")
        page.fill("#usernameInput", os.environ["FAB_TEST_USER"])
        page.fill("#passwordInput", os.environ["FAB_TEST_PASSWORD"])
        page.click("button[type=submit]")
        page.wait_for_url(base + "/", timeout=12000)
        for path in PAGES:
            try:
                page.set_viewport_size({"width": 375, "height": 812})
                response = page.goto(base + path, wait_until="domcontentloaded", timeout=12000)
                page.wait_for_timeout(480)
                sample = page.evaluate("window.sample")
                expected = base + REDIRECTS.get(path, path)
                if not response or response.status != 200 or page.url != expected:
                    failures.append((path, "navigation"))
                if sample["shift"] > 0.1:
                    failures.append((path, "layout shift"))
                for width in (375, 320, 768, 1440):
                    page.set_viewport_size({"width": width, "height": 850})
                    page.wait_for_timeout(80)
                    if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
                        failures.append((path, width))
                print(path, sample)
            except Error as error:
                failures.append((path, str(error)))
        browser.close()
    if failures:
        raise SystemExit(failures)


if __name__ == "__main__":
    main()
