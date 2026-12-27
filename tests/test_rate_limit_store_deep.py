"""Deep unit and failure-injection tests for core.rate_limit_store (Memory, DB, Redis backends)."""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch

from app.core import rate_limit_store as rls


def test_exact_user_key_matching_prevents_cross_user_clear():
    assert rls._exact_user_keys("   ") == set()
    assert rls._exact_user_keys("Alice") == {"alice", "user:alice", "user_account:alice", "login:alice"}
    assert rls._matches_user_key("user:alice", "Alice") is True
    assert rls._matches_user_key("ip:1.2.3.4:user_account:alice", "alice") is True
    assert rls._matches_user_key("user:alice2", "alice") is False
    assert rls._matches_user_key("user:alice", "  ") is False


def test_in_memory_store_backoff_eviction_and_clear_user():
    store = rls._InMemoryRateLimitStore(max_keys=3)

    # Sliding window consume
    assert store.consume("k1", 2, 60.0) is True
    assert store.consume("k1", 2, 60.0) is True
    assert store.consume("k1", 2, 60.0) is False

    # Exponential backoff lockout & expiry cleanup
    assert store.is_locked_out("u1", 2, 60.0, 10.0) is False
    store.record_failure("u1")
    store.record_failure("u1")
    assert store.is_locked_out("u1", 2, 60.0, 10.0) is True
    assert store.is_locked_out("u1", 2, 60.0, 10.0) is True  # hits cached _lockouts branch

    # Force expired lockout cleanup
    store._lockouts["u1"] = time.monotonic() - 1.0
    store._attempts["u1"] = [time.monotonic() - 1.0, time.monotonic() - 1.0]
    assert store.is_locked_out("u1", 2, 0.001, 0.001) is False

    # Key flooding must evict non-locked entries before active lockouts
    store.clear_all()
    store.record_failure("vip")
    store.record_failure("vip")
    assert store.is_locked_out("vip", 2, 60.0, 60.0) is True
    for i in range(6):
        store.consume(f"flood:{i}", 5, 60.0)
    assert "vip" in store._lockouts

    # Even stale attempts older than 24h & expired lockouts get swept
    store._attempts["stale"] = [time.monotonic() - 90000.0]
    store._lockouts["expired_lock"] = time.monotonic() - 5.0
    store._evict_if_needed(time.monotonic())
    assert "expired_lock" not in store._lockouts

    # Flood exclusively locked entries triggers oldest lockout eviction branch
    for i in range(5):
        store._attempts[f"locked:{i}"] = [time.monotonic()]
        store._lockouts[f"locked:{i}"] = time.monotonic() + 100.0 + i
    store._evict_if_needed(time.monotonic())
    assert len(store._attempts) <= 3

    # Exact user clear does not wipe prefix-overlapping user
    store.clear_all()
    store.record_failure("user:ali")
    store.record_failure("user:ali")
    store.is_locked_out("user:ali", 2, 60.0, 60.0)
    store.record_failure("user:alicia")
    store.record_failure("user:alicia")
    store.is_locked_out("user:alicia", 2, 60.0, 60.0)
    store.clear_user("ali")
    assert "user:ali" not in store._attempts and "user:ali" not in store._lockouts
    assert "user:alicia" in store._attempts and "user:alicia" in store._lockouts
    store.clear("user:alicia")
    assert "user:alicia" not in store._attempts


def test_db_store_consume_lockout_and_error_fallbacks():
    db_store = rls._DbRateLimitStore()

    with (
        patch("app.core.database.execute_db") as exec_db,
        patch("app.core.database.query_db", side_effect=[{"cnt": 1}, {"cnt": 2}]),
    ):
        assert db_store.consume("k", 2, 60.0) is True
        assert db_store.consume("k", 2, 60.0) is False
        assert exec_db.call_count >= 3

    with patch("app.core.database.execute_db") as exec_db:
        db_store.record_failure("k")
        db_store.clear("k")
        db_store.clear_all()
        assert exec_db.call_count == 4

    now = time.time()
    # Active window lockout
    with (
        patch("app.core.database.execute_db"),
        patch(
            "app.core.database.query_db",
            return_value=[{"hit_epoch": now - 5}, {"hit_epoch": now - 2}, {"hit_epoch": now - 1}],
        ),
    ):
        assert db_store.is_locked_out("k", 2, 60.0, 10.0) is True

    # Lockout duration exceeds window_s (burst branch)
    with (
        patch("app.core.database.execute_db"),
        patch(
            "app.core.database.query_db",
            return_value=[{"hit_epoch": now - 12}, {"hit_epoch": now - 11}],
        ),
    ):
        assert db_store.is_locked_out("k", 2, 5.0, 30.0) is True

    # Too few hits -> unlocked
    with (
        patch("app.core.database.execute_db"),
        patch("app.core.database.query_db", return_value=[{"hit_epoch": now - 1}]),
    ):
        assert db_store.is_locked_out("k", 2, 60.0, 10.0) is False

    # Old non-burst hits -> unlocked
    with (
        patch("app.core.database.execute_db"),
        patch(
            "app.core.database.query_db",
            return_value=[{"hit_epoch": now - 100}, {"hit_epoch": now - 20}],
        ),
    ):
        assert db_store.is_locked_out("k", 2, 10.0, 30.0) is False

    # clear_user escapes wildcards and falls back cleanly on error
    with patch("app.core.database.execute_db") as exec_db:
        db_store.clear_user("  ")
        assert exec_db.call_count == 0
        db_store.clear_user("a_b%c")
        assert exec_db.call_count == 5

    with (
        patch("app.core.database.execute_db", side_effect=RuntimeError("pg down")),
        patch.object(rls._fallback_in_memory, "clear_user") as mem_clear,
    ):
        db_store.clear_user("alice")
        assert mem_clear.called
        db_store.clear_all()  # swallows warning cleanly


def test_redis_store_lua_lockout_scan_and_memory_fallback():
    fake_client = MagicMock()
    pipe = MagicMock()
    fake_client.pipeline.return_value = pipe

    fake_redis_mod = MagicMock()
    fake_redis_mod.from_url.return_value = fake_client
    with patch.dict("sys.modules", {"redis": fake_redis_mod}):
        store = rls._RedisRateLimitStore("redis://127.0.0.1:6379/0")

    # Happy paths
    fake_client.eval.return_value = 1
    assert store.consume("rk", 5, 60.0) is True
    fake_client.eval.return_value = 0
    assert store.consume("rk", 5, 60.0) is False

    store.record_failure("rk")
    assert pipe.execute.called

    # Active lockout key in Redis
    now = time.time()
    fake_client.get.return_value = str(now + 60.0)
    assert store.is_locked_out("rk", 2, 60.0, 10.0) is True

    # Expired lockout key gets deleted, then triggers fresh lockout
    fake_client.get.return_value = str(now - 5.0)
    fake_client.zrangebyscore.return_value = [str(now - 2.0), str(now - 1.0)]
    assert store.is_locked_out("rk", 2, 60.0, 20.0) is True
    assert fake_client.delete.called and fake_client.setex.called

    # Too few failures -> unlocked
    fake_client.get.return_value = None
    fake_client.zrangebyscore.return_value = [str(now - 1.0)]
    assert store.is_locked_out("rk", 2, 60.0, 20.0) is False

    # clear, clear_user, clear_all
    fake_client.scan_iter.side_effect = [["rate_limit:hits:ip:user:alice"], [], ["rate_limit:hits:a"]]
    store.clear("rk")
    store.clear_user("  ")
    store.clear_user("alice")
    store.clear_all()
    assert fake_client.delete.call_count >= 3

    # Failure fallbacks to in-memory store
    rls._fallback_in_memory.clear_all()
    fake_client.eval.side_effect = RuntimeError("redis down")
    pipe.execute.side_effect = RuntimeError("redis down")
    fake_client.get.side_effect = RuntimeError("redis down")
    fake_client.delete.side_effect = RuntimeError("redis down")
    fake_client.scan_iter.side_effect = RuntimeError("redis down")

    assert store.consume("fb", 1, 60.0) is True
    store.record_failure("fb")
    assert isinstance(store.is_locked_out("fb", 1, 60.0, 30.0), bool)
    store.clear("fb")
    store.clear_user("fb")
    store.clear_all()
    rls._fallback_in_memory.clear_all()
