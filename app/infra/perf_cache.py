from __future__ import annotations

import inspect
import logging
import os
from collections import OrderedDict
from threading import RLock
from time import monotonic
from typing import Any, Callable, Hashable, Protocol

from app.core.config import settings

logger = logging.getLogger("fabouanes.cache")

# TTL Constants (seconds)
TTL_STABLE = 3600.0  # 1 hour
TTL_SEMI_STABLE = 300.0  # 5 minutes
TTL_FREQUENT = 30.0  # 30 seconds
TTL_REALTIME = 2.0  # 2 seconds

try:
    _MAX_ENTRIES = max(32, min(10000, int(os.environ.get("FAB_CACHE_MAX_ENTRIES", "512") or "512")))
except (ValueError, TypeError):
    _MAX_ENTRIES = 512


def _safe_int(val: Any) -> int:
    if val is None:
        return 0
    if type(val).__name__ in ("MagicMock", "Mock", "AsyncMock"):
        return 0
    try:
        return int(val)
    except (ValueError, TypeError):
        return 0


class CacheBackend(Protocol):
    def bump_cache_generation(self) -> int: ...
    def cache_generation(self) -> int: ...
    def get(self, key: tuple[Hashable, ...]) -> Any: ...
    def set(
        self, key: tuple[Hashable, ...], value: Any, ttl: float, fingerprint: str, tags: tuple[str, ...] = ()
    ) -> None: ...
    def invalidate_domains(self, *domains: str) -> int: ...
    def entry_count(self) -> int: ...
    def clear(self) -> None: ...


# --- InMemoryCache Implementation ---


class InMemoryCache(CacheBackend):
    def __init__(self) -> None:
        self._cache: OrderedDict[tuple[Hashable, ...], dict[str, Any]] = OrderedDict()
        self._lock = RLock()
        self._global_version = 0
        self._domain_versions: dict[str, int] = {}

    def _get_domain_version(self, domain: str) -> int:
        with self._lock:
            return self._global_version + self._domain_versions.get(domain, 0)

    def bump_cache_generation(self) -> int:
        with self._lock:
            self._global_version += 1
            return self._global_version

    def cache_generation(self) -> int:
        with self._lock:
            return self._global_version

    def get(self, key: tuple[Hashable, ...]) -> Any:
        now = monotonic()
        domain = str(key[0]) if key else ""
        version = self._get_domain_version(domain)
        fingerprint = f"v:{version}"
        with self._lock:
            entry = self._cache.get(key)
            if entry and entry["expires_at"] > now and entry["fingerprint"] == fingerprint:
                self._cache.move_to_end(key)
                return entry["value"]
        return None

    def set(
        self,
        key: tuple[Hashable, ...],
        value: Any,
        ttl: float,
        fingerprint: str,
        tags: tuple[str, ...] = (),
    ) -> None:
        now = monotonic()
        domain = str(key[0]) if key else ""

        v_param = None
        if fingerprint and fingerprint.startswith("v:"):
            try:
                v_param = int(fingerprint.split(":")[1])
            except ValueError:
                pass

        if inspect.iscoroutine(value) or inspect.isawaitable(value):
            logger.warning("Refusing to store un-awaited coroutine in cache for key %s", key)
            return

        with self._lock:
            current_version = self._global_version + self._domain_versions.get(domain, 0)
            if v_param is not None and v_param < current_version:
                # Stale snapshot computed before a concurrent invalidation; do not overwrite cache.
                return
            if v_param is not None and v_param != current_version:
                target_fingerprint = fingerprint
            else:
                target_fingerprint = f"v:{current_version}"
            self._cache[key] = {
                "expires_at": now + max(0.5, float(ttl or 0)),
                "fingerprint": target_fingerprint,
                "value": value,
                "tags": set(tags) if tags else set(),
            }
            self._cache.move_to_end(key)
            while len(self._cache) > _MAX_ENTRIES:
                self._cache.popitem(last=False)

    def invalidate_domains(self, *domains: str) -> int:
        removed = 0
        with self._lock:
            for domain in domains:
                prefix = str(domain or "").strip()
                if not prefix:
                    continue
                self._domain_versions[prefix] = self._domain_versions.get(prefix, 0) + 1
                keys_to_remove = []
                for k, entry in list(self._cache.items()):
                    if not k:
                        continue
                    first_part = str(k[0])
                    matches = (
                        first_part == prefix
                        or first_part.startswith(prefix + ":")
                        or first_part.startswith(prefix + "_")
                    )
                    if not matches and len(k) > 1:
                        matches = any(str(part) == prefix for part in k)
                    if not matches and entry and "tags" in entry:
                        matches = prefix in entry["tags"]
                    if matches:
                        keys_to_remove.append(k)
                for key in keys_to_remove:
                    self._cache.pop(key, None)
                    removed += 1
        return removed

    def invalidate_keys(self, *keys: tuple[Hashable, ...]) -> int:
        removed = 0
        with self._lock:
            for key in keys:
                if self._cache.pop(key, None) is not None:
                    removed += 1
        return removed

    def clear(self) -> None:
        with self._lock:
            self._global_version += 1
            self._cache.clear()

    def entry_count(self) -> int:
        with self._lock:
            return len(self._cache)


# --- RedisCache and HybridCache for test/mock compatibility ---


def _cache_dependencies(domain: str, tags: tuple[str, ...]) -> set[str]:
    return {*tags, *(domain[:index] for index, char in enumerate(domain) if index and char in ":_")}


class RedisCache(CacheBackend):
    def __init__(self, redis_url: str):
        import redis

        self.client = redis.from_url(redis_url)
        self.prefix = "fabouanes:cache:"
        self.gen_key = "fabouanes:cache_generation"
        self.domain_hash_key = "fabouanes:cache_generations"

    def _redis_key(self, key: tuple[Hashable, ...]) -> str:
        return self.prefix + ":".join(str(k) for k in key)

    def _read_domain_version(self, domain: str) -> int:
        global_version = self.client.get(self.gen_key)
        domain_version = self.client.hget(self.domain_hash_key, domain)
        return _safe_int(global_version) + _safe_int(domain_version)

    def _get_domain_version(self, domain: str) -> int:
        try:
            return self._read_domain_version(domain)
        except Exception:
            return 0

    def bump_cache_generation(self) -> int:
        try:
            return self.client.incr(self.gen_key)
        except Exception:
            return 1

    def cache_generation(self) -> int:
        try:
            val = self.client.get(self.gen_key)
            return _safe_int(val)
        except Exception:
            return 0

    def get(self, key: tuple[Hashable, ...]) -> Any:
        entry = self.get_entry(key)
        return entry["value"] if entry else None

    def _dependency_versions(self, domain: str, tags: tuple[str, ...]) -> dict[str, int]:
        names = sorted(_cache_dependencies(domain, tags) - {domain})
        if not names:
            return {}
        values = self.client.hmget(self.domain_hash_key, names)
        return {name: _safe_int(value) for name, value in zip(names, values, strict=True)}

    def get_entry(self, key: tuple[Hashable, ...]) -> dict[str, Any] | None:
        try:
            import json

            r_key = self._redis_key(key)
            data = self.client.get(r_key)
            if data:
                raw = data.decode("utf-8") if isinstance(data, bytes) else data
                entry = json.loads(raw)
                domain = str(key[0]) if key else ""
                gen = self._read_domain_version(domain)
                tags = tuple(entry.get("tags", ()))
                if (entry.get("fingerprint") == f"v:{gen}"
                        and entry.get("dependencies", {}) == self._dependency_versions(domain, tags)):
                    entry["remaining_ms"] = self.client.pttl(r_key)
                    return entry
            return None
        except Exception:
            return None

    def set(
        self,
        key: tuple[Hashable, ...],
        value: Any,
        ttl: float,
        fingerprint: str,
        tags: tuple[str, ...] = (),
    ) -> None:
        try:
            import json

            r_key = self._redis_key(key)
            domain = str(key[0]) if key else ""
            current_gen = self._read_domain_version(domain)
            v_param = None
            if fingerprint and fingerprint.startswith("v:"):
                try:
                    v_param = int(fingerprint.split(":")[1])
                except ValueError as exc:
                    logger.debug("RedisCache invalid fingerprint %r: %s", fingerprint, exc)
            if v_param is not None and v_param < current_gen:
                return
            if v_param is not None and v_param != current_gen:
                target_fingerprint = fingerprint
            else:
                target_fingerprint = f"v:{current_gen}"
            entry: dict[str, Any] = {"fingerprint": target_fingerprint, "value": value}
            entry["dependencies"] = self._dependency_versions(domain, tags)
            if tags:
                entry["tags"] = list(tags)
            self.client.setex(r_key, max(1, int(ttl)), json.dumps(entry))
        except Exception as exc:
            logger.debug("RedisCache.set failed: %s", exc)

    def invalidate_domains(self, *domains: str) -> int:
        try:
            for domain in domains:
                self.client.hincrby(self.domain_hash_key, domain, 1)
        except Exception as exc:
            logger.debug("RedisCache.invalidate_domains failed: %s", exc)
        return len(domains)

    def invalidate_keys(self, *keys: tuple[Hashable, ...]) -> int:
        if not keys:
            return 0
        try:
            r_keys = [self._redis_key(k) for k in keys]
            return int(self.client.delete(*r_keys) or 0)
        except Exception as exc:
            logger.debug("RedisCache.invalidate_keys failed: %s", exc)
            return 0

    def clear(self) -> None:
        try:
            self.client.incr(self.gen_key)
            keys = self.client.keys(self.prefix + "*")
            if keys:
                self.client.delete(*keys)
        except Exception as exc:
            logger.debug("RedisCache.clear failed: %s", exc)

    def entry_count(self) -> int:
        try:
            return len(self.client.keys(self.prefix + "*"))
        except Exception:
            return 0


class HybridCache(CacheBackend):
    def __init__(self, redis_url: str):
        self.l1 = InMemoryCache()
        self.l2 = RedisCache(redis_url)
        self.invalidate_channel = "fabouanes:cache_invalidate"

    def _start_invalidation_listener(self):
        pass

    def bump_cache_generation(self) -> int:
        self.l1.clear()
        try:
            return self.l2.bump_cache_generation()
        except Exception:
            return 1

    def cache_generation(self) -> int:
        try:
            return self.l2.cache_generation()
        except Exception:
            return 0

    def get(self, key: tuple[Hashable, ...]) -> Any:
        val = self.l1.get(key)
        if val is not None:
            return val
        try:
            domain = str(key[0]) if key else ""
            version = self.l1._get_domain_version(domain)
            started = monotonic()
            entry = self.l2.get_entry(key)
            if entry is not None:
                remaining = entry["remaining_ms"]
                if isinstance(remaining, int):
                    ttl = min(30.0, remaining / 1000 - (monotonic() - started))
                    if ttl >= 0.5:
                        self.l1.set(key, entry["value"], ttl, f"v:{version}", tags=tuple(entry.get("tags", ())))
                return entry["value"]
        except Exception as exc:
            logger.debug("HybridCache.get L2 fallback failed: %s", exc)
        return None

    def set(
        self,
        key: tuple[Hashable, ...],
        value: Any,
        ttl: float,
        fingerprint: str,
        tags: tuple[str, ...] = (),
    ) -> None:
        domain = str(key[0]) if key else ""
        version = self.l1._get_domain_version(domain)
        if fingerprint != f"v:{self.l2._get_domain_version(domain)}":
            return
        self.l1.set(key, value, ttl, f"v:{version}", tags=tags)
        try:
            try:
                self.l2.set(key, value, ttl, fingerprint, tags=tags)
            except TypeError:
                self.l2.set(key, value, ttl, fingerprint)
        except Exception as exc:
            logger.debug("HybridCache.set L2 failed: %s", exc)

    def invalidate_domains(self, *domains: str) -> int:
        removed = self.l1.invalidate_domains(*domains)
        try:
            self.l2.invalidate_domains(*domains)
        except Exception as exc:
            logger.debug("HybridCache.invalidate_domains L2 failed: %s", exc)
        return removed

    def invalidate_keys(self, *keys: tuple[Hashable, ...]) -> int:
        removed = self.l1.invalidate_keys(*keys)
        try:
            self.l2.invalidate_keys(*keys)
        except Exception as exc:
            logger.debug("HybridCache.invalidate_keys L2 failed: %s", exc)
        return removed

    def entry_count(self) -> int:
        return self.l1.entry_count()

    def clear(self) -> None:
        self.l1.clear()
        try:
            self.l2.clear()
        except Exception as exc:
            logger.debug("HybridCache.clear L2 failed: %s", exc)


def _mask_redis_url(raw_url: str) -> str:
    try:
        from urllib.parse import urlparse

        p = urlparse(raw_url)
        host = p.hostname or "localhost"
        port = f":{p.port}" if p.port else ""
        return f"{p.scheme}://{host}{port}{p.path}"
    except Exception:
        return "redis://***"


def _initialize_backend() -> CacheBackend:
    url = settings.redis_url
    if url:
        try:
            logger.info("Initializing HybridCache with Redis: %s", _mask_redis_url(url))
            return HybridCache(url)
        except Exception as e:
            logger.warning("Failed to initialize HybridCache: %s. Falling back to InMemoryCache.", e)
    return InMemoryCache()


_BACKEND = _initialize_backend()


# --- Public API ---


def bump_cache_generation() -> int:
    gen = _BACKEND.bump_cache_generation()
    try:
        from app.core.events import DomainEvent, emit

        emit(DomainEvent("invalidate", "all_cache", source="cache"))
    except Exception as exc:
        logger.debug("Failed to emit all_cache invalidation event: %s", exc)
    return gen


def cache_generation() -> int:
    return _BACKEND.cache_generation()


def _snapshot_domain_versions(domain: str, tags: tuple[str, ...] = ()) -> tuple[int, dict[str, int]]:
    global_ver = cache_generation()
    names = {domain} | _cache_dependencies(domain, tags)
    get_ver = getattr(_BACKEND, "_get_domain_version", None)
    if callable(get_ver):
        versions = {name: int(get_ver(name)) for name in names if name}
    elif hasattr(_BACKEND, "l2") and callable(getattr(_BACKEND.l2, "_get_domain_version", None)):
        versions = {name: int(_BACKEND.l2._get_domain_version(name)) for name in names if name}
    else:
        versions = {name: global_ver for name in names if name}
    return global_ver, versions


def cached_result(
    key_parts: tuple[Hashable, ...],
    builder: Callable[[], Any],
    *,
    ttl_seconds: float = 5.0,
    tags: tuple[str, ...] = (),
) -> Any:
    cache_key = tuple(key_parts)
    val = _BACKEND.get(cache_key)
    if val is not None:
        return val

    domain = str(cache_key[0]) if cache_key else ""
    before_global, before_versions = _snapshot_domain_versions(domain, tags)
    value = builder()
    after_global, after_versions = _snapshot_domain_versions(domain, tags)
    if after_global != before_global or after_versions != before_versions:
        return value
    fingerprint = f"v:{before_versions.get(domain, before_global)}"
    try:
        _BACKEND.set(cache_key, value, ttl_seconds, fingerprint, tags=tags)
    except TypeError:
        _BACKEND.set(cache_key, value, ttl_seconds, fingerprint)
    return value


async def async_cached_result(
    key_parts: tuple[Hashable, ...],
    builder: Callable[[], Any],
    *,
    ttl_seconds: float = 5.0,
    tags: tuple[str, ...] = (),
) -> Any:
    cache_key = tuple(key_parts)
    val = _BACKEND.get(cache_key)
    if val is not None and not inspect.iscoroutine(val) and not inspect.isawaitable(val):
        return val

    domain = str(cache_key[0]) if cache_key else ""
    before_global, before_versions = _snapshot_domain_versions(domain, tags)
    if inspect.iscoroutinefunction(builder):
        value = await builder()
    else:
        value = builder()
        if inspect.isawaitable(value):
            value = await value

    if not inspect.iscoroutine(value) and not inspect.isawaitable(value):
        after_global, after_versions = _snapshot_domain_versions(domain, tags)
        if after_global != before_global or after_versions != before_versions:
            return value
        fingerprint = f"v:{before_versions.get(domain, before_global)}"
        try:
            _BACKEND.set(cache_key, value, ttl_seconds, fingerprint, tags=tags)
        except TypeError:
            _BACKEND.set(cache_key, value, ttl_seconds, fingerprint)
    return value


def invalidate_cache_domain(domain: str) -> int:
    removed = _BACKEND.invalidate_domains(domain)
    try:
        from app.core.events import DomainEvent, emit

        emit(DomainEvent("invalidate", "cache", extra={"domains": [domain]}, source="cache"))
    except Exception as exc:
        logger.debug("Failed to emit cache invalidation event for %s: %s", domain, exc)
    return removed


def invalidate_cache_domains(*domains: str) -> int:
    removed = _BACKEND.invalidate_domains(*domains)
    try:
        from app.core.events import DomainEvent, emit

        emit(DomainEvent("invalidate", "cache", extra={"domains": list(domains)}, source="cache"))
    except Exception as exc:
        logger.debug("Failed to emit cache invalidation event for %s: %s", domains, exc)
    return removed


def invalidate_cache_tags(*tags: str) -> int:
    """Invalidation chirurgicale par tags/domaines métier."""
    return invalidate_cache_domains(*tags)


def cache_entry_count() -> int:
    return _BACKEND.entry_count()


def clear_cache() -> None:
    _BACKEND.clear()


def get_cached(key: tuple[Hashable, ...]) -> Any:
    """Direct cache read (mainly for testing)."""
    return _BACKEND.get(key)


def set_cached(key: tuple[Hashable, ...], value: Any, *, ttl: float = 30.0, domain: str = "") -> None:
    """Direct cache write (mainly for testing)."""
    domain_name = str(key[0]) if key else domain
    generation, versions = _snapshot_domain_versions(domain_name)
    fingerprint = f"v:{versions.get(domain_name, generation)}"
    _BACKEND.set(key, value, ttl, fingerprint)


async def warm_cache() -> None:
    """Pre-load critical dashboard data, activity lists, and system status into RAM cache at startup.

    Eliminates cold-start latency on first request for all primary routes.
    """
    from app.core.request_state import isolated_connection_scope

    with isolated_connection_scope():
        await _warm_cache()


async def _warm_cache() -> None:
    logger.info("RAM Cache warming started …")
    try:
        from datetime import date

        from app.modules.reports.repository import (
            get_dashboard_snapshot,
            get_kpis_for_date,
        )
        from app.modules.admin.activity_service import (
            list_activity_actions,
            list_activity_entity_types,
        )
        from app.modules.admin.system_service import get_system_status

        today = date.today().isoformat()
        await get_dashboard_snapshot(today)
        await get_kpis_for_date(today)
        await list_activity_actions()
        await list_activity_entity_types()
        await get_system_status()
        logger.info(
            "RAM Cache warming completed — dashboard, activity & system metrics pre-loaded in memory (%d entries)",
            cache_entry_count(),
        )
    except Exception:
        logger.warning("Cache warming failed (non-critical, app will still work)", exc_info=True)


def invalidate_client_cache(client_id: int) -> None:
    """
    Invalide uniquement les clés de cache liées à un client précis.
    """
    keys_to_delete = [
        ("client_detail", client_id),
        ("client_history", client_id),
        ("client_account", client_id),
        ("client_detail_context", client_id),
        ("client_history_context", client_id),
    ]

    # Safe across InMemoryCache, RedisCache, and HybridCache without wiping unrelated L2 domains
    if hasattr(_BACKEND, "invalidate_keys"):
        try:
            _BACKEND.invalidate_keys(*keys_to_delete)
        except Exception as exc:
            logger.debug("Failed invalidating cache keys for client %s: %s", client_id, exc)
    elif hasattr(_BACKEND, "l1") and hasattr(_BACKEND.l1, "_lock"):
        with _BACKEND.l1._lock:
            for key in keys_to_delete:
                _BACKEND.l1._cache.pop(key, None)
    elif hasattr(_BACKEND, "_lock") and hasattr(_BACKEND, "_cache"):
        with _BACKEND._lock:
            for key in keys_to_delete:
                _BACKEND._cache.pop(key, None)
    else:
        try:
            _BACKEND.invalidate_domains("client_detail", "client_history", "client_account")
        except Exception as exc:
            logger.debug("Failed invalidating cache domains for client %s: %s", client_id, exc)

    try:
        from app.core.events import DomainEvent, emit

        emit(DomainEvent("invalidate", "client_cache", extra={"client_id": client_id}, source="cache"))
    except Exception as exc:
        logger.debug("Failed emitting client_cache invalidation event: %s", exc)


def cache_remember(domain: str, key_str: str, builder: Callable[[], Any], ttl: float = 30.0) -> Any:
    """Convenience alias for memoizing results in the in-memory cache."""
    if inspect.iscoroutinefunction(builder):
        raise ValueError("Use async_cached_result or await builder() for coroutines.")
    return cached_result((domain, key_str), builder, ttl_seconds=ttl)
