import os
import re
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import delete, text
from test_register_integration import seed_import

from app.core.models import Client, ClientHistory, FinishedProduct, Payment, RawMaterial, RawSale, Sale, StockMovement
from app.core.uow import unit_of_work
from app.modules.admin.excel_import_service import parse_client_history_excel
from app.modules.payments.service import create_payment_record
from app.modules.sales.commands import SalesCommands
from app.modules.workbooks.sync import debt, inspect_history

pytestmark = pytest.mark.integration


async def seed_sales(client_id, day):
    async with unit_of_work() as db:
        product = FinishedProduct(name="Produit " + uuid4().hex, stock_qty=400, sale_price=90, avg_cost=30)
        material = RawMaterial(name="Matière " + uuid4().hex, stock_qty=300, avg_cost=30)
        db.add_all([product, material])
        await db.flush()
        for kind, item, quantity, price in (("finished", product, 300, 90), ("raw", material, 30, 140)):
            await SalesCommands(db).create_sale_record(client_id, kind, item.id, quantity, "kg", price, "credit",
                                                        day - timedelta(days=4), "", allow_overlimit=True)
        await create_payment_record(client_id, 90000, day - timedelta(days=1), "Premier versement", db=db)
        return product.id, material.id


async def state(client_id, product_id, material_id):
    async with unit_of_work() as db:
        return (await debt(db, client_id), (await db.get(FinishedProduct, product_id)).stock_qty,
                (await db.get(RawMaterial, material_id)).stock_qty,
                await db.scalar(text("SELECT count(*) FROM payments WHERE client_id=:client"), {"client": client_id}),
                await db.scalar(text("SELECT count(*) FROM client_history WHERE source='app' AND client_id=:client"),
                                {"client": client_id}))


async def cleanup(client_id, product_id, material_id):
    async with unit_of_work() as db:
        await db.execute(text("DELETE FROM register_events WHERE book_key IN "
                              "(SELECT book_key FROM register_links WHERE client_id=:id)"), {"id": client_id})
        await db.execute(text("DELETE FROM register_links WHERE client_id=:id"), {"id": client_id})
        for model in (Payment, Sale, RawSale, ClientHistory):
            await db.execute(delete(model).where(model.client_id == client_id))
        for kind, model, item in (("finished", FinishedProduct, product_id), ("raw", RawMaterial, material_id)):
            await db.execute(delete(StockMovement).where(StockMovement.item_kind == kind, StockMovement.item_id == item))
            await db.execute(delete(model).where(model.id == item))
        await db.execute(delete(Client).where(Client.id == client_id))


@pytest.mark.parametrize("scenario", ["opening", "scan", "copy", "duplicate", "erp_only"])
def test_mixed_register_round_trip(erp_client, monkeypatch, scenario):
    with TemporaryDirectory(prefix="fab-mixed-qa-") as directory:
        root = Path(directory)
        monkeypatch.setenv("FAB_REGISTER_DIR", directory)
        monkeypatch.setenv("FAB_REGISTER_WRITE", "1")
        monkeypatch.setenv("FAB_DATA_DIR", str(root / "settings"))
        path = root / ("Mixte-" + uuid4().hex + ".xlsx")
        if scenario == "copy":
            if not os.getenv("FAB_REGISTER_MIXED_QA_FILE"):
                pytest.skip("Copie de registre mixte non fournie")
            source = Path(os.environ["FAB_REGISTER_MIXED_QA_FILE"])
            path.write_bytes(source.read_bytes())
        else:
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
            sheet.append([date(2024, 1, 1), "Ancien solde", 318150, None, 318150])
            if scenario != "erp_only":
                sheet.append([date(2025, 1, 20), "verse", None, 70000, 248150])
            workbook.save(path)
        original = path.read_bytes()
        rows = parse_client_history_excel(str(path))["rows"]
        opening = rows if scenario == "erp_only" else rows[:-1]
        day = date.fromisoformat(rows[-1]["date"]) if scenario != "erp_only" else date(2025, 1, 20)
        client_id = erp_client.portal.call(seed_import, path.stem, opening)
        identifiers = erp_client.portal.call(seed_sales, client_id, day)
        base = "/bons/registre"
        book = sha256(path.name.encode()).hexdigest()
        try:
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', erp_client.get(base).text)[1]
            params = dict(csrf_token=csrf, folder="default", book=book, automatic="1")
            assert erp_client.post(base + "/dossier", data=params).status_code == 303
            assert erp_client.portal.call(state, client_id, *identifiers) == (259350, 100, 270, 1, 3)

            def scan():
                changes = erp_client.get(base + "/modifications").json()["changes"]
                assert len(changes) == 1
                return erp_client.post(base + "/synchroniser", data={**params, "digest": changes[0]["digest"]}).json()

            if scenario == "duplicate":
                sheet["A3"], sheet["D3"], sheet["E3"] = day - timedelta(days=1), 90000, 228150
                workbook.save(path)
                assert "review" in scan()
                assert erp_client.portal.call(state, client_id, *identifiers) == (259350, 100, 270, 1, 3)
                return
            if scenario == "opening":
                response = erp_client.post(base + "/ouverture", data=params, headers={"Accept": "application/json"})
                assert response.status_code == 200, response.json()
            else:
                assert scan()["imported"] == int(scenario != "erp_only")
            balance = 259350 if scenario == "erp_only" else 189350
            count = 1 if scenario == "erp_only" else 2
            assert erp_client.portal.call(state, client_id, *identifiers) == (balance, 100, 270, count, count + 2)
            result = inspect_history(path, None)
            assert result.balance == balance
            assert len(result.rows) == len(rows) + 3
            assert erp_client.get(base + "/modifications").json()["changes"] == []
            grid = erp_client.get(base + "?book=" + book).text
            assert 'id="grid-entry"' in grid and 'data-cell="day"' in grid
            lock = path.with_name("~$" + path.name)
            lock.touch()
            erp_client.portal.call(add_payment, client_id, day, 123)
            changes = erp_client.get(base + "/modifications").json()
            assert changes["changes"] == [] and changes["states"][book] == "pending"
            assert inspect_history(path, None).balance == balance
            lock.unlink()
            assert scan()["imported"] == 0
            assert inspect_history(path, None).balance == balance - 123
            assert erp_client.get(base + "/modifications").json()["changes"] == []
            assert erp_client.portal.call(state, client_id, *identifiers) == (balance - 123, 100, 270, count + 1, count + 3)
            if scenario == "copy":
                assert source.read_bytes() == original
        finally:
            erp_client.portal.call(cleanup, client_id, *identifiers)


async def add_payment(client_id, day, amount):
    async with unit_of_work() as db:
        await create_payment_record(client_id, amount, day, "Versement ERP", db=db)
