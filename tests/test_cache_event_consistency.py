import asyncio
import os
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core import events
from app.infra import perf_cache


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidation", ["stock", "stock_summary", "clear"])
async def test_inflight_calculation_cannot_repopulate_invalidated_cache(monkeypatch, invalidation):
    backend = perf_cache.InMemoryCache()
    monkeypatch.setattr(perf_cache, "_BACKEND", backend)
    monkeypatch.setattr(events, "_BACKEND", backend)
    ready = asyncio.Event()
    release = asyncio.Event()
    key = ("stock_summary:daily", 12)

    async def build():
        ready.set()
        await release.wait()
        return 12

    pending = asyncio.create_task(perf_cache.async_cached_result(key, build))
    await asyncio.wait_for(ready.wait(), timeout=2)
    if invalidation == "clear":
        perf_cache.clear_cache()
    else:
        event = events.DomainEvent("invalidate", "cache", extra={"domains": [invalidation]})
        decoded, sender = events._deserialize_event(events._serialize_event(event, "remote"))
        assert sender == "remote"
        events._auto_invalidate_cache(decoded)
    release.set()
    assert await pending == 12
    assert await perf_cache.async_cached_result(key, lambda: 8) == 8
    assert perf_cache.cached_result(key, lambda: 7) == 8


@pytest.mark.asyncio
@pytest.mark.parametrize("entity", ["sale_document", "purchase_document", "production"])
async def test_stock_events_run_after_commit_only(monkeypatch, entity):
    from app.core.uow import unit_of_work

    backend = perf_cache.InMemoryCache()
    monkeypatch.setattr(perf_cache, "_BACKEND", backend)
    monkeypatch.setattr(events, "_BACKEND", backend)
    monkeypatch.setattr(events, "audit_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(events, "log_activity", lambda *args, **kwargs: None)
    monkeypatch.setattr(events.manager, "broadcast_sync", lambda *args: None)
    monkeypatch.setattr(events, "refresh_client_balances_view", lambda: None)
    effects = []
    monkeypatch.setattr(events, "backup_database", effects.append)
    monkeypatch.setattr(events, "check_stock_alerts", lambda: effects.append("stock_alert"))
    key = ("stock_summary", 3)
    perf_cache.set_cached(key, 9)
    event = events.DomainEvent("create", entity, 42)
    with pytest.raises(RuntimeError, match="interruption"):
        async with unit_of_work():
            events._trigger_local_handlers(event)
            raise RuntimeError("interruption")
    assert effects == []
    assert perf_cache.get_cached(key) == 9
    async with unit_of_work():
        events._trigger_local_handlers(event)
        assert effects == []
    assert effects == [f"create_{entity}", "stock_alert"]
    assert perf_cache.get_cached(key) is None


def test_remote_event_continues_after_callable_listener_failure(monkeypatch):
    received = []

    class BrokenListener:
        def __call__(self, event):
            raise RuntimeError("offline listener")

    event = events.DomainEvent("update", "stock", 42)
    monkeypatch.setattr(events, "_listeners", {"update.stock": [BrokenListener(), received.append]})
    events._trigger_local_handlers(event, skip_default=True)
    assert received == [event]
    with pytest.raises(RuntimeError, match="offline listener"):
        events._trigger_local_handlers(event, raise_on_error=True)
    assert received == [event]


def test_direct_cache_can_be_repopulated_after_domain_change(monkeypatch):
    backend = perf_cache.InMemoryCache()
    monkeypatch.setattr(perf_cache, "_BACKEND", backend)
    key = ("dashboard", 2)
    perf_cache.set_cached(key, 10)
    backend.invalidate_domains("dashboard")
    assert perf_cache.get_cached(key) is None
    perf_cache.set_cached(key, 8)
    assert perf_cache.get_cached(key) == 8


@pytest.fixture
def redis_workers():
    url = os.getenv("FAB_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set FAB_TEST_REDIS_URL to an isolated Redis test instance")
    prefix = f"fab-test:{uuid4().hex}:"
    workers = [perf_cache.HybridCache(url) for _ in range(2)]
    for worker in workers:
        worker.l2.prefix = prefix + "cache:"
        worker.l2.gen_key = prefix + "generation"
        worker.l2.domain_hash_key = prefix + "domains"
    client = workers[0].l2.client
    try:
        assert client.ping()
        yield workers
    finally:
        for key in client.scan_iter(match=prefix + "*"):
            client.delete(key)
        for worker in workers:
            worker.l2.client.close()


@pytest.mark.integration
def test_redis_promotion_never_extends_a_short_lived_entry(redis_workers):
    source, remote = redis_workers
    key = ("prices", 3)
    source.set(key, 17, 60, "v:0")
    assert source.l2.client.pexpire(source.l2._redis_key(key), 300)
    assert remote.get(key) == 17
    assert remote.l1.get(key) is None


@pytest.mark.integration
@pytest.mark.parametrize("domain", ["stock", "dashboard", "dashboard_daily"])
def test_redis_worker_cannot_reload_stale_summary_after_remote_event(redis_workers, monkeypatch, domain):
    source, remote = redis_workers
    key = ("dashboard_daily", 12)
    source.set(key, 9, 60, "v:0", tags=("stock",))
    assert remote.get(key) == 9
    source.invalidate_domains(domain)
    monkeypatch.setattr(events, "_BACKEND", remote)
    events._auto_invalidate_cache(events.DomainEvent("invalidate", "cache", extra={"domains": [domain]}))
    assert remote.get(key) is None
    monkeypatch.setattr(perf_cache, "_BACKEND", remote)
    assert perf_cache.cached_result(key, lambda: 5, tags=("stock",)) == 5
    assert remote.l1.get(key) == 5
    assert source.l2.get(key) == 5


def test_event_payload_preserves_decimal_precision_and_date():
    payload = {"cost": Decimal("1234567890.1234"), "day": date(2026, 12, 27), "ids": {42}}
    event = events.DomainEvent("create", "purchase", 15, after=payload)
    decoded, sender = events._deserialize_event(events._serialize_event(event, "producer"))
    assert sender == "producer"
    assert decoded.after == {"cost": "1234567890.1234", "day": "2026-12-27", "ids": [42]}
    assert events._deserialize_event("not-json") is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redis_remote_invalidation_during_report_build(redis_workers, monkeypatch):
    source, remote = redis_workers
    monkeypatch.setattr(perf_cache, "_BACKEND", remote)
    key = ("dashboard_daily", 31)

    async def build():
        source.invalidate_domains("stock")
        return {"quantity": 42}

    assert await perf_cache.async_cached_result(key, build, tags=("stock",)) == {"quantity": 42}
    assert remote.get(key) is None
    assert source.get(key) is None


@pytest.mark.integration
def test_remote_client_event_keeps_unrelated_balances(redis_workers, monkeypatch):
    source, remote = redis_workers
    for client_id in (11, 12):
        key = ("client_account", client_id)
        source.set(key, client_id * 100, 60, "v:0")
        assert remote.get(key) == client_id * 100
    monkeypatch.setattr(events, "_BACKEND", remote)
    event = events.DomainEvent("invalidate", "client_cache", extra={"client_id": 11})
    decoded, sender = events._deserialize_event(events._serialize_event(event, "worker-one"))
    assert sender == "worker-one"
    events._trigger_local_handlers(decoded, skip_default=True)
    assert remote.get(("client_account", 11)) is None
    assert remote.get(("client_account", 12)) == 1200
