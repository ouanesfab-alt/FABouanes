import csv
import io
import re
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import delete, insert, select

from app.core.models import Expense, FinishedProduct, Sale, StockMovement
from app.core.uow import unit_of_work


pytestmark = pytest.mark.integration


@pytest.mark.parametrize("endpoint", ["/reports", "/reports/export-csv"])
@pytest.mark.parametrize("start,end", [("2026-02-30", ""), ("2026-03-02", "2026-03-01"), ("", "invalide")])
def test_invalid_period_never_exports_all_transactions(erp_client, endpoint, start, end):
    response = erp_client.get(endpoint, params={"format": "csv", "date_from": start, "date_to": end})
    assert response.status_code == 422
    assert "content-disposition" not in response.headers


def test_report_downloads_agree_on_period_sections_and_totals(erp_client):
    marker = uuid4().hex
    day = date(2003, 5, 14)

    async def seed():
        async with unit_of_work() as session:
            session.add_all([
                Expense(category=marker, date=day, amount=Decimal("10.55")),
                Expense(category=marker, date=day + timedelta(days=1), amount=Decimal("97.12")),
            ])

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Expense).where(Expense.category == marker))

    erp_client.portal.call(seed)
    try:
        params = {"date_from": day.isoformat(), "date_to": day.isoformat()}
        direct = erp_client.get("/reports/export-csv", params=params)
        alternate = erp_client.get("/reports", params={**params, "format": "csv"})
        assert direct.status_code == alternate.status_code == 200
        assert direct.content == alternate.content
        csv_rows = list(csv.reader(io.StringIO(direct.content.decode("utf-8-sig")), delimiter=";"))
        csv_totals = {row[0]: Decimal(row[1]) for row in csv_rows if row and row[0] in ("Total Dépenses", "Bénéfice Net")}
        assert csv_totals == {"Total Dépenses": Decimal("10.55"), "Bénéfice Net": Decimal("-10.55")}
        download = erp_client.get("/reports", params={**params, "format": "xlsx"})
        assert download.status_code == 200
        workbook = load_workbook(io.BytesIO(download.content), data_only=True)
        try:
            sheet = workbook["Rapport"]
            headings = [row[0] for row in sheet if str(row[0].value).startswith("===")]
            assert [cell.value for cell in headings] == [row[0] for row in csv_rows if row and row[0].startswith("===")]
            assert len(headings) == 4 and all(cell.font.bold for cell in headings)
            excel_totals = {row[0]: Decimal(str(row[1])) for row in sheet.values if row[0] in csv_totals}
            assert excel_totals == csv_totals
        finally:
            workbook.close()
    finally:
        erp_client.portal.call(cleanup)


def export_rows(browser, report):
    response = browser.get(f"/reports/{report}/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))[1:]


def test_complete_journal_keeps_every_entry_past_preview_limit(erp_client):
    marker = uuid4().hex

    async def seed():
        async with unit_of_work() as session:
            await session.execute(insert(Expense), [
                {"date": date.today(), "category": marker, "description": str(index), "amount": Decimal("1.01")}
                for index in range(5001)
            ])

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Expense).where(Expense.category == marker))

    erp_client.portal.call(seed)
    try:
        rows = [row for row in export_rows(erp_client, "livre-journal") if row[2].startswith(marker)]
        assert len(rows) == 5001
        assert len({row[1] for row in rows}) == 5001
        assert sum(Decimal(row[4]) for row in rows) == Decimal("5051.01")
    finally:
        erp_client.portal.call(cleanup)


def test_sale_form_edit_rejection_margin_and_reversal(erp_client):
    name = uuid4().hex

    async def seed():
        async with unit_of_work() as session:
            product = FinishedProduct(name=name, stock_qty=100, avg_cost=3)
            session.add(product)
            await session.flush()
            return product.id

    identifier = erp_client.portal.call(seed)

    async def read_sale():
        async with unit_of_work() as session:
            product = await session.get(FinishedProduct, identifier)
            sale = (await session.execute(select(Sale).where(Sale.finished_product_id == identifier))).scalar_one_or_none()
            return product.stock_qty, sale.id if sale else None, sale.total if sale else 0

    async def cleanup():
        async with unit_of_work() as session:
            await session.execute(delete(Sale).where(Sale.finished_product_id == identifier))
            await session.execute(delete(StockMovement).where(
                StockMovement.item_kind == "finished", StockMovement.item_id == identifier
            ))
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == identifier))

    try:
        page = erp_client.get("/sales/new", follow_redirects=True)
        assert page.status_code == 200
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        form = {
            "csrf_token": token, "sale_type": "cash", "item_key[]": f"finished:{identifier}",
            "quantity[]": "2", "unit[]": "kg", "unit_price[]": "6", "sale_date": date.today().isoformat(),
        }
        response = erp_client.post("/operations/sales/new", data=form)
        assert response.status_code == 303
        stock, sale_id, total = erp_client.portal.call(read_sale)
        assert (stock, total) == (98, 12)
        edit = f"/operations/sales/finished/{sale_id}/edit"
        assert erp_client.get(edit, follow_redirects=True).status_code == 200
        rejected = erp_client.post(edit, data={**form, "quantity[]": "101"})
        assert rejected.status_code == 303
        assert erp_client.portal.call(read_sale) == (98, sale_id, 12)
        edited = erp_client.post(edit, data={**form, "quantity[]": "3"})
        assert edited.status_code == 303
        stock, current_id, total = erp_client.portal.call(read_sale)
        assert (stock, total) == (97, 18)
        margin, = [row for row in export_rows(erp_client, "marge-brute") if row[0] == name]
        assert margin[1:] == ["3.00", "18.00", "3.00", "9.00", "9.00", "50.0%"]
        entry, = [row for row in export_rows(erp_client, "livre-journal") if row[1] == f"Vente #{current_id}"]
        assert entry[3:] == ["18.00", "0.00"]
        endpoint = f"/operations/sales/finished/{current_id}/delete"
        for _ in range(2):
            assert erp_client.post(endpoint, data={"csrf_token": token}).status_code == 303
            assert erp_client.portal.call(read_sale) == (100, None, 0)
    finally:
        erp_client.portal.call(cleanup)
