import asyncio
import json
import threading
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.requests import Request

from app.core.async_db import async_database_url
from app.core.models import (
    Client,
    FinishedProduct,
    ImportedClientHistory,
    Payment,
    ProductionBatch,
    RawMaterial,
    RawSale,
)
from app.modules.reports import bon_space_service as bons
from app.modules.reports import dashboard_repo, dashboard_web, repository, service

pytestmark = pytest.mark.asyncio


async def test_credit_aging_fifo_and_chart_reconciliation(monkeypatch):
    today = date(2026, 5, 1)
    monkeypatch.setattr(service, "algiers_today", lambda: today)
    repo = AsyncMock(spec=repository.ReportsRepository)
    repo.get_period_summary.return_value = {"total_sales": "100.10"}
    repo.get_expenses_total.return_value = Decimal("0.20")
    repo.get_cost_of_goods.return_value = Decimal("60.05")
    repo.get_clients.return_value = [
        dict(id=1, name="Atlas", notes="Limite: 1 000 DA", opening_credit=0),
        dict(id=2, name="Delta", notes="Limite:    DA", opening_credit=15),
        dict(id=3, name="Dune", notes="", credit_limit=500, opening_credit=0),
    ]
    repo.get_credit_sales.return_value = [
        dict(client_id=1, date=today, total=0),
        dict(client_id=1, date="2026-01-01", total=0),
        dict(client_id=2, date=None, total=5),
        dict(client_id=3, date=today - timedelta(days=90), total=10),
        dict(client_id=1, date=today.isoformat(), total="1000.20"),
        dict(client_id=1, date=today - timedelta(days=30), total=200),
        dict(client_id=1, date=datetime(2026, 1, 31), total=100),
    ]
    repo.get_payments.return_value = [
        dict(client_id=1, date="2026-04-03", amount=80, payment_type="versement"),
        dict(client_id=1, date=date(2026, 2, 1), amount=50, payment_type="avance"),
        dict(client_id=1, date=today, amount=999, payment_type="other"),
        dict(client_id=2, date=None, amount=5, payment_type="versement"),
    ]
    repo.get_sales_by_month.return_value = [{"month": "legacy", "profit": "0.30"}, {"month": "2026-05"}]
    repo.get_expenses_by_month.return_value = [{"month": "legacy", "total": "0.20"}]
    repo.get_daily_sales.return_value = [
        {"day": day, "total": None, "profit": None} for day in ("legacy", today, "2026-05-02")
    ]
    context = await service.ReportsService(None, repo).build_reports_context()
    assert context.net_profit == Decimal("39.85")
    first, second, third = context.client_debts
    assert (first.under_30, first.days_30_to_90, first.over_90) == (Decimal("1000.20"), 170, 0)
    assert first.avg_delay == 22
    assert first.limit == 1000 and first.limit_exceeded and first.limit_utilized_pct_clamped == 100
    assert second.limit == 200000 and second.over_90 == 15
    assert third.over_90 == 10 and third.limit == 500
    totals = context.debt_totals
    assert totals.outstanding == totals.under_30 + totals.days_30_to_90 + totals.over_90 == Decimal("1195.20")
    assert context.daily_labels == ["legacy", "01 Mai", "02 Mai"]
    assert context.chart_labels == ["Mai 26", "legacy"]
    assert context.chart_profit == [0, 0.1]


async def test_period_summary_preserves_cents_across_large_aggregates():
    amount = Decimal("100000000000000.01")
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[amount, 0, amount, 0, 10, 0, amount, 10, amount, 10]))
    summary = await repository.ReportsRepository(session).get_period_summary()
    for key in ("total_sales", "total_profit", "total_purchases", "total_payments"):
        assert summary[key] == amount


async def test_accounting_window_operations_and_printable_documents(monkeypatch):
    today = date.today()
    yesterday = today - timedelta(days=1)
    tag = uuid4().hex[:12]
    engine = create_async_engine(async_database_url)
    try:
        async with AsyncSession(engine) as session:
            repo = repository.ReportsRepository(session)
            window = (yesterday.isoformat(), today.isoformat())
            before = await repo.get_period_summary(*window)
            cost = await repo.get_cost_of_goods(*window)
            metrics = {"sales": [120.25, 120.25], "cash": [120.25, 140.35], "profit": [20.25, 20.25]}
            histories = {}
            for metric in metrics:
                _, histories[metric] = await dashboard_repo._build_kpi_history(metric, session, days=2)
            client = Client(name=f"Buyer{tag}", phone="555")
            product = FinishedProduct(name=f"Product{tag}")
            material = RawMaterial(name=f"Material{tag}")
            session.add_all([client, product, material])
            await session.flush()
            sale = RawSale(
                client_id=client.id,
                raw_material_id=material.id,
                sale_type="cash",
                sale_date=yesterday,
                quantity=1,
                unit="qt",
                unit_price=Decimal("120.25"),
                total=Decimal("120.25"),
                amount_paid=Decimal("120.25"),
                balance_due=0,
                cost_price_snapshot=1,
                profit_amount=Decimal("20.25"),
            )
            batch = ProductionBatch(
                finished_product_id=product.id,
                production_date=today,
                output_quantity=50,
                production_cost=Decimal("80.15"),
                notes="Lot 95",
            )
            session.add_all(
                [
                    sale,
                    batch,
                    ImportedClientHistory(client_id=client.id, entry_date=yesterday),
                    Payment(client_id=client.id, payment_date=today, amount=Decimal("20.10")),
                    Payment(client_id=client.id, payment_date=yesterday - timedelta(days=1), amount=999),
                ]
            )
            await session.flush()
            after = await repo.get_period_summary(*window)
            for key, delta in dict(
                total_sales=120.25, total_profit=20.25, total_payments=20.10, nb_sales=1, nb_payments=1
            ).items():
                assert after[key] - before[key] == Decimal(str(delta))
            assert await repo.get_cost_of_goods(*window) - cost == pytest.approx(100)
            for metric, expected in metrics.items():
                labels, values = await dashboard_repo._build_kpi_history(metric, session, days=2)
                assert labels == list(window)
                assert [new - old for new, old in zip(values, histories[metric])] == pytest.approx(expected)
            rows, count = await dashboard_repo.list_recent_operations(
                search=tag, date_from=window[0], date_to=window[1], kind="sale", page=2, page_size=1, db=session
            )
            assert rows == [] and count == 1
            monkeypatch.setattr(bons, "list_pdf_reader_files", lambda: [f"{tag} sale #1.pdf"])
            docs = await bons.list_bon_space_documents(q=tag, db=session)
            assert [doc["doc_date"] for doc in docs] == sorted((doc["doc_date"] for doc in docs), reverse=True)
            assert bons.find_bon_space_document(docs, f"sale_raw:{sale.id}")["amount"] == 120.25
            production = bons.find_bon_space_document(docs, f"production:{batch.id}")
            assert production["amount"] == 80.15 and "kg - Lot 95" in production["detail"]
            history = bons.find_bon_space_document(docs, f"client_history:{client.id}")
            assert "555 - 1 ligne" in history["detail"]
            assert docs[-1]["view_url"].endswith("%20sale%20%231.pdf")
            assert bons.find_bon_space_document(docs, "sale_raw:missing") is None
            await session.rollback()
    finally:
        await engine.dispose()


async def test_print_search_owned_session_legacy_data(monkeypatch):
    row = SimpleNamespace(
        id=42,
        production_date="2024-02-29T12:00",
        notes=None,
        product_name="Atlas",
        production_cost="unknown",
        output_quantity=3,
    )
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(all=lambda: [row])))
    monkeypatch.setattr(bons, "get_async_sessionmaker", lambda: lambda: nullcontext(session))
    result = await bons.list_bon_space_documents(q="atlas 2024-02", kind=" Production ")
    assert len(result) == 1
    assert result[0]["doc_date"] == "2024-02-29" and result[0]["amount"] == 0


@pytest.mark.parametrize("parse", [dashboard_repo._parse_iso_date, repository._parse_iso_date])
async def test_date_filters(parse):
    leap = date(2024, 2, 29)
    assert parse(leap) == parse(datetime(2024, 2, 29, 22)) == parse(" 2024-02-29 ") == leap
    assert parse("  ") is parse("2023-02-29") is None


async def test_expense_savepoint_failures_and_scalar_adapters():
    session = SimpleNamespace(begin_nested=nullcontext, execute=AsyncMock(side_effect=RuntimeError("unavailable")))
    repo = repository.ReportsRepository(session)
    assert await repo.get_expenses_by_month() == []
    assert await repo.get_expenses_by_category() == []
    assert await repo.get_expenses_total() == 0
    session.execute.side_effect = [
        SimpleNamespace(scalar=lambda: Decimal("12.34")),
        SimpleNamespace(scalar_one=lambda: 5),
        SimpleNamespace(scalar_one=Mock(side_effect=LookupError)),
        object(),
    ]
    assert [await repo.get_expenses_total() for _ in range(4)] == [12.34, 5, 0, 0]
    with pytest.raises(ValueError, match="Invalid period"):
        await dashboard_repo._build_kpis_for_period("year", session)


async def test_dashboard_redirects_and_assistant_defaults(monkeypatch):
    monkeypatch.setattr(dashboard_web, "get_current_user", lambda request: None)
    for endpoint in (dashboard_web.index, dashboard_web.dashboard, dashboard_web.mobile_connect):
        response = await endpoint(Request({"type": "http"}))
        assert response.status_code == 303 and response.headers["location"] == "/login"
    monkeypatch.setattr(dashboard_web, "get_gemini_api_key", lambda: "")
    monkeypatch.setattr(dashboard_web.db_manager, "get_setting", lambda *args: " ")
    assert dashboard_web._assistant_context() == {"has_key": False, "selected_model": "gemini-3.1-flash-lite"}


async def test_dashboard_validation_and_error_responses(monkeypatch):
    monkeypatch.setattr(dashboard_web, "get_current_user", lambda request: {"id": 1})
    request = Request({"type": "http", "query_string": b"date=2025-02-29&days=bad"})
    dates = (dashboard_web.api_kpi_date, dashboard_web.api_kpi_at_date)
    for endpoint in dates:
        response = await endpoint(request, db=None)
        assert response.status_code == 400
        assert json.loads(response.body)["error"]
    history = AsyncMock(return_value=(["2024-02-29"], [123.45]))
    monkeypatch.setattr(dashboard_web, "get_kpi_history_last_30_days", history)
    assert json.loads((await dashboard_web.api_kpi_history(request)).body)["values"] == [123.45]
    history.assert_awaited_once_with("sales", days=30)
    failure = RuntimeError("private detail")
    history.side_effect = failure
    monkeypatch.setattr(dashboard_web, "get_kpis_for_date", AsyncMock(side_effect=failure))
    monkeypatch.setattr(dashboard_web, "get_kpis_for_period", AsyncMock(side_effect=failure))
    for endpoint in (*dates, dashboard_web.api_kpi_period, dashboard_web.api_kpi_history):
        response = await endpoint(request)
        assert response.status_code == 500 and b"private detail" not in response.body
    summary = await dashboard_web.api_sabrina_smart_summary(
        request, db=SimpleNamespace(execute=AsyncMock(side_effect=failure))
    )
    assert json.loads(summary.body) == {"success": False, "alerts": [], "yesterday_sales_fmt": "0 DA"}


async def test_refresh_coalesces_writes_and_recovers_from_failure(monkeypatch):
    clock = SimpleNamespace(time=lambda: 100)
    session = SimpleNamespace(execute=AsyncMock(side_effect=[RuntimeError("busy"), None]))
    monkeypatch.setattr(dashboard_repo, "time", clock)
    monkeypatch.setattr(dashboard_repo, "unit_of_work", lambda *args, **kwargs: nullcontext(session))
    monkeypatch.setattr(dashboard_repo, "_LAST_REFRESH_TIME_IN_MEM", 0)
    monkeypatch.setattr(dashboard_repo, "_REFRESH_PENDING", False)
    tasks = set()
    monkeypatch.setattr(dashboard_repo, "_BACKGROUND_REFRESH_TASKS", tasks)
    await dashboard_repo.refresh_client_balances_view()
    await dashboard_repo.refresh_client_balances_view()
    await dashboard_repo.refresh_client_balances_view()
    assert len(tasks) == 1
    clock.time = lambda: 111
    with monkeypatch.context() as scoped:
        scoped.setattr(asyncio, "sleep", AsyncMock())
        await asyncio.gather(*tasks)
    assert not dashboard_repo._REFRESH_PENDING and not tasks
    assert session.execute.await_count == 2


async def test_refresh_thread_fallback_runs_once_after_throttle(monkeypatch):
    session = SimpleNamespace(execute=AsyncMock())
    clock = SimpleNamespace(time=lambda: 105, sleep=Mock())
    monkeypatch.setattr(dashboard_repo, "time", clock)
    monkeypatch.setattr(dashboard_repo, "unit_of_work", lambda *args, **kwargs: nullcontext(session))
    monkeypatch.setattr(dashboard_repo, "_LAST_REFRESH_TIME_IN_MEM", 100)
    monkeypatch.setattr(dashboard_repo, "_REFRESH_PENDING", False)
    thread = Mock()
    with monkeypatch.context() as scoped:
        scoped.setattr(asyncio, "get_running_loop", Mock(side_effect=RuntimeError))
        scoped.setattr(threading, "Thread", thread)
        await dashboard_repo.refresh_client_balances_view()
    thread.return_value.start.assert_called_once()
    assert thread.call_args.kwargs["daemon"] and dashboard_repo._REFRESH_PENDING
    clock.time = lambda: 111
    await asyncio.to_thread(thread.call_args.kwargs["target"])
    clock.sleep.assert_called_once_with(5.1)
    assert not dashboard_repo._REFRESH_PENDING
    session.execute.assert_awaited_once()
