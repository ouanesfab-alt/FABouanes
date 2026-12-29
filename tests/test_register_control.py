import re
from datetime import date
from hashlib import sha256
from uuid import uuid4

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text

from app.core.async_db import get_async_sessionmaker
from app.core.models import Client, ClientHistory
from app.core.uow import unit_of_work
from app.modules.workbooks.control import open_client
from app.modules.workbooks.folders import scoped_books
from app.modules.workbooks.reconciliation import reconcile
from app.modules.workbooks.sync import attach, edit_history, inspect_history, record, synchronize
from app.modules.workbooks.writer import Conflict


def ledger(folder, name, day=date(2025, 1, 1)):
    path = folder / (name + ".xlsx")
    workbook = Workbook()
    workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    workbook.active.append([day, "Ancien solde", 100, None, 100])
    workbook.save(path)
    return path


@pytest.mark.asyncio
async def test_correct_imported_row_without_replaying_stock(tmp_path, monkeypatch):
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    name = "Historique-" + uuid4().hex
    path = ledger(tmp_path, name)
    workbook = load_workbook(path)
    workbook.active.append([date(2025, 1, 2), "Ancien article", 1500, None, 1600])
    workbook.active.append([date(2025, 1, 3), "Versement", None, 100, 1500])
    workbook.save(path)
    key = uuid4().hex
    async with get_async_sessionmaker()() as db:
        try:
            client = Client(name=name)
            db.add(client)
            await db.flush()
            await attach(db, key, "Sheet", client.id, inspect_history(path, "Sheet"), 1)
            await record(db, key, {"token": str(uuid4()), "kind": "versement", "day": "2025-01-05",
                                   "amount": "20"}, 1, path=path)
            await synchronize(db, key, path)
            before = path.read_bytes()
            form = dict(number="3", index="1", day="2025-01-04", label="Article rectifié", debit="1250,50",
                        credit="", digest=sha256(before).hexdigest(), token=str(uuid4()))
            await edit_history(db, key, path, 1, form)
            assert path.read_bytes() == before
            lock = path.with_name("~$" + path.name)
            lock.touch()
            with pytest.raises(Conflict):
                await synchronize(db, key, path)
            assert path.read_bytes() == before
            lock.unlink()
            assert await synchronize(db, key, path)
            assert not await synchronize(db, key, path)
            report = await reconcile(db, key)
            assert report["balance"] == 1230.50 and report["opening"] == 1250.50 and report["received"] == 20
            rows = inspect_history(path, "Sheet").rows
            assert rows[1] == ["2025-01-04", "Article rectifié", "1250.50", "0.00", "1350.50"]
            assert rows[2][4] == "1250.50" and rows[3][4] == "1230.50"
            assert load_workbook(path).active["E5"].value == "=E4+C5-D5"
            assert await db.scalar(text("SELECT count(*) FROM sales WHERE client_id=:client"), {"client": client.id}) == 0
            assert await db.scalar(text("SELECT count(*) FROM payments WHERE client_id=:client"), {"client": client.id}) == 1
            assert await db.scalar(text("SELECT solde_cumule FROM client_history WHERE client_id=:client AND source='app'"),
                                   {"client": client.id}) == 1230.50
            assert await db.scalar(text("SELECT solde_cumule FROM client_history WHERE client_id=:client AND ordre_import=3 AND source='import_excel'"),
                                   {"client": client.id}) == 1250.50
            with pytest.raises(Conflict, match="changé"):
                await edit_history(db, key, path, 1, form)
        finally:
            await db.rollback()


@pytest.mark.asyncio
async def test_real_control_and_association(tmp_path, monkeypatch):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    name = "Contrôle " + uuid4().hex
    path = ledger(tmp_path, name)
    ledger(tmp_path, "Erreur", None)
    ledger(tmp_path, "Inconnu-" + uuid4().hex)
    books = scoped_books(tmp_path)
    keys = [book.key for book in books]
    original = path.read_bytes()
    async with get_async_sessionmaker()() as session:
        try:
            client = Client(name=name, opening_credit=100)
            session.add(client)
            await session.flush()
            existing = ClientHistory(client_id=client.id, operation_date=date(2025, 1, 1),
                                     designation="Autre", montant_achat=100, solde_cumule=100)
            session.add(existing)
            await session.flush()
            key = keys[0]
            info = inspect_history(path, "Sheet")
            with pytest.raises(Conflict, match="historique"):
                await attach(session, key, "Sheet", client.id, info, 1)
            with pytest.raises(Conflict, match="historique"):
                await open_client(session, tmp_path, books, key, 1)
            existing.designation = "Ancien solde"
            await session.flush()
            preview = await open_client(session, tmp_path, books, key, 1)
            assert not preview["create"] and not preview["linked"] and preview["name"] == name
            assert await open_client(session, tmp_path, books, key, 1, preview["confirmation"]) == {
                "linked": True, "sheet": 0,
            }
            assert (await open_client(session, tmp_path, books, key, 1))["linked"]
            with pytest.raises(Conflict, match="A2"):
                await open_client(session, tmp_path, books, keys[1], 1)
            assert (await open_client(session, tmp_path, books, keys[2], 1))["create"]
            assert path.read_bytes() == original
        finally:
            await session.rollback()


def test_open_save_and_find_client_operations(erp_client, tmp_path, monkeypatch):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    name = "Ferme-" + uuid4().hex
    path = ledger(tmp_path, name)
    book = sha256(path.name.encode()).hexdigest()
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get("/bons/registre").text)[1]
    params = {"csrf_token": csrf, "folder": "default", "book": book}
    url = "/bons/registre/ouverture"
    response = erp_client.post(url, data=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    proposal = response.json()
    assert proposal["create"] and proposal["balance"] == "100.00"
    assert erp_client.post(url, data={**params, "folder": "other"}).status_code == 409
    assert erp_client.post(url, data={**params, "book": "../other.xlsx"}).status_code == 409
    assert erp_client.post(url, data={**params, "confirmation": "stale"}).status_code == 409

    async def cleanup():
        async with unit_of_work() as db:
            client_id = await db.scalar(text("SELECT id FROM clients WHERE name=:name"), {"name": name})
            if client_id:
                for table in ("register_events", "register_links", "payments", "client_history", "client_keys"):
                    query = "DELETE FROM " + table + " WHERE client_id=:client"
                    if table == "register_events":
                        query = "DELETE FROM register_events WHERE book_key IN (SELECT book_key FROM register_links WHERE client_id=:client)"
                    await db.execute(text(query), {"client": client_id})
                await db.execute(text("DELETE FROM clients WHERE id=:client"), {"client": client_id})

    try:
        assert erp_client.post(url, data={**params, "automatic": "1"}).json()["linked"]
        assert erp_client.post(url, data=params).json()["linked"]
        original = path.read_bytes()
        post = "/bons/registre/operations?book=" + book
        form = dict(csrf_token=csrf, grid="1", kind="credit", payment="20", line_0_name="Versement",
                    action="save", digest=sha256(original).hexdigest(), day=date.today().isoformat(), token=str(uuid4()))
        assert erp_client.post(post, data={**form, "digest": "stale"}).status_code == 409
        assert erp_client.post(post, data=form).json() == {"saved": True}
        assert erp_client.post(post, data=form).status_code == 409
        assert inspect_history(path, "Sheet").balance == 80
        transactions = "/operations?name=" + name
        assert erp_client.get(transactions).text.count('data-row-key="') == 1
        lock = tmp_path / ("~$" + path.name)
        lock.touch()
        workbook = load_workbook(path, data_only=True)
        workbook.active.append([date.today(), "Versement", 0, 15, 65])
        workbook.save(path)
        saved = path.read_bytes()
        changes = erp_client.get("/bons/registre/modifications").json()["changes"]
        assert len(changes) == 1 and changes[0]["book"] == book
        params["digest"] = changes[0]["digest"]
        assert erp_client.post("/bons/registre/synchroniser", data=params).json() == {"imported": 1}
        assert erp_client.post("/bons/registre/synchroniser", data=params).json() == {"imported": 0}
        assert path.read_bytes() == saved and lock.exists()
        assert erp_client.get(transactions).text.count('data-row-key="') == 2
    finally:
        erp_client.portal.call(cleanup)
