"""Deterministic coverage tests for production/reports/users web routes and web deps (G-COV-2).

Uses real FastAPI routing, CSRF, Jinja2 templates, and PostgreSQL fixtures.
"""

from __future__ import annotations

import decimal
import io
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.routing import NoMatchFound

from app.core.auth_cookie import AUTH_COOKIE_NAME, build_auth_cookie_value
from app.core.database import execute_db, query_db
from app.core.models import User
from app.core.security import get_client_fingerprint
from app.modules.production.web import parse_production_form
from app.web import deps


def _csrf_token(client, path: str = "/") -> str:
    res = client.get(path)
    if res.status_code != 200:
        res = client.get("/login")
    assert res.status_code == 200
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', res.text) or re.search(
        r'name="csrf_token"\s+value="([^"]+)"', res.text
    )
    assert m, "Missing CSRF token"
    return m.group(1)


class _DummyForm(dict):
    def __init__(self, values: dict, lists: dict | None = None):
        super().__init__(values)
        self._lists = lists or {}

    def getlist(self, key: str):
        return list(self._lists.get(key, []))


# ── Production web routes ─────────────────────────────────────────────────────


def test_parse_production_form_invalid_decimals_and_raw_items():
    form = _DummyForm(
        {
            "finished_product_id": "7",
            "output_quantity": "not-a-number",
            "production_date": "2026-12-26",
            "notes": "batch note",
        },
        {
            "raw_material_id[]": ["1", "bad-id", ""],
            "quantity[]": ["2,5", "xyz", ""],
        },
    )
    parsed = parse_production_form(form)
    assert parsed["finished_product_id"] == 7
    assert parsed["output_quantity"] is None
    assert len(parsed["items"]) == 2
    assert parsed["items"][0]["raw_material_id"] == 1
    assert parsed["items"][0]["quantity"] == decimal.Decimal("2.5")
    assert parsed["items"][1] == {"raw_material_id": "bad-id", "quantity": "xyz"}


def test_production_web_full_lifecycle(erp_client):
    csrf = _csrf_token(erp_client, "/production")
    headers = {"X-CSRF-Token": csrf}

    old_fin = query_db("SELECT id FROM finished_products WHERE name = %s", ("GCOV2 Aliment Prod",), one=True)
    if old_fin:
        execute_db("DELETE FROM production_batch_items WHERE batch_id IN (SELECT id FROM production_batches WHERE finished_product_id = %s)", (old_fin["id"],))
        execute_db("DELETE FROM production_batches WHERE finished_product_id = %s", (old_fin["id"],))
        execute_db("DELETE FROM saved_recipe_items WHERE recipe_id IN (SELECT id FROM saved_recipes WHERE finished_product_id = %s)", (old_fin["id"],))
        execute_db("DELETE FROM saved_recipes WHERE finished_product_id = %s", (old_fin["id"],))
        execute_db("DELETE FROM finished_products WHERE id = %s", (old_fin["id"],))
    execute_db("DELETE FROM raw_materials WHERE name = %s", ("GCOV2 Mais Prod",))
    execute_db(
        "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price, alert_threshold, threshold_qty) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        ("GCOV2 Mais Prod", "kg", decimal.Decimal("50"), decimal.Decimal("10"), decimal.Decimal("15"), decimal.Decimal("0"), decimal.Decimal("0")),
    )
    execute_db(
        "INSERT INTO finished_products (name, default_unit, stock_qty, sale_price, avg_cost, alert_threshold) VALUES (%s, %s, %s, %s, %s, %s)",
        ("GCOV2 Aliment Prod", "kg", decimal.Decimal("0"), decimal.Decimal("25"), decimal.Decimal("0"), decimal.Decimal("0")),
    )
    raw_id = query_db("SELECT id FROM raw_materials WHERE name = %s", ("GCOV2 Mais Prod",), one=True)["id"]
    finished_id = query_db("SELECT id FROM finished_products WHERE name = %s", ("GCOV2 Aliment Prod",), one=True)["id"]

    # GET pages
    assert erp_client.get("/production").status_code == 200
    assert erp_client.get("/production/new").status_code == 200

    # Permission denied guards
    with patch("app.modules.production.web.require_permission", return_value=deps.login_redirect()):
        assert erp_client.get("/production", follow_redirects=False).status_code == 303
        assert erp_client.post("/production", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
        assert erp_client.get("/production/recipes/1", follow_redirects=False).status_code == 303
        assert erp_client.get("/production/new", follow_redirects=False).status_code == 303
        assert erp_client.post("/production/new", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
        assert erp_client.post("/production/1/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
        assert erp_client.post("/production/edit-notes", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303

    # Missing recipe returns 404
    assert erp_client.get("/production/recipes/999999").status_code == 404

    # Invalid POST /production (ValidationError) flashes error & redirects
    bad_prod = erp_client.post(
        "/production",
        data={
            "csrf_token": csrf,
            "finished_product_id": str(finished_id),
            "output_quantity": "-5",
            "production_date": "2026-12-26",
            "raw_material_id[]": [str(raw_id)],
            "quantity[]": ["5"],
        },
        follow_redirects=False,
    )
    assert bad_prod.status_code == 303
    assert bad_prod.headers["location"] == "/production"

    # Valid POST /production creates batch
    ok_prod = erp_client.post(
        "/production",
        data={
            "csrf_token": csrf,
            "finished_product_id": str(finished_id),
            "output_quantity": "10",
            "production_date": "2026-12-26",
            "notes": "prod direct",
            "raw_material_id[]": [str(raw_id)],
            "quantity[]": ["10"],
        },
        follow_redirects=False,
    )
    assert ok_prod.status_code == 303

    # Valid POST /production/new with save_recipe + print_after
    ok_new = erp_client.post(
        "/production/new",
        data={
            "csrf_token": csrf,
            "finished_product_id": str(finished_id),
            "output_quantity": "5",
            "production_date": "2026-12-26",
            "notes": "prod new",
            "save_recipe": "1",
            "recipe_name": "Recette GCOV2",
            "print_after": "1",
            "raw_material_id[]": [str(raw_id)],
            "quantity[]": ["5"],
        },
        follow_redirects=False,
    )
    assert ok_new.status_code == 303
    assert ok_new.headers["location"].startswith("/print/production/")

    # Invalid POST /production/new redirects back to /production/new
    bad_new = erp_client.post(
        "/production/new",
        data={
            "csrf_token": csrf,
            "finished_product_id": str(finished_id),
            "output_quantity": "0",
            "production_date": "2026-12-26",
            "raw_material_id[]": [str(raw_id)],
            "quantity[]": ["1"],
        },
        follow_redirects=False,
    )
    assert bad_new.status_code == 303
    assert bad_new.headers["location"] == "/production/new"

    # Fetch saved recipe detail
    with patch(
        "app.modules.production.web.recipe_detail",
        new=AsyncMock(
            return_value={
                "name": "Recette GCOV2",
                "finished_product_id": finished_id,
                "items": [{"raw_material_id": raw_id, "quantity": decimal.Decimal("5")}],
            }
        ),
    ):
        rec = erp_client.get("/production/recipes/1")
        assert rec.status_code == 200
        assert rec.json()["success"] is True
        assert rec.json()["data"]["name"] == "Recette GCOV2"

    # Edit notes (invalid id -> error flash, valid id -> success flash)
    bad_notes = erp_client.post(
        "/production/edit-notes",
        data={"csrf_token": csrf, "batch_id": "abc", "production_date": "2026-12-26", "notes": "x"},
        follow_redirects=False,
    )
    assert bad_notes.status_code == 303

    batch = query_db(
        "SELECT id FROM production_batches WHERE finished_product_id = %s ORDER BY id DESC LIMIT 1",
        (finished_id,),
        one=True,
    )
    assert batch is not None
    ok_notes = erp_client.post(
        "/production/edit-notes",
        data={"csrf_token": csrf, "batch_id": str(batch["id"]), "production_date": "2026-12-26", "notes": "updated"},
        headers=headers,
        follow_redirects=False,
    )
    assert ok_notes.status_code == 303

    # Delete existing batch and missing batch
    del_ok = erp_client.post(f"/production/{batch['id']}/delete", data={"csrf_token": csrf}, follow_redirects=False)
    assert del_ok.status_code == 303
    del_missing = erp_client.post("/production/999999/delete", data={"csrf_token": csrf}, follow_redirects=False)
    assert del_missing.status_code == 303

    # Cleanup
    remaining = query_db("SELECT id FROM production_batches WHERE finished_product_id = %s", (finished_id,))
    for row in remaining:
        erp_client.post(f"/production/{row['id']}/delete", data={"csrf_token": csrf}, follow_redirects=False)
    execute_db("DELETE FROM saved_recipe_items WHERE recipe_id IN (SELECT id FROM saved_recipes WHERE finished_product_id = %s)", (finished_id,))
    execute_db("DELETE FROM saved_recipes WHERE finished_product_id = %s", (finished_id,))
    execute_db("DELETE FROM raw_materials WHERE id = %s", (raw_id,))
    execute_db("DELETE FROM finished_products WHERE id = %s", (finished_id,))


# ── Reports web routes (notes, sw.js, pdf-reader/bons) ────────────────────────


def test_reports_notes_sw_and_bons(erp_client, tmp_path):
    csrf = _csrf_token(erp_client, "/agenda")
    headers = {"X-CSRF-Token": csrf}

    # Agenda API CRUD + validation + errors
    assert erp_client.get("/agenda").status_code == 200
    with patch("app.modules.reports.web.create_user_note", return_value={"id": "n1", "title": "T"}):
        r_create = erp_client.post(
            "/agenda/api/create",
            data={"csrf_token": csrf, "title": "T", "content": "C", "color": "blue"},
            headers=headers,
        )
        assert r_create.status_code == 200
        assert r_create.json()["success"] is True

    with patch("app.modules.reports.web.create_user_note", side_effect=RuntimeError("disk full")):
        r_create_err = erp_client.post("/agenda/api/create", data={"csrf_token": csrf, "title": "T"}, headers=headers)
        assert r_create_err.status_code == 500

    assert erp_client.post("/agenda/api/save", data={"csrf_token": csrf, "id": ""}, headers=headers).status_code == 400
    with patch("app.modules.reports.web.save_user_note", return_value={"id": "n1"}):
        r_save = erp_client.post(
            "/agenda/api/save",
            data={"csrf_token": csrf, "id": "n1", "title": "T2", "pinned": "true"},
            headers=headers,
        )
        assert r_save.status_code == 200
    with patch("app.modules.reports.web.save_user_note", side_effect=RuntimeError("save err")):
        assert erp_client.post("/agenda/api/save", data={"csrf_token": csrf, "id": "n1"}, headers=headers).status_code == 500

    assert erp_client.post("/agenda/api/delete", data={"csrf_token": csrf, "id": ""}, headers=headers).status_code == 400
    with patch("app.modules.reports.web.delete_user_note", return_value=True):
        assert erp_client.post("/agenda/api/delete", data={"csrf_token": csrf, "id": "n1"}, headers=headers).json() == {"success": True}
    with patch("app.modules.reports.web.delete_user_note", side_effect=RuntimeError("del err")):
        assert erp_client.post("/agenda/api/delete", data={"csrf_token": csrf, "id": "n1"}, headers=headers).status_code == 500

    # Unauthenticated guards on agenda/bons/sw
    with patch("app.modules.reports.web.get_current_user", return_value=None):
        assert erp_client.get("/agenda", follow_redirects=False).status_code == 303
        assert erp_client.post("/agenda/api/create", headers=headers).status_code == 401
        assert erp_client.post("/agenda/api/save", headers=headers).status_code == 401
        assert erp_client.post("/agenda/api/delete", headers=headers).status_code == 401
        assert erp_client.get("/bons", follow_redirects=False).status_code == 303
        assert erp_client.post("/bons", headers=headers, follow_redirects=False).status_code == 303
        assert erp_client.get("/bons/file/test.pdf", follow_redirects=False).status_code == 303

    # /sw.js dynamic version injection + fallback on read error
    sw_resp = erp_client.get("/sw.js")
    assert sw_resp.status_code == 200
    assert "CACHE_NAME" in sw_resp.text
    with patch("app.modules.reports.web.re.sub", side_effect=OSError("cant inject")):
        sw_fb = erp_client.get("/sw.js")
        assert sw_fb.status_code == 200

    # /pdf-reader & /bons legacy ?file= query, upload, error, delete, file download
    assert erp_client.get("/pdf-reader?file=missing.pdf").status_code == 200
    no_file = erp_client.post("/bons", data={"csrf_token": csrf, "action": "upload"}, follow_redirects=False)
    assert no_file.status_code == 303

    with patch("app.modules.reports.web.save_pdf_reader_upload", side_effect=ValueError("Seuls les PDF sont acceptes")):
        bad_pdf = erp_client.post(
            "/bons",
            data={"csrf_token": csrf, "action": "upload"},
            files={"pdf_file": ("bad.txt", io.BytesIO(b"nope"), "text/plain")},
            follow_redirects=False,
        )
        assert bad_pdf.status_code == 303

    with patch("app.modules.reports.web.save_pdf_reader_upload", return_value="bon_test.pdf"):
        ok_pdf = erp_client.post(
            "/bons",
            data={"csrf_token": csrf, "action": "upload"},
            files={"pdf_file": ("bon_test.pdf", io.BytesIO(b"%PDF-1.4"), "application/pdf")},
            follow_redirects=False,
        )
        assert ok_pdf.status_code == 303
        assert "bon_test.pdf" in ok_pdf.headers["location"]

    with patch("app.modules.reports.web.delete_pdf_reader_file", return_value=True):
        assert erp_client.post("/bons", data={"csrf_token": csrf, "action": "delete", "filename": "bon_test.pdf"}, follow_redirects=False).status_code == 303
    with patch("app.modules.reports.web.delete_pdf_reader_file", return_value=False):
        assert erp_client.post("/bons", data={"csrf_token": csrf, "action": "delete", "filename": "missing.pdf"}, follow_redirects=False).status_code == 303

    assert erp_client.get("/bons/file/does_not_exist.pdf").status_code == 404
    fake_pdf = tmp_path / "sample.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4 ok")
    with patch("app.modules.reports.web.get_pdf_reader_file_path", return_value=fake_pdf):
        dl = erp_client.get("/bons/file/sample.pdf")
        assert dl.status_code == 200
        assert dl.content.startswith(b"%PDF")


# ── Users web routes ──────────────────────────────────────────────────────────


def test_users_login_change_password_and_logout(erp_client):
    csrf = _csrf_token(erp_client)

    # Already authenticated redirects away from /login
    assert erp_client.get("/login", follow_redirects=False).status_code == 303
    assert erp_client.post("/login", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303

    # Change password page & unauth guards
    assert erp_client.get("/change-password").status_code == 200
    with patch("app.modules.users.web.get_current_user", return_value=None):
        assert erp_client.get("/change-password", follow_redirects=False).status_code == 303
        assert erp_client.post("/change-password", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303

    # Change password failure and success
    with patch("app.modules.users.web.change_user_password", new=AsyncMock(return_value={"ok": False, "message": "bad"})):
        r_fail = erp_client.post(
            "/change-password",
            data={"csrf_token": csrf, "current_password": "a", "new_password": "b", "confirm_password": "c"},
            follow_redirects=False,
        )
        assert r_fail.status_code == 303
        assert r_fail.headers["location"] == "/change-password"

    with patch("app.modules.users.web.change_user_password", new=AsyncMock(return_value={"ok": True, "message": "ok"})):
        r_ok = erp_client.post(
            "/change-password",
            data={"csrf_token": csrf, "current_password": "a", "new_password": "b", "confirm_password": "b"},
            follow_redirects=False,
        )
        assert r_ok.status_code == 303
        assert r_ok.headers["location"] == "/"
        assert AUTH_COOKIE_NAME in r_ok.headers.get("set-cookie", "")

    # Login failure (423) & success (must_change_password=1) when logged out
    with patch("app.modules.users.web.get_current_user", return_value=None):
        with patch(
            "app.modules.users.web.attempt_login",
            new=AsyncMock(return_value={"ok": False, "message": "locked", "status": 423}),
        ):
            r_lock = erp_client.post(
                "/login",
                data={"csrf_token": csrf, "username": "u", "password": "p"},
                follow_redirects=False,
            )
            assert r_lock.status_code == 423

        with patch(
            "app.modules.users.web.attempt_login",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "user": {"id": 1, "username": "admin", "must_change_password": 1},
                }
            ),
        ):
            r_login = erp_client.post(
                "/login",
                data={"csrf_token": csrf, "username": "admin", "password": "p", "remember": "1"},
                follow_redirects=False,
            )
            assert r_login.status_code == 303
            assert r_login.headers["location"] == "/change-password"

    # Logout clears session & cookie
    r_out = erp_client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert r_out.status_code == 303
    assert r_out.headers["location"] == "/login"


# ── Web deps helpers & security guards ────────────────────────────────────────


def test_deps_templates_url_for_and_json_encoder(tmp_path):
    sample_tpl = tmp_path / "sample.html"
    sample_tpl.write_text("ok", encoding="utf-8")
    with patch.object(deps.paths, "templates_dir", tmp_path), patch.object(
        deps.templates.env, "get_template", return_value=MagicMock()
    ):
        assert deps.preload_templates() == 1
    with patch.object(deps.paths, "templates_dir", tmp_path), patch.object(
        deps.templates.env, "get_template", side_effect=RuntimeError("bad tpl")
    ):
        assert deps.preload_templates() == 0
    with patch.object(deps.paths, "templates_dir", tmp_path / "missing"):
        assert deps.preload_templates() == 0

    # _SafeEncoder & XSS escaping
    raw_json = str(
        deps._custom_tojson_filter(
            {"d": decimal.Decimal("1.5"), "t": datetime(2026, 12, 26, 10, 0), "obj": object(), "xss": "<script>&'"}
        )
    )
    assert "\\u003cscript\\u003e" in raw_json
    assert "\\u0026" in raw_json
    assert "\\u0027" in raw_json

    # _append_query helper
    assert deps._append_query("/items?a=1", {"b": "2", "empty": ""}) == "/items?a=1&b=2"
    assert deps._append_query("/items", {}) == "/items"

    # app_url_for fallback via COMPAT_ROUTE_MAP and NoMatchFound error
    fake_app = SimpleNamespace(routes=[])
    fake_app.url_path_for = MagicMock(side_effect=NoMatchFound("missing", {}))
    fake_req = SimpleNamespace(app=fake_app, base_url=MagicMock())
    with pytest.raises(NoMatchFound):
        deps.app_url_for(fake_req, "totally_unknown_route_xyz")

    compat_name = next(iter(deps.COMPAT_ROUTE_MAP.keys()))
    compat_tpl = deps.COMPAT_ROUTE_MAP[compat_name]
    params = {k: "1" for k in re.findall(r"{([a-zA-Z_][a-zA-Z0-9_]*)}", compat_tpl)}
    built = deps.app_url_for(fake_req, compat_name, **params)
    assert isinstance(built, str) and built

    # get_db raises when no active db in context
    with patch("app.web.deps.get_state_value", return_value=None):
        with pytest.raises(RuntimeError):
            next(deps.get_db())

    # pop_flashed_messages with/without categories
    req = SimpleNamespace(session={"_flashes": [["info", "hello"]]})
    assert deps.pop_flashed_messages(req) == ["hello"]
    req2 = SimpleNamespace(session={"_flashes": [["info", "hello"]]})
    assert deps.pop_flashed_messages(req2, with_categories=True) == [["info", "hello"]]


@pytest.mark.asyncio
async def test_deps_csrf_and_async_session_guards():
    def _make_req(method="POST", path="/x", headers=None, session=None, cookies=None, client_host="127.0.0.1"):
        hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        req = MagicMock()
        req.method = method
        req.url.path = path
        req.headers = hdrs
        req.session = session if session is not None else {"csrf_token": "tok123"}
        req.cookies = cookies or {}
        req.state = SimpleNamespace(api_auth_verified=False, user=None)
        req.client = SimpleNamespace(host=client_host)
        return req

    # Skips GET, /api/v1/, and api_auth_verified
    await deps.verify_csrf_token(_make_req(method="GET"))
    await deps.verify_csrf_token(_make_req(path="/api/v1/clients"))
    api_req = _make_req()
    api_req.state.api_auth_verified = True
    await deps.verify_csrf_token(api_req)

    # JSON & form CSRF bodies
    json_req = _make_req(headers={"content-type": "application/json"})
    json_req.json = AsyncMock(return_value={"csrf_token": "tok123"})
    await deps.verify_csrf_token(json_req)

    form_req = _make_req(headers={"content-type": "application/x-www-form-urlencoded"})
    form_req.form = AsyncMock(return_value={"_csrf_token": "tok123"})
    await deps.verify_csrf_token(form_req)

    # Malformed form/json falls through to 403
    bad_json_req = _make_req(headers={"content-type": "application/json"})
    bad_json_req.json = AsyncMock(side_effect=ValueError("bad json"))
    with patch.dict("os.environ", {"FAB_DESKTOP": "0"}):
        with pytest.raises(HTTPException) as exc_403:
            await deps.verify_csrf_token(bad_json_req)
        assert exc_403.value.status_code == 403

    # FAB_DESKTOP=1 cross-site and cross-origin protections
    with patch.dict("os.environ", {"FAB_DESKTOP": "1"}):
        with pytest.raises(HTTPException):
            await deps.verify_csrf_token(_make_req(headers={"sec-fetch-site": "cross-site"}))
        with pytest.raises(HTTPException):
            await deps.verify_csrf_token(_make_req(headers={"origin": "https://evil.example"}))
        await deps.verify_csrf_token(_make_req(headers={"origin": "http://127.0.0.1:8000"}))

    # load_user_from_session: fingerprint mismatch & cookie fallback & password revocation
    fp_req = _make_req(session={"user_id": 1, "fingerprint": "wrong"})
    with patch("app.web.deps.get_client_fingerprint", return_value="real"):
        assert deps.load_user_from_session(fp_req) is None
        assert fp_req.session == {}

    now = datetime.now(timezone.utc)
    cookie_val = build_auth_cookie_value(5, "real", max_age=3600, auth_time=int((now - timedelta(hours=1)).timestamp()))
    revoked_row = {
        "id": 5,
        "username": "u5",
        "is_active": True,
        "last_password_change_at": now.isoformat(),
    }
    ck_req = _make_req(session={}, cookies={AUTH_COOKIE_NAME: cookie_val})
    with patch("app.web.deps.get_client_fingerprint", return_value="real"), patch(
        "app.web.deps.query_db", return_value=revoked_row
    ):
        assert deps.load_user_from_session(ck_req) is None

    # load_user_from_session_async: cookie fallback, valid user
    good_user = User(id=5, username="u5", password_hash="x", role="admin", is_active=True)
    good_user.last_password_change_at = None
    fake_db = AsyncMock()
    res_mock = MagicMock()
    res_mock.scalar_one_or_none.return_value = good_user
    fake_db.execute.return_value = res_mock
    async_req = _make_req(session={}, cookies={AUTH_COOKIE_NAME: cookie_val})
    with patch("app.web.deps.get_client_fingerprint", return_value="real"):
        loaded = await deps.load_user_from_session_async(async_req, fake_db)
        assert loaded is not None and loaded["username"] == "u5"

    # require_user_async & require_permission_async
    with pytest.raises(HTTPException) as exc_redir:
        await deps.require_user_async(_make_req(), user=None)
    assert exc_redir.value.status_code == 303

    perm_dep = deps.require_permission_async("clients:delete")
    with pytest.raises(HTTPException) as exc_perm_unauth:
        await perm_dep(_make_req(), user=None)
    assert exc_perm_unauth.value.status_code == 303

    with patch("app.web.deps.has_permission", return_value=False):
        with pytest.raises(HTTPException) as exc_perm_deny:
            await perm_dep(_make_req(), user={"id": 1, "role": "readonly"})
        assert exc_perm_deny.value.status_code == 303

    with patch("app.web.deps.has_permission", return_value=True):
        ok_user = await perm_dep(_make_req(), user={"id": 1, "role": "admin"})
        assert ok_user["role"] == "admin"

    assert isinstance(get_client_fingerprint(_make_req(headers={"user-agent": "pytest"})), str)


def test_qty_filter_formats_integer_and_decimal_thousands():
    assert deps._qty_filter(None) == "0"
    assert deps._qty_filter(0) == "0"
    assert deps._qty_filter(50) == "50"
    assert deps._qty_filter(50000) == "50 000"
    assert deps._qty_filter(1234567) == "1 234 567"
    assert deps._qty_filter(1234.5) == "1 234,5"
    assert deps._qty_filter("1000.25") == "1 000,25"
