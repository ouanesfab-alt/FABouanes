import asyncio
import os
import subprocess
import sys
import threading
from contextvars import Context
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest
import sqlglot
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from werkzeug.security import check_password_hash

from app.core import database as db
from app.core.request_state import ensure_request_state, isolated_connection_scope


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.delenv("DATABASE_READ_URL", raising=False)
    monkeypatch.setenv("FAB_DISABLE_PERFORMANCE_DB_LOGS", "1")
    instance = db.DatabaseManager()
    monkeypatch.setattr(db, "db_manager", instance)
    with isolated_connection_scope():
        try:
            yield instance
        finally:
            instance.shutdown()
    for engine in instance._engines.values():
        engine.dispose()


def test_parameter_and_cursor_compatibility(app_caplog):
    assert db._clean_params((1.1,)) == (Decimal("1.1"),)
    assert db._clean_params({"amount": 1.1, "other": None}) == {"amount": Decimal("1.1"), "other": None}
    assert db._clean_params("value") == "value"
    assert db._clean_params([[1.1, "a"], (1.2, 1)]) == [[Decimal("1.1"), "a"], (Decimal("1.2"), 1)]
    raw = Mock(description=None, lastrowid=12)
    raw.fetchall.return_value = [(1,)]
    raw.close.side_effect = OSError("already gone")
    with app_caplog.at_level("DEBUG", logger="fabouanes"), db.CompatCursor(raw) as cursor:
        assert cursor.fetchall() == [(1,)]
        assert cursor.lastrowid == 12
    raw.close.assert_called_once()
    assert "already gone" in app_caplog.text


def test_disconnect_classification(monkeypatch):
    assert not db._is_disconnect_error(ValueError())
    assert db._extract_sqlstate(RuntimeError({"C": "57p01"})) == "57P01"
    assert db._is_disconnect_error(OSError())

    class DriverError(RuntimeError):
        sqlstate = "25p02"

    original = DriverError("connection closed")
    error = OperationalError("SELECT", (), original)
    assert not db._is_disconnect_error(error)
    original.sqlstate = "08006"
    assert db._is_disconnect_error(error)
    original.sqlstate = ""
    monkeypatch.setitem(sys.modules, "pg8000.exceptions", None)
    assert db._is_disconnect_error(error)


def test_reconnect_once_and_closed_connection(manager):
    broken = Mock()
    broken.cursor.return_value.execute.side_effect = BrokenPipeError()
    broken.cursor.return_value.close.side_effect = OSError()
    broken.close.side_effect = OSError()
    replacement = Mock()
    reconnect = Mock(return_value=replacement)
    connection = db.CompatConnection(broken, reconnect=reconnect)
    connection.execute(text("SELECT 1")).close()
    replacement.cursor.return_value.execute.assert_called_once_with("SELECT 1", ())
    reconnect.assert_called_once()
    connection.close()
    connection.close()
    replacement.close.assert_called_once()
    with pytest.raises(RuntimeError, match="ferm"):
        connection.execute("SELECT 2")
    with pytest.raises(RuntimeError, match="indisponible"):
        db.CompatConnection(broken)._reset_postgres_connection()


def test_listener_fallback():
    raw = SimpleNamespace(_usock=Mock(), sock=Mock(), _sock=Mock())
    raw._usock.fileno.side_effect = OSError()
    raw.sock.fileno.return_value = -1
    raw._sock.fileno.return_value = 17
    connection = db.CompatConnection(raw)
    assert db.postgres_listener_fileno(connection) == 17
    raw._sock = None
    assert db.postgres_listener_fileno(connection) is None


def test_script_boundaries_and_cursor_lifetime():
    statement = r"""SELECT E'a\';b', 'it''s;', "a;b", $tag$a;b$tag$"""
    script = f"/* outer /* nested */ ; */ {statement}; -- ignored;\nSELECT 2"
    assert db.split_sql_script(script) == [statement, "SELECT 2"]
    raw = Mock()
    db.CompatConnection(raw).executescript(script)
    assert raw.cursor.return_value.execute.call_args_list == [call(statement, ()), call("SELECT 2", ())]
    assert raw.cursor.return_value.close.call_count == 2
    for invalid in ("/*", "'unfinished", "$tag$unfinished"):
        with pytest.raises(ValueError):
            db.split_sql_script(invalid)


def test_identifier_boundaries():
    db.validate_identifier("public.items")
    for invalid in ("", "items;DROP", "items\n"):
        with pytest.raises(ValueError):
            db.validate_identifier(invalid)


def test_engine_options_and_cleanup(manager, monkeypatch):
    monkeypatch.setenv("FAB_PG_POOL_SIZE", "invalid")
    assert manager._env_int("FAB_PG_POOL_SIZE", 3) == 3
    assert not db.is_sqlite()
    assert db.sqlalchemy_database_url("postgres://host/db") == "postgresql+pg8000://host/db"
    monkeypatch.setitem(sys.modules, "app.core.observability", None)
    engine = db.create_database_engine("sqlite://")
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar() == 10000
        raw = Mock()
        raw.cursor.return_value.execute.side_effect = OSError()
        engine.pool.dispatch.connect(raw, Mock())
        raw.cursor.return_value.close.assert_called_once()
    finally:
        engine.dispose()
    compat = db.connect_database("sqlite://")
    assert compat.execute("SELECT 1").fetchone()[0] == 1
    compat.close()


def test_setup_failure_cleanup_and_termux_retry(manager, monkeypatch):
    monkeypatch.setenv("PREFIX", "/data/com.termux")
    probe = Mock(side_effect=OSError())
    monkeypatch.setattr(subprocess, "run", probe)
    engine = Mock()
    engine.dispose.side_effect = OSError()
    raw = engine.raw_connection.return_value
    raw.close.side_effect = OSError()
    raw.cursor.return_value.execute.side_effect = ConnectionError("closed")
    monkeypatch.setattr(manager, "create_database_engine", Mock(return_value=engine))
    with pytest.raises(RuntimeError, match="closed"):
        db.connect_database("postgres://host/db")
    assert engine.dispose.call_count == raw.close.call_count == 2
    probe.assert_called_once()
    assert probe.call_args.args[0][0] == "pg_ctl"
    with pytest.raises(ConnectionError):
        manager._open_configured_connection(engine, "postgres://host/db")
    assert raw.close.call_count == 3
    engine.raw_connection.side_effect = RuntimeError("28P01")
    with pytest.raises(RuntimeError, match="authentification"):
        db.connect_database("postgres://host/db")
    engine.raw_connection.side_effect = RuntimeError("unexpected failure")
    engine.raw_connection.reset_mock()
    with pytest.raises(RuntimeError, match="unexpected failure"):
        db.connect_database("postgres://host/db")
    assert engine.raw_connection.call_count == 2


def test_missing_database_quotes_name_and_reconnects(manager, monkeypatch):
    admin = MagicMock(dialect=postgresql.dialect())
    create = Mock(return_value=admin)
    monkeypatch.setattr(db, "create_engine", create)
    engine = Mock()
    first = Mock(is_valid=False)
    second = Mock()
    engine.raw_connection.side_effect = [RuntimeError("3D000"), first, second]
    monkeypatch.setattr(manager, "create_database_engine", Mock(return_value=engine))
    connection = db.connect_database("postgres://user:pw@host:5555/order-items")
    create.assert_called_once_with(
        "postgresql+pg8000://user:pw@host:5555/postgres", future=True, isolation_level="AUTOCOMMIT"
    )
    command = admin.connect.return_value.__enter__.return_value.execute.call_args.args[0]
    assert str(command) == 'CREATE DATABASE "order-items"'
    admin.dispose.assert_called_once()
    connection.execute("SELECT 1").close()
    connection.close()
    first.close.assert_called_once()
    second.close.assert_called_once()


def test_postgres_workflow(manager, monkeypatch):
    url = db.settings.database_url
    assert db.healthcheck()
    assert db.get_database_engine(url) is db.get_database_engine(url)
    assert int(db.postgres_pool_status(url)["size"]) >= 1
    connection = db.get_write_db()
    assert db.get_db() is db.get_read_db() is connection
    assert "key" in db.list_columns(connection, "app_settings")
    connection.executescript("""
        CREATE TEMP TABLE qa_items (id serial PRIMARY KEY, label text);
        CREATE TEMP TABLE app_settings (key text PRIMARY KEY, value text, updated_at timestamp);
    """)
    db.set_setting("test", "first")
    db.update_setting("test", "second")
    assert db.get_setting("test") == "second"
    assert db.get_setting("absent", "default") == "default"
    assert db.execute_sa(text("INSERT INTO qa_items(label) VALUES (:label) RETURNING id").bindparams(label="one")) == 1
    assert db.query_sa(text("SELECT label FROM qa_items WHERE id=:key").bindparams(key=1), one=True)["label"] == "one"
    assert db.explain_query_plan("SELECT * FROM qa_items")[0]["QUERY PLAN"]
    with pytest.raises(ValueError), db.db_transaction():
        db.execute_db("DELETE FROM qa_items")
        raise ValueError()
    monkeypatch.setenv("DATABASE_READ_URL", url)
    replica = db.get_read_db()
    assert db.get_read_db() is replica and replica is not connection
    with db.db_transaction() as transaction:
        assert db.get_read_db() is transaction is connection
        with db.db_transaction():
            assert db.execute_db("INSERT INTO qa_items(label) VALUES ('two')") == 2
        with pytest.raises(ValueError):
            with db.db_transaction():
                db.execute_db("DELETE FROM qa_items")
                raise ValueError()
        assert manager._postgres_last_insert_id(connection, "INSERT INTO qa_missing_table") == 0
        assert [row[0] for row in db.query_db("SELECT label FROM qa_items ORDER BY id")] == ["one", "two"]
    monkeypatch.delenv("DATABASE_READ_URL")
    assert asyncio.run(db.execute_db_async("INSERT INTO qa_items(label) VALUES ('three') RETURNING id")) == 3
    assert asyncio.run(db.query_db_async("SELECT COUNT(*) FROM qa_items", one=True))[0] == 3
    connection.conn.close()
    assert connection.execute("SELECT 42").fetchone()[0] == 42


def test_task_and_pool_metrics(manager):
    assert Context().run(manager._tx_depth) == 0
    assert Context().run(manager._route_label) == ""
    task = db.db_task(threading.get_ident)
    assert task() == task.sync()
    assert asyncio.run(task.async_()) != task()
    engine = Mock()
    engine.pool.size.side_effect = OSError()
    engine.pool.checkedin.return_value = 4
    engine.pool.checkedout = engine.pool.overflow = None
    manager._engines["test"] = engine
    assert db.postgres_pool_status("test") == {"engine": "postgres", "checkedin": 4}


def test_pagination_and_invalidation(manager, monkeypatch):
    assert manager._guard_pagination("SELECT COUNT(*) FROM items") == "SELECT COUNT(*) FROM items"
    manager._invalidate_after_write("CREATE TABLE items (id int)")
    manager.MAX_UNPAGINATED_ROWS = 5
    assert manager._guard_pagination("SELECT 1").endswith("LIMIT 5")
    monkeypatch.setattr(sqlglot, "parse_one", Mock(side_effect=ValueError()))
    for query in ("UPDATE items SET amount=0", "SELECT 1 FOR SHARE", "SELECT 1 LIMIT 3"):
        assert manager._guard_pagination(query) == query
    assert manager._guard_pagination("SELECT 1;") == "SELECT 1 LIMIT 5"
    invalidate = Mock()
    monkeypatch.setattr(db, "invalidate_cache_domains", invalidate)
    for table, domain in (
        ("clients", "client_detail"),
        ("raw_materials", "catalog"),
        ("suppliers", "contacts"),
        ("production_batches", "productions"),
        ("expenses", "dashboard"),
        ("users", "admin"),
    ):
        manager._invalidate_after_write(f"DELETE FROM {table}")
        assert domain in invalidate.call_args.args


@pytest.mark.parametrize("write", [True, False])
def test_retry_discards_broken_handle(manager, monkeypatch, write):
    broken = Mock(_closed=False)
    broken.execute.side_effect = ConnectionError("connection lost")
    broken.rollback.side_effect = broken.close.side_effect = OSError()
    ensure_request_state().db = broken
    fresh = Mock(_closed=False)
    fresh.execute.return_value.fetchone.return_value = (7,)
    monkeypatch.setattr(manager, "connect_database", Mock(return_value=fresh))
    if write:
        assert db.execute_db("INSERT INTO items DEFAULT VALUES RETURNING id") == 7
        fresh.commit.assert_called_once()
    else:
        assert db.query_db("SELECT 7", one=True) == (7,)
    broken.rollback.assert_called_once()
    broken.close.assert_called_once()
    assert db.get_write_db() is fresh
    fresh.execute.side_effect = ValueError("invalid statement")
    with pytest.raises(ValueError):
        db.execute_db("bad")
    assert db.get_setting("missing", "fallback") == "fallback"


def test_uncertain_commit_is_not_replayed(manager, monkeypatch):
    connection = Mock(_closed=False)
    ensure_request_state().db = connection
    connection.commit.side_effect = ConnectionError("connection lost")
    invalidate = Mock()
    monkeypatch.setattr(db, "invalidate_cache_domains", invalidate)
    with pytest.raises(ConnectionError):
        db.execute_db("DELETE FROM expenses")
    connection.execute.assert_called_once()
    invalidate.assert_called_once_with("dashboard")


def test_nested_cleanup_errors_preserve_original_failure(manager):
    connection = Mock(_closed=False)
    ensure_request_state().db = connection
    connection.rollback.side_effect = OSError()
    connection.execute.side_effect = [Mock(), Mock(), ValueError(), OSError(), OSError()]
    with pytest.raises(RuntimeError, match="original"), db.db_transaction(), db.db_transaction():
        assert manager._postgres_last_insert_id(connection, "INSERT INTO items") == 0
        raise RuntimeError("original")
    assert manager._tx_depth() == 0
    connection.rollback.assert_called_once()


def test_worker_recovers_and_restarts(manager, monkeypatch):
    monkeypatch.setenv("FAB_DISABLE_PERFORMANCE_DB_LOGS", "0")
    ensure_request_state().request = SimpleNamespace(
        method="GET", url=SimpleNamespace(path="/items"), scope={"endpoint_name": "items"}
    )
    failed, committed, idle = threading.Event(), threading.Event(), threading.Event()
    broken, fresh = Mock(), Mock()
    broken.commit.side_effect = OSError("offline")
    broken.close.side_effect = failed.set
    fresh.commit.side_effect = committed.set
    connect = Mock(side_effect=[broken, fresh])
    monkeypatch.setattr(manager, "connect_database", connect)
    wait = manager._perf_event.wait

    def wait_for_event(timeout):
        if committed.is_set():
            idle.set()
        return wait(timeout)

    monkeypatch.setattr(manager._perf_event, "wait", wait_for_event)
    manager._record_performance_event("sql", "performance_logs", 1)
    assert manager._perf_thread is None
    manager._record_performance_event("route", "first", 1)
    assert failed.wait(5)
    manager._record_sql_timing(" SELECT   1 ", (1,), manager._slow_sql_threshold_ms + 1)
    assert idle.wait(5)
    assert fresh.execute.call_args.args[1] == (
        "sql",
        "SELECT 1",
        manager._slow_sql_threshold_ms + 1,
        "GET /items (items)",
        "params=1",
    )
    manager.shutdown()
    fresh.close.assert_called_once()
    manager._record_performance_event("route", "stopped", 1)
    assert manager._perf_thread is None and db.pending_performance_event_count() == 0
    manager.startup()
    connect.side_effect = None
    manager._record_performance_event("unknown", "again", 2)
    manager.shutdown()
    assert connect.return_value.execute.call_args.args[1][0] == "route"
    connect.return_value.commit.assert_called_once()


def test_manual_drain_recycles_and_releases_connections(manager, monkeypatch):
    manager._record_performance_event("route", "disabled", 1)
    assert db.drain_performance_events_once() == 0
    stale, fresh = Mock(), Mock()
    stale.close.side_effect = fresh.close.side_effect = OSError()
    monkeypatch.setattr(manager, "connect_database", Mock(side_effect=[stale, fresh]))
    event = ("maintenance", "cleanup", 1.0, "", "")
    manager._perf_queue.append(event)
    assert db.drain_performance_events_once() == 1
    manager._perf_conn_created_at -= 901
    manager._perf_queue.append(event)
    manager.shutdown()
    for connection in (stale, fresh):
        connection.commit.assert_called_once()
        connection.close.assert_called_once()
    assert manager._perf_conn is None


def test_drain_failure_drops_broken_connection(manager, monkeypatch, app_caplog):
    broken = Mock()
    broken.execute.side_effect = broken.close.side_effect = OSError("failed")
    monkeypatch.setattr(manager, "connect_database", Mock(return_value=broken))
    manager._perf_queue.append(("sql", "SELECT", 1.0, "", ""))
    manager.shutdown()
    assert "Error draining performance logs" in app_caplog.text
    assert manager._perf_conn is None
    broken.commit.assert_not_called()


def test_alembic_paths_and_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "settings", SimpleNamespace(base_dir=tmp_path, database_url="postgres://host/test"))
    db.run_alembic_upgrade()
    assert db._alembic_script_location() == tmp_path / "alembic"
    (tmp_path / "alembic.ini").touch()
    bundled = tmp_path / "migration_scripts" / "alembic"
    bundled.mkdir(parents=True)
    original = list(sys.path)
    command, config = db._load_alembic()
    assert sys.path == original
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert db._load_alembic() == (command, config)
    upgrade = Mock(side_effect=ValueError("broken migration"))
    monkeypatch.setattr(command, "upgrade", upgrade)
    with pytest.raises(RuntimeError, match="broken migration") as failure:
        db.run_alembic_upgrade()
    assert isinstance(failure.value.__cause__, ValueError)
    cfg, revision = upgrade.call_args.args
    assert revision == "head"
    assert cfg.get_main_option("script_location") == str(bundled)
    assert cfg.get_main_option("sqlalchemy.url") == "postgresql+pg8000://host/test"


def test_initial_pin_file_and_banner(tmp_path, monkeypatch, capsys):
    path = tmp_path / "initial.txt"
    monkeypatch.setattr(db, "FIRST_ADMIN_PASSWORD_FILE", path)
    monkeypatch.setattr(db, "DEFAULT_ADMIN_PASSWORD", "1234")
    monkeypatch.setattr(db, "DEFAULT_ADMIN_USERNAME", "qa")
    monkeypatch.setattr(db, "_INITIAL_PIN_PRINTED", False)
    monkeypatch.setattr(db, "ensure_runtime_dirs", Mock())
    monkeypatch.setenv("FAB_ALLOW_INSECURE_DEFAULT_ADMIN", "1")
    assert db.initial_admin_password() == "1234"
    monkeypatch.setenv("FAB_ALLOW_INSECURE_DEFAULT_ADMIN", "0")
    db.print_initial_admin_pin_if_exists()
    db._print_initial_admin_pin_banner("qa", "1234")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("FAB_TESTING", raising=False)
    db.print_initial_admin_pin_if_exists()
    db._print_initial_admin_pin_banner("qa", "")
    path.write_bytes(b"\xff")
    db.print_initial_admin_pin_if_exists()
    assert capsys.readouterr().out == ""
    with monkeypatch.context() as patch:
        patch.setattr(os, "chmod", Mock(side_effect=OSError()))
        pin = db.initial_admin_password()
    assert len(pin) == 4 and pin.isdigit()
    assert db.initial_admin_password() == pin
    db.print_initial_admin_pin_if_exists()
    db.print_initial_admin_pin_if_exists()
    output = capsys.readouterr().out
    assert output.count("PREMIER LANCEMENT") == 1
    assert "qa" in output and pin in output


def test_seeding_is_idempotent(manager, monkeypatch):
    monkeypatch.setattr(db, "DEFAULT_ADMIN_PASSWORD", "temporary-test-password")
    with db.get_database_engine(db.settings.database_url).connect() as connection:
        connection.exec_driver_sql("""
            CREATE TEMP TABLE users (id serial, username text UNIQUE, password_hash text, role text,
                must_change_password boolean, is_active boolean, last_password_change_at timestamp)
        """)
        connection.exec_driver_sql("CREATE TEMP TABLE app_settings (key text PRIMARY KEY, value text)")
        connection.exec_driver_sql("""
            CREATE TEMP TABLE raw_materials (id serial, name text, unit text, stock_qty int, avg_cost int,
                sale_price int, alert_threshold int, threshold_qty int)
        """)
        assert db.seed_default_data(connection)
        connection.exec_driver_sql("UPDATE raw_materials SET name=' autre ', unit='invalid'")
        connection.exec_driver_sql("UPDATE app_settings SET value='04:00' WHERE key='backup_snapshot_time'")
        generate = Mock(side_effect=AssertionError("existing admin must not generate a new PIN"))
        monkeypatch.setattr(db, "initial_admin_password", generate)
        assert db.seed_default_data(connection)
        generate.assert_not_called()
        account = connection.exec_driver_sql("SELECT role, password_hash FROM users").one()
        assert account.role == "admin" and check_password_hash(account.password_hash, "temporary-test-password")
        assert connection.exec_driver_sql("SELECT name, unit FROM raw_materials").one() == ("AUTRE", "unite")
        assert (
            connection.exec_driver_sql("SELECT value FROM app_settings WHERE key='backup_snapshot_time'").scalar()
            == "04:00"
        )


def test_seed_failure_and_driver_fallback(monkeypatch):
    direct = Mock(spec=["execute"])
    assert db._exec(direct, "SELECT %s", (1,)) is direct.execute.return_value
    direct.execute.assert_called_once_with("SELECT %s", (1,))
    raw = Mock(spec=["cursor", "rollback"])
    assert db._exec(raw, "SELECT 1") is raw.cursor.return_value.execute.return_value
    raw.cursor.return_value.execute.assert_called_once_with("SELECT 1", ())
    monkeypatch.setattr(db, "settings", SimpleNamespace(env="production", desktop_mode=False))
    monkeypatch.setattr(db, "DEFAULT_ADMIN_PASSWORD", "admin")
    raw.rollback.side_effect = OSError()
    assert not db.seed_default_data(raw)
    raw.rollback.assert_called_once()


def test_bootstrap_retries_only_until_success(manager, monkeypatch):
    monkeypatch.setattr(db, "_BOOTSTRAPPED", False)
    monkeypatch.setattr(db, "ensure_runtime_dirs", Mock())
    upgrade = Mock()
    monkeypatch.setattr(db, "run_alembic_upgrade", upgrade)
    engine = MagicMock()
    engine.connect.side_effect = [OSError(), OSError(), MagicMock()]
    monkeypatch.setattr(db, "get_database_engine", Mock(return_value=engine))
    seed = Mock(return_value=True)
    monkeypatch.setattr(db, "seed_default_data", seed)
    assert not db.healthcheck()
    db.bootstrap_and_migrate()
    assert not db._BOOTSTRAPPED
    db.bootstrap_and_migrate()
    db.bootstrap_and_migrate()
    assert db._BOOTSTRAPPED and upgrade.call_count == 2
    seed.assert_called_once()


def test_failed_fetch_releases_cursor_and_rolls_back(manager):
    raw = Mock()
    ensure_request_state().db = db.CompatConnection(raw)
    cursor = raw.cursor.return_value
    cursor.fetchone.side_effect = ValueError("invalid row")
    with pytest.raises(ValueError, match="invalid row"):
        db.query_db("SELECT 1", one=True)
    cursor.close.assert_called_once()
    raw.rollback.assert_called_once()
