import asyncio
import weakref
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core import async_db, uow
from app.core.request_state import ensure_request_state, isolated_connection_scope


class Ledger(DeclarativeBase):
    pass


class Invoice(Ledger):
    __tablename__ = "qa_invoices"
    __table_args__ = {"prefixes": ["TEMPORARY"]}

    id: Mapped[int] = mapped_column(primary_key=True)
    due: Mapped[int]


@pytest.fixture(autouse=True)
def isolated_engines(monkeypatch):
    monkeypatch.setattr(async_db, "_async_engines", weakref.WeakKeyDictionary())
    monkeypatch.setattr(async_db, "_default_engine", None)
    monkeypatch.setattr(uow, "_background_tasks", set())
    monkeypatch.setenv("FAB_PG_POOL_SIZE", "1")
    monkeypatch.setenv("FAB_PG_POOL_MAX_OVERFLOW", "0")
    token = uow._post_commit_hooks.set(None)
    try:
        yield
    finally:
        uow._post_commit_hooks.reset(token)


@pytest_asyncio.fixture
async def ledger(monkeypatch):
    monkeypatch.setattr(async_db, "SQLModel", Ledger)
    try:
        await async_db.create_db_and_tables()
        rows = await async_db.execute_sql_async(
            "INSERT INTO qa_invoices (id, due) VALUES (:invoice, :due)", {"invoice": 1, "due": 90}
        )
        assert rows == 1
        yield
    finally:
        await async_db.dispose_current_loop_engine()


async def outstanding():
    rows = await async_db.query_sql_async("SELECT due FROM qa_invoices WHERE id=:invoice", {"invoice": 1})
    return rows[0]["due"]


def test_urls_pool_limits_and_default_engine(monkeypatch, app_caplog):
    assert async_db.get_async_database_url(" postgres://localhost/erp ") == "postgresql+asyncpg://localhost/erp"
    assert async_db.get_async_database_url("sqlite://") == "sqlite://"
    monkeypatch.setenv("FAB_PG_POOL_SIZE", "bad")
    assert async_db._safe_int_env("FAB_PG_POOL_SIZE", 3) == 3
    assert "Invalid integer" in app_caplog.text
    monkeypatch.setenv("FAB_PG_POOL_SIZE", "999")
    assert async_db._safe_int_env("FAB_PG_POOL_SIZE", 3, max_value=10) == 10
    engine = async_db.get_async_engine()
    assert async_db.get_async_engine() is engine
    asyncio.run(async_db.close_async_engine())
    assert async_db._default_engine is None


@pytest.mark.asyncio
async def test_loop_disposal_and_health_failures(monkeypatch, app_caplog):
    loop = asyncio.get_running_loop()
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "get_running_loop", Mock(side_effect=RuntimeError()))
        await async_db.dispose_current_loop_engine()
    failed = Mock()
    failed.connect.side_effect = OSError("network down")
    failed.dispose = AsyncMock(side_effect=OSError("pool broken"))
    async_db._async_engines[loop] = failed
    assert not await async_db.async_healthcheck()
    await async_db.dispose_current_loop_engine()
    assert loop not in async_db._async_engines
    async_db._async_engines[loop] = failed
    await async_db.close_async_engine()
    assert failed.dispose.await_count == 2
    assert "network down" in app_caplog.text and "Failed to dispose loop" in app_caplog.text
    assert "Failed to dispose AsyncEngine" in app_caplog.text


@pytest.mark.asyncio
async def test_session_configuration_survives_factory_lookup(ledger):
    assert await async_db.async_healthcheck()
    async_db.AsyncSessionLocal.configure(info={"ledger": "receivables"})
    async with async_db.AsyncSessionLocal() as session:
        assert session.info["ledger"] == "receivables"
        assert await session.scalar(text("SHOW TIME ZONE")) == "UTC"


@pytest.mark.asyncio
async def test_reject_positional_parameters():
    for operation in (async_db.query_sql_async, async_db.execute_sql_async):
        with pytest.raises(TypeError, match="named parameters"):
            await operation("SELECT :invoice", (1,))


@pytest.mark.asyncio
async def test_locked_payment_refresh_and_borrowed_session(ledger):
    receipts = []

    @uow.with_uow
    async def pay(amount: int, db: AsyncSession | None = None):
        assert db is not None
        async with uow.unit_of_work(db) as borrowed:
            assert borrowed is db
            invoice = await uow.load_for_update(borrowed, Invoice, 1)
            assert invoice is not None
            invoice.due -= amount
            uow.register_post_commit_hook(lambda: receipts.append(amount))

    async with uow.unit_of_work() as session:
        cached = await session.get(Invoice, 1)
        assert cached is not None
        await session.execute(text("UPDATE qa_invoices SET due=80 WHERE id=1"))
        assert cached.due == 90
        await pay(20, session)
        assert cached.due == 60
        await pay(10, db=session)
        assert cached.due == 50 and receipts == []
        assert await uow.load_for_update(session, Invoice, 99) is None
    assert receipts == [20, 10] and await outstanding() == 50
    await pay(5)
    assert receipts == [20, 10, 5] and await outstanding() == 45


@pytest.mark.asyncio
async def test_request_commit_hooks_see_persisted_balance_in_isolated_scope(ledger):
    events = []

    async def notify():
        assert ensure_request_state().db is None
        events.append(await outstanding())

    with isolated_connection_scope():
        original = ensure_request_state()
        original.db = Mock()
        dependency = async_db.get_async_session()
        session = await anext(dependency)
        await session.execute(text("UPDATE qa_invoices SET due=35"))
        uow.register_post_commit_hook(Mock(side_effect=OSError("printer offline")))
        uow.register_post_commit_hook(lambda: notify())
        uow.register_post_commit_hook(notify)
        assert not events
        with pytest.raises(StopAsyncIteration):
            await anext(dependency)
        assert ensure_request_state() is original
    assert events == [35, 35]
    assert uow._post_commit_hooks.get() is None


@pytest.mark.asyncio
async def test_inactive_request_and_cancellation_discard_notifications(ledger):
    receipt = Mock()
    dependency = async_db.get_async_session()
    session = await anext(dependency)
    session.add(Invoice(id=1, due=100))
    uow.register_post_commit_hook(receipt)
    with pytest.raises(IntegrityError):
        await session.flush()
    assert not session.is_active
    with pytest.raises(StopAsyncIteration):
        await anext(dependency)
    dependency = async_db.get_async_session()
    session = await anext(dependency)
    await session.execute(text("UPDATE qa_invoices SET due=0"))
    uow.register_post_commit_hook(receipt)
    with pytest.raises(asyncio.CancelledError):
        await dependency.athrow(asyncio.CancelledError())
    assert await outstanding() == 90
    receipt.assert_not_called()
    assert uow._post_commit_hooks.get() is None


@pytest.mark.asyncio
async def test_explicit_and_implicit_rollback(ledger):
    receipt = Mock()
    async with uow.unit_of_work() as session:
        await session.execute(text("UPDATE qa_invoices SET due=10"))
        uow.register_post_commit_hook(receipt)
        await uow.rollback_request(session)
    async with uow.unit_of_work(auto_commit=False) as session:
        await session.execute(text("UPDATE qa_invoices SET due=20"))
        uow.register_post_commit_hook(receipt)
    assert await outstanding() == 90
    receipt.assert_not_called()


@pytest.mark.asyncio
async def test_nested_rollback_failure_retains_outer_hook():
    outer = SimpleNamespace(commit=Mock(), close=Mock())
    inner = AsyncMock(spec=AsyncSession)
    inner.__aenter__.return_value = inner
    inner.rollback.side_effect = OSError("inner rollback")
    receipt = Mock()
    async with uow.unit_of_work(session_factory=lambda: outer):
        uow.register_post_commit_hook(receipt)
        with pytest.raises(ValueError, match="sale rejected"):
            async with uow.unit_of_work(session_factory=lambda: lambda: inner):
                uow.register_post_commit_hook(Mock())
                raise ValueError("sale rejected")
        receipt.assert_not_called()
    outer.commit.assert_called_once()
    outer.close.assert_called_once()
    receipt.assert_called_once()
    inner.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_plain_session_cleanup_preserves_commit_failure():
    session = SimpleNamespace(
        commit=AsyncMock(side_effect=ValueError("commit failed")),
        rollback=AsyncMock(side_effect=OSError("rollback failed")),
        close=Mock(side_effect=OSError("close failed")),
    )
    notify = Mock()
    with pytest.raises(ValueError, match="commit failed"):
        async with uow.unit_of_work(session_factory=lambda: session):
            uow.register_post_commit_hook(notify)
    session.rollback.assert_awaited_once()
    session.close.assert_called_once()
    notify.assert_not_called()
    assert uow._post_commit_hooks.get() is None


@pytest.mark.asyncio
async def test_request_rollback_failure_preserves_cancellation(monkeypatch):
    session = AsyncMock(spec=AsyncSession)
    session.__aenter__.return_value = session
    session.rollback.side_effect = OSError("lost connection")
    monkeypatch.setattr(async_db, "get_async_sessionmaker", lambda: lambda: session)
    request = async_db.get_async_session()
    await anext(request)
    with pytest.raises(asyncio.CancelledError):
        await request.athrow(asyncio.CancelledError())
    assert uow._post_commit_hooks.get() is None


def test_hooks_without_event_loop(app_caplog):
    callback = AsyncMock()
    uow.register_post_commit_hook(callback)
    uow.register_post_commit_hook(lambda: callback())
    uow.register_post_commit_hook(Mock(side_effect=OSError("queue offline")))
    callback.assert_not_awaited()
    assert "Skipping async" in app_caplog.text and "Skipping coroutine" in app_caplog.text
    assert "queue offline" in app_caplog.text


@pytest.mark.asyncio
async def test_background_notifications_release_task_references(app_caplog):
    await uow.execute_post_commit_hooks()
    sent = AsyncMock()
    uow.register_post_commit_hook(lambda: sent())
    uow.register_post_commit_hook(AsyncMock(side_effect=OSError("mail offline")))
    assert len(uow._background_tasks) == 2
    await asyncio.gather(*uow._background_tasks, return_exceptions=True)
    sent.assert_awaited_once()
    assert not uow._background_tasks
    assert "mail offline" in app_caplog.text
