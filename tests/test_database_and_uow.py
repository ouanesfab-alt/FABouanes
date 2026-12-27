"""Comprehensive tests for Database layer, Connection pool, and Unit of Work (app/core/database.py & app/core/uow.py)."""
from __future__ import annotations

import asyncio
import sqlite3
from decimal import Decimal
from unittest import mock

import pytest
from sqlalchemy import column, table

from app.core.database import (
    CompatConnection,
    CompatCursor,
    CompatRow,
    DatabaseManager,
    _clean_params,
    _wrap_rows,
    db_manager,
    db_task,
    db_transaction,
    execute_db,
    execute_db_async,
    execute_sa,
    get_setting,
    is_sqlite,
    list_columns,
    postgres_pool_status,
    query_db_async,
    set_setting,
)
from app.core.uow import unit_of_work, with_uow


def test_isolated_connections_close_on_error_without_closing_parent():
    from app.core.request_state import (
        get_request_state, isolated_connection_scope, push_request_state, reset_request_state,
    )

    parent, writer, reader = mock.Mock(), mock.Mock(), mock.Mock()
    token = push_request_state(db=parent, db_tx_depth=1, user={"id": 8})
    try:
        with pytest.raises(RuntimeError, match="notification"):
            with isolated_connection_scope():
                state = get_request_state()
                assert state.db is None and state.read_db is None and state.db_tx_depth == 0
                assert state.user == {"id": 8}
                state.db, state.read_db = writer, reader
                raise RuntimeError("notification")
        writer.close.assert_called_once_with()
        reader.close.assert_called_once_with()
        parent.close.assert_not_called()
        assert get_request_state().db is parent
        assert get_request_state().db_tx_depth == 1
    finally:
        reset_request_state(token)


def test_compat_row():
    row_data = {"id": 1, "name": "Test Item", "price": 10.5}
    row = CompatRow(row_data)

    assert row["id"] == 1
    assert row["name"] == "Test Item"
    assert row[0] == 1
    assert row[1] == "Test Item"
    assert row[2] == 10.5


def test_clean_params():
    params = (1.5, [2.5, "keep"], {"a": 3.5})
    cleaned = _clean_params(params)
    assert cleaned[0] == Decimal("1.5")
    assert cleaned[1][0] == Decimal("2.5")
    assert cleaned[2]["a"] == Decimal("3.5")

    cleaned_tuple = _clean_params((10.25,))
    assert cleaned_tuple == (Decimal("10.25"),)

    assert _clean_params(None) is None
    assert _clean_params(()) == ()


def test_wrap_rows():
    rows = [(1, "Alice"), (2, "Bob")]
    desc = [("id",), ("name",)]
    wrapped = _wrap_rows(rows, desc)
    assert len(wrapped) == 2
    assert wrapped[0]["name"] == "Alice"
    assert wrapped[1][0] == 2

    assert _wrap_rows(rows, None) == rows


def test_compat_cursor():
    mock_cursor = mock.MagicMock()
    mock_cursor.description = [("id",), ("name",)]
    mock_cursor.fetchall.return_value = [(1, "Alice")]
    mock_cursor.fetchone.return_value = (2, "Bob")
    mock_cursor.lastrowid = 123

    compat = CompatCursor(mock_cursor)
    assert compat.lastrowid == 123

    res_all = compat.fetchall()
    assert len(res_all) == 1
    assert res_all[0]["name"] == "Alice"

    res_one = compat.fetchone()
    assert res_one["name"] == "Bob"

    compat.close()
    assert mock_cursor.close.called

    mock_cursor.fetchone.return_value = None
    assert compat.fetchone() is None


def test_compat_connection_methods():
    mock_raw_conn = mock.MagicMock()
    mock_cursor = mock.MagicMock()
    mock_raw_conn.cursor.return_value = mock_cursor

    on_close_called = []
    reconnect_conn = mock.MagicMock()

    conn = CompatConnection(
        mock_raw_conn,
        dialect="postgres",
        on_close=lambda c: on_close_called.append(c),
        reconnect=lambda: reconnect_conn,
    )

    res_cur = conn.execute("SELECT 1")
    assert res_cur is not None
    mock_cursor.execute.assert_called_with("SELECT 1", ())

    conn.executescript("SELECT 1; SELECT 2;")
    assert mock_cursor.execute.call_count >= 2

    conn.commit()
    mock_raw_conn.commit.assert_called_once()
    conn.rollback()
    mock_raw_conn.rollback.assert_called_once()

    conn.close()
    assert len(on_close_called) == 1
    assert conn._closed is True
    conn.close()


def test_compat_connection_reconnect_retry():
    from sqlalchemy.exc import OperationalError

    mock_raw_conn1 = mock.MagicMock()
    mock_cur1 = mock.MagicMock()
    mock_cur1.execute.side_effect = OperationalError("connection lost", None, Exception("Connection closed"))
    mock_raw_conn1.cursor.return_value = mock_cur1

    mock_raw_conn2 = mock.MagicMock()
    mock_cur2 = mock.MagicMock()
    mock_raw_conn2.cursor.return_value = mock_cur2

    conn = CompatConnection(mock_raw_conn1, dialect="postgres", reconnect=lambda: mock_raw_conn2)

    res = conn.execute("SELECT 1")
    assert res is not None
    mock_cur2.execute.assert_called_with("SELECT 1", ())


def test_compat_connection_and_cursor_sqlite(tmp_path):
    db_path = str(tmp_path / "test.db")
    conn = sqlite3.connect(db_path)
    c_conn = CompatConnection(conn)

    c_conn.execute("CREATE TABLE test (id INTEGER PRIMARY KEY, name TEXT)")
    c_conn.commit()

    c_conn.execute("INSERT INTO test VALUES (1, 'alice')")
    c_conn.commit()

    cursor = c_conn.execute("SELECT id, name FROM test ORDER BY id")
    row1 = cursor.fetchone()
    assert row1 is not None

    cursor.close()
    c_conn.close()


def test_db_manager_settings():
    with mock.patch.object(db_manager, "query_db") as mock_query, mock.patch.object(
        db_manager, "execute_db"
    ) as mock_execute:
        mock_query.return_value = {"value": "my_val_456"}

        set_setting("test_key_123", "my_val_456")
        mock_execute.assert_called_once()

        val = get_setting("test_key_123")
        assert val == "my_val_456"


def test_db_manager_settings_error():
    with mock.patch.object(db_manager, "query_db", side_effect=Exception("DB Error")):
        val_default = db_manager.get_setting("missing", "default_val")
        assert val_default == "default_val"


@pytest.mark.integration
@pytest.mark.parametrize("nested", [False, True])
def test_cancelled_transaction_does_not_leak_into_next_commit(nested):
    from app.core.request_state import isolated_connection_scope

    with isolated_connection_scope():
        with db_transaction() as connection:
            connection.execute("CREATE TEMP TABLE IF NOT EXISTS cancellation_probe (id integer)").close()
            connection.execute("TRUNCATE pg_temp.cancellation_probe").close()

        def interrupted():
            with db_transaction() as transaction:
                transaction.execute("INSERT INTO cancellation_probe VALUES (2)").close()
                raise asyncio.CancelledError

        if nested:
            with db_transaction() as outer:
                outer.execute("INSERT INTO cancellation_probe VALUES (1)").close()
                with pytest.raises(asyncio.CancelledError):
                    interrupted()
        else:
            with pytest.raises(asyncio.CancelledError):
                interrupted()
        with db_transaction() as transaction:
            transaction.execute("INSERT INTO cancellation_probe VALUES (3)").close()
            cursor = transaction.execute("SELECT id FROM cancellation_probe ORDER BY id")
            try:
                persisted = [row["id"] for row in cursor.fetchall()]
            finally:
                cursor.close()
            transaction.execute("DROP TABLE pg_temp.cancellation_probe").close()
        assert persisted == ([1, 3] if nested else [3])
        assert db_manager._tx_depth() == 0


def test_db_transaction_and_queries():
    mock_conn = mock.MagicMock()
    mock_cursor = mock.MagicMock()
    mock_cursor.fetchone.return_value = {"id": 1, "name": "Row A"}
    mock_conn.execute.return_value = mock_cursor

    with mock.patch.object(db_manager, "get_write_db", return_value=mock_conn):
        with db_transaction() as tx:
            tx.execute("INSERT INTO dummy VALUES (%s)", ("Row A",))
            cur = tx.execute("SELECT * FROM dummy")
            row = cur.fetchone()
            assert row["name"] == "Row A"


def test_postgres_pool_status():
    mock_pool = mock.MagicMock()
    mock_pool.size.return_value = 10
    mock_pool.checkedin.return_value = 5
    mock_pool.checkedout.return_value = 2
    mock_pool.overflow.return_value = 1

    mock_engine = mock.MagicMock()
    mock_engine.pool = mock_pool

    with mock.patch.object(db_manager, "get_database_engine", return_value=mock_engine):
        status = postgres_pool_status("postgresql://mock")
        assert status["engine"] == "postgres"
        assert status["size"] == 10
        assert status["checkedin"] == 5


def test_list_columns():
    mock_conn = mock.MagicMock()
    mock_cursor = mock.MagicMock()
    mock_cursor.fetchall.return_value = [{"column_name": "id"}, {"column_name": "email"}]
    mock_conn.execute.return_value = mock_cursor

    cols = list_columns(mock_conn, "some_table")
    assert "id" in cols
    assert "email" in cols


def test_explain_query_plan():
    mock_conn = mock.MagicMock()
    mock_cursor = mock.MagicMock()
    mock_cursor.fetchall.return_value = [{"plan": "Explain plan details"}]
    mock_conn.execute.return_value = mock_cursor

    with mock.patch.object(db_manager, "get_db", return_value=mock_conn):
        plan = db_manager.explain_query_plan("SELECT 1")
        assert len(plan) == 1
        assert "plan" in plan[0]


@pytest.mark.asyncio
async def test_db_task_decorator():
    @db_task
    def mock_db_operation(x):
        return x * 2

    assert mock_db_operation(5) == 10
    assert mock_db_operation.sync(5) == 10

    res = await mock_db_operation.async_(5)
    assert res == 10


@pytest.mark.asyncio
async def test_async_query_and_execute():
    with mock.patch.object(db_manager, "query_db", return_value={"res": 1}), mock.patch.object(
        db_manager, "execute_db", return_value=42
    ):
        q_res = await query_db_async("SELECT 1", one=True)
        assert q_res == {"res": 1}

        e_res = await execute_db_async("INSERT INTO dummy VALUES (1)")
        assert e_res == 42


def test_execute_db_sync():
    with mock.patch.object(db_manager, "execute_db", return_value=5) as m_exec:
        res = execute_db("UPDATE test SET x=1", (1,))
        assert res == 5
        m_exec.assert_called_once_with("UPDATE test SET x=1", (1,))


def test_execute_sa_compilation():
    test_table = table("users", column("id"), column("name"))
    query = test_table.update().where(test_table.c.id == 42).values(name="alice")

    with mock.patch("app.core.database.execute_db", return_value=1) as m_exec:
        res = execute_sa(query)
        assert res == 1
        m_exec.assert_called_once()
        args = m_exec.call_args[0]
        assert "UPDATE users" in args[0]


def test_sqlalchemy_url_postgresql():
    mgr = DatabaseManager()
    r = mgr.sqlalchemy_database_url("postgresql://u:p@h/db")
    assert r.startswith("postgresql+pg8000://")
    assert "u:p@h/db" in r


def test_sqlalchemy_url_postgres():
    mgr = DatabaseManager()
    r = mgr.sqlalchemy_database_url("postgres://u:p@h/db")
    assert r.startswith("postgresql+pg8000://")


def test_sqlalchemy_url_other_unchanged():
    mgr = DatabaseManager()
    r = mgr.sqlalchemy_database_url("sqlite:///test.db")
    assert r == "sqlite:///test.db"


def test_guard_pagination_adds_limit():
    mgr = DatabaseManager()
    result = mgr._guard_pagination("SELECT id, name FROM clients")
    assert "LIMIT" in result.upper()

    q_count = "SELECT COUNT(*) FROM clients"
    assert mgr._guard_pagination(q_count) == q_count

    q_insert = "INSERT INTO clients (name) VALUES ('test')"
    assert mgr._guard_pagination(q_insert) == q_insert


def test_invalidate_after_write():
    mgr = DatabaseManager()
    with mock.patch("app.core.database.invalidate_cache_domains") as m:
        mgr._invalidate_after_write("INSERT INTO sales (id) VALUES (1)")
        m.assert_called_once()
        domains = set(m.call_args[0])
        assert "sales" in domains
        assert "dashboard" in domains


def test_env_int_clamping():
    mgr = DatabaseManager()
    assert mgr._env_int("FAB_NONEXISTENT_XYZ_12345", 42, 1, 100) == 42

    with mock.patch.dict("os.environ", {"FAB_CLM_MIN_TEST_XYZ": "0"}):
        assert mgr._env_int("FAB_CLM_MIN_TEST_XYZ", 5, 1, 10) == 1

    with mock.patch.dict("os.environ", {"FAB_CLM_MAX_TEST_XYZ": "999"}):
        assert mgr._env_int("FAB_CLM_MAX_TEST_XYZ", 5, 1, 10) == 10


def test_disabled_performance_logs_never_reach_database_on_shutdown(monkeypatch):
    monkeypatch.setenv("FAB_DISABLE_PERFORMANCE_DB_LOGS", "1")
    manager = DatabaseManager()
    with mock.patch.object(manager, "connect_database") as connect:
        manager._record_performance_event("sql", "SELECT 1", 150.0, "details")
        assert manager.pending_performance_event_count() == 0
        manager.shutdown()
        assert not connect.called
        assert manager.pending_performance_event_count() == 0


@pytest.mark.integration
def test_performance_writer_flushes_once_per_lifecycle(monkeypatch):
    from contextlib import closing
    from threading import Event
    from uuid import uuid4

    from app.core.config import DATABASE_URL

    monkeypatch.delenv("FAB_DISABLE_PERFORMANCE_DB_LOGS", raising=False)
    manager = DatabaseManager()
    manager._slow_sql_threshold_ms = 100
    marker = "SELECT " + uuid4().hex
    delivered = Event()
    write = manager._write_performance_batch

    def observe(batch):
        write(batch)
        delivered.set()

    monkeypatch.setattr(manager, "_write_performance_batch", observe)
    with closing(manager.connect_database(DATABASE_URL)) as connection:
        try:
            for attempt in range(2):
                if attempt:
                    manager.startup()
                delivered.clear()
                manager._record_sql_timing(marker, (), 99)
                manager._record_sql_timing("SELECT * FROM performance_logs", (), 200)
                manager._record_sql_timing(marker, (1, 2), 150 + attempt)
                assert delivered.wait(5)
                manager._record_sql_timing(marker, (), 170 + attempt)
                manager.shutdown()
                manager._record_sql_timing(marker, (), 190)
                assert manager.pending_performance_event_count() == 0
                assert manager._perf_conn is None
            with connection.execute(
                "SELECT kind,elapsed_ms,details FROM performance_logs WHERE name=%s ORDER BY id", (marker,)
            ) as cursor:
                rows = [(row["kind"], row["elapsed_ms"], row["details"]) for row in cursor.fetchall()]
            assert rows == [
                ("sql", 150, "params=2"), ("sql", 170, "params=0"),
                ("sql", 151, "params=2"), ("sql", 171, "params=0"),
            ]
        finally:
            manager.shutdown()
            connection.execute("DELETE FROM performance_logs WHERE name=%s", (marker,)).close()
            connection.commit()


def test_is_sqlite():
    assert isinstance(is_sqlite(), bool)


@pytest.mark.asyncio
async def test_failed_flush_never_dispatches_success_hooks():
    from sqlalchemy.exc import IntegrityError

    from app.core.async_db import get_async_session
    from app.core.models_pkg.clients import Client
    from app.core.uow import register_post_commit_hook

    effects = []
    dependency = get_async_session()
    session = await anext(dependency)
    try:
        register_post_commit_hook(lambda: effects.append("refresh"))
        session.add_all([Client(id=-101, name="Probe A"), Client(id=-101, name="Probe B")])
        with pytest.raises(IntegrityError):
            await session.flush()
        assert not session.is_active
        with pytest.raises(StopAsyncIteration):
            await anext(dependency)
        assert effects == []
    finally:
        await dependency.aclose()


@pytest.mark.asyncio
async def test_failed_session_entry_preserves_outer_commit_hooks():
    from contextlib import asynccontextmanager

    from app.core.uow import register_post_commit_hook

    @asynccontextmanager
    async def unavailable():
        raise ConnectionError("session unavailable")
        yield

    effects = []
    async with unit_of_work():
        register_post_commit_hook(lambda: effects.append("before"))
        with pytest.raises(ConnectionError, match="session unavailable"):
            async with unit_of_work(session_factory=lambda: unavailable):
                pytest.fail("unavailable session yielded")
        register_post_commit_hook(lambda: effects.append("after"))
        assert effects == []
    assert effects == ["before", "after"]


@pytest.mark.asyncio
async def test_unit_of_work_lifecycle():
    fake_session = mock.AsyncMock()
    fake_session.is_active = True
    fake_session.commit = mock.AsyncMock()
    fake_session.rollback = mock.AsyncMock()
    fake_session.close = mock.AsyncMock()

    fake_session_maker = mock.MagicMock()
    fake_session_maker.return_value.__aenter__.return_value = fake_session
    fake_session_maker.return_value.__aexit__.return_value = None

    with mock.patch("app.core.uow.get_async_sessionmaker", return_value=fake_session_maker):
        async with unit_of_work() as session:
            assert session == fake_session

        fake_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_with_uow_decorator():
    fake_session = mock.AsyncMock()
    fake_session.is_active = True
    fake_session.commit = mock.AsyncMock()
    fake_session.rollback = mock.AsyncMock()

    fake_session_maker = mock.MagicMock()
    fake_session_maker.return_value.__aenter__.return_value = fake_session
    fake_session_maker.return_value.__aexit__.return_value = None

    @with_uow
    async def sample_service(x: int, db=None):
        assert db == fake_session
        return x * 10

    with mock.patch("app.core.uow.get_async_sessionmaker", return_value=fake_session_maker):
        res = await sample_service(5)
        assert res == 50


@pytest.mark.asyncio
async def test_uow_skips_post_commit_hooks_when_auto_commit_false():
    from app.core.uow import register_post_commit_hook

    fake_session = mock.AsyncMock()
    fake_session.commit = mock.AsyncMock()
    fake_session.rollback = mock.AsyncMock()
    fake_session_maker = mock.MagicMock()
    fake_session_maker.return_value.__aenter__.return_value = fake_session
    fake_session_maker.return_value.__aexit__.return_value = None

    called = []
    with mock.patch("app.core.uow.get_async_sessionmaker", return_value=fake_session_maker):
        async with unit_of_work(auto_commit=False):
            register_post_commit_hook(lambda: called.append(1))

    assert called == []
    fake_session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_uow_accepts_positional_db():
    sentinel_db = mock.AsyncMock()

    @with_uow
    async def sample_service(x: int, db=None):
        return x, db

    with mock.patch("app.core.uow.get_async_sessionmaker") as mock_maker:
        val, used_db = await sample_service(7, sentinel_db)
        assert val == 7
        assert used_db is sentinel_db
        mock_maker.assert_not_called()


@pytest.mark.asyncio
async def test_execute_post_commit_hooks_accepts_explicit_list():
    from app.core.uow import execute_post_commit_hooks

    ran = []

    async def hook():
        ran.append("ok")

    hooks = [hook]
    await execute_post_commit_hooks(hooks)
    assert ran == ["ok"]
    assert hooks == []


@pytest.mark.integration
def test_real_closed_connection_reopens_for_read():
    from app.core.request_state import isolated_connection_scope

    with isolated_connection_scope():
        connection = db_manager.get_write_db()
        connection.conn.close()
        cursor = connection.execute("SELECT 17 AS recovered")
        try:
            assert cursor.fetchone()["recovered"] == 17
        finally:
            cursor.close()


def test_compat_connection_does_not_reconnect_mid_transaction():
    from sqlalchemy.exc import OperationalError

    from app.core.request_state import ensure_request_state

    mock_raw = mock.MagicMock()
    mock_cur = mock.MagicMock()
    mock_cur.execute.side_effect = OperationalError("SELECT 1", {}, Exception("Connection closed"))
    mock_raw.cursor.return_value = mock_cur
    reconnect = mock.MagicMock()

    state = ensure_request_state()
    prev = getattr(state, "db_tx_depth", 0)
    state.db_tx_depth = 1
    try:
        conn = CompatConnection(mock_raw, reconnect=reconnect)
        with pytest.raises(OperationalError):
            conn.execute("SELECT 1")
        reconnect.assert_not_called()
    finally:
        state.db_tx_depth = prev


def test_production_batch_optional_decimals_preserve_none():
    from app.core.models_pkg.production import ProductionBatch

    batch = ProductionBatch(
        finished_product_id=1,
        output_quantity=10,
        production_cost=100,
        unit_cost=10,
        total_raw_quantity=None,
        waste_quantity=None,
        yield_rate=None,
    )
    assert batch.total_raw_quantity is None
    assert batch.waste_quantity is None
    assert batch.yield_rate is None
