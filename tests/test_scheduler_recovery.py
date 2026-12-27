import asyncio
import gzip
import sqlite3
import threading
from contextlib import closing
from datetime import datetime

import pytest

from app.core import config
from app.infra import worker
from app.modules.admin import alert_service, backup_service as backups


def test_sqlite_missing_source_is_not_a_valid_backup(tmp_path, monkeypatch):
    source = tmp_path / "ledger.db"
    monkeypatch.setattr(backups, "DATABASE_URL", f"sqlite:///{source}")
    monkeypatch.setattr(backups, "APP_DATA_DIR", tmp_path)
    with pytest.raises(FileNotFoundError):
        backups.create_hot_sqlite_backup()
    assert not source.exists()
    assert not list(tmp_path.rglob("*.gz"))


def test_sqlite_consecutive_snapshots_restore_distinct_states(tmp_path, monkeypatch):
    source = tmp_path / "ledger.db"
    monkeypatch.setattr(backups, "DATABASE_URL", f"sqlite:///{source}")
    monkeypatch.setattr(backups, "APP_DATA_DIR", tmp_path)

    class Clock(datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 1)

    monkeypatch.setattr(backups, "datetime", Clock)
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE totals(amount INTEGER)")
        conn.execute("INSERT INTO totals VALUES (125)")
        conn.commit()
        first = backups.create_hot_sqlite_backup("daily")
        conn.execute("INSERT INTO totals VALUES (75)")
        conn.commit()
        second = backups.create_hot_sqlite_backup("daily")
    assert first != second
    for snapshot, total in [(first, 125), (second, 200)]:
        restored = tmp_path / "restored.db"
        restored.write_bytes(gzip.decompress(snapshot.read_bytes()))
        with closing(sqlite3.connect(restored)) as conn:
            assert conn.execute("SELECT SUM(amount) FROM totals").fetchone() == (total,)


@pytest.fixture
def scheduler(monkeypatch):
    state = dict(started=False, thread=None, leader_conn=None, shutdown_requested=False)
    monkeypatch.setattr(backups, "BACKGROUND_STATE", state)
    monkeypatch.setattr(config, "configured_worker_count", lambda: 2)
    monkeypatch.delenv("FAB_DISABLE_BACKGROUND_JOBS", raising=False)
    monkeypatch.delenv("FAB_BACKUP_SCHEDULER", raising=False)
    yield state
    backups.shutdown_background_services()


def test_scheduler_start_failure_releases_leadership(scheduler, monkeypatch):
    from unittest.mock import Mock

    connection = Mock()
    scheduler["leader_conn"] = connection
    backups.start_background_services(type("DebugApp", (), {"debug": True})())
    assert not scheduler["started"]
    monkeypatch.setattr(config, "configured_worker_count", Mock(side_effect=ValueError("invalid")))
    monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError("thread unavailable")))
    connection.execute.side_effect = OSError("offline")
    with pytest.raises(RuntimeError, match="thread unavailable"):
        backups.start_background_services()
    assert scheduler["thread"] is None and not scheduler["started"]
    assert scheduler["leader_conn"] is None
    connection.close.assert_called_once()


@pytest.mark.parametrize("broken", [True, False])
def test_scheduler_without_leadership_closes_connection(scheduler, monkeypatch, broken):
    from unittest.mock import Mock

    connection = Mock()
    if broken:
        connection.execute.side_effect = OSError("offline")
    else:
        connection.execute.return_value.fetchone.return_value = {"locked": False}
    monkeypatch.setattr(backups, "connect_database", lambda url: connection)
    monkeypatch.setenv("FAB_BACKUP_SCHEDULER", "1")
    backups.start_background_services()
    assert not scheduler["started"]
    connection.close.assert_called_once()


@pytest.mark.parametrize("stop", ["backoff", "during_wait", "after_tasks"])
def test_scheduler_cadence_and_orderly_stop(scheduler, monkeypatch, stop):
    import secrets
    from unittest.mock import AsyncMock, Mock
    from app.core import async_db, database

    scheduler["loop_counter"] = 39
    calls = []
    delays = []

    async def dispatch(name, task, **options):
        calls.append(name)
        if stop == "after_tasks" and name == "dispatch_outbox_events_task":
            scheduler["shutdown_requested"] = True
        return stop != "backoff" or name != "run_pending_backup_jobs"

    async def advance(delay):
        delays.append(delay)
        if len(delays) == 1 and stop == "during_wait" or len(delays) >= 68:
            scheduler["shutdown_requested"] = True

    stats = Mock(return_value={})
    monkeypatch.setattr(database, "postgres_pool_status", stats)
    monkeypatch.setattr(backups, "_safe_run_async", dispatch)
    monkeypatch.setattr(secrets.SystemRandom, "uniform", lambda *args: 0.0)
    monkeypatch.setattr(asyncio, "sleep", advance)
    dispose = AsyncMock(side_effect=OSError("cleanup unavailable"))
    monkeypatch.setattr(async_db, "dispose_current_loop_engine", dispose)
    try:
        backups._background_loop(None)
    finally:
        asyncio.set_event_loop(None)
    dispose.assert_awaited_once()
    assert calls[:3] == ["run_deferred_event_backup", "run_pending_backup_jobs", "trigger_nightly_snapshot_if_due"]
    if stop == "after_tasks":
        assert not delays and scheduler["loop_counter"] == 39
    else:
        stats.assert_called_once()
        assert calls[-1] == "check_stock_alerts"
        assert sum(delays) == (67.5 if stop == "backoff" else 1)
        assert scheduler["last_run_ts"] > 0


def test_scheduler_holds_lock_until_active_task_finishes(scheduler, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    steps = []

    async def blocked():
        entered.set()
        await asyncio.to_thread(release.wait, 5)

    async def record(**kwargs):
        steps.append(kwargs)

    monkeypatch.setattr(backups, "run_deferred_event_backup", blocked)
    for name in ("run_pending_backup_jobs", "trigger_nightly_snapshot_if_due", "_purge_old_logs", "_weekly_vacuum"):
        monkeypatch.setattr(backups, name, record)
    monkeypatch.setattr(worker, "dispatch_outbox_events_task", record)
    monkeypatch.setattr(alert_service, "check_stock_alerts", record)
    backups.start_background_services()
    assert not scheduler["started"]
    monkeypatch.setenv("FAB_BACKUP_SCHEDULER", "1")
    backups.start_background_services()
    thread = scheduler["thread"]
    try:
        assert entered.wait(3)
        backups.start_background_services()
        assert scheduler["thread"] is thread
        with monkeypatch.context() as timeout:
            timeout.setattr(thread, "join", lambda **kwargs: None)
            backups.shutdown_background_services()
        assert scheduler["started"] and scheduler["leader_conn"] is not None
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert scheduler["leader_conn"] is None
    assert not scheduler["started"]
    assert not steps


def test_worker_cannot_restart_while_previous_job_drains(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def waiting_job():
        entered.set()
        release.wait(5)

    monkeypatch.setattr(worker, "_worker_poll_loop", waiting_job)
    monkeypatch.setattr(worker, "cleanup_background_jobs", lambda: None)
    worker.start_worker()
    first = worker._worker_thread
    try:
        assert entered.wait(2)
        with monkeypatch.context() as timeout:
            timeout.setattr(first, "join", lambda **kwargs: None)
            worker.stop_worker()
        worker.start_worker()
        assert worker._worker_thread is first
        assert not worker._worker_running
    finally:
        release.set()
        first.join(3)
        worker.stop_worker()


def test_pubsub_returns_connection_without_event_subscription(monkeypatch):
    import select

    from app.core import events

    conn, descriptor = events._open_pubsub_listen_conn()
    close = conn.close
    observed = []

    def inspect_channels():
        with closing(conn.execute("SELECT pg_listening_channels() AS name")) as cursor:
            return {row["name"] for row in cursor.fetchall()}

    def return_to_pool():
        try:
            observed.append(inspect_channels())
            conn.execute("UNLISTEN fabouanes_events").close()
            conn.commit()
        finally:
            close()

    monkeypatch.setattr(conn, "close", return_to_pool)
    try:
        assert "fabouanes_events" in inspect_channels()
        conn.commit()
        assert descriptor is not None
        with closing(events.pool_manager.connect_database(config.DATABASE_URL)) as sender:
            sender.execute("NOTIFY fabouanes_events").close()
            sender.commit()
        readable, _, _ = select.select([descriptor], [], [], 2)
        assert readable == [descriptor]
        conn.execute("SELECT 1").close()
        conn.commit()
        assert not select.select([descriptor], [], [], 0)[0]
    finally:
        events._close_pubsub_listen_conn(conn)
    assert len(observed) == 1 and "fabouanes_events" not in observed[0]


def test_postgres_poll_claims_due_jobs_in_priority_order(monkeypatch):
    from app.core.database import db_transaction, pool_manager
    from app.core.request_state import isolated_connection_scope

    claimed = []

    async def accept(job_id, task_name, payload):
        claimed.append((job_id, task_name, payload))
        if len(claimed) == 2:
            worker._worker_running = False

    async def skip_snapshot():
        return False

    monkeypatch.setattr(backups, "trigger_nightly_snapshot_if_due", skip_snapshot)
    monkeypatch.setattr(worker, "execute_job", accept)
    monkeypatch.setattr(worker, "_worker_running", True)
    with isolated_connection_scope():
        with db_transaction() as conn:
            conn.execute("CREATE TEMP TABLE background_jobs (LIKE public.background_jobs INCLUDING DEFAULTS)").close()
            conn.execute("CREATE TEMP TABLE idempotent_requests(created_at timestamptz)").close()
            conn.execute("""
                INSERT INTO background_jobs(id, task_name, payload, priority, run_at)
                VALUES (1,'standard','{}',1,now()),(2,'urgent','{}',10,now()),
                       (3,'future','{}',100,now()+interval '1 hour')
            """).close()
            conn.execute("""
                INSERT INTO background_jobs(id, task_name, payload, status, started_at, completed_at)
                VALUES (4,'crashed','{}','running',now()-interval '3 hours',NULL),
                       (5,'done','{}','completed',now()-interval '3 days',now()-interval '2 days')
            """).close()
        try:
            listener = pool_manager.connect_database(config.DATABASE_URL)
            channels = []
            close = listener.close

            def return_to_pool():
                channels.append("closed")
                try:
                    with closing(listener.execute("SELECT pg_listening_channels() AS name")) as cursor:
                        channels.extend(row["name"] for row in cursor.fetchall())
                    listener.execute("UNLISTEN *").close()
                    listener.commit()
                finally:
                    close()

            monkeypatch.setattr(listener, "close", return_to_pool)
            monkeypatch.setattr(pool_manager, "connect_database", lambda url: listener)
            watchdog = threading.Timer(5, setattr, args=(worker, "_worker_running", False))
            watchdog.start()
            try:
                worker._worker_poll_loop()
            finally:
                watchdog.cancel()
            assert claimed == [(2, "urgent", "{}"), (1, "standard", "{}")]
            assert channels == ["closed"]
            with db_transaction() as conn:
                with closing(conn.execute("SELECT id,status FROM pg_temp.background_jobs")) as cursor:
                    assert {row["id"]: row["status"] for row in cursor.fetchall()} == {
                        1: "running", 2: "running", 3: "pending", 4: "failed",
                    }
        finally:
            with db_transaction() as conn:
                conn.execute("DROP TABLE pg_temp.background_jobs, pg_temp.idempotent_requests").close()
