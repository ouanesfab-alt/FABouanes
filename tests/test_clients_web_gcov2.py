"""Real HTTP + PostgreSQL coverage tests for app/modules/clients/web.py (G-COV-2)."""

from __future__ import annotations

import re
import secrets
from decimal import Decimal

from sqlalchemy import select

from app.core.models import Client, Supplier
from app.core.uow import unit_of_work


def _get_csrf(client) -> str:
    res = client.get("/")
    assert res.status_code == 200
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', res.text)
    assert m, "Missing csrf-token meta tag"
    return m.group(1)


def test_clients_html_crud_history_print_and_shred(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    # Compatibility redirects & pages
    assert erp_client.get("/contacts?type=client").status_code == 200
    assert erp_client.get("/contacts/new?kind=client").status_code == 200
    assert erp_client.get("/clients", follow_redirects=False).status_code == 303
    assert erp_client.get("/clients/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients?name=ali", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/clients/1", follow_redirects=False).status_code == 303
    assert erp_client.get("/clients/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/clients/1/print-history", follow_redirects=False).status_code == 303

    # Missing IDs
    assert erp_client.get("/contacts/clients/999999", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients/999999/edit", follow_redirects=False).status_code == 303
    assert erp_client.post("/contacts/clients/999999/edit", data={"csrf_token": csrf, "name": "X"}, follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients/999999/history", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients/999999/print-history").status_code == 404
    assert erp_client.post("/contacts/clients/999999/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post("/contacts/clients/999999/shred", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303

    # Legacy POST /clients (invalid & valid)
    assert erp_client.post("/clients", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 303
    c1_name = f"GCOV2 Legacy Cli {tag}"
    assert erp_client.post("/clients", data={"csrf_token": csrf, "name": c1_name, "opening_credit": "12.50"}, follow_redirects=False).status_code == 303

    # POST /contacts/clients/new (invalid & valid)
    assert erp_client.post("/contacts/clients/new", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 200
    c2_name = f"GCOV2 Web Cli {tag}"
    r_create = erp_client.post(
        "/contacts/clients/new",
        data={"csrf_token": csrf, "name": c2_name, "phone": "0550112233", "opening_credit": "5.00"},
        follow_redirects=False,
    )
    assert r_create.status_code == 303

    async def _get_client_by_name(name: str):
        async with unit_of_work() as s:
            return (await s.execute(select(Client).where(Client.name == name))).scalar_one_or_none()

    c2 = erp_client.portal.call(_get_client_by_name, c2_name)
    assert c2 is not None and c2.opening_credit == Decimal("5.00")

    # Detail, edit GET, edit invalid, edit valid, history (invalid page clamped to 1), print-history
    assert erp_client.get(f"/contacts/clients/{c2.id}").status_code == 200
    assert erp_client.get(f"/contacts/clients/{c2.id}/edit").status_code == 200
    assert erp_client.post(f"/contacts/clients/{c2.id}/edit", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 200
    assert (
        erp_client.post(
            f"/contacts/clients/{c2.id}/edit",
            data={"csrf_token": csrf, "name": f"GCOV2 Web Cli Edit {tag}", "opening_credit": "7.25"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert erp_client.get(f"/contacts/clients/{c2.id}/history?page=bad").status_code == 200
    assert erp_client.get(f"/contacts/clients/{c2.id}/history?page=0").status_code == 200
    assert erp_client.get(f"/contacts/clients/{c2.id}/print-history").status_code == 200

    # Shred c1 and delete c2
    c1 = erp_client.portal.call(_get_client_by_name, c1_name)
    assert c1 is not None
    assert erp_client.post(f"/contacts/clients/{c1.id}/shred", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/contacts/clients/{c2.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303


def test_suppliers_html_crud_and_validation(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    # Redirects & missing IDs
    assert erp_client.get("/suppliers", follow_redirects=False).status_code == 303
    assert erp_client.get("/suppliers/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/suppliers/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/suppliers/1", follow_redirects=False).status_code == 303
    assert erp_client.get("/suppliers/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/suppliers/999999", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/suppliers/999999/edit", follow_redirects=False).status_code == 303
    assert erp_client.post("/contacts/suppliers/999999/edit", data={"csrf_token": csrf, "name": "X"}, follow_redirects=False).status_code == 303
    assert erp_client.post("/contacts/suppliers/999999/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303

    # Legacy & new supplier create (invalid & valid)
    assert erp_client.post("/suppliers", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 303
    s1_name = f"GCOV2 Legacy Sup {tag}"
    assert erp_client.post("/suppliers", data={"csrf_token": csrf, "name": s1_name}, follow_redirects=False).status_code == 303
    assert erp_client.post("/contacts/suppliers/new", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 303
    s2_name = f"GCOV2 Web Sup {tag}"
    assert erp_client.post("/contacts/suppliers/new", data={"csrf_token": csrf, "name": s2_name, "phone": "0660112233"}, follow_redirects=False).status_code == 303

    async def _get_sup(name: str):
        async with unit_of_work() as s:
            return (await s.execute(select(Supplier).where(Supplier.name == name))).scalar_one_or_none()

    s1 = erp_client.portal.call(_get_sup, s1_name)
    s2 = erp_client.portal.call(_get_sup, s2_name)
    assert s1 is not None and s2 is not None

    # Detail, edit GET, edit invalid, edit valid, delete
    assert erp_client.get(f"/contacts/suppliers/{s2.id}").status_code == 200
    assert erp_client.get(f"/contacts/suppliers/{s2.id}/edit").status_code == 200
    assert erp_client.post(f"/contacts/suppliers/{s2.id}/edit", data={"csrf_token": csrf, "name": ""}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/contacts/suppliers/{s2.id}/edit", data={"csrf_token": csrf, "name": f"GCOV2 Web Sup Edit {tag}"}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/contacts/suppliers/{s1.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/contacts/suppliers/{s2.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303


def test_clients_excel_import_preview_token_lifecycle(erp_client):
    csrf = _get_csrf(erp_client)
    headers = {"X-CSRF-Token": csrf}

    # Redirect & empty/invalid preview token
    assert erp_client.get("/clients/import-excel", follow_redirects=False).status_code == 303
    assert erp_client.get("/contacts/clients/import-excel").status_code == 200
    assert erp_client.get("/contacts/clients/import-excel?preview_token=bad-token").status_code == 200

    # Empty files rejected cleanly
    r_no_files = erp_client.post("/contacts/clients/import-excel", data={"csrf_token": csrf, "action": "preview"}, follow_redirects=False)
    assert r_no_files.status_code == 303

    # Save preview token (bad JSON, empty rows, valid rows)
    assert erp_client.post("/contacts/clients/import/save-preview-token", content=b"{bad", headers={"Content-Type": "application/json", **headers}).status_code == 400
    assert erp_client.post("/contacts/clients/import/save-preview-token", json={"rows": []}, headers=headers).status_code == 400
    tag = secrets.token_hex(3)
    save_res = erp_client.post(
        "/contacts/clients/import/save-preview-token",
        json={"rows": [{"name": f"Excel Cli {tag}", "opening_credit": 10.0, "entries": []}]},
        headers=headers,
    )
    assert save_res.status_code == 200
    token = save_res.json()["token"]

    # Load preview page with valid token
    assert erp_client.get(f"/contacts/clients/import-excel?preview_token={token}").status_code == 200

    # Single preview endpoint: invalid params, out-of-range index, valid index
    assert erp_client.get("/contacts/clients/import/preview-client?token=x&index=abc").status_code == 400
    assert erp_client.get("/contacts/clients/import/preview-client?token=&index=-1").status_code == 400
    assert erp_client.get(f"/contacts/clients/import/preview-client?token={token}&index=5").status_code == 404
    assert erp_client.get(f"/contacts/clients/import/preview-client?token={token}&index=0").status_code == 200

    # Single-row import JSON validation & out-of-range
    assert erp_client.post("/contacts/clients/import/import-preview-single-row", content=b"{bad", headers={"Content-Type": "application/json", **headers}).status_code == 400
    assert erp_client.post("/contacts/clients/import/import-preview-single-row", json={"token": token, "index": "bad"}, headers=headers).status_code == 400
    assert erp_client.post("/contacts/clients/import/import-preview-single-row", json={"token": "", "index": -1}, headers=headers).status_code == 400
    assert erp_client.post("/contacts/clients/import/import-preview-single-row", json={"token": token, "index": 9}, headers=headers).status_code == 404

    # Single-file endpoints without file return 400
    assert erp_client.post("/contacts/clients/import/import-single-file", data={"csrf_token": csrf}).status_code == 400
    assert erp_client.post("/contacts/clients/import/preview-single-file", data={"csrf_token": csrf}).status_code == 400

    # Clear preview token (bad JSON & valid)
    assert erp_client.post("/contacts/clients/import/clear-preview", content=b"{bad", headers={"Content-Type": "application/json", **headers}).status_code == 400
    assert erp_client.post("/contacts/clients/import/clear-preview", json={"token": token}, headers=headers).json() == {"success": True}
