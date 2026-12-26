import pytest
import pytest_asyncio
from sqlalchemy import text

from app.core.async_db import get_async_sessionmaker
from app.modules.assistant.briefing import generate_briefing_async


pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def ledger():
    async with get_async_sessionmaker()() as session:
        for relation in (
            "sales", "raw_sales", "purchases", "payments", "expenses",
            "clients_with_stats", "finished_products", "raw_materials",
        ):
            await session.execute(text(
                f"CREATE TEMP TABLE {relation} ON COMMIT DROP AS SELECT * FROM public.{relation} WITH NO DATA"
            ))
        yield session


async def test_empty_ledger_has_no_briefing(ledger):
    assert await generate_briefing_async(ledger) == {"has_briefing": False, "markdown": ""}


async def test_real_briefing_groups_inventory_yesterday_month_and_top_debtors(ledger):
    statements = [
        "INSERT INTO finished_products(name,stock_qty,alert_threshold,default_unit) VALUES ('Pain',0,2,'kg')",
        "INSERT INTO raw_materials(name,stock_qty,alert_threshold,unit) VALUES ('Farine',2,2,'kg'),('Sucre',3,2,'kg')",
        "INSERT INTO sales(sale_date,total,profit_amount) VALUES (current_date,100,30),(current_date-1,12.25,4)",
        "INSERT INTO raw_sales(sale_date,total,profit_amount) VALUES (current_date-1,7.50,3)",
        "INSERT INTO purchases(purchase_date,total) VALUES (current_date-1,8.75)",
        "INSERT INTO payments(payment_date,amount) VALUES (current_date-1,5.25)",
        "INSERT INTO expenses(date,amount) VALUES (current_date-1,2.50)",
        "INSERT INTO clients_with_stats(name,current_balance) VALUES ('Alpha',80),('Beta',40),('Gamma',5),('Delta',1)",
    ]
    for statement in statements:
        await ledger.execute(text(statement))
    result = await generate_briefing_async(ledger)
    assert result["has_briefing"] and result["sections_count"] == 4 and result["alert_count"] == 2
    report = result["markdown"]
    assert "Pain" in report and "Farine" in report and "Sucre" not in report
    assert report.index("Alpha") < report.index("Beta") < report.index("Gamma")
    assert "Delta" not in report
    for amount in ("19,75 DA", "8,75 DA", "5,25 DA", "2,50 DA"):
        assert amount in report
    first = await ledger.scalar(text("SELECT extract(day FROM current_date) = 1"))
    assert ("100,00 DA" if first else "119,75 DA") in report
    assert ("30,00 DA" if first else "34,50 DA") in report


async def test_future_sales_do_not_inflate_current_month(ledger):
    await ledger.execute(text("""
        INSERT INTO sales(sale_date,total,profit_amount) VALUES (current_date,40,12),(current_date+1,60,30)
    """))
    result = await generate_briefing_async(ledger)
    assert "40,00 DA" in result["markdown"]
    assert "12,00 DA" in result["markdown"]


async def test_failed_inventory_read_does_not_abort_remaining_sections(ledger):
    await ledger.execute(text("ALTER TABLE pg_temp.raw_materials DROP COLUMN unit"))
    await ledger.execute(text("INSERT INTO clients_with_stats(name,current_balance) VALUES ('Alpha',80)"))
    result = await generate_briefing_async(ledger)
    assert "Alpha" in result["markdown"]
    assert await ledger.scalar(text("SELECT 1")) == 1
