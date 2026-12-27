from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import text

from app.core.async_db import get_async_sessionmaker
from app.core.models import Client, FinishedProduct
from app.modules.workbooks.sync import attach, inspect_history, last_active, prior_rates, record, synchronize
from app.modules.workbooks.writer import Conflict


@pytest.mark.asyncio
async def test_register_real_transaction(tmp_path):
    path = tmp_path / "Test.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Designation", "Montant a Payer", "Versement", "Reste a Payer"])
    sheet.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
    sheet["E50"].number_format = "#,##0"
    workbook.save(path)
    original = path.read_bytes()
    key = uuid4().hex
    async with get_async_sessionmaker()() as session:
        try:
            client = Client(name="Test-" + key)
            product = FinishedProduct(name="Test-" + key, stock_qty=Decimal(500), sale_price=Decimal(60))
            session.add_all([client, product])
            await session.flush()
            info = inspect_history(path, "Sheet")
            await attach(session, key, "Sheet", client.id, info, 1)
            assert await session.scalar(text("SELECT opening_credit FROM clients WHERE id=:id"), {"id": client.id}) == 100
            form = {"token": str(uuid4()), "kind": "credit", "day": "2026-01-03", "entries": "1 bv 2400",
                    "bv": "60", "item_bv": str(product.id)}
            await record(session, key, form, 1)
            await record(session, key, form, 1)
            with pytest.raises(Conflict):
                await record(session, key, {**form, "entries": "2 bv 4800"}, 1)
            await session.refresh(product)
            assert product.stock_qty == 460
            assert not await prior_rates(session, key, date(2026, 1, 2))
            assert (await prior_rates(session, key, date(2026, 1, 4)))["bv"]["rate"] == "60"
            assert await session.scalar(text("SELECT count(*) FROM register_events WHERE book_key=:key"), {"key": key}) == 1
            assert path.read_bytes() == original
            lock = path.with_name("~$Test.xlsx")
            lock.touch()
            await synchronize(session, key, path, stage_only=True)
            with pytest.raises(Conflict):
                await synchronize(session, key, path)
            assert path.read_bytes() == original
            lock.unlink()
            await synchronize(session, key, path)
            await synchronize(session, key, path)
            assert load_workbook(path, data_only=True).active["E3"].value == 2500
            assert await session.scalar(text("SELECT current_debt FROM clients_with_stats WHERE id=:id"),
                                        {"id": client.id}) == 2500
            await record(session, key, {"token": str(uuid4()), "kind": "versement", "day": "2026-01-04",
                                       "amount": "500"}, 1)
            await synchronize(session, key, path, stage_only=True)
            await synchronize(session, key, path)
            assert load_workbook(path, data_only=True).active["E4"].value == 2000
            for expected in [2500, 100]:
                latest = await last_active(session, key)
                await record(session, key, {"token": str(uuid4()), "kind": "cancel", "day": "2026-01-05",
                                            "event": str(latest["id"])}, 1)
                await synchronize(session, key, path, stage_only=True)
                await synchronize(session, key, path)
                assert inspect_history(path, "Sheet").balance == expected
            await session.refresh(product)
            assert product.stock_qty == 500
            assert not await last_active(session, key)
            assert not await prior_rates(session, key, date(2026, 1, 6))
            await record(session, key, {**form, "token": str(uuid4()), "entries": "1 bv 2400 + 1 bv 2400"}, 1)
            await synchronize(session, key, path, stage_only=True)
            await synchronize(session, key, path)
            latest = await last_active(session, key)
            await record(session, key, {"token": str(uuid4()), "kind": "cancel", "day": "2026-01-05",
                                        "event": str(latest["id"])}, 1)
            await session.refresh(product)
            assert product.stock_qty == 500
            await record(session, key, {**form, "kind": "cash", "token": str(uuid4()), "entries": "1 fin 2400",
                                        "alias": "fin", "item_custom": str(product.id), "custom": "60"}, 1)
            for _ in range(2):
                await synchronize(session, key, path, stage_only=True)
                await synchronize(session, key, path)
            assert inspect_history(path, "Sheet").balance == 100
            assert (await prior_rates(session, key, date(2026, 1, 6)))["fin"]["rate"] == "60"
            await session.refresh(product)
            assert product.stock_qty == 460
            grid = {"token": str(uuid4()), "kind": "credit", "day": "2026-01-07",
                    "line_0_name": "Article libre " + key, "line_0_qty": "2",
                    "line_0_unit": "40", "line_0_amount": "4900"}
            with pytest.raises(Conflict):
                await record(session, key, grid, 1)
            await session.refresh(product)
            assert product.stock_qty == 460
            await record(session, key, {**grid, "line_0_stock": str(product.id)}, 1, path=path)
            await synchronize(session, key, path, stage_only=True)
            await synchronize(session, key, path)
            assert inspect_history(path, "Sheet").balance == 5000
            await session.refresh(product)
            assert product.stock_qty == 380
        finally:
            await session.rollback()
