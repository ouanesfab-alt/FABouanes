import csv
import io
import re
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import delete, select

from app.core.models import Client, ClientHistory, ClientKey
from app.core.uow import unit_of_work


pytestmark = pytest.mark.integration


@pytest.fixture
def contact_name(erp_client):
    marker = uuid4().hex

    async def cleanup():
        async with unit_of_work() as session:
            criteria = Client.name.startswith(marker)
            await session.execute(delete(ClientHistory).where(ClientHistory.client_id.in_(select(Client.id).where(criteria))))
            await session.execute(delete(ClientKey).where(ClientKey.client_id.in_(select(Client.id).where(criteria))))
            await session.execute(delete(Client).where(criteria))

    try:
        yield marker
    finally:
        erp_client.portal.call(cleanup)


def create_contact(browser, name):
    response = browser.post("/api/v1/clients", json={
        "name": name, "opening_credit": "1 234,56", "credit_limit": "2 500,00", "notes": "Conserver",
    })
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def account_state(identifier):
    async with unit_of_work() as session:
        row = await session.get(Client, identifier)
        return row.name, row.opening_credit, row.credit_limit, row.notes


def test_rename_keeps_financial_fields_and_export(erp_client, contact_name):
    identifier = create_contact(erp_client, contact_name)
    endpoint = f"/api/v1/clients/{identifier}"
    renamed = contact_name + ", dépôt"
    response = erp_client.put(endpoint, json={"name": renamed})
    assert response.status_code == 200
    assert erp_client.portal.call(account_state, identifier) == (
        renamed, Decimal("1234.56"), Decimal("2500"), "Conserver"
    )
    detail = erp_client.get(endpoint).json()["data"]
    assert detail["summary"]["current_balance"] == 1234.56
    response = erp_client.get("/api/v1/clients/export")
    assert response.status_code == 200
    rows = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    row, = [entry for entry in rows if entry["id"] == str(identifier)]
    assert row["nom"] == renamed
    assert Decimal(row["solde_actuel"]) == Decimal("1234.56")
    assert erp_client.put(endpoint, json={"name": renamed, "opening_credit": 0, "notes": ""}).status_code == 200
    assert erp_client.portal.call(account_state, identifier) == (renamed, 0, 2500, None)


@pytest.mark.parametrize("field", ["opening_credit", "credit_limit"])
@pytest.mark.parametrize("value", ["12,345", "NaN", "Infinity", "10000000000000", "-1", True])
def test_invalid_amount_is_rejected_before_save(erp_client, contact_name, field, value):
    response = erp_client.post("/api/v1/clients", json={"name": contact_name, field: value})
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["loc"] == ["body", field]
    assert erp_client.get("/api/v1/clients", params={"q": contact_name}).json()["data"] == []


def test_history_distinguishes_one_cent_outstanding_from_full_payment(erp_client, contact_name):
    identifier = create_contact(erp_client, contact_name)

    async def record_history():
        async with unit_of_work() as session:
            for position, paid in enumerate(["10.00", "9.99"]):
                session.add(ClientHistory(
                    client_id=identifier, operation_date=date.today(), ordre_import=position,
                    montant_achat=Decimal("10.00"), montant_verse=Decimal(paid),
                    solde_cumule=Decimal("10.00") - Decimal(paid),
                ))

    erp_client.portal.call(record_history)
    history = erp_client.get(f"/api/v1/clients/{identifier}/history").json()["data"]
    assert [(row["type_operation"], row["solde_cumule"]) for row in history["rows"]] == [
        ("immediat", 0), ("mixte", 0.01),
    ]


def test_empty_page_preserves_filtered_total(erp_client, contact_name):
    for suffix in ("B", "A"):
        create_contact(erp_client, contact_name + suffix)
    for page, suffix in [(1, "A"), (2, "B"), (3, None)]:
        response = erp_client.get("/api/v1/clients", params={"q": contact_name, "page_size": 1, "page": page})
        assert response.status_code == 200
        body = response.json()
        assert body["meta"]["total"] == 2
        assert [row["name"] for row in body["data"]] == ([contact_name + suffix] if suffix else [])


def test_contact_form_updates_the_same_balance_as_api(erp_client, contact_name):
    identifier = create_contact(erp_client, contact_name)
    path = f"/contacts/clients/{identifier}"
    edit = erp_client.get(path + "/edit")
    assert edit.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', edit.text)
    assert token
    response = erp_client.post(path + "/edit", data={
        "csrf_token": token.group(1), "name": contact_name, "opening_credit": "89,75",
    })
    assert response.status_code == 303
    assert response.headers["location"].endswith(path)
    assert erp_client.get(f"/api/v1/clients/{identifier}").json()["data"]["current_balance"] == 89.75
    for suffix in ("", "/history", "/print-history"):
        page = erp_client.get(path + suffix)
        assert page.status_code == 200
        assert "89,75 DA" in page.text


@pytest.fixture
def excel_book():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Désignation", "Achats", "Versements", "Solde"])
    sheet.append([date.today(), "Farine", 100.25, 0, 100.25])
    sheet.append([date.today(), "Versement", 0, 30, 70.25])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def test_queued_excel_import_uses_original_name_and_removes_temporary_file(
    erp_client, contact_name, excel_book, monkeypatch
):
    from app.infra import worker

    completed = []

    async def run_immediately(task_name, *args, **kwargs):
        result = await worker.TASK_MAPPING[task_name]({"job_id": "test-excel"}, *args, **kwargs)
        completed.append((Path(args[0]), result))
        return "test-excel"

    monkeypatch.setattr(worker, "enqueue_background_task", run_immediately)
    endpoint = "/api/v1/clients/import-history"
    response = erp_client.post(endpoint, files={"file": (contact_name + ".xlsx", excel_book)})
    assert response.status_code == 200, response.text
    assert response.json()["data"]["task_id"] == "test-excel"
    (temporary, result), = completed
    assert not temporary.exists()
    assert result["client_name"] == contact_name
    assert result["nb_lignes"] == 2
    assert erp_client.portal.call(account_state, result["client_id"])[1] == Decimal("70.25")


def test_excel_classifies_partial_payment_to_the_cent(tmp_path):
    from app.modules.admin.excel_import_service import parse_client_history_excel

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Désignation", "Achats", "Versements", "Solde"])
    sheet.append([date.today(), "Farine", 10, 9.99, 0.01])
    sheet.append([date.today(), "Huile", 10, 10, 0.01])
    path = tmp_path / "Client Exemple.xlsx"
    workbook.save(path)
    workbook.close()
    parsed = parse_client_history_excel(str(path))
    assert [row["type_operation"] for row in parsed["rows"]] == ["mixte", "immediat"]


def test_multi_excel_preview_duplicate_and_confirm(erp_client, contact_name, tmp_path, monkeypatch, excel_book):
    monkeypatch.setattr("app.modules.clients.service.IMPORT_DIR", tmp_path)
    endpoint = "/contacts/clients/import-excel"
    page = erp_client.get(endpoint)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    names = [contact_name + suffix for suffix in ("A", "B")]
    files = [("excel_files", (name + ".xlsx", excel_book)) for name in names]
    fields = {"csrf_token": token, "action": "preview"}
    duplicates = erp_client.post(endpoint, files=[files[0], files[0]], data=fields)
    assert duplicates.status_code == 200 and 'id="btnConfirmBatch"' not in duplicates.text
    assert not list(tmp_path.iterdir())
    preview = erp_client.post(endpoint, files=files, data=fields)
    assert preview.status_code == 200
    batch = re.search(r'id="btnConfirmBatch" data-token="([^"]+)"', preview.text)
    assert batch and all(name in preview.text for name in names)
    assert not erp_client.get("/api/v1/clients", params={"q": contact_name}).json()["data"]
    fields.update(action="confirm_preview", preview_token=batch.group(1))
    assert erp_client.post(endpoint, data=fields).status_code == 303
    assert not list(tmp_path.iterdir())
    customers = erp_client.get("/api/v1/clients", params={"q": contact_name}).json()["data"]
    assert [(row["name"], row["current_balance"]) for row in customers] == [(name, 70.25) for name in names]
    for customer in customers:
        history = erp_client.get(f"/api/v1/clients/{customer['id']}/history").json()["data"]
        assert [row["solde_cumule"] for row in history["rows"]] == [100.25, 70.25]


def test_excel_preview_import_and_replay_use_original_filename(erp_client, contact_name, tmp_path, monkeypatch, excel_book):
    monkeypatch.setattr("app.modules.clients.service.IMPORT_DIR", tmp_path)
    root = "/contacts/clients/import"
    page = erp_client.get(root + "-excel")
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    headers = {"X-CSRF-Token": token}
    files = {"excel_file": (contact_name + ".xlsx", excel_book)}
    for action in ("create", "update"):
        preview = erp_client.post(root + "/preview-single-file", files=files, headers=headers).json()
        assert preview["success"], preview
        row = preview["row"]
        assert row["name"] == contact_name
        assert row["opening_credit"] == 70.25
        assert row["status"] == action
        stored = erp_client.post(root + "/save-preview-token", json={"rows": [row]}, headers=headers).json()
        params = {"token": stored["token"], "index": 0}
        assert contact_name in erp_client.get(root + "-excel", params={"preview_token": stored["token"]}).text
        assert contact_name in erp_client.get(root + "/preview-client", params=params).text
        imported = erp_client.post(root + "/import-preview-single-row", json=params, headers=headers)
        assert imported.json() == {"success": True, "client_name": contact_name, "status": action}
        assert erp_client.post(root + "/clear-preview", json=params, headers=headers).json()["success"]
        assert not list(tmp_path.iterdir())
    customer, = erp_client.get("/api/v1/clients", params={"q": contact_name}).json()["data"]
    assert customer["current_balance"] == 70.25
    history = erp_client.get(f"/api/v1/clients/{customer['id']}/history").json()["data"]
    assert history["total"] == 2
    assert [entry["solde_cumule"] for entry in history["rows"]] == [100.25, 70.25]


def test_bulk_history_reimport_keeps_one_balance_per_customer(erp_client, contact_name, excel_book):
    archive = io.BytesIO()
    names = [contact_name + suffix for suffix in ("A", "B")]
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in names:
            bundle.writestr(f"clients/{name}.xlsx", excel_book)
        bundle.writestr("incomplet.xlsx", b"invalid workbook")
        bundle.writestr("notes.txt", "ignored")
    identifiers = {}
    for _ in range(2):
        response = erp_client.post(
            "/api/v1/clients/import-history/bulk", files={"file": ("dossiers.zip", archive.getvalue())}
        )
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["importes"] == 2 and report["erreurs"] == 1, report
        assert report["success"] is False
        assert report["detail_erreurs"][0]["fichier"] == "incomplet.xlsx"
        assert [row["client_name"] for row in report["detail_succes"]] == names
        for row in report["detail_succes"]:
            identifier = row["client_id"]
            assert identifiers.setdefault(row["client_name"], identifier) == identifier
            endpoint = f"/api/v1/clients/{identifier}"
            assert erp_client.get(endpoint).json()["data"]["current_balance"] == 70.25
            for page, expected in enumerate([100.25, 70.25], start=1):
                result = erp_client.get(endpoint + "/history", params={"page": page, "page_size": 1})
                history = result.json()["data"]
                assert history["total"] == history["total_pages"] == 2
                assert [entry["solde_cumule"] for entry in history["rows"]] == [expected]


@pytest.mark.parametrize("filename", [None, "notes.txt"])
def test_bulk_history_requires_an_excel_archive(erp_client, filename):
    archive = io.BytesIO()
    if filename:
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(filename, "no workbook")
    response = erp_client.post(
        "/api/v1/clients/import-history/bulk", files={"file": ("dossiers.zip", archive.getvalue())}
    )
    assert response.status_code == 400


@pytest.mark.parametrize("resource", ["suppliers", "raw-materials", "finished-products"])
def test_directory_lifecycle_preserves_omitted_fields(erp_client, resource):
    endpoint = f"/api/v1/{resource}"
    marker = uuid4().hex
    supplier = resource == "suppliers"
    initial = {"phone": "0555012345", "notes": "Dépôt"} if supplier else {
        "stock_qty": 3.125, "avg_cost": 12.25, "sale_price": 17.50,
    }
    created = erp_client.post(endpoint, json={"name": marker, **initial})
    assert created.status_code == 201, created.text
    identifier = created.json()["data"]["id"]
    detail = f"{endpoint}/{identifier}"
    updates = {"address": "Alger"} if supplier else {"unit": "kg"}
    renamed = marker + " B"
    try:
        updated = erp_client.put(detail, json={"name": renamed, **updates})
        assert updated.status_code == 200, updated.text
        for response in (updated, erp_client.get(detail)):
            data = response.json()["data"]
            assert data["name"] == renamed
            for key, expected in initial.items():
                assert data[key] == expected, key
            if supplier:
                assert data["address"] == "Alger"
        listing = erp_client.get(endpoint, params={"q": marker, "page_size": 1}).json()
        assert listing["meta"]["total"] == 1
        assert [row["id"] for row in listing["data"]] == [identifier]
    finally:
        deleted = erp_client.delete(detail)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["deleted"] is True
    assert erp_client.get(detail).status_code == 404
    assert erp_client.put(detail, json={"name": marker, **updates}).status_code == 404
    assert erp_client.delete(detail).status_code == 404
    assert erp_client.get(endpoint, params={"q": marker}).json()["data"] == []
