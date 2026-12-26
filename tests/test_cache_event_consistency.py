import asyncio
from datetime import date
from decimal import Decimal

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


def test_direct_cache_can_be_repopulated_after_domain_change(monkeypatch):
    backend = perf_cache.InMemoryCache()
    monkeypatch.setattr(perf_cache, "_BACKEND", backend)
    key = ("dashboard", 2)
    perf_cache.set_cached(key, 10)
    backend.invalidate_domains("dashboard")
    assert perf_cache.get_cached(key) is None
    perf_cache.set_cached(key, 8)
    assert perf_cache.get_cached(key) == 8


def test_event_payload_preserves_decimal_precision_and_date():
    payload = {"cost": Decimal("1234567890.1234"), "day": date(2026, 12, 27), "ids": {42}}
    event = events.DomainEvent("create", "purchase", 15, after=payload)
    decoded, sender = events._deserialize_event(events._serialize_event(event, "producer"))
    assert sender == "producer"
    assert decoded.after == {"cost": "1234567890.1234", "day": "2026-12-27", "ids": [42]}
    assert events._deserialize_event("not-json") is None
