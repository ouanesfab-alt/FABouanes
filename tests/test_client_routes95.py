from datetime import date
from io import BytesIO
import re
import secrets
from unittest.mock import AsyncMock

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.core.models import Client, Supplier
from app.core.uow import unit_of_work
from app.modules.clients import service, web
from app.web import deps

CLIENTS = "/contacts/clients"
SUPPLIERS = "/contacts/suppliers"
IMPORT = f"{CLIENTS}/import"
EXCEL = f"{CLIENTS}/import-excel"
SAVE = f"{IMPORT}/save-preview-token"
ROW = f"{IMPORT}/import-preview-single-row"
CLEAR = f"{IMPORT}/clear-preview"
PREVIEW = f"{IMPORT}/preview-single-file"
UPLOAD = f"{IMPORT}/import-single-file"
VIEW = f"{IMPORT}/preview-client"


class ContactBrowser:
    def __init__(self, client, csrf):
        self.get = client.get
        self.request = client.request
        self.portal = client.portal
        self.csrf = csrf

    def post(self, path, **kwargs):
        if isinstance(kwargs.get("json"), dict):
            kwargs["json"] = {**kwargs["json"], "csrf_token": self.csrf}
        elif "json" in kwargs or "content" in kwargs:
            kwargs.setdefault("headers", {})["X-CSRF-Token"] = self.csrf
        else:
            kwargs["data"] = {**kwargs.get("data", {}), "csrf_token": self.csrf}
        return self.request("POST", path, **kwargs)


@pytest.fixture
def browser(erp_client, monkeypatch, tmp_path):
    monkeypatch.setattr(service, "IMPORT_DIR", tmp_path)
    page = erp_client.get("/contacts?name=Route95&type=client")
    assert page.status_code == 200
    match = re.search(r'name="csrf-token"\s+content="([^"]+)"', page.text)
    assert match
    return ContactBrowser(erp_client, match.group(1))


@pytest.fixture
def book():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Désignation", "Achats", "Versements", "Solde"])
    sheet.append([date.today(), "Farine", 123.25, 0, 123.25])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    return f"Route{secrets.token_hex(5)}.xlsx", stream.getvalue()


async def _lookup(model, name):
    async with unit_of_work() as session:
        return (await session.execute(select(model).where(model.name == name))).scalar_one_or_none()


def _redirect(response, destination):
    assert response.status_code == 303, response.text[:300]
    assert response.headers["location"] == destination


def test_permission_matrix_denies_before_data_access(browser, monkeypatch):
    requested = []

    def deny(user, permission):
        requested.append(permission)
        return False

    monkeypatch.setattr(deps, "has_permission", deny)
    for route in web.router.routes:
        path = route.path.format(client_id=11, supplier_id=12)
        method = next(iter(route.methods))
        if path.endswith(("/delete", "/shred")):
            permission = web.PERMISSION_CONTACTS_DELETE
        elif method == "POST" or path.endswith(("/new", "/edit", "/import-excel")):
            permission = web.PERMISSION_CONTACTS_WRITE
        else:
            permission = web.PERMISSION_CONTACTS_READ
        requested.clear()
        response = browser.request(method, path, headers={"X-CSRF-Token": browser.csrf})
        assert permission in requested, path
        if path in (SAVE, ROW, CLEAR, PREVIEW, UPLOAD):
            assert response.status_code == 403
            assert response.json() == {"success": False, "error": "Non autorisé"}
        else:
            _redirect(response, "/")


def test_legacy_links_and_filter_encoding(browser):
    for root in ("/clients", "/suppliers"):
        kind = root[1:-1]
        _redirect(browser.get(root), f"/contacts?type={kind}")
        for suffix in ("/new", "/42", "/42/edit"):
            _redirect(browser.get(root + suffix), "/contacts" + root + suffix)
        _redirect(browser.get("/contacts" + root + "/new"), f"/contacts/new?kind={kind}")
        assert browser.get(f"/contacts/new?kind={kind}").status_code == 200
    _redirect(browser.get("/clients/42/print-history"), f"{CLIENTS}/42/print-history")
    _redirect(browser.get("/clients/import-excel"), EXCEL)
    _redirect(browser.get(CLIENTS, params={"name": "A & B", "type": "all"}), "/contacts?name=A+%26+B&type=client")


def test_missing_contacts_and_invalid_creation(browser):
    for root in (CLIENTS, SUPPLIERS):
        kind = root.split("/")[-1][:-1]
        missing = root + "/-1"
        for suffix in ("", "/edit"):
            _redirect(browser.get(missing + suffix), f"/contacts?type={kind}")
        for suffix in ("/edit", "/delete"):
            _redirect(browser.post(missing + suffix), f"/contacts?type={kind}")
        _redirect(browser.post(f"/{kind}s", data={"name": ""}), root + "/new")
    _redirect(browser.get(f"{CLIENTS}/-1/history"), web.CLIENTS_FILTER_URL)
    _redirect(browser.post(f"{CLIENTS}/-1/shred"), web.CLIENTS_FILTER_URL)
    printed = browser.get(f"{CLIENTS}/-1/print-history")
    assert printed.status_code == 404 and "Historique client introuvable" in printed.text
    _redirect(browser.post(web.NEW_SUPPLIER_URL, data={"name": ""}), web.NEW_SUPPLIER_URL)
    invalid = browser.post(web.NEW_CLIENT_URL, data={"name": ""})
    assert invalid.status_code == 200 and "Erreur de validation" in invalid.text


def test_client_balance_protects_history_and_empty_account_can_be_deleted(browser, erp_credentials):
    name = "Balance " + secrets.token_hex(5)
    _redirect(browser.post("/clients", data={"name": name, "opening_credit": "5"}), web.CLIENTS_FILTER_URL)
    client = browser.portal.call(_lookup, Client, name)
    path = f"{CLIENTS}/{client.id}"
    for suffix in ("", "/edit", "/history?page=bad", "/history?page=-1", "/print-history"):
        response = browser.get(path + suffix)
        assert response.status_code == 200 and name in response.text
    assert erp_credentials["username"] in response.text
    _redirect(browser.post(path + "/delete"), web.CLIENTS_FILTER_URL)
    assert browser.portal.call(_lookup, Client, name).opening_credit == 5
    invalid = browser.post(path + "/edit", data={"name": ""})
    assert invalid.status_code == 200 and "Erreur de validation" in invalid.text
    _redirect(browser.post(path + "/edit", data={"name": name, "opening_credit": "7"}), path)
    assert browser.portal.call(_lookup, Client, name).opening_credit == 7
    _redirect(browser.post(path + "/shred"), web.CLIENTS_FILTER_URL)
    assert browser.portal.call(_lookup, Client, name).phone == "[SHREDDED]"

    empty = "Empty " + secrets.token_hex(5)
    _redirect(browser.post(web.NEW_CLIENT_URL, data={"name": empty}), web.CLIENTS_FILTER_URL)
    account = browser.portal.call(_lookup, Client, empty)
    _redirect(browser.post(f"{CLIENTS}/{account.id}/delete"), web.CLIENTS_FILTER_URL)
    assert browser.portal.call(_lookup, Client, empty) is None


@pytest.mark.parametrize("endpoint", ["/suppliers", web.NEW_SUPPLIER_URL])
def test_supplier_edit_and_delete_retry(browser, endpoint, monkeypatch):
    name = "Supplier " + secrets.token_hex(5)
    _redirect(browser.post(endpoint, data={"name": name}), web.SUPPLIERS_FILTER_URL)
    supplier = browser.portal.call(_lookup, Supplier, name)
    path = f"{SUPPLIERS}/{supplier.id}"
    for suffix in ("", "/edit"):
        assert name in browser.get(path + suffix).text
    invalid = browser.post(path + "/edit", data={"name": ""})
    _redirect(invalid, str(invalid.request.url))
    renamed = name + " revised"
    _redirect(browser.post(path + "/edit", data={"name": renamed}), web.SUPPLIERS_FILTER_URL)
    with monkeypatch.context() as patch:
        patch.setattr(web, "delete_supplier_by_id", AsyncMock(side_effect=ValueError("Achats associés")))
        _redirect(browser.post(path + "/delete"), web.SUPPLIERS_FILTER_URL)
        assert "Achats associés" in browser.get(web.SUPPLIERS_FILTER_URL).text
        assert browser.portal.call(_lookup, Supplier, renamed).id == supplier.id
    _redirect(browser.post(path + "/delete"), web.SUPPLIERS_FILTER_URL)
    assert browser.portal.call(_lookup, Supplier, renamed) is None


def test_batch_preview_confirm_and_direct_update(browser, book):
    _redirect(browser.post(EXCEL, data={"action": "preview"}), EXCEL)
    files = [("excel_files", book)]
    preview = browser.post(EXCEL, data={"action": "preview"}, files=files)
    match = re.search(r'data-token="([^"]+)"', preview.text)
    assert match and book[0] in preview.text
    token = match.group(1)
    assert token in browser.get(EXCEL, params={"preview_token": token}).text
    confirmation = {"action": "confirm_preview", "preview_token": token}
    _redirect(browser.post(EXCEL, data=confirmation), web.CLIENTS_FILTER_URL)
    expired = browser.post(EXCEL, data=confirmation)
    assert expired.status_code == 200 and "introuvable" in expired.text
    _redirect(browser.post("/clients/import-excel", files=files), web.CLIENTS_FILTER_URL)
    assert "1 mis à jour" in browser.get(web.CLIENTS_FILTER_URL).text
    invalid = [("excel_files", ("bad.txt", b"bad"))]
    preview = browser.post(EXCEL, data={"action": "preview"}, files=files * 2 + invalid)
    assert "Doublon" in preview.text and "format non supporte" in preview.text
    _redirect(browser.post(EXCEL, files=invalid), web.CLIENTS_FILTER_URL)
    assert "format non supporte" in browser.get(web.CLIENTS_FILTER_URL).text


def test_single_file_then_saved_row_import(browser, book):
    result = browser.post(PREVIEW, files={"excel_file": book}).json()
    assert result["success"], result
    row = result["row"]
    assert row["opening_credit"] == 123.25
    assert browser.portal.call(_lookup, Client, row["name"]) is None
    token = browser.post(SAVE, json={"rows": [row]}).json()["token"]
    params = {"token": token, "index": 0}
    assert "Farine" in browser.get(VIEW, params=params).text
    assert browser.post(ROW, json=params).json() == {"success": True, "client_name": row["name"], "status": "create"}
    assert browser.portal.call(_lookup, Client, row["name"]).opening_credit == 123.25
    assert browser.post(ROW, json=params).json()["status"] == "update"
    uploaded = browser.post(UPLOAD, files={"excel_file": book}).json()
    assert uploaded == {
        "success": True,
        "filename": book[0],
        "status": "update",
        "created": 0,
        "updated": 1,
        "warnings": row["warnings"],
    }
    assert browser.get(VIEW, params={**params, "index": 1}).status_code == 404
    assert browser.post(ROW, json={**params, "index": 1}).status_code == 404
    assert browser.post(CLEAR, json={"token": token}).json() == {"success": True}
    assert "expiré" in browser.get(EXCEL, params={"preview_token": token}).text


def test_duplicate_preview_disables_confirmation_and_failed_row_rolls_back(browser, book):
    row = browser.post(PREVIEW, files={"excel_file": book}).json()["row"]
    row["history_rows"][0]["date"] = "invalid"
    token = browser.post(SAVE, json={"rows": [row, dict(row, name=row["name"].upper())]}).json()["token"]
    page = browser.get(EXCEL, params={"preview_token": token})
    assert row["name"].upper() in page.text and f'data-token="{token}"' not in page.text
    failed = browser.post(ROW, json={"token": token, "index": 0}).json()
    assert not failed["success"] and "Date" in failed["errors"][0]
    assert browser.portal.call(_lookup, Client, row["name"]) is None


def test_invalid_import_payloads(browser):
    for endpoint in (CLEAR, SAVE, ROW):
        response = browser.post(endpoint, content=b"{", headers={"Content-Type": "application/json"})
        assert response.status_code == 400 and not response.json()["success"]
    for rows in ([], "bad", [None]):
        assert browser.post(SAVE, json={"rows": rows}).status_code == 400
    for payload in ([], {"token": ["bad"], "index": 0}):
        response = browser.post(ROW, json=payload)
        assert response.status_code == 400
        assert response.json() == {"success": False, "error": "Requête JSON invalide"}
    _redirect(browser.post(EXCEL, data={"excel_files": "not a file"}), EXCEL)
    for index in ("bad", -1):
        params = {"token": "test", "index": index}
        assert browser.get(VIEW, params=params).status_code == 400
        assert browser.post(ROW, json=params).status_code == 400
    for endpoint in (PREVIEW, UPLOAD):
        assert browser.post(endpoint).status_code == 400
        assert browser.post(endpoint, data={"excel_file": "not a file"}).status_code == 400
        error = browser.post(endpoint, files={"excel_file": ("bad.txt", b"bad")}).json()
        assert not error["success"] and "format non supporte" in error["errors"][0]


def test_preview_boundary_failures(browser, monkeypatch, book):
    parse = AsyncMock(return_value={"errors": [], "rows": []})
    monkeypatch.setattr(web.ClientService, "_parse_client_import_files", parse)
    empty = browser.post(PREVIEW, files={"excel_file": book})
    assert empty.json() == {"success": False, "error": "Fichier vide ou invalide"}
    parse.side_effect = OSError("private path")
    failed = browser.post(PREVIEW, files={"excel_file": book})
    assert failed.status_code == 500 and "private path" not in failed.text
    params = {"token": "missing", "index": 0}
    assert browser.get(VIEW, params=params).status_code == 500
    assert browser.post(ROW, json=params).status_code == 500
