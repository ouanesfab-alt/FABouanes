from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.core.async_db import get_async_session
from app.core.registry import discover_modules, mount_web_routes
from app.modules.workbooks.preview import catalog_rates
from app.web.router import router


def test_catalog_requires_unique_finished_product():
    item = {"key": "finished:1", "label": "ALIMENT BOVIN - produit final", "sale_price": 60.0}
    assert catalog_rates([item, dict(item, key="raw:2")]) == {"bv": "60"}
    assert catalog_rates([item, dict(item, key="finished:2")]) == {}


@pytest.fixture
def register_client():
    app = FastAPI()
    app.include_router(router)
    discover_modules(Path(__file__).resolve().parents[1] / "app" / "modules")
    mount_web_routes(app.router)
    app.dependency_overrides[get_async_session] = lambda: None
    user = {"role": "admin", "id": 1, "username": "demo"}

    @app.middleware("http")
    async def session(request, call_next):
        request.scope["session"] = {"csrf_token": "test-token"}
        request.state.user = user
        return await call_next(request)

    with TestClient(app, follow_redirects=False) as client:
        yield client, user


def test_folder_selection_requires_registered_directory(register_client, tmp_path, monkeypatch):
    from app.modules.workbooks.folders import remember_folder

    client, user = register_client
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    monkeypatch.delenv("FAB_REGISTER_DIR", raising=False)
    with pytest.raises(ValueError):
        remember_folder(str(tmp_path))
    Workbook().save(tmp_path / "Test.xlsx")
    token = remember_folder(str(tmp_path))
    url = "/bons/registre/dossier"
    assert client.post(url, data={"folder": token}).status_code == 403
    form = {"folder": str(tmp_path), "csrf_token": "test-token"}
    assert client.post(url, data=form).status_code == 400
    form["folder"] = token
    assert client.post(url, data=form).status_code == 303
    user["role"] = "readonly"
    assert client.post(url, data=form).status_code == 403


def test_native_excel_rejects_untrusted_requests(register_client, tmp_path, monkeypatch):
    client, user = register_client
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    path = "/bons/registre/excel"
    form = {"folder": "default", "book": "../Other.xlsx"}
    assert client.post(path, data=form).status_code == 403
    form["csrf_token"] = "test-token"
    assert client.post(path, data=form).status_code == 409
    form["book"] = "a" * 64
    assert client.post(path, data=form).status_code == 404
    monkeypatch.setenv("FAB_REGISTER_WRITE", "0")
    assert client.post(path, data=form).status_code == 403
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    user["role"] = "readonly"
    assert client.post(path, data=form).status_code == 403


def test_preview_form_without_database(register_client):
    client, user = register_client
    path = "/bons/saisie"
    form = {"entries": "1 bv 2400 et 3 croissance 12000", "bv": "60", "cr": "80"}
    assert client.post(path, data=form).status_code == 403
    form["csrf_token"] = "test-token"
    response = client.post(path, data=form)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "14400.00 DA" in response.text and "190 kg" in response.text
    form["entries"] = "1 bv + 3 croissance 14400"
    assert "Ligne 1" in client.post(path, data=form).text
    user.clear()
    assert client.get(path).status_code == 303


def test_register_listing_and_access(register_client, tmp_path, monkeypatch):
    client, user = register_client
    path = "/bons/registre"
    monkeypatch.delenv("FAB_REGISTER_DIR", raising=False)
    assert "Choisir un dossier" in client.get(path).text
    monkeypatch.setenv("FAB_REGISTER_WRITE", "0")
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    workbook = Workbook()
    workbook.active.append(["Date", "Désignation", "Montant"])
    workbook.active.append([None, "<b>Essai</b>", 2400])
    target = tmp_path / "Exemple.xlsx"
    workbook.save(target)
    original = target.read_bytes()
    listing = client.get(path)
    assert listing.status_code == 200 and "Exemple.xlsx" in listing.text
    assert listing.headers["cache-control"] == "no-store"
    key = listing.context["files"][0].key
    page = client.get(path, params={"book": key})
    assert "2400" in page.text and "&lt;b&gt;Essai&lt;/b&gt;" in page.text
    assert str(tmp_path) not in page.text and target.read_bytes() == original
    assert "Nouvelle opération" in page.text
    url = f"{path}?book={key}&sheet=0&page=1&compose=1"
    form = {"entries": "1 bv 2400 et 3 croissance 12000", "bv": "60", "cr": "80"}
    assert client.post(url, data=form).status_code == 403
    form["csrf_token"] = "test-token"
    result = client.post(url, data=form)
    assert result.status_code == 200 and result.context["selected"].key == key
    assert "14400.00 DA" in result.text and "190 kg" in result.text
    assert "Exemple.xlsx" in result.text and target.read_bytes() == original
    form["entries"] = "1 bv + 3 croissance 14400"
    assert "Ligne 1" in client.post(url, data=form).text
    assert client.get(path, params={"book": "../Exemple.xlsx"}).status_code == 404
    target.write_bytes(b"broken")
    assert client.get(path, params={"book": key}).status_code == 422
    target.unlink()
    assert client.get(path, params={"book": key}).status_code == 404
    user["role"] = "readonly"
    assert client.get(path).status_code == 403
    user.clear()
    assert client.get(path).status_code == 303
