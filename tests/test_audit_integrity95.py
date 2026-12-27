from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.requests import Request

from app.core import audit, database
from app.core.async_db import dispose_current_loop_engine, get_async_engine
from app.core.request_state import push_request_state, reset_request_state, set_state_value


@pytest.fixture(autouse=True)
def isolated_audit(monkeypatch):
    for name in ("_AUDIT_QUEUE", "_AUDIT_LOOP", "_AUDIT_TASK"):
        monkeypatch.setattr(audit, name, None)
    monkeypatch.setattr(audit, "_AUDIT_DROPPED", 0)
    monkeypatch.setattr(audit, "_last_warned_ts", 0.0)
    monkeypatch.setattr(audit, "_ACTOR_CACHE", {})
    token = push_request_state()
    try:
        yield
    finally:
        reset_request_state(token)


@pytest.mark.parametrize(
    "value, expected",
    [
        (datetime(2026, 3, 5, 23, 59), date(2026, 3, 5)),
        (date(2026, 3, 5), date(2026, 3, 5)),
        (" 05/03/2026 ", date(2026, 3, 5)),
        ("2026-03-05T12:15:00+02:00", date(2026, 3, 5)),
        ("2026-03-05 UTC", date(2026, 3, 5)),
        ("2026-02-29", None),
        (" ", None),
    ],
)
def test_date_filters_use_calendar_days(value, expected):
    assert audit.safe_parse_date(value) == expected


def test_partial_actor_overrides_do_not_change_later_delete_attribution(monkeypatch):
    lookup = Mock(return_value={"username": "operator", "role": "staff"})
    monkeypatch.setattr(database, "query_db", lookup)
    audit._ACTOR_CACHE.update(dict.fromkeys(range(512), ("other", "staff")))
    assert audit._resolve_actor({"id": 700, "username": "alias"}) == (700, "alias", "staff")
    assert len(audit._ACTOR_CACHE) == 512
    assert 0 not in audit._ACTOR_CACHE
    audit.audit_delete_event("invoice", 23, {"password": "hidden"}, user_id=700)
    event = audit._get_audit_queue().get_nowait()
    assert event[:7] == (700, "operator", "staff", "system", "delete", "invoice", "23")
    assert json.loads(event[11]) == {"password": "[redacted]"}
    lookup.assert_called_once()
    audit.invalidate_actor_cache(700)
    assert 700 not in audit._ACTOR_CACHE
    assert len(audit._ACTOR_CACHE) == 511
    audit.invalidate_actor_cache()
    assert not audit._ACTOR_CACHE


def test_actor_precedence_and_unavailable_lookup(monkeypatch):
    actor = SimpleNamespace(id=12, username="staff", role="user")
    set_state_value("user", {"id": 9, "username": "owner", "role": "admin"})
    assert audit._resolve_actor() == (9, "owner", "admin")
    assert audit._resolve_actor(actor) == (12, "staff", "user")
    set_state_value("user", actor)
    assert audit._resolve_actor() == (12, "staff", "user")
    monkeypatch.setattr(database, "query_db", Mock(side_effect=ConnectionError))
    assert audit._resolve_actor(user_id=56) == (56, "anonymous", "anonymous")
    assert not audit._ACTOR_CACHE


def test_row_adapters_and_recursive_redaction():
    class KeyedRow:
        _mapping = None

        def keys(self):
            return ["api_key", "amount"]

        def __getitem__(self, key):
            return {"api_key": "private", "amount": Decimal("12.30")}[key]

    class InvalidRow:
        def keys(self):
            raise KeyError("missing")

    invalid = InvalidRow()
    row = SimpleNamespace(_mapping={"items": [KeyedRow(), (date(2026, 1, 1), Mock(), None)]})
    assert audit.row_to_dict(row) == {"items": [{"api_key": "private", "amount": "12.30"}, ["2026-01-01", None, None]]}
    assert audit.sanitize_payload(row) == {
        "items": [{"api_key": "[redacted]", "amount": "12.30"}, ["2026-01-01", None, None]]
    }
    assert audit.row_to_dict(invalid) is invalid
    assert audit.sanitize_payload(invalid) is invalid


@pytest.mark.integration
@pytest.mark.asyncio
async def test_worker_savepoints_pagination_export_and_integrity(monkeypatch):
    try:
        async with get_async_engine().connect() as connection:
            await connection.execute(text("CREATE TEMP TABLE audit_logs (LIKE public.audit_logs) ON COMMIT DROP"))
            await connection.execute(
                text("ALTER TABLE pg_temp.audit_logs ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY")
            )
            sessions = async_sessionmaker(connection, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(audit, "get_async_sessionmaker", lambda: sessions)
            set_state_value("user", {"id": 7, "username": "=René", "role": "staff"})
            set_state_value("request_id", "trace-95")
            set_state_value(
                "request",
                Request(
                    {
                        "type": "http",
                        "path": "/api/orders",
                        "client": ("192.0.2.5", 443),
                        "headers": [(b"user-agent", b"x" * 550)],
                    }
                ),
            )
            audit.start_audit_worker()
            worker = audit._AUDIT_TASK
            try:
                audit.start_audit_worker()
                assert audit._AUDIT_TASK is worker
                audit.audit_event("update", "order", 1, before={"name": "First"}, meta="import")
                audit.audit_event("invalid\x00text")
                audit.audit_event("update", "order", 2, after={"name": "First", "token": "private"})
            finally:
                await asyncio.wait_for(audit.stop_audit_worker(), 5)
            assert audit.get_audit_stats() == {"audit_queue_size": 0, "audit_dropped": 1}
            filters = {
                "actor": "ren",
                "entity_type": "ORD",
                "action": "UPD",
                "status": "success",
                "date_from": "2000-01-01",
                "date_to": "2100-01-01",
                "q": "FIRST",
            }
            rows = await audit.list_audit_logs(filters)
            assert [row["entity_id"] for row in rows] == ["2", "1"]
            assert rows[0]["ip_address"] == "192.0.2.5"
            assert rows[0]["source"] == "api"
            assert rows[0]["user_agent"] == "x" * 500
            assert json.loads(rows[1]["meta_json"])["original_meta"] == "import"
            assert await audit.audit_log_page(filters, page=2, page_size=1) == (rows[1:], 2)
            assert await audit.audit_log_page(filters, page=3, page_size=1) == ([], 2)
            assert await audit.audit_log_page({"status": "failed"}, page=1, page_size=1) == ([], 0)
            exported = (await audit.export_audit_logs_csv(filters)).decode()
            records = list(csv.DictReader(io.StringIO(exported)))
            assert records[0]["actor_username"] == "'=René"
            assert records[0]["request_id"] == "trace-95"
            assert json.loads(records[0]["after_json"])["token"] == "[redacted]"
            assert "private" not in exported
            async with sessions() as session:
                assert await audit.list_audit_logs(limit=0, db=session) == rows[:1]
                report = await audit.verify_audit_log_integrity(db=session)
                assert report["ok"] and report["verified_count"] == 2
                await session.execute(text("UPDATE audit_logs SET status='failed' WHERE entity_id='2'"))
                await session.execute(
                    text("""
                    INSERT INTO audit_logs (actor_username, actor_role, source, action, status, meta_json, created_at)
                    SELECT 'user', 'staff', 'web', 'legacy', 'success', meta, now()
                    FROM (VALUES (NULL), ('{}'), ('{')) AS legacy(meta)
                """)
                )
                report = await audit.verify_audit_log_integrity(db=session)
                assert not report["ok"]
                assert report["verified_count"] == 1
                assert report["unsigned_count"] == 2
                assert report["tampered_count"] == 2
                malformed, modified = report["tampered_records"]
                assert "JSON" in malformed["reason"]
                assert modified["id"] == rows[0]["id"]
                assert "HMAC" in modified["reason"]
    finally:
        await dispose_current_loop_engine()


def test_no_loop_and_queue_pressure(monkeypatch, app_caplog):
    audit.start_audit_worker()
    assert audit._AUDIT_TASK is None
    queue = asyncio.Queue(maxsize=5002)
    monkeypatch.setattr(audit, "_AUDIT_QUEUE", queue)
    for index in range(5000):
        queue.put_nowait(index)
    for action in ("first", "second", "overflow"):
        audit.audit_event(action)
    assert app_caplog.text.count("high-watermark") == 1
    assert audit.get_audit_stats() == {"audit_queue_size": 5002, "audit_dropped": 1}


def test_threadsafe_enqueue_race_and_loop_shutdown(monkeypatch):
    queue = asyncio.Queue(maxsize=1)
    loop = asyncio.new_event_loop()
    monkeypatch.setattr(audit, "_AUDIT_QUEUE", queue)
    monkeypatch.setattr(audit, "_AUDIT_LOOP", loop)
    try:
        audit.audit_event("first")
        audit.audit_event("overflow")
        loop.run_until_complete(asyncio.sleep(0))
        assert queue.get_nowait()[4] == "first"
        assert audit.get_audit_stats()["audit_dropped"] == 1
        monkeypatch.setattr(loop, "call_soon_threadsafe", Mock(side_effect=RuntimeError("closing")))
        audit.audit_event("late")
        assert audit.get_audit_stats() == {"audit_queue_size": 0, "audit_dropped": 2}
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_idle_shutdown_and_flusher_retry(monkeypatch, app_caplog):
    await audit.stop_audit_worker()
    queue = audit._get_audit_queue()
    queue.put_nowait(None)

    async def fail_once():
        monkeypatch.delattr(queue, "get")
        raise RuntimeError("read failure")

    monkeypatch.setattr(queue, "get", fail_once)
    delay = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", delay)
    await audit._audit_flusher_task(queue)
    delay.assert_awaited_once_with(2.0)
    assert "Error in audit flusher task" in app_caplog.text
    await asyncio.wait_for(queue.join(), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError, asyncio.CancelledError])
async def test_failed_batch_accounts_for_all_events(monkeypatch, failure):
    queue = audit._get_audit_queue()
    audit.audit_event("first")
    audit.audit_event("second")
    queue.put_nowait(None)
    monkeypatch.setattr(audit, "get_async_sessionmaker", Mock(side_effect=failure))
    await audit._audit_flusher_task(queue)
    await asyncio.wait_for(queue.join(), 1)
    assert audit.get_audit_stats() == {"audit_queue_size": 0, "audit_dropped": 2}
