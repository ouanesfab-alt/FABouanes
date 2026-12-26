# -*- coding: utf-8 -*-
"""
Unit of Work (UoW) pattern implementation for FABouanes.
Manages transactional boundaries, automatic commit/rollback, and eliminates session leaks.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Callable, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_sessionmaker

logger = logging.getLogger("fabouanes.uow")

_post_commit_hooks: contextvars.ContextVar[list[Callable[..., Any]] | None] = contextvars.ContextVar(
    "post_commit_hooks", default=None
)
# Keep strong references to background tasks so GC cannot cancel them mid-flight.
_background_tasks: set[asyncio.Task[Any]] = set()


def _track_task(task: asyncio.Task[Any]) -> None:
    _background_tasks.add(task)

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        _background_tasks.discard(done_task)
        if not done_task.cancelled():
            exc = done_task.exception()
            if exc is not None:
                logger.warning("Background post-commit task failed: %s", exc)

    task.add_done_callback(_on_done)


def register_post_commit_hook(callback: Callable[..., Any]) -> None:
    """Enregistre une action à exécuter uniquement après le succès de uow.commit()."""
    hooks = _post_commit_hooks.get()
    if hooks is not None:
        hooks.append(callback)
    else:
        _dispatch_hook(callback)


def _dispatch_hook(callback: Callable[..., Any]) -> None:
    try:
        if asyncio.iscoroutinefunction(callback):
            try:
                loop = asyncio.get_running_loop()
                _track_task(loop.create_task(callback()))
            except RuntimeError:
                logger.warning("Skipping async post-commit hook outside a running event loop: %s", callback)
        else:
            res = callback()
            if asyncio.iscoroutine(res):
                try:
                    loop = asyncio.get_running_loop()
                    _track_task(loop.create_task(res))
                except RuntimeError:
                    res.close()
                    logger.warning("Skipping coroutine post-commit hook outside a running event loop: %s", callback)
    except Exception as exc:
        logger.warning("Error executing post-commit action: %s", exc)


async def execute_post_commit_hooks(hooks: list[Callable[..., Any]] | None = None) -> None:
    """Exécute tous les hooks enregistrés pour le cycle UoW courant."""
    target = hooks if hooks is not None else _post_commit_hooks.get()
    if not target:
        return
    current = list(target)
    target.clear()
    for cb in current:
        try:
            if asyncio.iscoroutinefunction(cb):
                await cb()
            else:
                res = cb()
                if asyncio.iscoroutine(res):
                    await res
        except Exception as exc:
            logger.warning("Post-commit action failed: %s", exc)


Model = TypeVar("Model")


async def load_for_update(session: AsyncSession, model: type[Model], row_id: int) -> Model | None:
    """Flush pending changes before replacing cached values with the locked database row."""
    await session.flush()
    statement = select(model).where(model.id == row_id).with_for_update().execution_options(populate_existing=True)
    return (await session.execute(statement)).scalar_one_or_none()


async def rollback_request(session: AsyncSession) -> None:
    hooks = _post_commit_hooks.get()
    if hooks is not None:
        hooks.clear()
    await session.rollback()


@asynccontextmanager
async def unit_of_work(
    db: AsyncSession | None = None,
    *,
    auto_commit: bool = True,
    session_factory: Callable[..., Any] | None = None,
) -> AsyncGenerator[AsyncSession, None]:
    """
    Context manager providing an AsyncSession with Unit of Work guarantees:
    - If `db` is already provided (e.g. from FastAPI Depends(get_async_session)),
      yields `db` directly. The outer caller retains ownership of the session and transaction.
    - If `db` is None, opens a new loop-bound AsyncSession. If no exception occurs and `auto_commit`
      is True, commits all pending changes and executes registered post-commit hooks.
    - Each owning unit_of_work scopes its own hook list so nested failures never clear outer hooks.
    """
    if db is not None:
        yield db
        return

    factory = session_factory or get_async_sessionmaker
    session_maker = factory()
    session_candidate = session_maker() if callable(session_maker) else session_maker

    local_hooks: list[Callable[..., Any]] = []
    token = _post_commit_hooks.set(local_hooks)

    async def _run_maybe_async(fn: Any) -> Any:
        if fn and callable(fn):
            res = fn()
            if asyncio.iscoroutine(res):
                return await res
        return None

    if hasattr(session_candidate, "__aenter__"):
        async with session_candidate as session:
            try:
                yield session
                if auto_commit:
                    await _run_maybe_async(getattr(session, "commit", None))
                    await execute_post_commit_hooks(local_hooks)
            except Exception:
                local_hooks.clear()
                try:
                    await _run_maybe_async(getattr(session, "rollback", None))
                except Exception as rb_exc:
                    logger.debug("UoW rollback failed: %s", rb_exc)
                raise
            finally:
                _post_commit_hooks.reset(token)
        return

    session = session_candidate
    try:
        yield session
        if auto_commit:
            await _run_maybe_async(getattr(session, "commit", None))
            await execute_post_commit_hooks(local_hooks)
    except Exception:
        local_hooks.clear()
        try:
            await _run_maybe_async(getattr(session, "rollback", None))
        except Exception as rb_exc:
            logger.debug("UoW rollback failed: %s", rb_exc)
        raise
    finally:
        _post_commit_hooks.reset(token)
        try:
            await _run_maybe_async(getattr(session, "close", None))
        except Exception as close_exc:
            logger.debug("UoW close failed: %s", close_exc)


def with_uow(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    Decorator for service/repository functions accepting `db: AsyncSession | None = None`.
    Ensures that if `db` is None (passed positionally or by keyword), a new unit_of_work
    session is created, passed, and committed upon successful completion.
    """
    sig = inspect.signature(func)

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = sig.bind_partial(*args, **kwargs)
        if bound.arguments.get("db") is not None:
            return await func(*args, **kwargs)
        async with unit_of_work() as session:
            bound.arguments["db"] = session
            return await func(*bound.args, **bound.kwargs)

    return wrapper
