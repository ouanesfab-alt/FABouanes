"""Coverage & behavioral tests for app/web/deps.py and app/infra/printing/invoice_printer.py (G-COV-2)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.infra.printing import invoice_printer
from app.web import deps


def _make_request(
    *,
    method="POST",
    path="/operations/sales/new",
    headers=None,
    session=None,
    cookies=None,
    client_host="127.0.0.1",
    form_data=None,
    json_data=None,
    form_exc=None,
    json_exc=None,
):
    req = MagicMock()
    req.method = method
    req.url = SimpleNamespace(path=path, query="")
    req.headers = headers or {}
    req.session = {} if session is None else session
    req.cookies = cookies or {}
    req.client = SimpleNamespace(host=client_host) if client_host else None
    req.state = SimpleNamespace()
    if form_exc:
        req.form = AsyncMock(side_effect=form_exc)
    else:
        req.form = AsyncMock(return_value=form_data or {})
    if json_exc:
        req.json = AsyncMock(side_effect=json_exc)
    else:
        req.json = AsyncMock(return_value=json_data or {})
    return req


@pytest.mark.asyncio
async def test_verify_csrf_token_all_guards(monkeypatch):
    for method in ("GET", "HEAD", "OPTIONS"):
        await deps.verify_csrf_token(_make_request(method=method))
    await deps.verify_csrf_token(_make_request(path="/api/v1/clients"))
    authed = _make_request()
    authed.state.api_auth_verified = True
    await deps.verify_csrf_token(authed)

    req_hdr = _make_request(session={"csrf_token": "tok123"}, headers={"X-CSRF-Token": "tok123"})
    await deps.verify_csrf_token(req_hdr)

    monkeypatch.setenv("FAB_DESKTOP", "0")
    with pytest.raises(HTTPException) as exc1:
        await deps.verify_csrf_token(
            _make_request(
                session={"csrf_token": "tok"},
                headers={"content-type": "application/x-www-form-urlencoded"},
                form_exc=RuntimeError("bad form"),
            )
        )
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        await deps.verify_csrf_token(
            _make_request(
                session={"csrf_token": "tok"},
                headers={"content-type": "application/json"},
                json_exc=ValueError("bad json"),
            )
        )
    assert exc2.value.status_code == 403

    monkeypatch.setenv("FAB_DESKTOP", "1")
    await deps.verify_csrf_token(_make_request(session={"csrf_token": "tok"}, headers={"sec-fetch-site": "same-origin"}))
    with pytest.raises(HTTPException) as exc_cs:
        await deps.verify_csrf_token(_make_request(session={"csrf_token": "tok"}, headers={"sec-fetch-site": "cross-site"}))
    assert exc_cs.value.status_code == 403
    with pytest.raises(HTTPException) as exc_co:
        await deps.verify_csrf_token(_make_request(session={"csrf_token": "tok"}, headers={"origin": "https://evil.example"}))
    assert exc_co.value.status_code == 403


def test_get_db_and_filters():
    with patch.object(deps, "get_state_value", return_value=None):
        gen = deps.get_db()
        with pytest.raises(RuntimeError):
            next(gen)

    fake_db = object()
    with patch.object(deps, "get_state_value", return_value=fake_db):
        assert list(deps.get_db()) == [fake_db]

    assert deps._dt_filter(None) == ""
    dt = datetime(2026, 12, 26, 14, 30, tzinfo=timezone.utc)
    assert len(deps._dt_filter(dt, 10)) == 10
    assert len(deps._dt_filter(dt, 16)) == 16
    assert deps._dt_filter(date(2026, 12, 26)) == "2026-12-26 00:00"
    assert deps._dt_filter(date(2026, 12, 26), 10) == "2026-12-26"
    assert deps._dt_filter("2026-12-26 10:20:30", 10) == "2026-12-26"

    rendered = str(deps._custom_tojson_filter({"a": Decimal("1.50"), "d": date(2026, 1, 2), "x": "<script>&'", "o": object()}))
    assert "\\u003cscript\\u003e" in rendered
    assert "\\u0026" in rendered
    assert "\\u0027" in rendered
    assert "1.5" in rendered


@pytest.mark.asyncio
async def test_session_loading_and_auth_dependencies():
    anon = _make_request()
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"), patch.object(
        deps, "read_auth_cookie_payload", return_value=None
    ):
        assert deps.load_user_from_session(anon) is None
        assert deps.require_user(anon).status_code == 303
        with pytest.raises(HTTPException) as exc:
            await deps.require_user_async(anon, user=None)
        assert exc.value.status_code == 303

    mismatch = _make_request(session={"user_id": 1, "fingerprint": "old_fp"})
    with patch.object(deps, "get_client_fingerprint", return_value="new_fp"):
        assert deps.load_user_from_session(mismatch) is None
        assert mismatch.session == {}

    req_inactive = _make_request(session={"user_id": 1, "fingerprint": "fp1"})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"), patch.object(
        deps, "query_db", return_value={"id": 1, "is_active": 0}
    ):
        assert deps.load_user_from_session(req_inactive) is None
        assert req_inactive.session == {}

    future_iso = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    req_revoked = _make_request(session={"user_id": 1, "fingerprint": "fp1", "auth_time": 100.0})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"), patch.object(
        deps, "query_db", return_value={"id": 1, "is_active": 1, "last_password_change_at": future_iso}
    ):
        assert deps.load_user_from_session(req_revoked) is None
        assert req_revoked.session == {}

    req_err = _make_request(session={"user_id": 1})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"), patch.object(
        deps, "query_db", side_effect=RuntimeError("db down")
    ):
        assert deps.load_user_from_session(req_err) is None

    fake_db = MagicMock()
    user_obj = MagicMock()
    user_obj.model_dump.return_value = {"id": 2, "username": "u", "role": "operator", "is_active": True, "last_password_change_at": None}
    res_mock = MagicMock()
    res_mock.scalar_one_or_none.return_value = user_obj
    fake_db.execute = AsyncMock(return_value=res_mock)

    req_cookie = _make_request(cookies={deps.AUTH_COOKIE_NAME: "tok"})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"), patch.object(
        deps, "read_auth_cookie_payload", return_value={"user_id": 2, "auth_time": 9999999999.0}
    ):
        loaded = await deps.load_user_from_session_async(req_cookie, fake_db)
        assert loaded is not None and loaded["id"] == 2

    dep = deps.require_permission_async("settings.manage")
    with pytest.raises(HTTPException) as exc_unauth:
        await dep(_make_request(), user=None)
    assert exc_unauth.value.status_code == 303

    with patch.object(deps, "has_permission", return_value=False), patch.object(deps, "flash"):
        with pytest.raises(HTTPException) as exc_forb:
            await dep(_make_request(), user={"id": 2, "role": "operator"})
        assert exc_forb.value.status_code == 303

    with patch.object(deps, "has_permission", return_value=True):
        allowed = await dep(_make_request(), user={"id": 1, "role": "admin"})
        assert allowed["id"] == 1

    user_revoked = MagicMock()
    user_revoked.model_dump.return_value = {"id": 2, "is_active": True, "last_password_change_at": future_iso}
    res_rev = MagicMock()
    res_rev.scalar_one_or_none.return_value = user_revoked
    fake_db.execute = AsyncMock(return_value=res_rev)
    req_async_rev = _make_request(session={"user_id": 2, "fingerprint": "fp1", "auth_time": 100.0})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"):
        assert await deps.load_user_from_session_async(req_async_rev, fake_db) is None

    fake_db.execute = AsyncMock(side_effect=RuntimeError("boom"))
    req_async_err = _make_request(session={"user_id": 2, "fingerprint": "fp1"})
    with patch.object(deps, "get_client_fingerprint", return_value="fp1"):
        assert await deps.load_user_from_session_async(req_async_err, fake_db) is None


def test_invoice_printer_pdf_variants_and_unavailable():
    with patch.object(invoice_printer, "REPORTLAB_AVAILABLE", False):
        assert invoice_printer.generate_invoice_pdf({}, "admin") is None

    base_doc = {
        "title": "Facture",
        "number": "FAC-2026-001",
        "date": "2026-12-26",
        "printed_date": "2026-12-26",
        "printed_time": "14:30",
        "partner_label": "Fournisseur",
        "partner_name": "SARL Test",
        "partner_phone": "0550123456",
        "partner_address": "Alger",
        "payment_mode": "credit",
        "notes": "Livraison matinale",
        "lines": [
            {"designation": "Maïs", "quantity": 10, "unit": "kg", "unit_price": 45.0, "total": 450.0},
            {"designation": "Soja", "quantity": 5.5, "unit": "kg", "unit_price": 80.0, "total": 440.0},
        ],
        "subtotal": 890.0,
        "discount": 10.0,
        "tax": 0.0,
        "total": 880.0,
        "grand_total": 880.0,
        "paid": 300.0,
        "due": 580.0,
        "previous_balance": 120.0,
        "new_balance": 700.0,
    }
    buf = invoice_printer.generate_invoice_pdf(base_doc, "admin")
    assert buf is not None and buf.getvalue().startswith(b"%PDF")

    buf_model = invoice_printer._generate_invoice_pdf_model(base_doc, "admin")
    assert buf_model is not None and buf_model.getvalue().startswith(b"%PDF")
