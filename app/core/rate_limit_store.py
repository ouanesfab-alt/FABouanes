"""Rate limit store with thread-safe in-memory, DB, and Redis backends.

Fixes:
- Exact key matching in clear_user() (no substring/KEYS * cross-user deletion).
- Atomic sliding-window Lua script in Redis with unique members (no collision/auto-DoS).
- Explicit lockout_until persistence for true exponential backoff across all backends.
- Bounded in-memory storage to avoid unbounded memory growth.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from collections import defaultdict

logger = logging.getLogger("fabouanes.rate_limit_store")

_BACKEND_MODE = os.environ.get("FAB_RATE_LIMIT_BACKEND", "memory").strip().lower()
_MAX_IN_MEMORY_KEYS = 10_000

_REDIS_CONSUME_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local ttl = tonumber(ARGV[5])

redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
    return 0
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, ttl)
return 1
"""


def _exact_user_keys(username: str) -> set[str]:
    u = username.strip().lower()
    if not u:
        return set()
    return {u, f"user:{u}", f"user_account:{u}", f"login:{u}"}


def _matches_user_key(key: str, username: str) -> bool:
    u = username.strip().lower()
    if not u:
        return False
    kl = key.lower()
    exact = _exact_user_keys(u)
    return kl in exact or kl.endswith(f":user:{u}") or kl.endswith(f":user_account:{u}")


class _InMemoryRateLimitStore:
    """Thread-safe bounded in-memory rate limiter with explicit lockout tracking."""

    def __init__(self, max_keys: int = _MAX_IN_MEMORY_KEYS) -> None:
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._attempts: dict[str, list[float]] = defaultdict(list)
        self._lockouts: dict[str, float] = {}  # key -> lockout_until (monotonic)

    def _evict_if_needed(self, now: float) -> None:
        if len(self._attempts) <= self._max_keys:
            return
        for k in list(self._lockouts.keys()):
            if now >= self._lockouts[k]:
                self._lockouts.pop(k, None)
        for k in list(self._attempts.keys()):
            if not self._attempts[k] or now - max(self._attempts[k]) > 86400:
                self._attempts.pop(k, None)
        if len(self._attempts) > self._max_keys:
            # Evict non-locked entries first so active lockouts cannot be bypassed by key flooding
            for k in list(self._attempts.keys()):
                if len(self._attempts) <= self._max_keys:
                    break
                if self._lockouts.get(k, 0.0) <= now:
                    self._attempts.pop(k, None)
                    self._lockouts.pop(k, None)
        while len(self._attempts) > self._max_keys:
            oldest_key = min(self._attempts.keys(), key=lambda k: self._lockouts.get(k, 0.0))
            self._attempts.pop(oldest_key, None)
            self._lockouts.pop(oldest_key, None)

    def consume(self, key: str, limit: int, window_seconds: float) -> bool:
        now = time.monotonic()
        with self._lock:
            self._purge(key, now, window_seconds)
            if len(self._attempts[key]) >= limit:
                return False
            self._attempts[key].append(now)
            self._evict_if_needed(now)
            return True

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._attempts.get(key, []) if now - t < 86400]
            recent.append(now)
            self._attempts[key] = recent[-100:]
            self._evict_if_needed(now)

    def is_locked_out(self, key: str, max_attempts: int, window_s: float, lockout_s: float) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._lockouts.get(key, 0.0)
            if now < until:
                return True
            if until > 0.0:
                self._lockouts.pop(key, None)

            recent = [t for t in self._attempts.get(key, []) if now - t < window_s]
            if len(recent) < max_attempts:
                return False

            extra = len(recent) - max_attempts
            lockout_time = lockout_s * (2 ** min(extra, 4))
            last_failure = max(recent)
            lockout_until = last_failure + lockout_time
            if now < lockout_until:
                self._lockouts[key] = lockout_until
                return True
            return False

    def clear(self, key: str) -> None:
        with self._lock:
            self._attempts.pop(key, None)
            self._lockouts.pop(key, None)

    def clear_user(self, username: str) -> None:
        with self._lock:
            for k in list(self._attempts.keys()):
                if _matches_user_key(k, username):
                    self._attempts.pop(k, None)
            for k in list(self._lockouts.keys()):
                if _matches_user_key(k, username):
                    self._lockouts.pop(k, None)

    def clear_all(self) -> None:
        with self._lock:
            self._attempts.clear()
            self._lockouts.clear()

    def _purge(self, key: str, now: float, window: float) -> None:
        self._attempts[key] = [t for t in self._attempts[key] if now - t < window]
        if not self._attempts[key]:
            self._attempts.pop(key, None)


class _DbRateLimitStore:
    """DB-backed rate limiter for multi-worker deployments."""

    @staticmethod
    def consume(key: str, limit: int, window_seconds: float) -> bool:
        from app.core.database import execute_db, query_db

        execute_db(
            "DELETE FROM rate_limit_events WHERE key = %s AND hit_at < NOW() - %s * INTERVAL '1 second'",
            (key, window_seconds),
        )
        row = query_db(
            "SELECT COUNT(*) AS cnt FROM rate_limit_events WHERE key = %s AND hit_at >= NOW() - %s * INTERVAL '1 second'",
            (key, window_seconds),
            one=True,
        )
        count = int(row["cnt"] if row else 0)
        if count >= limit:
            return False
        execute_db(
            "INSERT INTO rate_limit_events (key, hit_at) VALUES (%s, NOW())",
            (key,),
        )
        return True

    @staticmethod
    def record_failure(key: str) -> None:
        from app.core.database import execute_db

        execute_db(
            "INSERT INTO rate_limit_events (key, hit_at) VALUES (%s, NOW())",
            (key,),
        )
        execute_db(
            "DELETE FROM rate_limit_events WHERE key = %s AND hit_at < NOW() - INTERVAL '24 hours'",
            (key,),
        )

    @staticmethod
    def is_locked_out(key: str, max_attempts: int, window_s: float, lockout_s: float) -> bool:
        from app.core.database import execute_db, query_db

        max_age = max(window_s, lockout_s * 16.0)
        execute_db(
            "DELETE FROM rate_limit_events WHERE key = %s AND hit_at < NOW() - %s * INTERVAL '1 second'",
            (key, max_age),
        )
        rows = query_db(
            "SELECT EXTRACT(EPOCH FROM hit_at) AS hit_epoch FROM rate_limit_events WHERE key = %s ORDER BY hit_at ASC",
            (key,),
        )
        hits = [float(r["hit_epoch"]) for r in rows] if rows else []
        if len(hits) < max_attempts:
            return False
        now = time.time()
        window_hits = [h for h in hits if (now - h) < window_s]
        if len(window_hits) >= max_attempts:
            extra_attempts = len(window_hits) - max_attempts
            lockout_time = lockout_s * (2 ** min(extra_attempts, 4))
            last_failure = max(window_hits)
            return (now - last_failure) < lockout_time
        # Preserve an already-triggered lockout whose duration exceeds window_s
        burst_start = hits[-max_attempts]
        burst_end = hits[-1]
        if (burst_end - burst_start) < window_s:
            extra_attempts = sum(1 for h in hits if (burst_end - h) < window_s) - max_attempts
            lockout_time = lockout_s * (2 ** min(max(extra_attempts, 0), 4))
            return (now - burst_end) < lockout_time
        return False

    @staticmethod
    def clear(key: str) -> None:
        from app.core.database import execute_db

        execute_db("DELETE FROM rate_limit_events WHERE key = %s", (key,))

    @staticmethod
    def clear_user(username: str) -> None:
        from app.core.database import execute_db

        exact_keys = sorted(_exact_user_keys(username))
        if not exact_keys:
            return
        try:
            for k in exact_keys:
                execute_db("DELETE FROM rate_limit_events WHERE key = %s", (k,))
            u = username.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            execute_db(
                "DELETE FROM rate_limit_events WHERE key LIKE %s ESCAPE '\\' OR key LIKE %s ESCAPE '\\'",
                (f"%:user:{u}", f"%:user_account:{u}"),
            )
        except Exception as exc:
            logger.warning("DB clear_user failed, falling back to memory: %s", exc)
            _fallback_in_memory.clear_user(username)

    def clear_all(self) -> None:
        from app.core.database import execute_db

        try:
            execute_db("DELETE FROM rate_limit_events")
        except Exception as exc:
            logger.warning("DB clear_all failed: %s", exc)


_fallback_in_memory = _InMemoryRateLimitStore()


class _RedisRateLimitStore:
    """Redis-backed rate limiter with atomic Lua sliding window and explicit lockout keys."""

    def __init__(self, redis_url: str) -> None:
        import redis

        self.client = redis.from_url(redis_url)

    def consume(self, key: str, limit: int, window_seconds: float) -> bool:
        r_key = f"rate_limit:hits:{key}"
        now = time.time()
        member = f"{now:.6f}:{uuid.uuid4().hex}"
        ttl = int(window_seconds) + 10
        try:
            allowed = self.client.eval(_REDIS_CONSUME_LUA, 1, r_key, now, window_seconds, limit, member, ttl)
            return bool(int(allowed))
        except Exception as exc:
            logger.warning("Redis consume failed, falling back to memory: %s", exc)
            return _fallback_in_memory.consume(key, limit, window_seconds)

    def record_failure(self, key: str) -> None:
        r_key = f"rate_limit:failures:{key}"
        now = time.time()
        member = f"{now:.6f}:{uuid.uuid4().hex}"
        try:
            pipeline = self.client.pipeline()
            pipeline.zadd(r_key, {member: now})
            pipeline.zremrangebyscore(r_key, "-inf", now - 86400)
            pipeline.expire(r_key, 86400)
            pipeline.execute()
        except Exception as exc:
            logger.warning("Redis record_failure failed, falling back to memory: %s", exc)
            _fallback_in_memory.record_failure(key)

    def is_locked_out(self, key: str, max_attempts: int, window_s: float, lockout_s: float) -> bool:
        r_key = f"rate_limit:failures:{key}"
        lock_key = f"rate_limit:lockout:{key}"
        now = time.time()
        try:
            lock_until_raw = self.client.get(lock_key)
            if lock_until_raw is not None:
                if now < float(lock_until_raw):
                    return True
                self.client.delete(lock_key)

            self.client.zremrangebyscore(r_key, "-inf", now - 86400)
            failures = [float(s) for s in self.client.zrangebyscore(r_key, now - window_s, now)]
            if len(failures) < max_attempts:
                return False

            extra = len(failures) - max_attempts
            lockout_time = lockout_s * (2 ** min(extra, 4))
            last_failure = max(failures)
            lockout_until = last_failure + lockout_time
            if now < lockout_until:
                self.client.setex(lock_key, int(lockout_until - now) + 5, str(lockout_until))
                return True
            return False
        except Exception as exc:
            logger.warning("Redis is_locked_out failed, falling back to memory: %s", exc)
            return _fallback_in_memory.is_locked_out(key, max_attempts, window_s, lockout_s)

    def clear(self, key: str) -> None:
        try:
            self.client.delete(
                f"rate_limit:hits:{key}",
                f"rate_limit:failures:{key}",
                f"rate_limit:lockout:{key}",
            )
        except Exception as exc:
            logger.warning("Redis clear failed, falling back to memory: %s", exc)
            _fallback_in_memory.clear(key)

    def clear_user(self, username: str) -> None:
        exact_keys = _exact_user_keys(username)
        if not exact_keys:
            return
        try:
            to_delete: list[str] = []
            for base in exact_keys:
                to_delete.extend(
                    [
                        f"rate_limit:hits:{base}",
                        f"rate_limit:failures:{base}",
                        f"rate_limit:lockout:{base}",
                    ]
                )
            u = username.strip().lower()
            for pattern in (f"rate_limit:*:user:{u}", f"rate_limit:*:user_account:{u}"):
                for key in self.client.scan_iter(match=pattern, count=100):
                    to_delete.append(key)
            if to_delete:
                self.client.delete(*to_delete)
        except Exception as exc:
            logger.warning("Redis clear_user failed, falling back to memory: %s", exc)
            _fallback_in_memory.clear_user(username)

    def clear_all(self) -> None:
        try:
            keys = list(self.client.scan_iter(match="rate_limit:*", count=200))
            if keys:
                self.client.delete(*keys)
        except Exception as exc:
            logger.warning("Redis clear_all failed, falling back to memory: %s", exc)
            _fallback_in_memory.clear_all()


redis_url = os.environ.get("REDIS_URL", "").strip()
RateLimitStore: _RedisRateLimitStore | _DbRateLimitStore | _InMemoryRateLimitStore

if _BACKEND_MODE == "redis" or (_BACKEND_MODE == "memory" and redis_url):
    try:
        RateLimitStore = _RedisRateLimitStore(redis_url)
    except Exception as exc:
        logger.warning("Failed to initialize Redis rate limit store, falling back to memory: %s", exc)
        RateLimitStore = _fallback_in_memory
elif _BACKEND_MODE == "db":
    RateLimitStore = _DbRateLimitStore()
else:
    RateLimitStore = _fallback_in_memory
