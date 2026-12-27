"""Real Chromium + PostgreSQL E2E tests for FABouanes Google Agenda (/agenda)."""

from __future__ import annotations

import os
import secrets
import socket
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.utils import tool_pages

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


def _login(page, base_url: str, credentials: dict[str, str]) -> None:
    endpoint = base_url + "/login"
    page.goto(endpoint, wait_until="domcontentloaded")
    page.fill('input[name="username"]', credentials["username"])
    page.fill('input[name="password"]', credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == endpoint) as reply:
        page.click('button[type="submit"]')
    assert reply.value.status == 303 and reply.value.headers["location"] == "/"
    page.wait_for_url(base_url + "/", wait_until="domcontentloaded", timeout=10000)


def _assert_no_overflow(page, width: int, label: str) -> None:
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"Horizontal overflow on {label} at {width}px: {overflow}px"


@pytest.mark.parametrize("width", VIEWPORTS)
def test_google_agenda_views_crud_and_responsive(erp_credentials, erp_client, local_server, tmp_path, monkeypatch, width):
    folders = SimpleNamespace(notes_dir=tmp_path / f"notes_{width}", pdf_reader_dir=tmp_path / f"pdf_{width}")
    folders.notes_dir.mkdir(parents=True, exist_ok=True)
    folders.pdf_reader_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tool_pages, "paths", folders)
    monkeypatch.setattr(tool_pages, "ensure_runtime_dirs", lambda: None)

    today = date.today().isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    marker = f"GC-{width}-{secrets.token_hex(3)}"
    ev_title = f"Livraison {marker}"

    # Seed one timed event + one overlapping + one all-day for realistic Google Calendar view
    tool_pages.create_user_note("Réunion matin", "Point stock", "mint", date=today, time_str="09:00", duration=60, location="Bureau", category="client")
    tool_pages.create_user_note("Appel fournisseur", "Soja 48%", "lavender", date=today, time_str="09:30", duration=60, category="fournisseur")
    tool_pages.create_user_note("Inventaire mensuel", "Silo principal", "yellow", date=today, all_day=True, category="livraison")

    page_errors: list[str] = []
    api_prefetch_calls: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": width, "height": 844}, service_workers="block")
        page = context.new_page()
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on("request", lambda req: api_prefetch_calls.append(req.url) if "/api/v1/" in req.url else None)

        _login(page, local_server, erp_credentials)

        # Old /notes route must be gone
        assert page.request.get(f"{local_server}/notes").status == 404

        page.goto(f"{local_server}/agenda", wait_until="domcontentloaded")
        page.locator("#gcalTimeView").wait_for(state="visible")
        _assert_no_overflow(page, width, "/agenda week (light)")
        timed_blocks = page.evaluate(
            """() => [...document.querySelectorAll('.gcal-time-event')].map(e => ({
                text: e.innerText,
                top: e.getBoundingClientRect().top,
                height: e.getBoundingClientRect().height,
                pos: getComputedStyle(e).position,
            }))"""
        )
        assert len(timed_blocks) == 2, f"Expected 2 timed events in week grid, got {timed_blocks}"
        assert all(b["pos"] == "absolute" for b in timed_blocks), f"Timed events must be position:absolute, got {timed_blocks}"
        if width == 1280:
            assert all(0 < b["top"] < 450 for b in timed_blocks), f"Timed events should be visible in 08:00-10:30 viewport, got {timed_blocks}"

        # Capture Google Calendar Week Dark/Light & Mobile screenshots
        if width in (390, 1280):
            os.makedirs(tmp_path, exist_ok=True)
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            page.wait_for_timeout(150)
            page.screenshot(path=os.path.join(tmp_path, f"gcal_week_dark_{width}.png"))
            if width == 1280:
                page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
                page.wait_for_timeout(150)
                page.screenshot(path=os.path.join(tmp_path, "gcal_week_light_1280.png"))

        # Verify "Mes agendas" category checkbox live filtering in Week view
        if width < 992:
            page.locator("#gcalMenuToggle").click()
        page.locator('#gcalMyCalendars input[data-cal-cat="client"]').uncheck()
        assert page.locator(".gcal-time-event").count() == 1
        page.locator('#gcalMyCalendars input[data-cal-cat="client"]').check()
        assert page.locator(".gcal-time-event").count() == 2

        # Verify Google Calendar keyboard shortcuts work even with focus on a checkbox ('m' -> Month, 'w' -> Week)
        page.keyboard.press("m")
        page.locator("#gcalMonthView").wait_for(state="visible")
        page.keyboard.press("w")
        page.locator("#gcalTimeView").wait_for(state="visible")
        if width < 992:
            page.keyboard.press("Escape")

        # Verify Dupliquer in popover creates a second event cleanly
        page.locator(".gcal-time-event").filter(has_text="Réunion matin").first.click()
        page.locator("#gcalPopover").wait_for(state="visible")
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/create") and r.status == 200):
            page.locator("#gcalPopoverDupBtn").click()
        page.locator("#gcalPopover").wait_for(state="hidden")
        assert page.locator(".gcal-time-event").count() == 3

        # Switch across all 4 Google Calendar views
        page.select_option("#gcalViewSelect", "day")
        page.locator("#gcalTimeView").wait_for(state="visible")
        _assert_no_overflow(page, width, "day view")

        page.select_option("#gcalViewSelect", "month")
        page.locator("#gcalMonthView").wait_for(state="visible")
        _assert_no_overflow(page, width, "month view")
        if width == 1280:
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            page.wait_for_timeout(100)
            page.screenshot(path=os.path.join(tmp_path, "gcal_month_dark_1280.png"))

        page.select_option("#gcalViewSelect", "schedule")
        page.locator("#gcalScheduleView").wait_for(state="visible")
        assert "Réunion matin" in page.locator("#gcalScheduleView").inner_text()
        _assert_no_overflow(page, width, "schedule view")

        # Open event modal via sidebar toggle + Créer button (or shortcut 'c')
        if width < 992:
            page.locator("#gcalMenuToggle").click()
        page.locator("#gcalCreateBtn").click()
        page.locator("#gcalEventModal").wait_for(state="visible")
        page.keyboard.press("Escape")
        assert page.locator("#gcalEventModal").is_hidden()

        # Empty title validation
        if width < 992:
            page.locator("#gcalMenuToggle").click()
        page.locator("#gcalCreateBtn").click()
        page.locator("#gcalSaveBtn").click()
        assert page.locator("#gcalFormError").is_visible()

        # Create timed recurring event with location & duration
        page.fill("#gcalTitleInput", ev_title)
        page.fill("#gcalDateInput", tomorrow)
        page.fill("#gcalTimeInput", "11:00")
        page.select_option("#gcalDurationInput", "90")
        page.fill("#gcalLocationInput", "Entrepôt Sud")
        page.select_option("#gcalCategoryInput", "livraison")
        page.select_option("#gcalRecurrenceInput", "weekly")
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/create") and r.status == 200):
            page.locator("#gcalSaveBtn").click()
        page.locator("#gcalEventModal").wait_for(state="hidden")

        # Reload and confirm persistence in Schedule view + popover + mark done + delete
        page.reload(wait_until="domcontentloaded")
        page.select_option("#gcalViewSelect", "schedule")
        page.locator("#gcalScheduleView").wait_for(state="visible")
        assert ev_title in page.locator("#gcalScheduleView").inner_text()

        page.locator("#gcalScheduleView .gcal-sched-main").filter(has_text=ev_title).first.click()
        page.locator("#gcalPopover").wait_for(state="visible")
        assert "11:00 – 12:30" in page.locator("#gcalPopoverWhen").inner_text()
        assert "Entrepôt Sud" in page.locator("#gcalPopoverLocation").inner_text()

        with page.expect_response(lambda r: r.url.endswith("/agenda/api/save") and r.status == 200):
            page.locator("#gcalPopoverDoneBtn").click()
        page.locator("#gcalPopover").wait_for(state="hidden")

        page.locator("#gcalScheduleView .gcal-sched-main").filter(has_text=ev_title).first.click()
        page.locator("#gcalPopoverDelBtn").click()
        page.locator("#gcalDeleteModal").wait_for(state="visible")
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/delete") and r.status == 200):
            page.locator("#gcalConfirmDeleteBtn").click()
        page.locator("#gcalDeleteModal").wait_for(state="hidden")
        assert ev_title not in page.locator("#gcalScheduleView").inner_text()

        # Check Google Tasks side panel, quick-add, star, complete, and full-page Board
        page.locator("#gcalTasksPanelBtn").click()
        page.locator("#gcalTasksPanel").wait_for(state="visible")
        _assert_no_overflow(page, width, "tasks panel")
        task_title = f"Tâche E2E {width}"
        page.fill("#gcalTaskQuickTitle", task_title)
        page.fill("#gcalTaskQuickDate", today)
        page.locator("#gcalTaskQuickStar").click()
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/create") and r.status == 200):
            page.locator("#gcalTaskQuickAddBtn").click()
        page.locator("#gcalTasksList .gcal-task-item").filter(has_text=task_title).first.wait_for(state="visible")
        if width == 1280:
            page.evaluate("() => window.scrollTo(0, 0)")
            page.screenshot(path=os.path.join(tmp_path, "gcal_tasks_panel_1280.png"))
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
            page.wait_for_timeout(120)
            page.screenshot(path=os.path.join(tmp_path, "gcal_tasks_panel_dark_1280.png"))

        # Switch to full-page Google Tasks board & create custom list
        page.locator("#gcalTasksExpandBtn").click()
        page.locator("#gcalTasksBoard").wait_for(state="visible")
        _assert_no_overflow(page, width, "tasks board")
        page.fill("#gcalNewListInput", "Livraisons")
        page.locator("#gcalNewListBtn").click()
        assert "Livraisons" in page.locator("#gcalBoardColumns").inner_text()
        if width == 1280:
            page.evaluate("() => window.scrollTo(0, 0)")
            page.screenshot(path=os.path.join(tmp_path, "gcal_tasks_board_dark_1280.png"))
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
            page.wait_for_timeout(120)
            page.screenshot(path=os.path.join(tmp_path, "gcal_tasks_board_1280.png"))
        page.locator("#gcalModeCalendar").click()
        page.locator("#gcalStage").wait_for(state="visible")

        # Complete and clean up the E2E task via Tasks panel (switch back from "Livraisons" filter to "all")
        if not page.locator("#gcalTasksPanel").is_visible():
            page.locator("#gcalTasksPanelBtn").click()
        page.locator("#gcalTasksPanel").wait_for(state="visible")
        page.select_option("#gcalTaskListFilter", "all")
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/save") and r.status == 200):
            page.locator("#gcalTasksList .gcal-task-item").filter(has_text=task_title).first.locator("[data-toggle-done]").click()
        page.locator("#gcalTasksDoneToggle").click()
        page.locator("#gcalTasksDoneList .gcal-task-item").filter(has_text=task_title).first.locator("[data-edit-task]").click()
        page.locator("#gcalEventModal").wait_for(state="visible")
        page.locator("#gcalDeleteBtn").click()
        page.locator("#gcalDeleteModal").wait_for(state="visible")
        with page.expect_response(lambda r: r.url.endswith("/agenda/api/delete") and r.status == 200):
            page.locator("#gcalConfirmDeleteBtn").click()
        page.locator("#gcalDeleteModal").wait_for(state="hidden")
        if width < 992:
            page.locator("#gcalTasksCloseBtn").click()

        # Check @media print zero overflow
        page.emulate_media(media="print")
        page.set_viewport_size({"width": width, "height": 844})
        print_overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert print_overflow <= 1, f"Print overflow on /agenda at {width}px: {print_overflow}px"

        browser.close()

    assert page_errors == [], f"Unexpected page errors at {width}px: {page_errors}"
    assert api_prefetch_calls == [], f"Unexpected /api/v1 prefetch calls without Bearer: {api_prefetch_calls}"
