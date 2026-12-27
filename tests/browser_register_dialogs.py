from __future__ import annotations

import socket
import time
from io import BytesIO
from pathlib import Path

import pytest
import uvicorn
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

pytestmark = [pytest.mark.integration]

LONG_ACCENTED_BOOK = (
    "Coopérative Agricole d'Élevage Bovin — Béjaïa 2026.xlsx"
)
SECOND_BOOK = "Ferme_Ouanes_002.xlsx"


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


def _create_temp_workbooks(folder: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Registre"
    ws.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    for idx in range(1, 16):
        ws.append([f"{idx:02d}/01/2026", f"Aliment Bovin lot {idx} — Béjaïa", 2400, 0, idx * 2400])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    payload = buf.getvalue()
    (folder / LONG_ACCENTED_BOOK).write_bytes(payload)
    (folder / SECOND_BOOK).write_bytes(payload)


def _login(page, base_url: str, creds: dict[str, str]) -> None:
    page.goto(f"{base_url}/login", wait_until="domcontentloaded")
    page.fill('input[name="username"]', creds["username"])
    page.fill('input[name="password"]', creds["password"])
    with page.expect_response(lambda r: r.url.endswith("/login") and r.request.method == "POST"):
        page.click('button[type="submit"]')
    page.wait_for_url(f"{base_url}/", wait_until="domcontentloaded")


def _set_theme(page, theme: str) -> None:
    bs_theme = "dark" if theme == "dark" else "light"
    page.evaluate(
        """([t, bs]) => {
            document.documentElement.setAttribute('data-theme', t);
            document.documentElement.setAttribute('data-bs-theme', bs);
        }""",
        [theme, bs_theme],
    )
    page.wait_for_timeout(450)


def _assert_no_overflow(page, label: str, dialog_selector: str | None = None) -> None:
    metrics = page.evaluate(
        """(sel) => {
            const out = {
                docScrollW: document.documentElement.scrollWidth,
                innerW: window.innerWidth,
            };
            if (sel) {
                const el = document.querySelector(sel);
                if (el) {
                    const rect = el.getBoundingClientRect();
                    out.dialogScrollW = el.scrollWidth;
                    out.dialogClientW = el.clientWidth;
                    out.dialogLeft = rect.left;
                    out.dialogRight = rect.right;
                }
            }
            return out;
        }""",
        dialog_selector,
    )
    assert metrics["docScrollW"] <= metrics["innerW"] + 1, f"{label} page overflow: {metrics}"
    if dialog_selector and "dialogRight" in metrics:
        assert metrics["dialogLeft"] >= -1, f"{label} dialog clipped left: {metrics}"
        assert metrics["dialogRight"] <= metrics["innerW"] + 1, (
            f"{label} dialog clipped right: {metrics}"
        )


def _is_focus_within(page, selector: str) -> bool:
    return page.evaluate(
        """(sel) => {
            const container = document.querySelector(sel);
            return Boolean(container && container.contains(document.activeElement));
        }""",
        selector,
    )


def _matches_active_element(page, selector: str) -> bool:
    return page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            return Boolean(el && document.activeElement === el);
        }""",
        selector,
    )


def _matches_active_href(page, href: str) -> bool:
    return page.evaluate(
        """(targetHref) => {
            const active = document.activeElement;
            if (!active || active.tagName !== 'A') return false;
            return active.getAttribute('href') === targetHref;
        }""",
        href,
    )


@pytest.mark.parametrize("width,height", [(360, 800), (768, 900), (1440, 900)])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_register_folder_and_sheet_dialogs(
    erp_credentials,
    local_server,
    tmp_path,
    monkeypatch,
    width,
    height,
    theme,
):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "0")
    _create_temp_workbooks(tmp_path)

    js_errors: list[str] = []
    api_prefetches: list[str] = []

    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": width, "height": height},
            service_workers="block",
        )
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda exc: js_errors.append(str(exc)))
        page.on(
            "request",
            lambda req: api_prefetches.append(req.url) if "/api/v1/" in req.url else None,
        )

        _login(page, local_server, erp_credentials)
        page.goto(f"{local_server}/bons/registre", wait_until="domcontentloaded")
        _set_theme(page, theme)
        _assert_no_overflow(page, f"directory-{theme}-{width}")

        # 1) Folder dialog: #register-folder-open -> dialog#register-folder-dialog -> Escape -> focus return
        folder_open = page.locator("#register-folder-open")
        folder_dialog = page.locator("dialog#register-folder-dialog")
        expect(folder_open).to_be_visible()
        expect(folder_dialog).to_be_hidden()

        folder_open.click()
        expect(folder_dialog).to_be_visible()
        assert _is_focus_within(page, "dialog#register-folder-dialog"), (
            "Focus should move inside dialog#register-folder-dialog when opened"
        )
        _assert_no_overflow(page, f"folder-dialog-{theme}-{width}", "dialog#register-folder-dialog")

        page.keyboard.press("Escape")
        expect(folder_dialog).to_be_hidden()
        assert _matches_active_element(page, "#register-folder-open"), (
            "Focus should return to #register-folder-open after closing folder dialog with Escape"
        )

        # 2) Workbook dialog: #register-list a -> dialog#classeur -> print/PDF -> #register-close -> focus return
        first_book = page.locator("#register-list a").first
        first_href = first_book.get_attribute("href")
        assert first_href
        sheet_dialog = page.locator("dialog#classeur")
        expect(sheet_dialog).to_be_hidden()

        first_book.click()
        expect(sheet_dialog).to_be_visible()
        expect(sheet_dialog.locator(".register-grid table")).to_be_visible()
        assert _is_focus_within(page, "dialog#classeur"), (
            "Focus should move inside dialog#classeur when opened"
        )
        _assert_no_overflow(page, f"sheet-dialog-{theme}-{width}", "dialog#classeur")

        # Verify print layout and landscape PDF generation from open sheet dialog
        page.emulate_media(media="print")
        page.wait_for_timeout(150)
        print_state = page.evaluate(
            """() => {
                const grid = document.querySelector('dialog#classeur .register-grid');
                const gs = grid ? getComputedStyle(grid) : null;
                const head = document.querySelector('header.book-head');
                const aside = document.querySelector('aside');
                return {
                    headDisplay: head ? getComputedStyle(head).display : null,
                    asideDisplay: aside ? getComputedStyle(aside).display : null,
                    gridOverflow: gs ? gs.overflow : null,
                    gridMaxHeight: gs ? gs.maxHeight : null,
                    scrollW: document.documentElement.scrollWidth,
                    innerW: window.innerWidth,
                };
            }"""
        )
        assert print_state["headDisplay"] == "none", f"Header should be hidden in print: {print_state}"
        assert print_state["asideDisplay"] == "none", f"Directory should be hidden in print: {print_state}"
        assert print_state["gridOverflow"] == "visible", f"Grid overflow in print: {print_state}"
        assert print_state["gridMaxHeight"] == "none", f"Grid maxHeight in print: {print_state}"
        assert print_state["scrollW"] <= print_state["innerW"] + 1, (
            f"Print horizontal overflow: {print_state}"
        )

        pdf_bytes = page.pdf(landscape=True, print_background=True)
        assert pdf_bytes.startswith(b"%PDF") and len(pdf_bytes) > 1000

        # Return to screen mode and close via #register-close
        page.emulate_media(media="screen")
        page.wait_for_timeout(150)
        close_btn = sheet_dialog.locator("#register-close")
        expect(close_btn).to_be_visible()
        close_btn.click()
        expect(sheet_dialog).to_be_hidden()
        assert _matches_active_href(page, first_href), (
            f"Focus should return to clicked book link ({first_href}) after #register-close"
        )

        # 3) Reopen workbook dialog and close via Escape with focus restored
        first_book.click()
        expect(sheet_dialog).to_be_visible()
        page.keyboard.press("Escape")
        expect(sheet_dialog).to_be_hidden()
        assert _matches_active_href(page, first_href), (
            f"Focus should return to clicked book link ({first_href}) after Escape"
        )

        assert not js_errors, f"Unexpected JS errors: {js_errors}"
        assert not api_prefetches, f"Unexpected /api/v1/ requests: {api_prefetches}"

        browser.close()
