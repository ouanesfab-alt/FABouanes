import json
import re
import secrets
import socket
import time
from datetime import date
from decimal import Decimal

import pytest
import uvicorn
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import sync_playwright

from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    Purchase,
    RawMaterial,
    Sale,
    Supplier,
    SupplierPayment,
)
from app.core.models_pkg.payments import PaymentType
from app.core.uow import unit_of_work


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


def _login(page, origin, credentials):
    page.goto(origin + "/login")
    page.locator("#usernameInput").fill(credentials["username"])
    page.locator("#passwordInput").fill(credentials["password"])
    with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + "/login"):
        page.locator(".btn-login").click()
    page.wait_for_url(origin + "/", wait_until="domcontentloaded")


def _parse_money(text: str) -> Decimal:
    cleaned = text.replace("\u202f", "").replace("\xa0", "").replace(" ", "").replace("DA", "").replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    assert match, f"Cannot parse money from {text!r}"
    return Decimal(match.group(0))


def _render_scf_nonzero_html() -> str:
    env = Environment(loader=FileSystemLoader("templates"), autoescape=select_autoescape(["html", "xml"]))
    env.globals["url_for"] = lambda name, **kw: f"/{name}"
    env.globals["csp_nonce"] = "fe06nonce"
    env.globals["csrf_token"] = "fe06csrf"
    tmpl = env.get_template("accounting_scf.html")
    ctx = {
        "balance": [],
        "tcr": {
            "chiffre_affaires": Decimal("100.00"),
            "achats_consommes": Decimal("40.00"),
            "marge_brute": Decimal("60.00"),
            "autres_charges_externes": Decimal("10.00"),
            "resultat_net": Decimal("50.00"),
        },
        "bilan": {
            "actif": {
                "stocks": Decimal("10.00"),
                "creances_clients": Decimal("20.00"),
                "avances_fournisseurs": Decimal("12.50"),
                "tresorerie_caisse": Decimal("30.00"),
                "total": Decimal("72.50"),
            },
            "passif": {
                "capitaux_propres": Decimal("5.00"),
                "dettes_fournisseurs": Decimal("15.00"),
                "avances_clients": Decimal("7.25"),
                "decouvert_caisse": Decimal("5.25"),
                "resultat_exercice": Decimal("40.00"),
                "total": Decimal("72.50"),
            },
        },
    }
    body = "".join(tmpl.blocks["content"](tmpl.new_context(ctx)))
    return f"<!doctype html><html lang='fr'><head><meta charset='utf-8'></head><body>{body}</body></html>"


def test_fe06_scf_nonzero_balance_cls_and_offline_resilience(erp_credentials, local_server):
    cls_init_script = """
        window.__clsShifts = [];
        try {
            new PerformanceObserver(list => {
                for (const e of list.getEntries()) {
                    if (!e.hadRecentInput) window.__clsShifts.push({v: e.value, t: e.startTime});
                }
            }).observe({type: 'layout-shift', buffered: true});
        } catch (err) {}
    """
    routes = ["/", "/operations", "/contacts", "/catalog", "/production", "/reports", "/accounting/scf", "/admin"]
    report = {"scf_nonzero": {}, "cls": {}, "mobile_numeric": {}, "offline": {}, "errors": {}}
    pageerrors = []
    ref_api_requests = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 360, "height": 800}, service_workers="block")
        page = context.new_page()
        page.set_default_timeout(10000)
        page.add_init_script(cls_init_script)
        page.on("pageerror", lambda e: pageerrors.append(str(e)))
        page.on(
            "request",
            lambda req: ref_api_requests.append(f"{req.method} {req.url}")
            if any(x in req.url for x in ("/api/v1/clients", "/api/v1/sellable-items", "/api/v1/suppliers", "/api/v1/raw-materials"))
            else None,
        )
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        # 1. Permanent non-zero SCF balance sheet equality in Chromium DOM
        page.set_content(_render_scf_nonzero_html(), wait_until="domcontentloaded")
        actif_col = page.locator("#bilanPane .col-lg-6").nth(0)
        passif_col = page.locator("#bilanPane .col-lg-6").nth(1)
        actif_rows = [_parse_money(actif_col.locator(".d-flex.justify-content-between.py-2").nth(i).locator("span").nth(1).inner_text()) for i in range(4)]
        passif_rows = [_parse_money(passif_col.locator(".d-flex.justify-content-between.py-2").nth(i).locator("span").nth(1).inner_text()) for i in range(5)]
        actif_total = _parse_money(actif_col.locator(".fs-5.fw-bold.font-monospace").inner_text())
        passif_total = _parse_money(passif_col.locator(".fs-5.fw-bold.font-monospace").inner_text())
        assert Decimal("12.50") in actif_rows
        assert Decimal("7.25") in passif_rows
        assert Decimal("5.25") in passif_rows
        assert sum(actif_rows) == actif_total == Decimal("72.50")
        assert sum(passif_rows) == passif_total == Decimal("72.50")
        report["scf_nonzero"] = {
            "actif_rows": [str(v) for v in actif_rows],
            "actif_total": str(actif_total),
            "passif_rows": [str(v) for v in passif_rows],
            "passif_total": str(passif_total),
        }

        # 2. CLS <= 0.1 & overflow across 360, 768, 1280 px on 8 core pages
        for route in routes:
            report["cls"][route] = {}
            for w in (360, 768, 1280):
                page.set_viewport_size({"width": w, "height": 800})
                page.goto(local_server + route, wait_until="load")
                page.wait_for_timeout(120)
                metrics = page.evaluate("""() => {
                    const shifts = window.__clsShifts || [];
                    let maxWin = 0, curWin = 0, winStart = 0, lastT = 0;
                    for (const s of shifts) {
                        if (!curWin || s.t - lastT > 1000 || s.t - winStart > 5000) {
                            winStart = s.t; curWin = 0;
                        }
                        curWin += s.v; lastT = s.t;
                        if (curWin > maxWin) maxWin = curWin;
                    }
                    return {
                        cls: Number(maxWin.toFixed(6)),
                        sum: Number(shifts.reduce((a, b) => a + b.v, 0).toFixed(6)),
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                    };
                }""")
                report["cls"][route][str(w)] = metrics
                assert not metrics["overflow"], f"Overflow on {route} at {w}px"
                assert metrics["cls"] <= 0.1, f"CLS {metrics['cls']} > 0.1 on {route} at {w}px"

        # Verify FE-05-KBD-01: numeric inputmode on admin retention fields
        assert page.locator("#retentionNightInput").get_attribute("inputmode") == "numeric"
        assert page.locator("#retentionEventInput").get_attribute("inputmode") == "numeric"
        report["mobile_numeric"] = {"retentionNightInput": "numeric", "retentionEventInput": "numeric"}

        # 3. Offline -> reconnect guard without uncaught pageerror or /api/v1 storm
        page.set_viewport_size({"width": 360, "height": 800})
        page.goto(local_server + "/operations", wait_until="load")
        context.set_offline(True)
        offline_status = page.evaluate("""async () => {
            try { await fetch('/operations', { cache: 'no-store' }); return 'ok'; }
            catch (e) { return 'network_error'; }
        }""")
        assert offline_status == "network_error"
        context.set_offline(False)
        online_status = page.evaluate("""async () => {
            const r = await fetch('/operations', { cache: 'no-store' });
            return r.status;
        }""")
        assert online_status == 200
        report["offline"] = {"offline_fetch": offline_status, "online_reconnect_status": online_status}

        browser.close()

    report["errors"] = {"pageerrors": pageerrors, "ref_api_requests": ref_api_requests}
    print("\nFE06_RESULT::" + json.dumps(report, ensure_ascii=False))
    assert not pageerrors, f"Unexpected pageerrors: {pageerrors}"
    assert not ref_api_requests, f"Unexpected /api/v1 requests: {ref_api_requests}"


def _read_bilan_snapshot(page, origin):
    target_url = origin + "/accounting/scf#bilan"
    if page.url.startswith(origin + "/accounting/scf"):
        page.reload(wait_until="load")
    else:
        page.goto(target_url, wait_until="load")
    page.locator("#bilan-tab").click()
    page.wait_for_timeout(120)
    actif_col = page.locator("#bilanPane .col-lg-6").nth(0)
    passif_col = page.locator("#bilanPane .col-lg-6").nth(1)

    def _map_rows(col):
        out = {}
        rows = col.locator(".d-flex.justify-content-between.py-2")
        for i in range(rows.count()):
            label = rows.nth(i).locator("span").nth(0).inner_text().strip()
            val = _parse_money(rows.nth(i).locator("span").nth(1).inner_text())
            out[label] = val
        return out

    actif = _map_rows(actif_col)
    passif = _map_rows(passif_col)
    actif_total = _parse_money(actif_col.locator(".fs-5.fw-bold.font-monospace").inner_text())
    passif_total = _parse_money(passif_col.locator(".fs-5.fw-bold.font-monospace").inner_text())

    def _find(mapping, prefix):
        for k, v in mapping.items():
            if prefix in k:
                return v
        raise AssertionError(f"Missing bilan row containing {prefix!r}: {list(mapping)}")

    return {
        "creances_clients": _find(actif, "Créances Clients"),
        "avances_fournisseurs": _find(actif, "Avances Fournisseurs"),
        "dettes_fournisseurs": _find(passif, "Dettes Fournisseurs"),
        "avances_clients": _find(passif, "Avances Clients"),
        "actif_rows_sum": sum(actif.values()),
        "actif_total": actif_total,
        "passif_rows_sum": sum(passif.values()),
        "passif_total": passif_total,
    }


def test_fe06_scf_distinct_parties_no_netting(erp_client, erp_credentials, local_server):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        before = _read_bilan_snapshot(page, local_server)

        async def _seed_parties():
            tag = secrets.token_hex(3)
            today = date(2026, 12, 26)
            async with unit_of_work() as session:
                rm = RawMaterial(name=f"BE06 RM {tag}", unit="kg", stock_qty=Decimal("10.0000"), avg_cost=Decimal("10.0000"))
                fp = FinishedProduct(name=f"BE06 FP {tag}", default_unit="kg", stock_qty=Decimal("10.0000"), avg_cost=Decimal("10.0000"), sale_price=Decimal("13.2500"))
                ca = Client(name=f"BE06 Client A {tag}", opening_credit=Decimal("0.00"))
                cb = Client(name=f"BE06 Client B {tag}", opening_credit=Decimal("0.00"))
                sa = Supplier(name=f"BE06 Fourn A {tag}")
                sb = Supplier(name=f"BE06 Fourn B {tag}")
                session.add_all([rm, fp, ca, cb, sa, sb])
                await session.flush()
                session.add_all([
                    Sale(
                        client_id=ca.id,
                        finished_product_id=fp.id,
                        quantity=Decimal("1.000000"),
                        unit="kg",
                        unit_price=Decimal("13.250000"),
                        total=Decimal("13.25"),
                        amount_paid=Decimal("0.00"),
                        balance_due=Decimal("13.25"),
                        sale_type="credit",
                        sale_date=today,
                    ),
                    Payment(
                        client_id=cb.id,
                        payment_type=PaymentType.AVANCE,
                        amount=Decimal("5.03"),
                        payment_date=today,
                    ),
                    Purchase(
                        supplier_id=sa.id,
                        raw_material_id=rm.id,
                        quantity=Decimal("4.000000"),
                        unit="kg",
                        unit_price=Decimal("10.000000"),
                        total=Decimal("40.00"),
                        purchase_date=today,
                    ),
                    SupplierPayment(
                        supplier_id=sa.id,
                        payment_type="versement",
                        amount=Decimal("15.00"),
                        payment_date=today,
                    ),
                    SupplierPayment(
                        supplier_id=sb.id,
                        payment_type="avance",
                        amount=Decimal("12.51"),
                        payment_date=today,
                    ),
                ])
                await session.flush()

        erp_client.portal.call(_seed_parties)
        after = _read_bilan_snapshot(page, local_server)
        browser.close()

    assert after["actif_rows_sum"] == after["actif_total"]
    assert after["passif_rows_sum"] == after["passif_total"]
    deltas = {
        k: str(after[k] - before[k])
        for k in ("creances_clients", "avances_clients", "dettes_fournisseurs", "avances_fournisseurs")
    }
    print("\nFE06_SCF_DELTAS::" + json.dumps(deltas))
    assert after["creances_clients"] - before["creances_clients"] == Decimal("13.25"), deltas
    assert after["avances_clients"] - before["avances_clients"] == Decimal("5.03"), deltas
    assert after["dettes_fournisseurs"] - before["dettes_fournisseurs"] == Decimal("25.00"), deltas
    assert after["avances_fournisseurs"] - before["avances_fournisseurs"] == Decimal("12.51"), deltas


def test_fe06_desktop_dblclick_maximizes_without_fullscreen(erp_credentials, local_server):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, service_workers="block")
        page.set_default_timeout(10000)
        page.add_init_script("""
            window.__winCalls = [];
            window.pywebview = {
                api: {
                    toggle_maximize() { window.__winCalls.push('maximize'); },
                    toggle_fullscreen() { window.__winCalls.push('fullscreen'); },
                    start_drag() { window.__winCalls.push('drag'); },
                },
            };
        """)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local_server + "/") else route.abort())
        _login(page, local_server, erp_credentials)

        page.goto(local_server + "/", wait_until="load")
        page.wait_for_timeout(100)
        page.evaluate("() => window.dispatchEvent(new Event('pywebviewready'))")
        # Full double-click sequence (mousedown/mouseup x2 + dblclick) must toggle maximize without triggering drag or fullscreen
        page.evaluate("""() => {
            window.__winCalls = [];
            const nav = document.getElementById('appNavbar');
            nav.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, buttons: 1, detail: 1, screenX: 200, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0, detail: 1, screenX: 200, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, buttons: 1, detail: 2, screenX: 200, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0, detail: 2, screenX: 200, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, detail: 2, screenX: 200, screenY: 20 }));
        }""")
        assert page.evaluate("() => window.__winCalls") == ["maximize"]

        # Holding mouse down and dragging >= 4px on empty navbar triggers drag exactly once
        page.evaluate("""() => {
            window.__winCalls = [];
            const nav = document.getElementById('appNavbar');
            nav.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, buttons: 1, detail: 1, screenX: 200, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, button: 0, buttons: 1, screenX: 202, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, button: 0, buttons: 1, screenX: 210, screenY: 20 }));
            nav.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0, screenX: 210, screenY: 20 }));
        }""")
        assert page.evaluate("() => window.__winCalls") == ["drag"]

        # Interactive control inside navbar must not maximize or drag
        page.evaluate("""() => {
            window.__winCalls = [];
            const btn = document.querySelector('#appNavbar a, #appNavbar button, #navClock');
            if (btn) {
                btn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, buttons: 1, detail: 1, screenX: 100, screenY: 20 }));
                btn.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, button: 0, buttons: 1, screenX: 120, screenY: 20 }));
                btn.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, detail: 2, screenX: 100, screenY: 20 }));
            }
        }""")
        assert page.evaluate("() => window.__winCalls") == []

        browser.close()
