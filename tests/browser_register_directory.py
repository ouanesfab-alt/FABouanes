from __future__ import annotations

import os
import socket
import time
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
import uvicorn
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

pytestmark = [pytest.mark.integration]

EXPECTED_WORKBOOK_COUNT = 355
LONG_ACCENTED_NAME = (
    "Coopérative Agricole d'Élevage Bovin & Laitier des Hauts-Plateaux — "
    "Région Étendue Béjaïa 2026.xlsx"
)
UNBREAKABLE_LONG_NAME = (
    "ÉtablissementTrèsLongSansEspacePourVérifierDécoupeEtDébordementHorizontal2026.xlsx"
)
ACCENTED_SEARCH_NAME = "Béjaïa Élevage Spécialisé.xlsx"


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


def _build_template_workbook_bytes() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Registre"
    ws.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    for idx in range(1, 36):
        total = idx * 1000
        ws.append([f"{(idx % 28) + 1:02d}/01/2026", f"Aliment Bovin lot {idx} — Béjaïa", 1000, 0, total])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _create_355_workbooks(folder: Path) -> tuple[str, str]:
    payload = _build_template_workbook_bytes()
    special_names = [
        LONG_ACCENTED_NAME,
        UNBREAKABLE_LONG_NAME,
        ACCENTED_SEARCH_NAME,
    ]
    for name in special_names:
        (folder / name).write_bytes(payload)
    remaining = EXPECTED_WORKBOOK_COUNT - len(special_names)
    for index in range(1, remaining + 1):
        (folder / f"Client_{index:03d}_Ferme_Ouanes.xlsx").write_bytes(payload)
    files = list(folder.glob("*.xlsx"))
    assert len(files) == EXPECTED_WORKBOOK_COUNT
    return LONG_ACCENTED_NAME, sha256(LONG_ACCENTED_NAME.encode()).hexdigest()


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


def _audit_list_geometry(page) -> dict:
    return page.evaluate(
        """() => {
            const links = [...document.querySelectorAll('#register-list a')].filter(
                el => !el.classList.contains('d-none') && el.offsetParent !== null
            );
            const items = links.map((a, idx) => {
                const ar = a.getBoundingClientRect();
                const aStyle = getComputedStyle(a);
                const strong = a.querySelector('strong');
                const sr = strong ? strong.getBoundingClientRect() : ar;
                const sStyle = strong ? getComputedStyle(strong) : null;
                const text = strong ? strong.textContent.trim() : '';
                const horizClip = strong ? (
                    strong.scrollWidth > strong.clientWidth + 1 ||
                    sr.right > ar.right + 1 ||
                    sr.left < ar.left - 1
                ) : false;
                const vertClip = strong ? (
                    strong.scrollHeight > strong.clientHeight + 1 ||
                    sr.bottom > ar.bottom + 1 ||
                    a.scrollHeight > a.clientHeight + 1
                ) : false;
                const ellipsis = sStyle ? (sStyle.textOverflow === 'ellipsis' && sStyle.overflow === 'hidden') : false;
                return {
                    idx,
                    text,
                    top: ar.top,
                    bottom: ar.bottom,
                    height: Math.round((ar.bottom - ar.top) * 100) / 100,
                    left: ar.left,
                    right: ar.right,
                    flexShrink: aStyle.flexShrink,
                    overflow: aStyle.overflow,
                    horizClip,
                    vertClip,
                    ellipsis,
                    scrollW: strong ? strong.scrollWidth : 0,
                    clientW: strong ? strong.clientWidth : 0,
                    scrollH: a.scrollHeight,
                    clientH: a.clientHeight,
                };
            });

            const cols = [];
            for (const item of items) {
                if (!cols.some(c => Math.abs(c - item.left) <= 8)) cols.push(item.left);
            }

            const overlaps = [];
            for (let i = 0; i < items.length; i++) {
                const a = items[i];
                for (let j = i + 1; j < items.length; j++) {
                    const b = items[j];
                    if (b.top >= a.bottom - 1) break;
                    const xOverlap = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                    const yOverlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                    if (xOverlap > 1 && yOverlap > 1) {
                        overlaps.push({ a: a.text, b: b.text, xOverlap, yOverlap });
                        if (overlaps.length >= 10) break;
                    }
                }
                if (overlaps.length >= 10) break;
            }

            const clipped = items.filter(i => i.horizClip || i.vertClip || i.ellipsis);
            const listEl = document.getElementById('register-list');
            const gridEl = document.querySelector('.register-grid');
            const listStyle = listEl ? getComputedStyle(listEl) : null;
            const gridStyle = gridEl ? getComputedStyle(gridEl) : null;

            return {
                count: items.length,
                columns: cols.length,
                display: listStyle ? listStyle.display : null,
                listScrollH: listEl ? listEl.scrollHeight : 0,
                listClientH: listEl ? listEl.clientHeight : 0,
                listOverscrollY: listStyle ? listStyle.overscrollBehaviorY : null,
                gridOverscrollY: gridStyle ? gridStyle.overscrollBehaviorY : null,
                overlaps,
                clippedCount: clipped.length,
                clippedSample: clipped.slice(0, 5),
                docScrollW: document.documentElement.scrollWidth,
                innerW: window.innerWidth,
            };
        }"""
    )


def _check_search_and_clear(page) -> None:
    search = page.locator("#register-search")
    count_badge = page.locator("#register-count")
    no_results = page.locator("#no-results")

    expect(count_badge).to_have_text(str(EXPECTED_WORKBOOK_COUNT))
    expect(no_results).to_be_hidden()

    # Accent-insensitive search
    search.fill("bejaia")
    expect(count_badge).to_have_text("2")
    visible_texts = page.locator("#register-list a:not(.d-none) strong").all_inner_texts()
    assert any("Béjaïa" in text for text in visible_texts)
    assert any("Coopérative" in text for text in visible_texts)
    expect(no_results).to_be_hidden()

    # Unbreakable long name search
    search.fill("sansespace")
    expect(count_badge).to_have_text("1")
    expect(page.locator("#register-list a:not(.d-none) strong")).to_contain_text("ÉtablissementTrèsLong")

    # Non-existent query -> empty state
    search.fill("zzzz_client_introuvable_999")
    expect(count_badge).to_have_text("0")
    expect(no_results).to_be_visible()

    # Clear button restores all 355 entries and hides itself
    clear_btn = page.locator("#register-search-clear")
    expect(clear_btn).to_be_visible()
    clear_btn.click()
    expect(count_badge).to_have_text(str(EXPECTED_WORKBOOK_COUNT))
    expect(no_results).to_be_hidden()
    expect(clear_btn).to_be_hidden()


@pytest.mark.parametrize("width,height", [(360, 800), (1280, 900), (1846, 1000)])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_register_directory_355_responsive_and_themes(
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
    selected_name, selected_key = _create_355_workbooks(tmp_path)
    shot_dir = Path(os.getenv("G15_SCREENSHOT_DIR", str(tmp_path / "shots")))
    shot_dir.mkdir(parents=True, exist_ok=True)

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

        # 1) Directory view (/bons/registre)
        page.goto(f"{local_server}/bons/registre", wait_until="domcontentloaded")
        _set_theme(page, theme)
        _check_search_and_clear(page)

        dir_geom = _audit_list_geometry(page)
        page.screenshot(path=shot_dir / f"g15_dir_{theme}_{width}.png", full_page=False)

        assert dir_geom["count"] == EXPECTED_WORKBOOK_COUNT
        assert dir_geom["columns"] == 1, f"Directory expected 1 vertical column, got {dir_geom['columns']}"
        assert dir_geom["docScrollW"] <= dir_geom["innerW"] + 1, f"Directory overflow: {dir_geom}"
        assert not dir_geom["overlaps"], f"Directory overlaps: {dir_geom['overlaps']}"
        assert dir_geom["clippedCount"] == 0, f"Directory clipped names: {dir_geom['clippedSample']}"

        # Verify directory scrolls smoothly to the very last workbook
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        page.wait_for_timeout(100)
        scroll_y = page.evaluate("window.scrollY")
        assert scroll_y > 0, "Directory page did not scroll with 355 workbooks"
        last_link = page.locator("#register-list a").last
        last_link.scroll_into_view_if_needed()
        expect(last_link).to_be_visible()

        # 2) Selected workbook view (?book=...#classeur)
        page.goto(
            f"{local_server}/bons/registre?book={selected_key}#classeur",
            wait_until="domcontentloaded",
        )
        _set_theme(page, theme)
        expect(page.locator("#classeur h2")).to_contain_text(selected_name[:-5])
        expect(page.locator(".register-grid table")).to_be_visible()

        if width < 1200:
            page.locator("#register-search").focus()
            page.wait_for_timeout(100)

        ws_geom = _audit_list_geometry(page)
        page.screenshot(path=shot_dir / f"g15_ws_{theme}_{width}.png", full_page=False)

        failures: list[str] = []
        if ws_geom["count"] != EXPECTED_WORKBOOK_COUNT:
            failures.append(f"Workspace count={ws_geom['count']}")
        if ws_geom["columns"] != 1:
            failures.append(
                f"Workspace sidebar columns={ws_geom['columns']} (display={ws_geom['display']})"
            )
        if ws_geom["docScrollW"] > ws_geom["innerW"] + 1:
            failures.append(f"Workspace overflow: {ws_geom['docScrollW']} > {ws_geom['innerW']}")
        if ws_geom["overlaps"]:
            failures.append(f"Workspace overlaps: {ws_geom['overlaps'][:3]}")
        if ws_geom["clippedCount"] > 0:
            failures.append(
                f"Workspace clipped={ws_geom['clippedCount']}/{ws_geom['count']} "
                f"sample={ws_geom['clippedSample'][:2]}"
            )
        if ws_geom["listScrollH"] <= ws_geom["listClientH"]:
            failures.append(
                f"Sidebar not scrollable: scrollH={ws_geom['listScrollH']} clientH={ws_geom['listClientH']}"
            )
        scrolled_to = page.evaluate(
            """() => {
                const list = document.getElementById('register-list');
                list.scrollTop = list.scrollHeight;
                return list.scrollTop;
            }"""
        )
        if scrolled_to <= 0:
            failures.append("Sidebar #register-list did not scroll")

        page.evaluate("document.getElementById('register-list').scrollTop = 0")
        _check_search_and_clear(page)

        # 3) Print preview & PDF generation of the selected sheet
        page.emulate_media(media="print")
        page.wait_for_timeout(150)
        print_state = page.evaluate(
            """() => {
                const grid = document.querySelector('.register-grid');
                const gs = grid ? getComputedStyle(grid) : null;
                const hidden = ['header.book-head', '.register-folders', 'aside'].map(sel => {
                    const el = document.querySelector(sel);
                    return { sel, display: el ? getComputedStyle(el).display : null };
                });
                const heading = document.querySelector('#classeur h2');
                return {
                    hidden,
                    headingDisplay: heading ? getComputedStyle(heading).display : null,
                    gridOverflow: gs ? gs.overflow : null,
                    gridMaxHeight: gs ? gs.maxHeight : null,
                    scrollW: document.documentElement.scrollWidth,
                    innerW: window.innerWidth,
                };
            }"""
        )
        for item in print_state["hidden"]:
            if item["display"] != "none":
                failures.append(f"Expected hidden in print: {item}")
        if print_state["headingDisplay"] == "none":
            failures.append("Sheet heading hidden in print")
        if print_state["gridOverflow"] != "visible":
            failures.append(f"Print grid overflow={print_state['gridOverflow']}")
        if print_state["gridMaxHeight"] != "none":
            failures.append(f"Print grid maxHeight={print_state['gridMaxHeight']}")
        if print_state["scrollW"] > print_state["innerW"] + 1:
            failures.append(f"Print overflow: {print_state['scrollW']} > {print_state['innerW']}")

        pdf_bytes = page.pdf(landscape=True, print_background=True)
        if not (pdf_bytes.startswith(b"%PDF") and len(pdf_bytes) > 1000):
            failures.append(f"Invalid PDF output ({len(pdf_bytes)} bytes)")

        if js_errors:
            failures.append(f"JS errors: {js_errors}")
        if api_prefetches:
            failures.append(f"/api/v1/ requests: {api_prefetches}")

        browser.close()

        assert not failures, (
            f"dir_cols={dir_geom['columns']} dir_overscrollY={dir_geom['listOverscrollY']} "
            f"ws_overscrollY={ws_geom['listOverscrollY']} grid_overscrollY={ws_geom['gridOverscrollY']} "
            f"pdf_bytes={len(pdf_bytes)} | FAILURES: " + " ; ".join(failures)
        )
