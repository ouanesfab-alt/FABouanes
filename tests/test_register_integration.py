import asyncio
import os
import re
import subprocess
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text

from app.core.models import Client, ClientHistory, FinishedProduct
from app.core.uow import unit_of_work
from app.modules.admin.excel_import_service import parse_client_history_excel
from app.modules.workbooks.sync import attach, debt, drain, inspect_history, pending, record, synchronize
from app.modules.workbooks.writer import Conflict, check_package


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


async def seed_import(name, rows):
    async with unit_of_work() as db:
        client = Client(name=name, opening_credit=Decimal(str(rows[-1]["solde_cumule"])))
        db.add(client)
        await db.flush()
        for row in rows:
            db.add(ClientHistory(client_id=client.id, operation_date=date.fromisoformat(row["date"]),
                                 designation=row["designation"], montant_achat=row["montant_achat"],
                                 montant_verse=row["montant_verse"], solde_cumule=row["solde_cumule"],
                                 ordre_import=row["ordre_import"], source="import_excel"))
        return client.id


@pytest.mark.parametrize("scenario", ["opening", "watch", "mismatch", "bad_date", "unknown", "duplicate", "stale", "copy"])
def test_resume_previous_excel_import(erp_client, excel_workspace, monkeypatch, scenario):
    tmp_path = excel_workspace
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    name = "Reprise-" + uuid4().hex
    path = tmp_path / (name + ".xlsx")
    if scenario == "copy":
        if not os.getenv("FAB_REGISTER_RECOVERY_QA_FILE"):
            pytest.skip("Copie de registre avec une date estimée et un dernier versement")
        source = Path(os.environ["FAB_REGISTER_RECOVERY_QA_FILE"])
        assert source.resolve() != path.resolve()
        path.write_bytes(source.read_bytes())
    else:
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
        sheet.append(["06/11/2023", "Ancien solde", 100, None, 100])
        sheet.append(["023/11/2023", "Ancienne vente", 30, None, 130])
        sheet.append(["11/11/2023", "Verse", None, 10, 120])
        sheet.append([date(2025, 1, 1), "verse", None, 20, 100])
        workbook.save(path)
    rows = parse_client_history_excel(str(path))["rows"]
    assert any(row["date_estimated"] for row in rows[:-1])
    if scenario == "mismatch":
        rows[1]["designation"] = "Autre vente"
    if scenario == "bad_date":
        sheet["A5"] = "date inconnue"
        workbook.save(path)
    if scenario == "unknown":
        sheet["B5"], sheet["C5"], sheet["D5"], sheet["E5"] = "Produit inconnu", 20, None, 140
        workbook.save(path)
    if scenario == "duplicate":
        sheet["A5"], sheet["D5"], sheet["E5"] = "11/11/2023", 10, 110
        workbook.save(path)
    original = path.read_bytes()
    client_id = erp_client.portal.call(seed_import, name, rows[:-1])
    base = "/bons/registre"
    book = sha256(path.name.encode()).hexdigest()

    async def totals():
        async with unit_of_work() as db:
            return (await debt(db, client_id),
                    await db.scalar(text("SELECT count(*) FROM payments WHERE client_id=:id"), {"id": client_id}),
                    await db.scalar(text("SELECT count(*) FROM register_links WHERE client_id=:id"), {"id": client_id}))

    try:
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get(base).text)[1]
        params = dict(csrf_token=csrf, folder="default", book=book, automatic="1")
        assert erp_client.post(base + "/dossier", data=params).status_code == 303
        if scenario in {"mismatch", "bad_date", "unknown", "duplicate"}:
            assert erp_client.post(base + "/ouverture", data=params).status_code == 409
            data = {**params, "digest": sha256(original).hexdigest()}
            assert "review" in erp_client.post(base + "/synchroniser", data=data).json()
            assert erp_client.portal.call(totals) == (120, 0, 0)
            assert path.read_bytes() == original
            return
        if scenario == "stale":
            assert "review" in erp_client.post(base + "/synchroniser", data={**params, "digest": "stale"}).json()
            assert erp_client.portal.call(totals) == (120, 0, 0)
            return
        if scenario in {"watch", "copy"}:
            changes = erp_client.get(base + "/modifications").json()["changes"]
            assert len(changes) == 1 and changes[0]["book"] == book
            data = {**params, "digest": changes[0]["digest"]}
            assert erp_client.post(base + "/synchroniser", data=data).json() == {"imported": 1}
            assert erp_client.post(base + "/synchroniser", data=data).json() == {"imported": 0}
        assert erp_client.post(base + "/ouverture", data=params).json()["linked"]
        assert erp_client.portal.call(totals) == (rows[-1]["solde_cumule"], 1, 1)
        assert path.read_bytes() == original
        grid = erp_client.get(base + "?book=" + book).text
        assert 'id="grid-entry"' in grid and 'data-cell="day"' in grid and "Date ERP conservée" in grid
        assert erp_client.get("/operations?name=" + name).text.count('data-row-key="') == 1
        form = dict(csrf_token=csrf, grid="1", kind="credit", payment="1", line_0_name="Versement",
                    action="save", digest=sha256(original).hexdigest(), day=date.today().isoformat(), token=str(uuid4()))
        assert erp_client.post(base + "/operations?book=" + book, data=form).json() == {"saved": True}
        assert erp_client.portal.call(totals) == (rows[-1]["solde_cumule"] - 1, 2, 1)
        assert parse_client_history_excel(str(path))["solde_final"] == rows[-1]["solde_cumule"] - 1
        assert erp_client.get(base + "/modifications").json()["changes"] == []
        if scenario == "copy":
            assert source.read_bytes() == original
    finally:
        erp_client.portal.call(clean_client, client_id)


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


def attach_test_register(erp_client, tmp_path, monkeypatch, client_id):
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    path = tmp_path / "revision.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    sheet.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
    workbook.save(path)
    book = sha256(path.name.encode()).hexdigest()
    url = "/bons/registre/operations?book=" + book
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get(url).text)[1]
    request = dict(csrf_token=csrf, folder="default", book=book)
    assert erp_client.post("/bons/registre/dossier", data=request).status_code == 303
    binding = dict(csrf_token=csrf, action="attach", client_id=client_id, sheet_name="Sheet",
                   digest=sha256(path.read_bytes()).hexdigest())
    assert erp_client.post(url, data=binding).status_code == 303
    return path, workbook, url, request


def revision_approval(erp_client, url, request, balance=None):
    page = erp_client.get(url).text
    if balance is not None:
        assert f"Solde ERP : <strong>{balance}.00 DA" in page
    signature = re.search(r'name="revision" value="([^"]+)"', page)
    assert signature
    return dict(csrf_token=request["csrf_token"], action="revise", revision=signature[1])


def test_excel_revision_requires_current_confirmation(erp_client, tmp_path, monkeypatch):
    client_id = erp_client.portal.call(create_test_client)
    try:
        path, workbook, url, request = attach_test_register(erp_client, tmp_path, monkeypatch, client_id)
        sheet = workbook.active
        sheet.append([date(2025, 1, 2), "Versement", None, 20, 80])
        workbook.save(path)

        def scan():
            return erp_client.post("/bons/registre/synchroniser", data={
                **request, "digest": sha256(path.read_bytes()).hexdigest()
            }).json()

        def approval(balance):
            return revision_approval(erp_client, url, request, balance)

        assert scan() == {"imported": 1}
        sheet.column_dimensions["B"].width = 38
        workbook.save(path)
        assert scan() == {"imported": 0}
        assert erp_client.get("/bons/registre/modifications").json()["changes"] == []
        sheet["D3"], sheet["E3"] = 120, -20
        workbook.save(path)
        invalid = approval(80)
        assert erp_client.post(url, data=invalid).status_code != 303
        assert "Solde ERP : <strong>80.00 DA" in erp_client.get(url).text
        sheet["D3"], sheet["E3"] = 25, 75
        workbook.save(path)
        assert "review" in scan()
        stale = approval(80)
        sheet["D3"], sheet["E3"] = 30, 70
        workbook.save(path)
        assert erp_client.post(url, data=stale).status_code != 303
        response = erp_client.post(url, data={**stale, "grid": "1"})
        assert response.status_code == 303
        assert response.headers["location"].startswith("/bons/registre?book=")
        assert "Correction non appliquée" in erp_client.get(response.headers["location"]).text
        current = approval(80)
        original = path.read_bytes()
        lock = path.with_name("~$" + path.name)
        lock.touch()
        assert erp_client.post(url, data=current).status_code != 303
        lock.unlink()
        assert approval(80) == current
        assert erp_client.post(url, data=current).status_code == 303
        assert erp_client.post(url, data=current).status_code != 303
        assert scan() == {"imported": 0}
        assert path.read_bytes() == original
        sheet.delete_rows(3)
        workbook.save(path)
        assert "review" in scan()
        removal = approval(70)
        original = path.read_bytes()
        assert erp_client.post(url, data=removal).status_code == 303
        assert "Solde ERP : <strong>100.00 DA" in erp_client.get(url).text
        assert scan() == {"imported": 0}
        assert path.read_bytes() == original
    finally:
        erp_client.portal.call(clean_client, client_id)


def test_excel_batch_revision_preserves_unchanged_entries(erp_client, tmp_path, monkeypatch):
    client_id = erp_client.portal.call(create_test_client)
    try:
        path, workbook, url, request = attach_test_register(erp_client, tmp_path, monkeypatch, client_id)
        sheet = workbook.active
        for day, amount, balance in [(2, 20, 80), (3, 10, 70), (4, 5, 65)]:
            sheet.append([date(2025, 1, day), "Versement", None, amount, balance])
        workbook.save(path)
        request["digest"] = sha256(path.read_bytes()).hexdigest()
        assert erp_client.post("/bons/registre/synchroniser", data=request).json() == {"imported": 3}

        async def payments():
            async with unit_of_work() as db:
                return (await db.execute(text(
                    "SELECT id, amount FROM payments WHERE client_id=:client ORDER BY payment_date"
                ), {"client": client_id})).all()

        def approve():
            return erp_client.post(url, data=revision_approval(erp_client, url, request))

        initial = erp_client.portal.call(payments)
        sheet["D3"], sheet["E3"], sheet["E4"] = 25, 75, 65
        sheet["D5"], sheet["E5"] = 90, -25
        workbook.save(path)
        assert approve().status_code != 303
        assert erp_client.portal.call(payments) == initial
        sheet["D5"], sheet["E5"] = 15, 50
        workbook.save(path)
        saved = path.read_bytes()
        page = erp_client.get(url).text
        assert "2 différences à vérifier" in page
        assert "Version précédente" in page and "Excel actuel" in page
        assert "Solde client : 65 DA → <strong>50 DA</strong>" in page
        assert approve().status_code == 303
        assert path.read_bytes() == saved
        corrected = erp_client.portal.call(payments)
        assert corrected[1] == initial[1]
        assert [row.amount for row in corrected] == [25, 10, 15]
        assert "Solde ERP : <strong>50.00 DA" in erp_client.get(url).text

        sheet.delete_rows(3)
        sheet["E3"], sheet["E4"] = 90, 75
        workbook.save(path)
        assert approve().status_code == 303
        assert erp_client.portal.call(payments) == corrected[1:]
        assert "Solde ERP : <strong>75.00 DA" in erp_client.get(url).text
        sheet["B2"] = "Historique modifié"
        workbook.save(path)
        assert 'name="revision"' not in erp_client.get(url).text
        sheet["B2"] = "Ancien solde"
        sheet.insert_rows(2)
        sheet["A2"], sheet["B2"], sheet["D2"], sheet["E2"] = date(2024, 12, 31), "Versement", 3, -3
        sheet["E3"], sheet["E4"], sheet["D5"], sheet["E5"] = 97, 87, 17, 70
        workbook.save(path)
        assert 'name="revision"' not in erp_client.get(url).text
        assert erp_client.portal.call(payments) == corrected[1:]
    finally:
        erp_client.portal.call(clean_client, client_id)


def test_excel_sale_and_payment_revised_together(erp_client, tmp_path, monkeypatch):
    client_id = erp_client.portal.call(create_test_client)
    name = "Produit " + uuid4().hex

    async def seed():
        async with unit_of_work() as db:
            product = FinishedProduct(name=name, stock_qty=500, sale_price=60)
            db.add(product)
            await db.flush()
            return product.id

    async def snapshot():
        async with unit_of_work() as db:
            return (await db.execute(text("""
                SELECT stock_qty,
                       (SELECT current_debt FROM clients_with_stats WHERE id=:client),
                       (SELECT sum(total) FROM sales WHERE client_id=:client),
                       (SELECT sum(amount) FROM payments WHERE client_id=:client),
                       (SELECT count(*) FROM stock_movements WHERE item_kind='finished' AND item_id=:product)
                FROM finished_products WHERE id=:product
            """), {"client": client_id, "product": product_id})).one()

    async def clear_sales():
        async with unit_of_work() as db:
            await db.execute(text("DELETE FROM payments WHERE client_id=:client"), {"client": client_id})
            await db.execute(text("DELETE FROM sales WHERE client_id=:client"), {"client": client_id})
            await db.execute(text("DELETE FROM stock_movements WHERE item_kind='finished' AND item_id=:product"),
                             {"product": product_id})
            await db.execute(text("DELETE FROM finished_products WHERE id=:product"), {"product": product_id})

    product_id = erp_client.portal.call(seed)
    try:
        path, workbook, url, request = attach_test_register(erp_client, tmp_path, monkeypatch, client_id)
        sheet = workbook.active
        sheet.append([date(2025, 1, 2), name, 2400, None, 2500])
        sheet.append([date(2025, 1, 3), "Versement", None, 300, 2200])
        workbook.save(path)
        request["digest"] = sha256(path.read_bytes()).hexdigest()
        assert erp_client.post("/bons/registre/synchroniser", data=request).json() == {"imported": 2}
        assert erp_client.portal.call(snapshot) == (460, 2200, 2400, 300, 1)

        sheet["C3"], sheet["E3"], sheet["E4"] = 3000, 3100, 2800
        workbook.save(path)

        def confirm():
            return erp_client.post(url, data=revision_approval(erp_client, url, request))

        assert confirm().status_code != 303
        assert erp_client.portal.call(snapshot) == (460, 2200, 2400, 300, 1)
        sheet["D4"], sheet["E4"] = 500, 2600
        sheet["B2"] = "Solde initial modifié"
        workbook.save(path)
        assert 'name="revision"' not in erp_client.get(url).text
        sheet["B2"] = "Ancien solde"
        workbook.save(path)
        saved = path.read_bytes()
        assert confirm().status_code == 303
        assert erp_client.portal.call(snapshot) == (450, 2600, 3000, 500, 3)
        assert erp_client.get("/bons/registre/modifications").json()["changes"] == []
        assert path.read_bytes() == saved
        page = erp_client.get(url).text
        assert "Registre rapproché" in page and "3 000 DA" in page and "500 DA" in page

        async def change_stock_movement():
            async with unit_of_work() as db:
                await db.execute(text("""
                    UPDATE stock_movements SET quantity=1 WHERE item_kind='finished' AND item_id=:product
                    AND reason='create_sale' AND reference_id IN (SELECT id FROM sales WHERE client_id=:client)
                """), {"product": product_id, "client": client_id})
        erp_client.portal.call(change_stock_movement)
        assert "Mouvement de stock incohérent" in erp_client.get(url).text
        sheet.append([date(2025, 1, 4), "Versement", None, 100, 2500])
        workbook.save(path)
        request["digest"] = sha256(path.read_bytes()).hexdigest()
        assert "review" in erp_client.post("/bons/registre/synchroniser", data=request).json()
        assert erp_client.portal.call(snapshot) == (450, 2600, 3000, 500, 3)
    finally:
        erp_client.portal.call(clear_sales)
        erp_client.portal.call(clean_client, client_id)


@pytest.fixture
def excel_workspace():
    with TemporaryDirectory(prefix="fab-excel-qa-") as directory:
        yield Path(directory)


@pytest.mark.skipif(not os.getenv("FAB_EXCEL_QA_DIR"), reason="Validation Excel Windows sur copie explicite")
def test_native_excel_round_trip(erp_client, excel_workspace, monkeypatch):
    tmp_path = excel_workspace
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    path = tmp_path / "Validation.xlsx"
    sources = Path(os.environ["FAB_EXCEL_QA_DIR"]).glob("*.xlsx")
    for source in sorted(sources, key=lambda item: item.stat().st_size):
        if source.name.startswith("~$") or source.is_symlink() or source.resolve() == path.resolve():
            continue
        with ZipFile(source) as archive:
            check_package(archive)
            if any((name.endswith(".bin") and not name.startswith("xl/printerSettings/"))
                   or "externalLinks" in name or "connections" in name
                   for name in archive.namelist()):
                continue
        original = source.read_bytes()
        path.write_bytes(original)
        workbook = load_workbook(path, read_only=True, data_only=True)
        title = workbook.worksheets[0].title
        workbook.close()
        try:
            initial = inspect_history(path, title)
        except Conflict:
            continue
        if initial.balance > 100 and len(initial.rows) <= 10 and len(set(tuple(row[:4]) for row in initial.rows)) == len(initial.rows):
            break
    else:
        pytest.fail("Aucun classeur compatible pour la validation Excel")
    client_id = erp_client.portal.call(create_test_client)
    command = ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
               "-File", str(Path(__file__).with_name("verify_register_excel.ps1")), "-Path", str(path)]
    try:
        key = sha256(path.name.encode()).hexdigest()
        base = "/bons/registre"
        url = base + "/operations?book=" + key
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get(url).text)[1]
        request = dict(csrf_token=csrf, book=key, folder="default")
        assert erp_client.post(base + "/dossier", data=request).status_code == 303
        assert erp_client.post(url, data=dict(csrf_token=csrf, action="attach", client_id=client_id,
                                              sheet_name=title, digest=initial.digest)).status_code == 303
        old = initial.rows[-1]
        correction = dict(request, index=len(initial.rows) - 1, number=initial.last_row,
                          day=old[0], label="Report QA", debit=str(Decimal(old[2]) + 1), credit=old[3],
                          digest=initial.digest, token=str(uuid4()))
        edited = erp_client.post(base + "/historique", data=correction)
        assert edited.status_code == 200, edited.text[:300]
        changed = inspect_history(path, title)
        assert changed.rows[-1][1] == "Report QA" and changed.balance == initial.balance + 1
        index = initial.last_row + 1
        subprocess.run([*command, "-Row", str(index)], check=True, timeout=25)
        latest = inspect_history(path, title)
        assert latest.rows[:-1] == changed.rows and latest.balance == changed.balance - 10
        request["digest"] = latest.digest
        assert erp_client.post(base + "/synchroniser", data=request).json() == {"imported": 1}
        assert erp_client.post(base + "/synchroniser", data=request).json() == {"imported": 0}
        async def account_name():
            async with unit_of_work() as db:
                return await db.scalar(text("SELECT name FROM clients WHERE id=:client"), {"client": client_id})

        search = {"name": erp_client.portal.call(account_name)}
        assert erp_client.get("/operations", params=search).text.count('data-row-key="') == 1
        form = dict(csrf_token=csrf, action="save", grid="1", kind="credit", payment="15",
                    digest=latest.digest, day=date.today().isoformat(), token=str(uuid4()))
        assert erp_client.post(url, data=form).json() == {"saved": True}
        assert erp_client.get("/operations", params=search).text.count('data-row-key="') == 2
        final = inspect_history(path, title)
        assert final.balance == changed.balance - 25
        result = subprocess.check_output([*command, "-Row", str(index + 1), "-Verify"], text=True, timeout=25)
        assert Decimal(result.strip()) == final.balance
        assert erp_client.get(base + "/modifications").json()["changes"] == []
        assert source.read_bytes() == original
    finally:
        erp_client.portal.call(clean_client, client_id)


@pytest.mark.parametrize("row,diagnostic", [
    ([date(2025, 1, 1), "Ancien solde", 100, None, 300], "E2 : solde incohérent. Excel : 300.00 DA · Attendu : 100.00 DA"),
    ([None, "Ancien solde", 100, None, 100], "A2 : date manquante"),
    ([date(2025, 1, 1), "Ancien solde", 100, "?", 100], "D2 : Montant invalide"),
    ([date(2025, 1, 1), "Ancien solde", 100, None, "=C2-D2"], "E2 : solde non calculé"),
])
def test_inconsistent_sheet_is_read_only(erp_client, tmp_path, monkeypatch, row, diagnostic):
    path = tmp_path / "test.xlsx"
    workbook = Workbook()
    workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    workbook.active.append(row)
    workbook.save(path)
    original = path.read_bytes()
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    response = erp_client.get("/bons/registre/operations?book=" + sha256(path.name.encode()).hexdigest())
    assert response.status_code == 409
    assert "Écriture bloquée" in response.text and "Ligne 2" in response.text
    assert diagnostic in response.text
    assert not re.search(r'<button\b[^>]*value="(?:attach|review|confirm)"', response.text)
    assert path.read_bytes() == original


def test_duplicate_check_shows_excel_row_numbers(erp_client, tmp_path, monkeypatch):
    path = tmp_path / "test.xlsx"
    workbook = Workbook()
    workbook.active.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    workbook.active.append([date(2025, 1, 1), "1 BV", 2400, None, 2400])
    workbook.active.append([])
    workbook.active.append([date(2025, 1, 1), "1 bv", 2400, None, 4800])
    workbook.save(path)
    monkeypatch.setenv("FAB_REGISTER_DIR", str(tmp_path))
    monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
    response = erp_client.get("/bons/registre/operations?book=" + sha256(path.name.encode()).hexdigest())
    assert "Lignes 2, 4" in response.text
    assert 'value="attach"' not in response.text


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
        assert "ERP en attente" not in complete.text and 'class="revision-row"' not in complete.text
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
