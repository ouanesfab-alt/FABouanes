import asyncio
import re
from datetime import date
from hashlib import sha256
from uuid import uuid4

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text

from app.core.models import Client
from app.core.uow import unit_of_work
from app.modules.workbooks.sync import attach, debt, drain, inspect_history, pending, record, synchronize


async def create_test_client():
    async with unit_of_work() as db:
        client = Client(name="QA registre " + uuid4().hex)
        db.add(client)
        await db.flush()
        return client.id


async def clean_client(client_id):
    async with unit_of_work() as db:
        for query in (
            "DELETE FROM register_events WHERE book_key IN (SELECT book_key FROM register_links WHERE client_id=:id)",
            "DELETE FROM register_links WHERE client_id=:id",
            "DELETE FROM payments WHERE client_id=:id",
            "DELETE FROM client_history WHERE client_id=:id",
            "DELETE FROM clients WHERE id=:id",
        ):
            await db.execute(text(query), {"id": client_id})


def test_external_batch_atomicity_and_replay(erp_client, tmp_path, monkeypatch):
    client_id = erp_client.portal.call(create_test_client)
    try:
        monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
        monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
        sheet.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
        path = tmp_path / "test.xlsx"
        workbook.save(path)
        book = sha256(path.name.encode()).hexdigest()
        base = "/bons/registre"
        url = base + "/operations?book=" + book
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get(url).text)[1]
        form = dict(csrf_token=csrf, book=book, folder="default")
        assert erp_client.post(base + "/dossier", data=form).status_code == 303
        binding = dict(csrf_token=csrf, action="attach", client_id=client_id, sheet_name="Sheet",
                       digest=sha256(path.read_bytes()).hexdigest())
        assert erp_client.post(url, data=binding).status_code == 303

        def sync():
            return erp_client.post(base + "/synchroniser", data=form).json()

        sheet.append([date(2025, 1, 2), "Versement", None, 20, 80])
        sheet.append([date(2025, 1, 3), "Versement", None, 90, -10])
        workbook.save(path)
        form["digest"] = erp_client.get(base + "/modifications").json()["changes"][0]["digest"]
        assert "review" in sync()
        assert "Solde ERP : <strong>100.00 DA" in erp_client.get(url).text
        sheet["D4"], sheet["E4"] = 30, 50
        workbook.save(path)
        assert "review" in sync()
        form["digest"] = sha256(path.read_bytes()).hexdigest()
        assert sync() == {"imported": 2}
        assert sync() == {"imported": 0}
        assert "Solde ERP : <strong>50.00 DA" in erp_client.get(url).text
        sheet.append([date(2025, 1, 3), "Versement", None, 30, 20])
        workbook.save(path)
        form["digest"] = sha256(path.read_bytes()).hexdigest()
        assert "Doublon" in sync()["review"]
        sheet["B2"] = "Correction"
        workbook.save(path)
        form["digest"] = sha256(path.read_bytes()).hexdigest()
        assert "review" in sync()
        assert "Solde ERP : <strong>50.00 DA" in erp_client.get(url).text
    finally:
        erp_client.portal.call(clean_client, client_id)


def test_inconsistent_sheet_is_read_only(erp_client, tmp_path, monkeypatch):
    path = tmp_path / "test.xlsx"
    workbook = Workbook()
    workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    workbook.active.append([date(2025, 1, 1), "Ancien solde", 100, None, 300])
    workbook.save(path)
    original = path.read_bytes()
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    response = erp_client.get("/bons/registre/operations?book=" + sha256(path.name.encode()).hexdigest())
    assert response.status_code == 409
    assert "Écriture bloquée" in response.text and "Ligne 2" in response.text
    assert not re.search(r'<button\b[^>]*value="(?:attach|review|confirm)"', response.text)
    assert path.read_bytes() == original


@pytest.mark.parametrize("unavailable", ["locked", "missing"])
def test_approved_import_payment_retry(erp_client, tmp_path, monkeypatch, unavailable):
    client_id = erp_client.portal.call(create_test_client)
    try:
        path = tmp_path / "test.xlsx"
        workbook = Workbook()
        workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
        workbook.active.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
        workbook.active["E50"].number_format = "#,##0"
        workbook.save(path)
        original = path.read_bytes()
        monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
        monkeypatch.setenv("FAB_REGISTER_WRITE", "0")
        url = "/bons/registre/operations?book=" + sha256(path.name.encode()).hexdigest()
        assert erp_client.get(url).status_code == 403
        monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
        start = erp_client.get(url)
        assert start.status_code == 200
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', start.text)[1]
        binding = dict(csrf_token=csrf, action="attach", client_id=client_id, sheet_name="Sheet",
                       digest=sha256(original).hexdigest())
        assert erp_client.post(url, data=binding).status_code == 303
        page = erp_client.get(url)
        assert "Solde ERP : <strong>100.00 DA" in page.text
        form = dict(csrf_token=csrf, action="review", kind="versement", amount="25",
                    day="2026-01-02", token=re.search(r'name="token" value="([^"]+)"', page.text)[1])
        review = erp_client.post(url, data=form)
        assert 'id="confirmation"' in review.text
        assert "Solde après validation<br><strong>75.00 DA" in review.text
        lock = tmp_path / "~$test.xlsx"
        if unavailable == "locked":
            lock.touch()
        else:
            path.unlink()
        assert erp_client.post(url, data={**form, "action": "confirm"}).status_code == 303
        waiting = erp_client.get(url)
        assert "Solde ERP : <strong>75.00 DA" in waiting.text
        assert "1 opération(s) ERP en attente" in waiting.text
        book = sha256(path.name.encode()).hexdigest()
        if unavailable == "locked":
            state = erp_client.get("/bons/registre/modifications").json()
            assert state["states"] == {book: "pending"}
            assert state["changes"] == []
            attempt = {"csrf_token": csrf, "folder": "default", "book": book}
            assert erp_client.post("/bons/registre/excel", data=attempt).status_code == 409
            assert path.read_bytes() == original
            lock.unlink()
        else:
            assert not path.exists()
            path.write_bytes(original)
        for _ in range(2):
            assert erp_client.post(url, data={"csrf_token": csrf, "action": "retry"}).status_code == 303
        complete = erp_client.get(url)
        assert erp_client.get("/bons/registre/modifications").json()["states"] == {book: "linked"}
        assert "ERP en attente" not in complete.text and "classeur a changé" not in complete.text
        assert "Solde ERP : <strong>75.00 DA" in complete.text
        assert load_workbook(path, data_only=True).active["E3"].value == 75
        edited = load_workbook(path, data_only=True)
        edited.active["A4"] = date(2026, 1, 3)
        edited.active["B4"] = "Versement Excel"
        edited.active["D4"] = 10
        edited.active["E4"] = 65
        edited.save(path)
        external = path.read_bytes()
        assert erp_client.get("/bons/registre/modifications").json()["states"] == {book: "review"}
        changes = erp_client.get(url)
        assert "Versement Excel" in changes.text and "Solde ERP : <strong>75.00 DA" in changes.text
        form.update(external=sha256(external).hexdigest(), day="2026-01-03", amount="10",
                    token=re.search(r'name="token" value="([^"]+)"', changes.text)[1])
        assert 'id="confirmation"' in erp_client.post(url, data=form).text
        assert erp_client.post(url, data={**form, "action": "confirm"}).status_code == 303
        assert "Solde ERP : <strong>65.00 DA" in erp_client.get(url).text
        assert path.read_bytes() == external
    finally:
        erp_client.portal.call(clean_client, client_id)


@pytest.mark.parametrize("scenario", ["protected", "formula", "queued"])
def test_incompatible_target_does_not_commit_payment(erp_client, tmp_path, monkeypatch, scenario):
    client_id = erp_client.portal.call(create_test_client)
    try:
        path = tmp_path / "incompatible.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
        sheet.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
        if scenario == "protected":
            sheet.protection.sheet = True
        else:
            sheet["E4" if scenario == "queued" else "E3"] = "=SUM(C2:C30)"
        workbook.save(path)
        original = path.read_bytes()
        monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
        monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
        url = "/bons/registre/operations?book=" + sha256(path.name.encode()).hexdigest()
        start = erp_client.get(url)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', start.text)[1]
        binding = dict(csrf_token=csrf, action="attach", client_id=client_id, sheet_name="Sheet",
                       digest=sha256(original).hexdigest())
        assert erp_client.post(url, data=binding).status_code == 303

        def submit(amount):
            page = erp_client.get(url)
            form = dict(csrf_token=csrf, action="review", kind="versement", amount=amount,
                        day="2026-01-02", token=re.search(r'name="token" value="([^"]+)"', page.text)[1])
            review = erp_client.post(url, data=form)
            if 'id="confirmation"' not in review.text:
                return review
            return erp_client.post(url, data={**form, "action": "confirm"})

        if scenario == "queued":
            (tmp_path / "~$incompatible.xlsx").touch()
            assert submit("10").status_code == 303
        refused = submit("25")
        assert refused.status_code == 200
        assert ("Feuille protégée" if scenario == "protected" else "Formule non reconnue") in refused.text
        current = erp_client.get(url)
        expected = "90.00" if scenario == "queued" else "100.00"
        assert f"Solde ERP : <strong>{expected} DA" in current.text
        assert ("ERP en attente" in current.text) == (scenario == "queued")
        assert path.read_bytes() == original
    finally:
        erp_client.portal.call(clean_client, client_id)


async def concurrent_and_interrupted(path, client_id):
    key = uuid4().hex
    async with unit_of_work() as db:
        await attach(db, key, "Sheet", client_id, inspect_history(path, "Sheet"), 1)
    form = {"token": str(uuid4()), "kind": "avance", "amount": "40", "day": "2026-01-02"}

    async def submit():
        async with unit_of_work() as db:
            await record(db, key, form, 1)

    await asyncio.gather(submit(), submit())
    async with unit_of_work() as db:
        assert await debt(db, client_id) == 60
        assert len(await pending(db, key)) == 1
        await synchronize(db, key, path, stage_only=True)
    async with unit_of_work() as db:
        await synchronize(db, key, path)
        await db.rollback()
    published = path.read_bytes()
    async with unit_of_work() as db:
        assert len(await pending(db, key)) == 1
    await asyncio.gather(drain(key, path), drain(key, path))
    assert path.read_bytes() == published
    assert inspect_history(path, "Sheet").balance == 60
    async with unit_of_work() as db:
        assert not await pending(db, key)
        assert await debt(db, client_id) == 60


def test_concurrent_retry_after_publication(erp_client, tmp_path):
    client_id = erp_client.portal.call(create_test_client)
    try:
        path = tmp_path / "concurrent.xlsx"
        workbook = Workbook()
        workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
        workbook.active.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
        workbook.active["E50"].number_format = "#,##0"
        workbook.save(path)
        erp_client.portal.call(concurrent_and_interrupted, path, client_id)
    finally:
        erp_client.portal.call(clean_client, client_id)
