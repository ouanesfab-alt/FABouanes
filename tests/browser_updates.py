"""Browser E2E tests for FABouanes admin menu GitHub updates button & red dot indicator."""

from __future__ import annotations

import json
import os
import socket
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

pytestmark = [pytest.mark.integration]

VIEWPORTS = [320, 390, 1280]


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


@pytest.mark.parametrize("width", VIEWPORTS)
def test_admin_updates_button_red_dot_modal_and_apply(erp_credentials, local_server, tmp_path, width):
    page_errors: list[str] = []
    api_prefetch_calls: list[str] = []
    apply_called = {"count": 0, "has_csrf": False}

    def _mock_check(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "success": True,
                    "app_version": "2.3.0",
                    "repo_url": "https://github.com/ouanesfab-alt/FABouanes",
                    "mode": "git",
                    "branch": "main",
                    "local_sha": "962980a",
                    "remote_sha": "b7c4d21",
                    "commits_behind": 2,
                    "pending_commits": [
                        "b7c4d21 feat: google agenda + tasks",
                        "a123456 fix: mobile polish",
                    ],
                    "update_available": True,
                    "has_local_changes": False,
                    "can_apply": True,
                    "message": "2 mise(s) à jour disponible(s) depuis GitHub officiel.",
                    "error": "",
                    "checked_at": int(time.time()),
                }
            ),
        )

    def _mock_apply(route):
        body = route.request.post_data or ""
        apply_called["count"] += 1
        apply_called["has_csrf"] = "csrf_token" in body
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "success": True,
                    "before_sha": "962980a",
                    "after_sha": "b7c4d21",
                    "updated_commits": 2,
                    "already_up_to_date": False,
                    "restart_required": True,
                    "message": "Mise à jour terminée (2 commit(s) : 962980a → b7c4d21). Redémarrez FABouanes.",
                }
            ),
        )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 844}, service_workers="block")
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("request", lambda req: api_prefetch_calls.append(req.url) if "/api/v1/" in req.url else None)
        page.route("**/updates/api/check*", _mock_check)
        page.route("**/updates/api/apply", _mock_apply)

        _login(page, local_server, erp_credentials)
        page.goto(f"{local_server}/agenda", wait_until="domcontentloaded")

        # Confirm red dot appears automatically on desktop user menu or mobile drawer
        if width >= 768:
            page.locator("#userMenuUpdateDot").wait_for(state="visible")
            page.locator("#userMenuBtn").click()
            assert page.locator("a", has_text="Mot de passe").count() == 0
            page.locator("#navUpdateDot").wait_for(state="visible")
            page.locator("#navUpdatesBtn").click()
        else:
            page.locator("#drawerBtn").click()
            page.locator("#navDrawer.open").wait_for(state="visible")
            assert page.locator("#navDrawer a", has_text="Mot de passe").count() == 0
            page.locator("#drawerUpdateDot").wait_for(state="visible")
            page.locator("#drawerUpdatesBtn").click()

        page.locator("#updatesModal.show").wait_for(state="visible")
        page.locator("#updatesApplyBtn").wait_for(state="visible")
        pending_text = page.locator("#updatesPendingList").inner_text()
        assert "b7c4d21" in pending_text
        assert "feat: google agenda + tasks" in pending_text

        overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        assert overflow <= 1, f"Horizontal overflow on updates modal at {width}px: {overflow}px"

        if width == 1280:
            os.makedirs(tmp_path, exist_ok=True)
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            page.wait_for_timeout(150)
            page.screenshot(path=os.path.join(tmp_path, "updates_modal_dark_1280.png"))
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
            page.wait_for_timeout(150)
            page.screenshot(path=os.path.join(tmp_path, "updates_modal_light_1280.png"))

        # Click apply update -> CSRF sent, red dots cleared, Reload button shown
        page.locator("#updatesApplyBtn").click()
        page.locator("#updatesReloadBtn").wait_for(state="visible")
        assert apply_called["count"] == 1
        assert apply_called["has_csrf"] is True
        assert page.locator("#navUpdateDot").is_hidden()
        assert page.locator("#drawerUpdateDot").is_hidden()
        assert page.locator("#userMenuUpdateDot").is_hidden()

        browser.close()

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
    assert api_prefetch_calls == [], f"Unexpected /api/v1 prefetch calls: {api_prefetch_calls}"
