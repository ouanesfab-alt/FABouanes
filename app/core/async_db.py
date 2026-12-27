from __future__ import annotations

import asyncio
import logging
import os
import threading
import weakref
from contextvars import ContextVar
from typing import Any, AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from app.core.config import settings

logger = logging.getLogger("fabouanes.async_db")


def get_async_database_url(database_url: str) -> str:
    """Translates standard postgresql URLs to use the asyncpg driver."""
    url = str(database_url or "").strip()
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    return url


def _safe_int_env(name: str, default: int, *, min_value: int = 1, max_value: int = 1000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return min(max(int(raw), min_value), max_value)
    except ValueError:
        logger.warning("Invalid integer for %s=%r; using default %d", name, raw, default)
        return default


async_database_url = get_async_database_url(settings.database_url)

# Use WeakKeyDictionary for loop-bound engines so closed temporary event loops do not leak pools.
_async_engines: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, AsyncEngine] = weakref.WeakKeyDictionary()
_default_engine: AsyncEngine | None = None
_ENGINES_LOCK = threading.Lock()


def _create_engine_instance() -> AsyncEngine:
    is_termux = "com.termux" in os.environ.get("PREFIX", "") or os.path.exists("/data/data/com.termux")
    default_pool = 5 if is_termux else 10
    url = get_async_database_url(settings.database_url)

    connect_kwargs: dict = {}
    if "asyncpg" in url:
        timeout_ms = _safe_int_env("FAB_PG_STATEMENT_TIMEOUT_MS", 30000, min_value=1000, max_value=600000)
        connect_kwargs["server_settings"] = {
            "timezone": "UTC",
            "work_mem": os.environ.get("FAB_PG_WORK_MEM", "64MB"),
            "statement_timeout": str(timeout_ms),
        }

    return create_async_engine(
        url,
        echo=False,
        future=True,
        pool_pre_ping=True,
        pool_size=_safe_int_env("FAB_PG_POOL_SIZE", default_pool, min_value=1, max_value=100),
        max_overflow=_safe_int_env("FAB_PG_POOL_MAX_OVERFLOW", default_pool, min_value=0, max_value=100),
        pool_recycle=1800,
        connect_args=connect_kwargs,
    )


def get_async_engine() -> AsyncEngine:
    """Returns an AsyncEngine instance specific to the current event loop."""
    global _default_engine
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        with _ENGINES_LOCK:
            if _default_engine is None:
                _default_engine = _create_engine_instance()
            return _default_engine

    with _ENGINES_LOCK:
        engine = _async_engines.get(loop)
        if engine is None:
            engine = _create_engine_instance()
            _async_engines[loop] = engine
        return engine


async def dispose_current_loop_engine() -> None:
    """Disposes only the AsyncEngine bound to the currently running event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _ENGINES_LOCK:
        engine = _async_engines.pop(loop, None)
    if engine is not None:
        try:
            await engine.dispose()
        except Exception as exc:
            logger.warning("Failed to dispose loop AsyncEngine: %s", exc)


async def close_async_engine() -> None:
    """Properly closes and disposes of all global AsyncEngines."""
    global _default_engine
    with _ENGINES_LOCK:
        engines = list(_async_engines.values())
        _async_engines.clear()
        if _default_engine is not None:
            engines.append(_default_engine)
            _default_engine = None
    for engine in engines:
        try:
            await engine.dispose()
        except Exception as exc:
            logger.warning("Failed to dispose AsyncEngine: %s", exc)


_session_options: ContextVar[dict[str, Any] | None] = ContextVar("session_options", default=None)


def get_async_sessionmaker():
    """Returns a sessionmaker bound to the loop-safe AsyncEngine."""
    factory = async_sessionmaker(
        bind=get_async_engine(),
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
    options = _session_options.get()
    if options:
        factory.configure(**options)
    return factory


class LoopBoundSessionLocal:
    """Dynamic sessionmaker that forwards calls to the current loop-safe sessionmaker."""

    def __call__(self, *args, **kwargs):
        return get_async_sessionmaker()(*args, **kwargs)

    def configure(self, **kwargs: Any) -> None:
        """Apply defaults to subsequent sessions in this context, never to unrelated requests."""
        _session_options.set({**(_session_options.get() or {}), **kwargs})


AsyncSessionLocal = LoopBoundSessionLocal()


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency injection session getter for FastAPI endpoints with Unit of Work guarantees."""
    from app.core.uow import _post_commit_hooks, execute_post_commit_hooks
    from app.core.request_state import isolated_connection_scope

    session_local = get_async_sessionmaker()
    async with session_local() as session:
        hooks: list = []
        token = _post_commit_hooks.set(hooks)
        try:
            yield session
            if not session.is_active:
                hooks.clear()
                await session.rollback()
                return
            await session.commit()
            if hooks:
                with isolated_connection_scope():
                    await execute_post_commit_hooks(hooks)
        except BaseException:
            hooks.clear()
            try:
                await session.rollback()
            except Exception as rollback_error:
                logger.warning("Request rollback failed: %s", rollback_error)
            raise
        finally:
            _post_commit_hooks.reset(token)


async def create_db_and_tables():
    """Bootstraps/Creates database tables defined via SQLModel."""
    engine = get_async_engine()
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)


async def query_sql_async(statement_str: str, params: dict | None = None):
    """Executes a raw SQL statement asynchronously using SQLAlchemy 2.0 AsyncSession."""
    from sqlalchemy import text

    if params is not None and not isinstance(params, dict):
        raise TypeError("query_sql_async expects a dict of named parameters for SQLAlchemy 2.0 text().")

    session_local = get_async_sessionmaker()
    async with session_local() as session:
        result = await session.execute(text(statement_str), params or {})
        return result.mappings().all()


async def execute_sql_async(statement_str: str, params: dict | None = None):
    """Executes a raw DML statement asynchronously using SQLAlchemy 2.0 AsyncSession."""
    from sqlalchemy import text

    if params is not None and not isinstance(params, dict):
        raise TypeError("execute_sql_async expects a dict of named parameters for SQLAlchemy 2.0 text().")

    session_local = get_async_sessionmaker()
    async with session_local() as session:
        result = await session.execute(text(statement_str), params or {})
        await session.commit()
        return result.rowcount


async def async_healthcheck() -> bool:
    """Perform a native async connectivity check to the database using AsyncEngine."""
    try:
        from sqlalchemy import text

        engine = get_async_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        import logging

        logging.getLogger("fabouanes").error("Async database healthcheck failed: %s", e)
        return False
