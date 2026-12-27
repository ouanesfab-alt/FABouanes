import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import text

from app import main
from app.core import async_db, audit, request_state
from app.core.database import db_manager, db_transaction
from app.infra import perf_cache
from app.modules.admin import activity_service as activity


def test_metrics_access_distinguishes_service_account_and_admin(monkeypatch):
    def check(host, token=""):
        request = Request({"type": "http", "client": (host, 8000),
                           "headers": [(b"authorization", ("Bearer " + token).encode())]})
        main._verify_metrics_access(request)

    monkeypatch.setenv("METRICS_SCRAPE_TOKEN", "test-monitor")
    check("::1")
    check("192.0.2.1", "test-monitor")
    monkeypatch.setattr(request_state, "get_state_value", lambda key: {"role": "admin"})
    check("192.0.2.1")
    for lookup in (lambda key: None, Mock(side_effect=RuntimeError("no request state"))):
        monkeypatch.setattr(request_state, "get_state_value", lookup)
        with pytest.raises(HTTPException) as denied:
            check("192.0.2.1", "unknown")
        assert denied.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("failure, status", [(asyncio.TimeoutError(), "timeout"), (OSError("offline"), "error")])
async def test_readiness_under_component_failures(monkeypatch, failure, status):
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: 7200))
    monkeypatch.setattr(main, "BACKGROUND_STATE", {
        "started": status == "timeout", "last_run_ts": 6750, "last_backup_ts": 1800,
    })
    monkeypatch.setattr(async_db, "async_healthcheck", AsyncMock(side_effect=failure))
    unavailable = Mock(side_effect=OSError("offline"))
    disk = unavailable if status == "error" else lambda path: SimpleNamespace(free=99 * 1024**2)
    monkeypatch.setattr(main, "shutil", SimpleNamespace(disk_usage=disk))
    monkeypatch.setattr(perf_cache, "cache_entry_count", unavailable)
    monkeypatch.setattr(db_manager, "pending_performance_event_count", unavailable)
    monkeypatch.setattr(audit, "get_audit_stats", unavailable)
    result = await main.health_check()
    data = json.loads(result.body)
    assert result.status_code == 503 and data["status"] == "degraded"
    assert data["db"] == status
    assert data["disk"] == ("low" if status == "timeout" else "unknown")
    assert data["scheduler"] == ("stalled" if status == "timeout" else "stopped")
    assert data["last_run_age_s"] == "450"
    assert data["last_backup_age_h"] == "1.5"
    for field in ("cache_entries", "perf_queue_size", "audit_dropped", "audit_queue_size"):
        assert data[field] == "unknown"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_admin_activity_filter_combination_and_date_boundaries(monkeypatch):
    monkeypatch.setattr(perf_cache, "_BACKEND", perf_cache.InMemoryCache())
    async with async_db.get_async_sessionmaker()() as session:
        await session.execute(text("""
            CREATE TEMP TABLE activity_logs (
                id serial, username text, action text, entity_type text, details text, created_at timestamp
            ) ON COMMIT DROP
        """))
        await session.execute(text("""
            INSERT INTO activity_logs(username, action, entity_type, details, created_at) VALUES
            ('Alice', 'update', 'sale', 'Invoice 27', '2026-03-01 23:59:59'),
            ('Alice', 'update', 'sale', 'Invoice 27', '2026-03-02 00:00:00'),
            ('Bob', 'create', 'payment', 'Invoice 28', '2026-03-01 12:00:00')
        """))
        filters = {"activity_user": "ali", "activity_action": "UPDATE", "activity_type": "SALE",
                   "activity_q": "invoice 27", "activity_date": "2026-03-01"}
        rows = await activity.list_admin_activity(filters, db=session)
        assert [row["id"] for row in rows] == [1]
        assert "Invoice 27" in rows[0]["sentence"]
        assert await activity.list_activity_actions(db=session) == ["create", "update"]
        assert await activity.list_activity_entity_types(db=session) == ["payment", "sale"]
        assert await activity.list_admin_activity({"activity_date": "2026-02-30"}, db=session) == []


@pytest.mark.integration
def test_activity_and_error_logging_with_legacy_actor(monkeypatch):
    records = []
    monkeypatch.setattr(activity, "write_text_log", lambda name, content: records.append((name, content)))
    monkeypatch.setattr(activity, "get_state_value", lambda key: {"id": "invalid"} if key == "user" else None)
    with db_transaction() as connection:
        for table in ("activity_logs", "error_logs"):
            connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS) ON COMMIT DROP").close()
        activity.log_activity("edit", "payment", 27, old_value="old", new_value={"amount": "17.50"})
        with connection.execute("SELECT username, user_id, old_value, new_value FROM activity_logs") as cursor:
            row = cursor.fetchone()
        assert row["username"] == "system" and row["user_id"] is None
        assert row["old_value"] == "old" and json.loads(row["new_value"]) == {"amount": "17.50"}
        request = Request({"type": "http", "path": "/sales", "headers": []})
        monkeypatch.setattr(activity, "get_state_value", lambda key: request if key == "request" else None)
        try:
            raise ValueError("invalid amount")
        except ValueError as exc:
            activity.log_error(exc)
        with connection.execute("SELECT route, error_type, message FROM error_logs") as cursor:
            error = cursor.fetchone()
        assert error["route"] == "/sales" and error["error_type"] == "ValueError"
        assert error["message"] == "invalid amount"
    monkeypatch.setattr(activity, "execute_db", Mock(side_effect=OSError("offline")))
    activity.log_activity("edit", details="fallback")
    activity.log_error(ValueError("unavailable"), route="/backup")
    assert records[-2][0] == "activity.log" and "fallback" in records[-2][1]
    assert records[-1][0] == "errors.log" and "/backup" in records[-1][1]


def test_legacy_activity_formatting():
    circular = []
    circular.append(circular)
    assert activity._json_or_text(circular) == "[[...]]"
    assert activity._display_date("") == ""
    assert activity._display_date("unknown") == "unknown"
    assert activity._display_date("2026-04-03T08:30:00").startswith("03/04/2026")
    assert activity._target_label(None, None) == "-"
