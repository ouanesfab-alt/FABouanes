import json
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.core import async_db, events
from app.core.database import db_transaction
from app.infra.perf_cache import InMemoryCache


def unavailable(*args, **kwargs):
    raise OSError("offline")


@pytest.mark.integration
@pytest.mark.parametrize("route", ["outbox", "pubsub", "notify_failure", "inline"])
def test_delivery_routes_without_duplicate_local_work(monkeypatch, route):
    delivered = []
    marker = uuid4()
    event = events.DomainEvent("update", "stock", extra={"marker": marker})
    monkeypatch.setattr(events, "_listeners", {"update.stock": [delivered.append]})
    for key in ("PYTEST_CURRENT_TEST", "FAB_TESTING", "FASTAPI_ENV"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FAB_FORCE_OUTBOX", "1" if route in ("outbox", "inline") else "0")
    original = events.execute_db

    def execute(query, *args):
        if route == "inline" or query.startswith("NOTIFY"):
            if route != "pubsub":
                raise OSError("unavailable")
            return None
        return original(query, *args)

    monkeypatch.setattr(events, "execute_db", execute)
    with db_transaction() as connection:
        for table in ("pubsub_events", "outbox_events"):
            connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS) ON COMMIT DROP").close()
        events.emit(event)
        assert delivered == ([] if route == "outbox" else [event])
        for table in ("pubsub_events", "outbox_events"):
            with connection.execute(f"SELECT payload FROM {table}") as cursor:
                rows = cursor.fetchall()
            expected = route == "outbox" if table == "outbox_events" else route in ("pubsub", "notify_failure")
            assert len(rows) == int(expected)
            if rows:
                decoded, sender = events._deserialize_event(rows[0]["payload"])
                assert sender == events.WORKER_ID
                assert decoded.extra == {"marker": str(marker)}


def test_invalidation_does_not_schedule_new_side_effects(monkeypatch):
    domains = []
    monkeypatch.setattr(events, "invalidate_cache_domains", lambda *names: domains.append(set(names)))
    invalidate = events.DomainEvent("invalidate", "stock")
    for handler in (events._auto_check_stock_alert, events._auto_domain_cache_invalidation,
                    events._auto_rebuild_catalog_embeddings):
        handler(invalidate)
    for entity in ("supplier", "misc"):
        events._auto_domain_cache_invalidation(events.DomainEvent("update", entity))
    assert domains == [{"clients", "contacts_context", "supplier_detail_context", "dashboard"}, {"dashboard"}]
    cache = InMemoryCache()
    monkeypatch.setattr(events, "_BACKEND", cache)
    cache.set(("stock", 1), 5, 60, "v:0")
    events._auto_invalidate_all_cache(events.DomainEvent("invalidate", "all_cache"))
    assert cache.get(("stock", 1)) is None
    legacy = SimpleNamespace(invalidate_domains=Mock())
    monkeypatch.setattr(events, "_BACKEND", legacy)
    client = events.DomainEvent("invalidate", "client_cache", extra={"client_id": 7})
    events._auto_invalidate_client_cache(client)
    legacy.invalidate_domains.assert_called_once_with("client_detail", "client_history", "client_account")


@pytest.mark.parametrize("entity", ["client_cache", "cache", "all_cache"])
def test_unavailable_cache_does_not_block_next_listener(monkeypatch, entity):
    delivered = []
    monkeypatch.setattr(events, "_BACKEND", SimpleNamespace(
        invalidate_domains=unavailable, invalidate_keys=unavailable, clear=unavailable))
    event = events.DomainEvent("invalidate", entity, extra={"domains": ["stock"], "client_id": 7})
    pattern = "invalidate." + entity
    monkeypatch.setattr(events, "_listeners", {pattern: [*events._listeners[pattern], delivered.append]})
    events._trigger_local_handlers(event, skip_default=True, raise_on_error=True)
    assert delivered == [event]


def test_catalog_enqueue_and_alerts_release_loop_even_on_failure(monkeypatch):
    dispose = AsyncMock()
    enqueue = AsyncMock(side_effect=OSError("offline"))
    monkeypatch.setattr(async_db, "dispose_current_loop_engine", dispose)
    monkeypatch.setattr(events, "enqueue_background_task", enqueue)
    monkeypatch.setattr(events, "broadcast_overdue_alerts", AsyncMock(side_effect=OSError("alerts")))
    event = events.DomainEvent("update", "raw_material")
    events._auto_rebuild_catalog_embeddings(event)
    enqueue.assert_awaited_once_with("rebuild_catalog_embeddings_task")
    with pytest.raises(OSError, match="alerts"):
        events._run_overdue_alerts_job()
    assert dispose.await_count == 2
    monkeypatch.setattr(events, "asyncio", SimpleNamespace(get_running_loop=unavailable))
    events._auto_rebuild_catalog_embeddings(event)
    assert enqueue.await_count == 1


def test_listen_setup_closes_broken_connection_and_supports_polling(monkeypatch):
    connection = Mock()
    monkeypatch.setattr(events.pool_manager, "connect_database", lambda url: connection)
    connection.execute.side_effect = unavailable
    connection.close.side_effect = unavailable
    with pytest.raises(OSError, match="offline"):
        events._open_pubsub_listen_conn()
    connection.close.assert_called_once()
    connection.execute.side_effect = None
    monkeypatch.setattr(events, "postgres_listener_fileno", lambda conn: None)
    assert events._open_pubsub_listen_conn() == (connection, None)
    connection.commit.assert_called_once()


@pytest.mark.parametrize("mode", ["reconnect", "socket", "heartbeat", "poll"])
def test_listener_fallback_preserves_order_and_closes_sockets(monkeypatch, mode):
    received = []
    stock = events.DomainEvent("update", "stock", 7)
    messages = ["invalid", json.dumps({"type": "global", "message": "all"}),
                json.dumps({"type": "user", "user_id": 4, "message": "one"})]
    rows = [{"id": number, "channel": "fabouanes:ws_broadcast", "payload": message}
            for number, message in enumerate(messages, 1)]
    rows.append({"id": 4, "channel": "fabouanes:events", "payload": events._serialize_event(stock, "other")})
    connection = Mock()
    if mode == "heartbeat":
        connection.commit.side_effect = unavailable
    open_listener = Mock(side_effect=unavailable if mode == "reconnect" else None, return_value=(connection, 5))
    monkeypatch.setattr(events, "_open_pubsub_listen_conn", open_listener)
    monkeypatch.setattr(events, "select", SimpleNamespace(
        select=unavailable if mode == "socket" else lambda *args: ([5], [], [])))
    ticks = iter([0, 6, 7, 8])
    monkeypatch.setattr(events, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda delay: None))
    monkeypatch.setattr(events, "_last_seen_pubsub_id", 0)
    monkeypatch.setattr(events, "_db_listener_running", True)
    monkeypatch.setattr(events, "_listeners", {"update.stock": [received.append]})
    monkeypatch.setattr(events.manager, "_local_broadcast_global", received.append)
    monkeypatch.setattr(events.manager, "_local_broadcast_user", lambda user, msg: received.append((user, msg)))

    def query(statement, *args, **kwargs):
        if "MAX" in statement:
            return unavailable()
        events._db_listener_running = False
        return unavailable() if mode == "poll" else rows

    monkeypatch.setattr(events, "query_db", query)
    prune = Mock()
    monkeypatch.setattr(events, "execute_db", prune)
    events._db_event_listener_loop()
    assert received == ([] if mode == "poll" else ["all", (4, "one"), stock])
    assert events._last_seen_pubsub_id == (0 if mode == "poll" else 4)
    assert prune.call_count == int(mode != "poll")
    if mode == "reconnect":
        assert open_listener.call_count == 2
    else:
        connection.close.assert_called_once()


def test_event_module_without_optional_scheduler(monkeypatch):
    monkeypatch.setitem(sys.modules, "apscheduler.schedulers.background", None)
    module = runpy.run_path(events.__file__)
    assert module["scheduler"] is None
    assert module["_listeners"]["invalidate.cache"]


@pytest.mark.parametrize("broken", [True, False])
def test_alert_schedule_registration_and_shutdown(monkeypatch, broken):
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    if broken:
        scheduler = Mock(running=True)
        scheduler.add_job.side_effect = unavailable
        scheduler.shutdown.side_effect = unavailable
    monkeypatch.setattr(events, "scheduler", scheduler)
    monkeypatch.setattr(events, "_db_listener_running", False)
    monkeypatch.setattr(events, "_db_listener_thread", None)
    monkeypatch.setattr(events, "execute_db", unavailable)
    monkeypatch.setattr(events, "_db_event_listener_loop", lambda: None)
    try:
        events.startup()
        events.startup()
        if not broken:
            assert [job.id for job in scheduler.get_jobs()] == ["daily_overdue_alerts"]
    finally:
        events.shutdown()
    assert not events._db_listener_running
    if broken:
        scheduler.shutdown.assert_called_once()
    else:
        assert not scheduler.running
