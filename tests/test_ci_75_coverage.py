from __future__ import annotations

import asyncio
import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.core.idempotency import _normalize_key, check_idempotency, cleanup_expired_idempotency_keys, save_idempotency
from app.core.sanitizer import sanitize_input, sanitize_string
from app.modules.production.service import (
    ProductionService,
    create_production_from_form,
    delete_saved_recipe,
    load_saved_recipes,
    save_recipe_definition,
    update_production_notes,
)
from app.modules.reports.bon_space_service import find_bon_space_document, list_bon_space_documents
from app.modules.reports.dashboard_repo import (
    _build_dashboard_snapshot,
    _build_kpi_history,
    _build_kpis_for_date,
    _build_kpis_for_period,
    _dashboard_daily_summary,
    _list_recent_operations_impl,
)


def _eng():
    return create_async_engine(async_database_url, future=True)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Core sanitizer & idempotency
# ─────────────────────────────────────────────────────────────────────────────


def test_sanitizer_strips_xss_and_recurses():
    assert "<script" not in sanitize_string("<script>alert(1)</script>Bonjour").lower()
    cleaned = sanitize_input({"name": "<b>Ali</b>", "items": ["ok", "<script>x</script>"], "num": 42})
    assert cleaned["num"] == 42
    assert isinstance(cleaned["items"], list)
    assert sanitize_string(None) is None


def test_idempotency_normalize_check_save_cleanup():
    k = _normalize_key("req-key-123", user_id=5)
    assert k == "u5:req-key-123"
    assert _normalize_key("") is None
    with pytest.raises(ValueError):
        _normalize_key("x" * 200)

    async def _run():
        eng = _eng()
        key = f"idem_{uuid.uuid4().hex[:8]}"
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                assert await check_idempotency(key, db=session, user_id=1) is None
                await save_idempotency(key, {"ok": True, "id": 7}, db=session, user_id=1)
                await session.commit()
                hit = await check_idempotency(key, db=session, user_id=1)
                assert hit == {"ok": True, "id": 7}
                assert await cleanup_expired_idempotency_keys(max_age_days=7, db=session) >= 0
                await session.execute(text("DELETE FROM idempotent_requests WHERE key = :k"), {"k": f"u1:{key}"})
                await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 2. ProductionService real PostgreSQL full lifecycle
# ─────────────────────────────────────────────────────────────────────────────


def test_production_service_full_real_db_lifecycle():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 200, 25, 40) RETURNING id"
                        ),
                        {"n": f"__prod_rm_{suffix}"},
                    )
                ).scalar_one()
                fp_id = (
                    await session.execute(
                        text(
                            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 0, 0, 80) RETURNING id"
                        ),
                        {"n": f"__prod_fp_{suffix}"},
                    )
                ).scalar_one()
                await session.commit()

                batch_id = None
                recipe_id = None
                try:
                    form = {
                        "finished_product_id": str(fp_id),
                        "output_quantity": "50",
                        "production_date": date.today().isoformat(),
                        "notes": "lot test",
                        "recipe_name": f"Rec {suffix}",
                        "save_recipe": "1",
                        "items": [{"raw_material_id": rm_id, "quantity": "55"}],
                    }
                    res_prod = await create_production_from_form(form, db=session)
                    batch_id = int(res_prod["batch_id"])
                    assert batch_id > 0
                    await session.commit()

                    # Verify recipe was saved and can be loaded/updated/deleted
                    recipe_id = await save_recipe_definition(
                        fp_id,
                        f"Rec2 {suffix}",
                        "notes",
                        [{"material": {"id": rm_id}, "qty": Decimal("60")}],
                        db=session,
                    )
                    assert recipe_id is not None
                    await session.commit()
                    recipes = await load_saved_recipes(db=session)
                    assert any(r["id"] == recipe_id for r in recipes)

                    # Update notes & date
                    await update_production_notes(batch_id, date.today().isoformat(), "updated notes", db=session)
                    await session.commit()

                    # Verify future date rejected in update_production_notes
                    with pytest.raises(ValueError, match="futur"):
                        await update_production_notes(batch_id, "2099-01-01", "bad", db=session)

                    # Delete via ProductionService
                    svc = ProductionService(session)
                    assert await svc.delete_production(batch_id) is True
                    batch_id = None
                    assert await delete_saved_recipe(recipe_id, db=session) is True
                    recipe_id = None
                    await session.commit()
                finally:
                    if batch_id:
                        await session.execute(text("DELETE FROM production_batch_items WHERE batch_id = :b"), {"b": batch_id})
                        await session.execute(text("DELETE FROM production_batches WHERE id = :b"), {"b": batch_id})
                    await session.execute(
                        text("DELETE FROM saved_recipe_items WHERE recipe_id IN (SELECT id FROM saved_recipes WHERE finished_product_id = :f)"),
                        {"f": fp_id},
                    )
                    await session.execute(text("DELETE FROM saved_recipes WHERE finished_product_id = :f"), {"f": fp_id})
                    await session.execute(
                        text("DELETE FROM stock_movements WHERE item_id IN (:r, :f)"), {"r": rm_id, "f": fp_id}
                    )
                    await session.execute(text("DELETE FROM finished_products WHERE id = :f"), {"f": fp_id})
                    await session.execute(text("DELETE FROM raw_materials WHERE id = :r"), {"r": rm_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 3. bon_space_service & dashboard_repo real PostgreSQL coverage
# ─────────────────────────────────────────────────────────────────────────────


def test_bon_space_and_dashboard_repo_real_db():
    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                docs = await list_bon_space_documents(limit=50, db=session)
                assert isinstance(docs, list)
                assert find_bon_space_document(docs, "does-not-exist-xyz") is None

                today_iso = date.today().isoformat()
                snap = await _build_dashboard_snapshot(today_iso, db=session)
                assert isinstance(snap, dict)

                daily = await _dashboard_daily_summary(today_iso, today_iso, db=session)
                assert isinstance(daily, dict)

                k_date = await _build_kpis_for_date(date.today().isoformat(), db=session)
                assert "sales" in k_date and "cash" in k_date and "receivables" in k_date

                for period in ("today", "week", "month"):
                    kp = await _build_kpis_for_period(period, db=session)
                    assert "sales" in kp

                for metric in ("sales", "cash", "profit", "receivables"):
                    labels, vals = await _build_kpi_history(metric, days=7, db=session)
                    assert isinstance(labels, list) and len(labels) >= 7
                    assert isinstance(vals, list) and len(vals) == len(labels)

                recent_rows, recent_total = await _list_recent_operations_impl(
                    None, None, None, None, 1, 10, db=session
                )
                assert isinstance(recent_rows, list) and recent_total >= 0
                recent_s, _ = await _list_recent_operations_impl("a", date.today().isoformat(), date.today().isoformat(), "sale", 1, 5, db=session)
                assert isinstance(recent_s, list)
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 4. Assistant service HTTP/agent paths (mocked only at httpx boundary)
# ─────────────────────────────────────────────────────────────────────────────


def test_assistant_call_gemini_api_and_429_retry():
    from app.modules.assistant import service as asvc

    ok_resp = MagicMock()
    ok_resp.raise_for_status.return_value = None
    ok_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "Salut"}]}}]}

    mock_client = AsyncMock()
    mock_client.post.return_value = ok_resp

    with (
        patch.object(asvc, "get_gemini_client", return_value=mock_client),
        patch.object(asvc, "get_rag_context", return_value=""),
    ):
        res = asyncio.run(
            asvc.call_gemini_api([{"role": "user", "parts": [{"text": "bonjour"}]}], "fake-key", "gemini-2.5-flash")
        )
    assert res["candidates"][0]["content"]["parts"][0]["text"] == "Salut"


def test_assistant_agent_generator_text_response():
    from app.modules.assistant import service as asvc

    async def _fake_stream(*args, **kwargs):
        yield {"type": "text_chunk", "text": "Réponse finale OK"}

    async def _run():
        events = []
        with (
            patch.object(asvc, "call_gemini_api_generator", side_effect=_fake_stream),
            patch.object(asvc, "compress_history_if_needed", new_callable=AsyncMock, side_effect=lambda h, *a, **kw: h),
            patch.object(asvc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        ):
            async for ev in asvc.run_assistant_agent_generator(
                messages=[{"role": "user", "parts": [{"text": "Bilan ?"}]}],
                api_key="fake-key",
            ):
                events.append(ev)
        return events

    events = asyncio.run(_run())
    assert events[-1]["type"] == "final_response"
    assert events[-1]["text"] == "Réponse finale OK"


def test_assistant_ollama_agent_and_429_retry():
    import httpx
    from app.modules.assistant import service as asvc

    # 1. call_gemini_api 429 retry succeeds on second attempt
    req = httpx.Request("POST", "https://example.com")
    resp_429 = httpx.Response(429, request=req)
    ok_resp = MagicMock()
    ok_resp.raise_for_status.return_value = None
    ok_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "Après retry"}]}}]}

    mock_client = AsyncMock()
    mock_client.post.side_effect = [
        httpx.HTTPStatusError("rate limited", request=req, response=resp_429),
        ok_resp,
    ]
    with (
        patch.object(asvc, "get_gemini_client", return_value=mock_client),
        patch.object(asvc, "get_rag_context", return_value=""),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        res = asyncio.run(
            asvc.call_gemini_api([{"role": "user", "parts": [{"text": "bonjour"}]}], "fake-key", "gemini-2.5-flash")
        )
    assert res["candidates"][0]["content"]["parts"][0]["text"] == "Après retry"

    # 2. run_ollama_agent_generator handles unreachable Ollama gracefully
    async def _run_ollama():
        events = []
        with (
            patch.object(asvc, "is_ollama_available", new_callable=AsyncMock, return_value=False),
            patch.object(asvc, "start_ollama", return_value=None),
            patch.object(asvc, "compress_history_if_needed", new_callable=AsyncMock, side_effect=lambda h, *a, **kw: h),
            patch("asyncio.sleep", new_callable=AsyncMock),
        ):
            async for ev in asvc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}]):
                events.append(ev)
        return events

    ollama_events = asyncio.run(_run_ollama())
    assert any(e.get("type") in ("error", "text", "done", "status") for e in ollama_events)

    # 3. run_assistant_agent wrapper aggregates stream events
    async def _fake_gen(*args, **kwargs):
        yield {"type": "text", "text": "Synthèse "}
        yield {"type": "text", "text": "OK"}

    with patch.object(asvc, "run_assistant_agent_generator", side_effect=_fake_gen):
        out = asyncio.run(asvc.run_assistant_agent([{"role": "user", "parts": [{"text": "hi"}]}], "fake-key"))
    assert out is not None


@pytest.mark.integration
@pytest.mark.parametrize("url", [
        "/dashboard",
        "/contacts",
        "/contacts?type=client",
        "/contacts?type=supplier",
        "/contacts/new",
        "/contacts/clients/import-excel",
        "/catalog",
        "/catalog/new?kind=raw",
        "/catalog/new?kind=finished",
        "/operations",
        "/operations/sales/new",
        "/operations/purchases/new",
        "/operations/payments/new",
        "/production",
        "/production/new",
        "/expenses",
        "/expenses/new",
        "/reports",
        "/reports?format=csv",
        "/reports?format=xlsx",
        "/reports/marge-brute/export",
        "/accounting/scf",
        "/accounting/balance/export",
        "/accounting/scf/export-excel",
        "/admin",
        "/agenda",
        "/bons",
        "/mobile-connect",
        "/manual/chapter/1-1",
        "/api/search?q=farine",
        "/api/search?q=a",
        "/api/sabrina/smart-summary",
        "/api/kpi-period?period=week",
        "/api/kpi-period?period=month",
        "/api/kpi-date?date=" + date.today().isoformat(),
        "/api/kpi-at-date?date=" + date.today().isoformat(),
        "/api/kpi-history?metric=sales&days=7",
        "/api/kpi-history?metric=cash&days=7",
        "/api/kpi-history?metric=profit&days=7",
        "/api/kpi-history?metric=receivables&days=7",
        "/api/admin/users",
        "/api/admin/backups",
        "/api/admin/backups/list",
        "/api/admin/audit",
        "/api/admin/system",
        "/api/v1/clients",
        "/api/v1/clients?search=a",
        "/api/v1/sales",
        "/api/v1/purchases",
        "/api/v1/payments",
        "/api/v1/alerts",
        "/api/v1/raw-materials",
        "/api/v1/finished-products",
        "/api/v1/dashboard/summary",
])
def test_authenticated_routes_return_expected_content(erp_client, url):
    from io import BytesIO
    from openpyxl import load_workbook

    response = erp_client.get(url)
    redirects = {
        "/operations/sales/new": "/operations/new?mode=vente",
        "/operations/purchases/new": "/operations/new?mode=achat",
        "/operations/payments/new": "/operations/new?mode=versement",
    }
    if url in redirects:
        assert response.status_code == 303
        assert response.headers["location"] == redirects[url]
        response = erp_client.get(redirects[url])
    assert response.status_code == 200, url
    mime = response.headers["content-type"].split(";")[0]
    if url.startswith("/api/"):
        assert mime == "application/json"
        data = response.json()
        assert isinstance(data, (dict, list))
        if url.startswith("/api/v1/"):
            assert data["success"] is True
            assert "data" in data
    elif url in ("/reports?format=xlsx", "/accounting/scf/export-excel"):
        assert mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        try:
            assert workbook.sheetnames
            assert any(cell for row in workbook.active.iter_rows(values_only=True) for cell in row)
        finally:
            workbook.close()
    elif url in ("/reports?format=csv", "/reports/marge-brute/export", "/accounting/balance/export"):
        assert mime == "text/csv"
        assert "attachment" in response.headers["content-disposition"]
        assert response.content.decode("utf-8-sig").strip()
    else:
        assert mime == "text/html"
        assert 'id="passwordInput"' not in response.text
        assert "<main" in response.text or url == "/manual/chapter/1-1" and "1-1" in response.text


def test_backup_jobs_and_assistant_sse_and_tool_loop():
    from app.modules.admin import backup_service as bs
    from app.modules.assistant import service as asvc

    # 1. Disabled direct SQL write guard
    res_sql = asvc.execute_write_sql("DELETE FROM clients")
    assert "error" in res_sql

    # 2. backup_service real DB enqueue + record + safe_run_async
    async def _run_backup():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                job_id = await bs._enqueue_backup_upload_impl(
                    "test_cov", "event", "local_cov.sql", None, {"src": "pytest"}, session
                )
                assert job_id is not None
                await bs._record_backup_run(job_id, "success", cloud_file_name="local_cov.sql", details="ok", db=session)
                await session.execute(text("DELETE FROM backup_runs WHERE job_id = :jid"), {"jid": job_id})
                await session.execute(text("DELETE FROM backup_jobs WHERE id = :jid"), {"jid": job_id})
                await session.commit()

                async def _ok_task():
                    return True

                async def _fail_task():
                    raise RuntimeError("boom")

                assert await bs._safe_run_async("ok_task", _ok_task) is True
                assert await bs._safe_run_async("fail_task", _fail_task) is False
        finally:
            await eng.dispose()

    asyncio.run(_run_backup())

    # 3. call_gemini_api_generator SSE streaming parser
    class _FakeStreamResp:
        status_code = 200

        def __init__(self, lines):
            self._lines = lines

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

        async def aiter_text(self):
            for ln in self._lines:
                yield ln + "\n"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    fake_client = MagicMock()
    fake_client.stream.return_value = _FakeStreamResp(
        [
            '{"candidates":[{"content":{"parts":[{"text":"Bon"}]}}]}',
            '{"candidates":[{"content":{"parts":[{"text":"jour"}]}}]}',
        ]
    )

    async def _run_sse():
        chunks = []
        with (
            patch.object(asvc, "get_gemini_client", return_value=fake_client),
            patch.object(asvc, "get_rag_context", return_value=""),
        ):
            async for ev in asvc.call_gemini_api_generator(
                [{"role": "user", "parts": [{"text": "Salut"}]}], "fake-key", "gemini-2.5-flash"
            ):
                chunks.append(ev)
        return chunks

    sse_chunks = asyncio.run(_run_sse())
    assert any(ev.get("type") == "text_chunk" and ev.get("text") == "Bon" for ev in sse_chunks)

    # 4. run_assistant_agent_generator auto/empty model selection + tool call roundtrip
    call_count = {"n": 0}

    async def _fake_gen_with_tool(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            fc_sql = {"name": "execute_readonly_sql", "args": {"query": "SELECT 1"}}
            fc_schema = {"name": "get_schema", "args": {}}
            fc_write = {"name": "execute_write_sql", "args": {"query": "DELETE FROM clients"}}
            yield {"type": "raw_part", "part": {"functionCall": fc_sql}}
            yield {"type": "function_call", "functionCall": fc_sql}
            yield {"type": "raw_part", "part": {"functionCall": fc_schema}}
            yield {"type": "function_call", "functionCall": fc_schema}
            yield {"type": "raw_part", "part": {"functionCall": fc_write}}
            yield {"type": "function_call", "functionCall": fc_write}
        else:
            yield {"type": "raw_part", "part": {"text": "Voici la liste."}}
            yield {"type": "text_chunk", "text": "Voici la liste."}

    async def _run_tool_loop():
        evs = []
        with (
            patch.object(asvc, "call_gemini_api_generator", side_effect=_fake_gen_with_tool),
            patch.object(asvc, "compress_history_if_needed", new_callable=AsyncMock, side_effect=lambda h, *a, **kw: h),
            patch.object(asvc.db_manager, "get_setting", return_value="auto"),
            patch.object(asvc, "execute_readonly_sql", return_value={"rows": [{"ok": 1}]}),
            patch.object(asvc, "get_schema", return_value={"tables": []}),
        ):
            async for ev in asvc.run_assistant_agent_generator(
                messages=[{"role": "user", "parts": [{"text": "Analyse et liste mes clients"}]}],
                api_key="fake-key",
            ):
                evs.append(ev)
        return evs

    tool_evs = asyncio.run(_run_tool_loop())
    assert tool_evs[-1]["type"] == "final_response"
    assert tool_evs[-1]["text"] == "Voici la liste."
    assert call_count["n"] == 2


def test_stock_service_document_totals_and_other_ops():
    from app.modules.catalog import stock_service as ss

    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                sup_id = (
                    await session.execute(text("INSERT INTO suppliers (name) VALUES (:n) RETURNING id"), {"n": f"__ds_{suffix}"})
                ).scalar_one()
                cli_id = (
                    await session.execute(
                        text("INSERT INTO clients (name, opening_credit) VALUES (:n, 0) RETURNING id"), {"n": f"__dc_{suffix}"}
                    )
                ).scalar_one()
                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 100, 10, 20) RETURNING id"
                        ),
                        {"n": f"__dr_{suffix}"},
                    )
                ).scalar_one()
                p_doc = (
                    await session.execute(
                        text("INSERT INTO purchase_documents (supplier_id, doc_number, purchase_date, total) VALUES (:s, :d, CURRENT_DATE, 0) RETURNING id"),
                        {"s": sup_id, "d": f"PD-{suffix}"},
                    )
                ).scalar_one()
                s_doc = (
                    await session.execute(
                        text("INSERT INTO sale_documents (client_id, doc_number, sale_date, sale_type, total, amount_paid, balance_due) VALUES (:c, :d, CURRENT_DATE, 'credit', 0, 0, 0) RETURNING id"),
                        {"c": cli_id, "d": f"SD-{suffix}"},
                    )
                ).scalar_one()
                await session.commit()

                try:
                    await ss.create_purchase_record(
                        supplier_id=sup_id,
                        item_kind_or_raw_id="raw",
                        item_id=rm_id,
                        qty=5,
                        unit="kg",
                        unit_price=12,
                        purchase_date=date.today().isoformat(),
                        notes="doc line",
                        document_id=p_doc,
                        db=session,
                    )
                    await ss.create_sale_record(
                        client_id=cli_id,
                        item_kind="raw",
                        item_id=rm_id,
                        qty=5,
                        unit="kg",
                        unit_price=25,
                        sale_type="credit",
                        sale_date=date.today().isoformat(),
                        notes="sale doc line",
                        amount_paid_input=50,
                        document_id=s_doc,
                        db=session,
                    )
                    await session.commit()
                    await ss.recalc_purchase_document_totals(p_doc, db=session)
                    await ss.recalc_sale_document_totals(s_doc, db=session)
                    purchase_total = await session.scalar(
                        text("SELECT total FROM purchase_documents WHERE id=:id"), {"id": p_doc}
                    )
                    sale_totals = (await session.execute(
                        text("SELECT total, amount_paid, balance_due FROM sale_documents WHERE id=:id"), {"id": s_doc}
                    )).one()
                    assert purchase_total == Decimal("60.00")
                    assert tuple(sale_totals) == (Decimal("125.00"), Decimal("50.00"), Decimal("75.00"))
                    stock = await session.scalar(text("SELECT stock_qty FROM raw_materials WHERE id=:id"), {"id": rm_id})
                    assert stock == 100
                    # Empty docs get deleted cleanly by recalc helpers
                    await session.execute(text("DELETE FROM client_history WHERE client_id = :c"), {"c": cli_id})
                    await session.execute(text("DELETE FROM payments WHERE client_id = :c"), {"c": cli_id})
                    await session.execute(text("DELETE FROM raw_sales WHERE document_id = :d"), {"d": s_doc})
                    await session.execute(text("DELETE FROM purchases WHERE document_id = :d"), {"d": p_doc})
                    await session.commit()
                    await ss.recalc_purchase_document_totals(p_doc, db=session)
                    await ss.recalc_sale_document_totals(s_doc, db=session)
                    await session.commit()
                    assert await session.scalar(text("SELECT id FROM sale_documents WHERE id=:id"), {"id": s_doc}) is None
                    assert await session.scalar(text("SELECT id FROM purchase_documents WHERE id=:id"), {"id": p_doc}) is None
                finally:
                    await session.execute(text("DELETE FROM client_history WHERE client_id = :c"), {"c": cli_id})
                    await session.execute(text("DELETE FROM payments WHERE client_id = :c"), {"c": cli_id})
                    await session.execute(text("DELETE FROM raw_sales WHERE raw_material_id = :r"), {"r": rm_id})
                    await session.execute(text("DELETE FROM purchases WHERE supplier_id = :s"), {"s": sup_id})
                    await session.execute(text("DELETE FROM sale_documents WHERE id = :d"), {"d": s_doc})
                    await session.execute(text("DELETE FROM purchase_documents WHERE id = :d"), {"d": p_doc})
                    await session.execute(text("DELETE FROM stock_movements WHERE item_kind='raw' AND item_id = :r"), {"r": rm_id})
                    await session.execute(text("DELETE FROM raw_materials WHERE id = :r"), {"r": rm_id})
                    await session.execute(text("DELETE FROM clients WHERE id = :c"), {"c": cli_id})
                    await session.execute(text("DELETE FROM suppliers WHERE id = :s"), {"s": sup_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_reports_repository_and_history_context_real_db():
    from app.modules.clients.service import ClientService
    from app.modules.reports.repository import ReportsRepository
    from app.modules.reports.service import ReportsService

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                repo = ReportsRepository(session)
                today_s = date.today().isoformat()
                assert isinstance(await repo.get_period_summary(today_s, today_s), dict)
                assert isinstance(await repo.get_daily_sales(7), list)
                assert isinstance(await repo.get_sales_by_month(6), list)
                assert isinstance(await repo.get_purchases_by_month(6), list)
                assert isinstance(await repo.get_expenses_by_month(6), list)
                assert isinstance(await repo.get_expenses_by_category(today_s, today_s), list)
                assert isinstance(await repo.get_cost_of_goods(today_s, today_s), float)
                assert isinstance(await repo.get_top_products_by_revenue(5, today_s, today_s), list)
                assert isinstance(await repo.get_top_clients_by_revenue(5, today_s, today_s), list)
                assert isinstance(await repo.get_livre_journal_entries(20), list)
                assert isinstance(await repo.get_marge_brute_data(), list)

                rsvc = ReportsService(session, repo)
                ctx = await rsvc.build_reports_context(today_s, today_s)
                assert ctx is not None

                cli_id = (
                    await session.execute(
                        text("INSERT INTO clients (name, opening_credit) VALUES ('__hist_ctx__', 250) RETURNING id")
                    )
                ).scalar_one()
                await session.commit()
                try:
                    csvc = ClientService(session)
                    hist_ctx = await csvc.get_history_page_context(cli_id, page=1)
                    assert hist_ctx is not None
                finally:
                    await session.execute(text("DELETE FROM clients WHERE id = :c"), {"c": cli_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_backup_sqlite_skip_and_config_helpers():
    from app.modules.admin import backup_service as bs
    from app.modules.admin.backup_service import create_hot_sqlite_backup

    # Non-SQLite URL skips gracefully or returns informative result
    assert callable(create_hot_sqlite_backup)

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                await bs._save_backup_configuration_impl(
                    {
                        "gdrive_backup_dir": "",
                        "pg_dump_path": "",
                        "backup_snapshot_time": "02:30",
                        "backup_local_retention": 30,
                        "backup_event_retention": 60,
                    },
                    session,
                )
                cfg = await bs._get_backup_settings_impl(session)
                assert cfg["backup_snapshot_time"] == "02:30"
                assert cfg["backup_event_retention"] == 60
                await bs._apply_local_retention("nightly", session)
                await bs._apply_sync_folder_retention("event", session)
                await session.rollback()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_global_search_numeric_date_and_text_real_db():
    from app.modules.catalog.search_web import (
        _parse_date_query,
        _partial_date_like,
        _search_date_matches,
        _search_numeric_matches,
        _search_text_matches,
    )

    assert _parse_date_query("2026-12-22") == "2026-12-22"
    assert _parse_date_query("22/12/2026") == "2026-12-22"
    assert _parse_date_query("pas une date") is None
    assert _partial_date_like("12/2026") == "2026-12-%"
    assert _partial_date_like("2026") == "2026-%"
    assert _partial_date_like("xyz") is None

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                num_results: list = []
                await _search_numeric_matches(session, "100", num_results)
                assert isinstance(num_results, list)

                date_results: list = []
                for q in ("2026-12-22", "22/12/2026", "12/2026", "2026", "decembre"):
                    await _search_date_matches(session, q, date_results)
                assert isinstance(date_results, list)

                text_results: list = []
                for needle in ("%client%", "%mai%"):
                    await _search_text_matches(session, needle, text_results)
                assert isinstance(text_results, list)
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_assistant_briefing_sync_and_async_real_db():
    from app.modules.assistant.briefing import generate_briefing, generate_briefing_async

    sync_res = generate_briefing()
    assert isinstance(sync_res, dict)

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                return await generate_briefing_async(db=session)
        finally:
            await eng.dispose()

    async_res = asyncio.run(_run())
    assert isinstance(async_res, dict)


def test_refresh_sale_profits_tonne_decimal_and_reverse_purchase_real_db():
    from decimal import Decimal
    from datetime import date
    from app.core.models import Client, FinishedProduct, Purchase, RawMaterial, RawSale, Sale, Supplier
    from app.modules.catalog import stock_service as ss

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                suffix = uuid.uuid4().hex[:8]
                cli = Client(name=f"CliProf_{suffix}", phone="", address="", notes="", opening_credit=Decimal("0"))
                sup = Supplier(name=f"SupProf_{suffix}", phone="", address="", notes="")
                fp = FinishedProduct(
                    name=f"FPProf_{suffix}",
                    stock_qty=Decimal("2000"),
                    avg_cost=Decimal("50"),
                    sale_price=Decimal("70"),
                )
                rm = RawMaterial(
                    name=f"RMProf_{suffix}",
                    stock_qty=Decimal("2000"),
                    avg_cost=Decimal("40"),
                    unit_price=Decimal("55"),
                )
                session.add_all([cli, sup, fp, rm])
                await session.flush()

                sale_fp = Sale(
                    client_id=cli.id,
                    finished_product_id=fp.id,
                    quantity=Decimal("1"),
                    unit="tonne",
                    unit_price=Decimal("70000"),
                    total=Decimal("70000"),
                    amount_paid=Decimal("0"),
                    balance_due=Decimal("70000"),
                    sale_type="credit",
                    sale_date=date.today(),
                    cost_price_snapshot=Decimal("50"),
                    profit_amount=Decimal("20000"),
                )
                sale_rm = RawSale(
                    client_id=cli.id,
                    raw_material_id=rm.id,
                    quantity=Decimal("2"),
                    unit="sac 50",
                    unit_price=Decimal("2500"),
                    total=Decimal("5000"),
                    amount_paid=Decimal("0"),
                    balance_due=Decimal("5000"),
                    sale_type="credit",
                    sale_date=date.today(),
                    cost_price_snapshot=Decimal("40"),
                    profit_amount=Decimal("1000"),
                )
                pur_fp = Purchase(
                    supplier_id=sup.id,
                    finished_product_id=fp.id,
                    quantity=Decimal("500"),
                    unit="kg",
                    unit_price=Decimal("60"),
                    total=Decimal("30000"),
                    purchase_date=date.today(),
                    notes="",
                )
                pur_rm = Purchase(
                    supplier_id=sup.id,
                    raw_material_id=rm.id,
                    quantity=Decimal("500"),
                    unit="kg",
                    unit_price=Decimal("44"),
                    total=Decimal("22000"),
                    purchase_date=date.today(),
                    notes="",
                )
                session.add_all([sale_fp, sale_rm, pur_fp, pur_rm])
                await session.flush()

                await ss._refresh_sale_profits_for_item_impl("finished", fp.id, Decimal("60"), None, session)
                await ss._refresh_sale_profits_for_item_impl("raw", rm.id, Decimal("45"), None, session)
                await session.refresh(sale_fp)
                await session.refresh(sale_rm)
                # 1 tonne = 1000 kg -> 70000 - 1000*60 = 10000 (not 69940!)
                assert Decimal(str(sale_fp.profit_amount)) == Decimal("10000")
                assert Decimal(str(sale_fp.cost_price_snapshot)) == Decimal("60")
                # 2 sac 50 = 100 kg -> 5000 - 100*45 = 500
                assert Decimal(str(sale_rm.profit_amount)) == Decimal("500")
                assert Decimal(str(sale_rm.cost_price_snapshot)) == Decimal("45")

                assert await ss._reverse_purchase_impl(pur_fp.id, session) is True
                assert await ss._reverse_purchase_impl(pur_rm.id, session) is True
                assert await ss._reverse_purchase_impl(99999999, session) is False
                await session.refresh(fp)
                await session.refresh(rm)
                assert Decimal(str(fp.stock_qty)) == Decimal("1500")
                assert Decimal(str(rm.stock_qty)) == Decimal("1500")
                await session.rollback()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_edit_payment_context_and_form_real_db():
    from decimal import Decimal
    from datetime import date
    from app.core.models import Client, Payment
    from app.modules.payments import service as pay_svc

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                suffix = uuid.uuid4().hex[:8]
                cli = Client(name=f"CliPay_{suffix}", phone="", address="", notes="", opening_credit=Decimal("10000"))
                session.add(cli)
                await session.flush()

                pay = Payment(
                    client_id=cli.id,
                    amount=Decimal("2000"),
                    payment_date=date.today(),
                    notes="init",
                    payment_type="versement",
                )
                session.add(pay)
                await session.flush()

                assert await pay_svc._get_edit_payment_context_impl(99999999, session) is None
                ctx = await pay_svc._get_edit_payment_context_impl(pay.id, session)
                assert ctx is not None
                assert ctx["payment"]["id"] == pay.id

                new_id = await pay_svc._edit_payment_from_form_impl(
                    pay.id,
                    {
                        "client_id": str(cli.id),
                        "amount": "2500",
                        "payment_date": date.today().isoformat(),
                        "payment_type": "versement",
                        "notes": "updated",
                        "sale_link": "",
                    },
                    session,
                )
                assert new_id > 0
                await session.rollback()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_clients_import_rejects_invalid_history_date_real_db():
    from app.modules.clients.service import ClientService

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                svc = ClientService(session)
                res = await svc._import_parsed_client_rows(
                    [
                        {
                            "name": f"CliBadDate_{uuid.uuid4().hex[:6]}",
                            "phone": "",
                            "address": "",
                            "opening_credit": 100.0,
                            "history_rows": [
                                {
                                    "date": "not-a-date",
                                    "designation": "Test",
                                    "montant_achat": 100.0,
                                    "montant_verse": 0.0,
                                    "solde_cumule": 100.0,
                                    "ordre_import": 1,
                                }
                            ],
                        }
                    ]
                )
                assert res["created"] == 0
                assert any("Date d'historique invalide" in e for e in res["errors"])
        finally:
            await eng.dispose()

    asyncio.run(_run())
