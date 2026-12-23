"""Regression tests for sales/repository.py, users/service.py, and admin/api.py fixes."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from starlette.requests import Request
from werkzeug.security import generate_password_hash

from app.core.async_db import async_database_url
from app.core.models import Client, FinishedProduct, Payment, Sale


def _eng():
    return create_async_engine(async_database_url, future=True)


def _json_request(method: str, path: str, payload: dict) -> Request:
    body = json.dumps(payload).encode("utf-8")

    async def _receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
        },
        receive=_receive,
    )


def test_line_has_linked_payments_ignores_initial_payment_real_db():
    from app.modules.sales.repository import SaleRepository

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                suffix = uuid.uuid4().hex[:8]
                cli = Client(name=f"CliLnk_{suffix}", phone="", address="", notes="", opening_credit=Decimal("0"))
                fp = FinishedProduct(
                    name=f"FPLnk_{suffix}",
                    default_unit="kg",
                    stock_qty=Decimal("500"),
                    avg_cost=Decimal("50"),
                    sale_price=Decimal("70"),
                )
                session.add_all([cli, fp])
                await session.flush()

                sale = Sale(
                    client_id=cli.id,
                    finished_product_id=fp.id,
                    quantity=Decimal("10"),
                    unit="kg",
                    unit_price=Decimal("70"),
                    total=Decimal("700"),
                    amount_paid=Decimal("200"),
                    balance_due=Decimal("500"),
                    sale_type="credit",
                    sale_date=date.today(),
                    cost_price_snapshot=Decimal("50"),
                    profit_amount=Decimal("200"),
                )
                session.add(sale)
                await session.flush()

                init_pay = Payment(
                    client_id=cli.id,
                    sale_id=sale.id,
                    amount=Decimal("200"),
                    payment_date=date.today(),
                    payment_type="versement",
                    notes="initial",
                    is_initial_payment=True,
                )
                session.add(init_pay)
                await session.flush()

                repo = SaleRepository(session)
                # Initial upfront payment must NOT block editing/deleting the sale
                assert await repo.line_has_linked_payments("finished", sale.id, cli.id) is False

                follow_pay = Payment(
                    client_id=cli.id,
                    sale_id=sale.id,
                    amount=Decimal("100"),
                    payment_date=date.today(),
                    payment_type="versement",
                    notes="follow-up",
                    is_initial_payment=False,
                )
                session.add(follow_pay)
                await session.flush()

                # Real subsequent payment MUST block editing/deleting the sale
                assert await repo.line_has_linked_payments("finished", sale.id, cli.id) is True
                await session.rollback()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_users_service_utc_lockout_and_bool_password_update():
    from app.modules.users import service as usvc

    async def _run():
        future_utc = datetime.now(timezone.utc) + timedelta(minutes=10)
        locked_user = {
            "id": 42,
            "username": "locked_u",
            "password_hash": generate_password_hash("StrongPass!123"),
            "role": "operator",
            "is_active": True,
            "locked_until": future_utc,
            "must_change_password": False,
            "last_password_change_at": None,
        }
        with (
            patch.dict("os.environ", {"FAB_ENABLE_LOGIN_LOCKOUT": "1"}),
            patch.object(usvc, "get_user_by_username", new_callable=AsyncMock, return_value=locked_user),
            patch.object(usvc, "is_locked_out", return_value=False),
            patch.object(usvc, "consume_rate_limit", return_value=True),
            patch.object(usvc, "audit_event"),
        ):
            res = await usvc.attempt_login("locked_u", "StrongPass!123")
            assert res["ok"] is False
            assert res["status"] == 423

        with (
            patch.dict("os.environ", {"FAB_ENABLE_LOGIN_LOCKOUT": "0"}),
            patch.object(usvc, "get_user_by_username", new_callable=AsyncMock, return_value=locked_user),
            patch("app.modules.users.repository.reset_account_login_failures", new_callable=AsyncMock),
            patch.object(usvc, "touch_login", new_callable=AsyncMock),
            patch.object(usvc, "log_activity"),
            patch.object(usvc, "audit_event"),
        ):
            res_unlocked = await usvc.attempt_login("locked_u", "StrongPass!123")
            assert res_unlocked["ok"] is True

        # change_user_password must pass bool False (not int 0) to update_password
        captured = {}

        async def _fake_update(user_id, pw_hash, must_change):
            captured["must_change"] = must_change
            return 1

        active_user = {
            "id": 43,
            "username": "op_u",
            "password_hash": generate_password_hash("OldStrong!123"),
            "role": "operator",
            "is_active": True,
            "must_change_password": True,
            "last_password_change_at": None,
        }
        with (
            patch.object(usvc, "get_user_by_id", new_callable=AsyncMock, return_value=active_user),
            patch.object(usvc, "update_password", side_effect=_fake_update),
            patch.object(usvc, "execute_sql_async", new_callable=AsyncMock, return_value=0),
            patch.object(usvc, "validate_password_strength", return_value=(True, "")),
            patch.object(usvc, "log_activity"),
            patch.object(usvc, "audit_event"),
        ):
            res_bad = await usvc.change_user_password(43, "wrong", "NewStrong!123", "NewStrong!123")
            assert res_bad["ok"] is False
            res_mismatch = await usvc.change_user_password(43, "OldStrong!123", "NewStrong!123", "Other!123")
            assert res_mismatch["ok"] is False
            res_ok = await usvc.change_user_password(43, "OldStrong!123", "NewStrong!123", "NewStrong!123")
            assert res_ok["ok"] is True
            assert captured["must_change"] is False

    asyncio.run(_run())


def test_admin_api_null_safe_fields_and_async_offload():
    from app.modules.admin import api as admin_api

    admin_user = {"id": 1, "username": "admin", "role": "admin"}

    async def _run():
        with patch.object(admin_api, "enforce_permission", return_value=admin_user):
            # Null values must NOT crash with AttributeError: 'NoneType' has no attribute 'strip'
            r_user = await admin_api.api_create_user(
                _json_request("POST", "/api/admin/users", {"username": None, "password": None, "role": None}),
                db=None,
            )
            assert json.loads(r_user.body)["success"] is False

            r_restore = await admin_api.api_restore_backup(
                _json_request("PUT", "/api/admin/backups/restore", {"backup_name": None})
            )
            assert r_restore["ok"] is False

            with patch.object(admin_api.db_manager, "set_setting") as mock_set:
                r_ai = await admin_api.api_save_sabrina_settings(
                    _json_request(
                        "PATCH",
                        "/api/admin/sabrina/settings",
                        {"gemini_api_key": None, "gemini_model": None, "chat_mode": "local"},
                    )
                )
                assert r_ai["ok"] is True
                mock_set.assert_called_once_with("gemini_model", "local")

            with patch.object(admin_api, "list_restore_backups", return_value=[]):
                r_list = await admin_api.api_list_backups(_json_request("GET", "/api/admin/backups/list", {}))
                assert r_list == {"ok": True, "backups": []}

            with patch.object(admin_api, "run_database_maintenance", return_value={"ok": True}):
                r_maint = await admin_api.api_run_maintenance(_json_request("POST", "/api/admin/maintenance", {}))
                assert r_maint == {"ok": True}

    asyncio.run(_run())
