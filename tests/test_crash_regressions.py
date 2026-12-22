from __future__ import annotations

import asyncio
import os

from fastapi.testclient import TestClient
from sqlalchemy import text

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.core.database import db_manager
from app.main import app


def test_import_excel_route_not_shadowed_by_client_id():
    """GET /contacts/clients/import-excel must not match /{client_id:int} (which returned 422)."""
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/contacts/clients/import-excel", follow_redirects=False)
    assert resp.status_code != 422, f"Route shadowed by client_id: {resp.text}"
    assert resp.status_code in (200, 303, 401, 403)


def test_preview_client_invalid_index_returns_400_not_500():
    """GET /contacts/clients/import/preview-client must handle non-integer index gracefully."""
    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.get("/contacts/clients/import/preview-client?token=abc&index=notanint", follow_redirects=False)
    assert resp.status_code != 500


def test_recalc_client_history_balances_accepts_bigint_triggers():
    """Regression: 0004 defined recalc_client_history_balances(INT), crashing on BIGINT client_id triggers."""
    db_url = os.environ["DATABASE_URL"]
    eng = db_manager.get_database_engine(db_url)
    with eng.begin() as conn:
        funcs = conn.execute(
            text(
                "SELECT pg_get_function_identity_arguments(p.oid) "
                "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE p.proname = 'recalc_client_history_balances'"
            )
        ).scalars().all()
        assert "p_client_id bigint" in funcs

        client_id = conn.execute(
            text("INSERT INTO clients (name, opening_credit) VALUES ('__test_bigint_trigger__', 0) RETURNING id")
        ).scalar_one()
        try:
            payment_id = conn.execute(
                text(
                    "INSERT INTO payments (client_id, payment_type, amount, payment_date) "
                    "VALUES (:cid, 'versement', 250.00, CURRENT_DATE) RETURNING id"
                ),
                {"cid": client_id},
            ).scalar_one()
            conn.execute(
                text("UPDATE payments SET amount = 300.00 WHERE id = :pid"),
                {"pid": payment_id},
            )
            conn.execute(
                text("DELETE FROM payments WHERE id = :pid"),
                {"pid": payment_id},
            )
        finally:
            conn.execute(text("DELETE FROM client_history WHERE client_id = :cid"), {"cid": client_id})
            conn.execute(text("DELETE FROM clients WHERE id = :cid"), {"cid": client_id})


def test_required_tables_exist_after_migrations():
    """Regression: supplier_payments and sabrina_threads must exist from Alembic migrations."""
    db_url = os.environ["DATABASE_URL"]
    eng = db_manager.get_database_engine(db_url)
    with eng.connect() as conn:
        tables = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name IN ('supplier_payments', 'sabrina_threads')"
                )
            ).fetchall()
        }
    assert tables == {"supplier_payments", "sabrina_threads"}


def test_system_status_does_not_poison_shared_async_session():
    """Regression: GET /api/admin/system failed with InFailedSQLTransactionError after caught DB errors."""

    async def _run():
        from app.modules.admin.system_service import _get_system_status_impl

        engine = create_async_engine(async_database_url, future=True)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as session:
                status_info = await _get_system_status_impl(session)
                assert status_info["database"]["ok"] is True
                # Subsequent queries on the same session must still succeed (transaction not aborted)
                err_rows = (await session.execute(text("SELECT COUNT(*) FROM error_logs"))).scalar_one()
                assert err_rows >= 0
                await session.rollback()
        finally:
            await engine.dispose()

    asyncio.run(_run())
