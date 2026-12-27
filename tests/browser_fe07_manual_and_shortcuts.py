"""Chromium verification for the bilingual user manual (FR/AR) and real shortcuts."""

from __future__ import annotations

import socket
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright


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


def _login(page, base_url: str, credentials: dict[str, str]) -> None:
    page.goto(base_url + "/login", wait_until="load")
    page.fill('input[name="username"]', credentials["username"])
    page.fill('input[name="password"]', credentials["password"])
    page.click('button[type="submit"]')
    page.wait_for_url(lambda url: "/login" not in url, timeout=10000)


def test_fe07_manual_bilingual_rtl_dark_and_shortcuts(erp_credentials, local_server):
    page_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort(),
        )
        _login(page, local_server, erp_credentials)

        # Open admin manual directly in dark mode
        page.goto(local_server + "/admin?focus=manual", wait_until="load")
        page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
        page.locator("#page-1-1.active").wait_for(state="visible")
        assert page.locator("#adminManual .toc-item").count() == 18

        # Switch to chapter 6-4 (real shortcuts)
        page.locator('#adminManual .toc-item[data-chapter="6-4"]').click()
        page.locator("#page-6-4.active").wait_for(state="visible")
        text_fr = page.locator("#page-6-4 .lang-fr").inner_text()
        assert "Ctrl + K" in text_fr and "Alt + S" in text_fr
        assert page.locator("#page-6-4 .bg-light").count() == 0

        # Switch to Arabic RTL
        page.click("#btnSwitchLanguage")
        assert page.locator("#adminManual").get_attribute("dir") == "rtl"
        assert page.locator("#page-6-4 .lang-ar").is_visible()
        assert not page.locator("#page-6-4 .lang-fr").is_visible()
        text_ar = page.locator("#page-6-4 .lang-ar").inner_text()
        assert "Ctrl + K" in text_ar and "Alt + S" in text_ar
        assert "سابرينا" not in text_ar

        # No horizontal overflow on desktop (1280px) or mobile (360px)
        for width in (1280, 360):
            page.set_viewport_size({"width": width, "height": 800})
            page.wait_for_timeout(120)
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 1, f"Horizontal overflow at {width}px: {overflow}px"

        # Alt + / opens shortcutsModal and Escape closes it
        page.set_viewport_size({"width": 1280, "height": 800})
        page.locator("body").click(position={"x": 10, "y": 10})
        page.keyboard.press("Alt+/")
        page.locator("#shortcutsModal.show").wait_for(state="visible")
        page.wait_for_timeout(450)
        page.keyboard.press("Escape")
        page.locator("#shortcutsModal").wait_for(state="hidden")

        browser.close()

    assert page_errors == [], f"Unexpected page errors: {page_errors}"
