import asyncio
import csv
import hashlib
import io
import json
import os
import threading
from datetime import date
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.async_db import get_async_engine
from app.core.models import FinishedProduct, RawMaterial, RawSale, Sale
from app.modules.admin import backup_service
from app.modules.sales.commands import SalesCommands
from app.modules.sales.schemas import SaleFormSchema, SaleLineSchema

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest_asyncio.fixture
async def isolated_sessions():
    async with get_async_engine().connect() as connection:
        transaction = await connection.begin()
        try:
            yield async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        finally:
            await transaction.rollback()


@pytest.mark.parametrize("operation", ["get_stock_status", "add_purchase"])
async def test_assistant_stock_and_purchase_identifiers(isolated_sessions, operation):
    from app.core.models import Purchase, Supplier
    from app.modules.assistant.tool_actions_operations import handle_operations

    marker = "MiXeD" + uuid4().hex
    async with isolated_sessions() as session:
        raw = RawMaterial(name=marker + "Raw", unit="kg", stock_qty=10, avg_cost=5)
        product = FinishedProduct(name=marker + "Finished", stock_qty=3, avg_cost=6)
        supplier = Supplier(name=marker)
        session.add_all([raw, product, supplier])
        await session.commit()
    if operation == "get_stock_status":
        result = await handle_operations(operation, {"product_name": marker.lower()}, isolated_sessions)
        assert [row["id"] for row in result["raw_materials"]] == [raw.id]
        assert [row["id"] for row in result["finished_products"]] == [product.id]
        return
    result = await handle_operations("add_purchase", {
        "supplier_id": supplier.id, "item_id": raw.id, "quantity": 2, "unit_price": 5, "notes": marker,
    }, isolated_sessions)
    async with isolated_sessions() as session:
        saved = (await session.scalars(select(Purchase).where(Purchase.supplier_id == supplier.id))).one()
        assert result["purchase_id"] == saved.id
        assert saved.total == 10
        assert (await session.get(RawMaterial, raw.id)).stock_qty == 12


async def test_generic_sale_reference_distinguishes_missing_and_ambiguous(isolated_sessions):
    from app.modules.assistant.tool_actions_operations import handle_operations

    async with isolated_sessions() as session:
        for table in ("sales", "raw_sales"):
            await session.execute(text(f"CREATE TEMP TABLE {table} (id bigint PRIMARY KEY) ON COMMIT DROP"))
            await session.execute(text(f"INSERT INTO {table} VALUES (41)"))
        await session.commit()
    for identifier, expected in ((40, "introuvable"), (41, "sale_raw")):
        result = await handle_operations("delete_operation", {"tx_kind": "sale", "tx_id": identifier}, isolated_sessions)
        assert expected in result["error"]
    async with isolated_sessions() as session:
        assert await session.scalar(text("SELECT id FROM pg_temp.sales")) == 41
        assert await session.scalar(text("SELECT id FROM pg_temp.raw_sales")) == 41


async def test_admin_unlock_commits_and_audits_only_existing_account(isolated_sessions, monkeypatch):
    from fastapi import HTTPException, Request
    from app.api.v1 import admin
    from app.core import uow
    from app.modules.users import repository

    monkeypatch.setattr(uow, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(admin, "require_api_user", lambda request, permission: {"username": "admin"})
    history = []
    monkeypatch.setattr(admin, "audit_event", lambda *args, after: history.append((args, after)))
    name = "unlock-" + uuid4().hex
    identifier = await repository.create_user(name, "unused")
    async with isolated_sessions() as session:
        await session.execute(text(
            "UPDATE users SET failed_login_count=5, locked_until=NOW() WHERE id=:identifier"
        ), {"identifier": identifier})
        await session.commit()
    request = Request({"type": "http"})
    with pytest.raises(HTTPException) as missing:
        await admin.api_unlock_user(-1, request)
    assert missing.value.status_code == 404
    response = await admin.api_unlock_user(identifier, request)
    assert json.loads(response.body)["data"] == {"unlocked": True, "user_id": identifier}
    account = await repository.get_user_by_id(identifier)
    assert account["failed_login_count"] == 0 and account["locked_until"] is None
    assert history == [(("account_unlock", "user", identifier), {"username": name})]


async def test_admin_user_lifecycle_and_audit_csv(isolated_sessions, monkeypatch):
    from app.core import audit
    from app.modules.admin import service
    from app.modules.users import repository

    actor = "operator-" + uuid4().hex
    monkeypatch.setattr(audit, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(service, "log_activity", lambda *args: None)
    monkeypatch.setattr(service, "mark_backup_needed", lambda *args: None)
    queue = asyncio.Queue()
    monkeypatch.setattr(audit, "_AUDIT_QUEUE", queue)
    monkeypatch.setattr(audit, "_AUDIT_TASK", None)
    monkeypatch.setattr(audit, "_AUDIT_LOOP", None)
    monkeypatch.setattr(audit, "_AUDIT_DROPPED", 0)
    monkeypatch.setattr(audit, "get_state_value", lambda key: {"username": actor} if key == "user" else None)
    async with isolated_sessions() as session:
        await session.execute(text("""
            CREATE TEMP TABLE audit_logs (
                LIKE public.audit_logs INCLUDING DEFAULTS,
                CHECK (action <> 'invalid_probe')
            ) ON COMMIT DROP
        """))
        await session.execute(text("ALTER TABLE audit_logs ALTER COLUMN id DROP DEFAULT"))
        await session.execute(text("ALTER TABLE audit_logs ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY"))
        identifier = await repository.create_user(actor, "unused", db=session)
        assert await repository.user_exists(actor, db=session)
        assert (await service.update_user_account(identifier, "operator", False, db=session))["ok"]
        assert not (await repository.get_user_by_id(identifier, db=session))["is_active"]
        audit.audit_event("invalid_probe")
        assert (await service.delete_user_account(identifier, db=session))["ok"]
        assert await repository.get_user_by_id(identifier, db=session) is None
        await session.commit()
    audit.start_audit_worker()
    try:
        await asyncio.wait_for(queue.join(), timeout=5)
    finally:
        await audit.stop_audit_worker()
    async with isolated_sessions() as session:
        report = await audit.verify_audit_log_integrity(db=session)
        assert report["verified_count"] == 2 and report["ok"]
        await session.execute(text("UPDATE audit_logs SET created_at = '2026-12-27 23:59:59'"))
        await session.commit()
    assert audit.get_audit_stats() == {"audit_queue_size": 0, "audit_dropped": 1}
    filters = {"actor": actor, "action": "user", "entity_type": "user", "status": "success",
               "date_from": "27/12/2026", "date_to": "2026-12-27", "q": "USER"}
    rows = await audit.list_audit_logs(filters, limit=1)
    assert [row["action"] for row in rows] == ["delete_user"]
    exported = await audit.export_audit_logs_csv(filters)
    parsed = list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig"))))
    assert [row["action"] for row in parsed] == ["delete_user", "update_user"]
    assert all(row["entity_id"] == str(identifier) for row in parsed)
    assert not await audit.list_audit_logs({**filters, "date_from": "2026-12-28"})

    from fastapi import Request
    from app.api.v1 import admin

    monkeypatch.setattr(admin, "require_api_user", lambda request, permission: {"username": actor})
    for page, action, expected, total in (
        (2, "user", ["update_user"], 2),
        (1, "user", ["delete_user"], 2),
        (3, "user", [], 2),
        (1, "delete", ["delete_user"], 1),
        (1, "unknown", [], 0),
    ):
        query = f"actor={actor}&action={action}&page={page}&page_size=1"
        request = Request({"type": "http", "headers": [], "query_string": query.encode()})
        payload = json.loads((await admin.api_audit_logs(request)).body)
        assert [row["action"] for row in payload["data"]] == expected
        assert payload["meta"] == {"page": page, "page_size": 1, "returned": len(expected), "total": total}


async def test_retention_separates_backup_families_and_preserves_unrelated_sql(isolated_sessions, tmp_path, monkeypatch):
    files = ["report.sql", "database_20261222_120000_nightly_snapshot.sql.gz.enc",
             "database_20261223_120000_manual.sql.gz", "database_20261224_120000_nightly_snapshot.sql.gz.enc",
             "database_20261225_120000_event.sql.gz"]
    for index, name in enumerate(files):
        path = tmp_path / name
        path.write_bytes(b"fixture")
        os.utime(path, (1000 + index, 1000 + index))
    async with isolated_sessions() as session:
        await session.execute(text("CREATE TEMP TABLE app_settings (LIKE public.app_settings INCLUDING ALL) ON COMMIT DROP"))
        await backup_service.save_backup_configuration({"backup_local_retention": 1, "backup_event_retention": 1}, db=session)
        with monkeypatch.context() as locked:
            def deny_unlink(path):
                raise PermissionError("busy")

            locked.setattr(type(tmp_path), "unlink", deny_unlink)
            await backup_service._apply_retention_to_directory(tmp_path, "nightly", session)
            assert {path.name for path in tmp_path.iterdir()} == set(files)
        await backup_service._apply_retention_to_directory(tmp_path, "nightly", session)
        assert {path.name for path in tmp_path.iterdir()} == set(files) - {files[1]}
        await backup_service._apply_retention_to_directory(tmp_path, "event", session)
        assert {path.name for path in tmp_path.iterdir()} == {files[0], files[3], files[4]}


async def test_two_nightly_schedulers_capture_only_once(monkeypatch, tmp_path):
    from app.infra import storage

    started = threading.Event()
    release = threading.Event()
    captures = []
    audits = []

    async def settings(session):
        await session.execute(text("CREATE TEMP TABLE app_settings (LIKE public.app_settings INCLUDING ALL) ON COMMIT DROP"))
        await session.execute(text("CREATE TEMP TABLE backup_jobs (LIKE public.backup_jobs INCLUDING ALL) ON COMMIT DROP"))
        return {"backup_snapshot_time": "00:00", "backup_last_nightly_date": ""}

    def capture(reason):
        target = tmp_path / f"{reason}-{uuid4().hex}.sql"
        captures.append(target)
        if not started.is_set():
            started.set()
            assert release.wait(10)
        target.write_text("SELECT 1;", encoding="utf-8")
        return target

    monkeypatch.setattr(backup_service, "_get_backup_settings_impl", settings)
    monkeypatch.setattr(backup_service, "audit_event", lambda **kwargs: audits.append(kwargs))
    monkeypatch.setattr(storage, "read_backup_marker_value", lambda: "")
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", capture)
    first = asyncio.create_task(backup_service.trigger_nightly_snapshot_if_due())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        second = await asyncio.wait_for(backup_service.trigger_nightly_snapshot_if_due(), 4)
    finally:
        release.set()
        completed = await first
    assert (completed, second) == (True, False)
    assert len(captures) == len(audits) == 1


@pytest.mark.parametrize("retention", [7, 2.5])
async def test_admin_backup_patch_preserves_unrelated_settings(isolated_sessions, monkeypatch, tmp_path, retention):
    from fastapi import HTTPException, Request
    from app.modules.admin import api, service

    monkeypatch.setattr(api, "enforce_permission", lambda *args: None)
    monkeypatch.setattr(service, "log_activity", lambda *args: None)
    audits = []
    monkeypatch.setattr(service, "audit_event", lambda *args, after: audits.append(after))

    async def receive():
        return {"type": "http.request", "body": json.dumps({"backup_event_retention": retention}).encode()}

    request = Request({"type": "http", "method": "PATCH", "path": "/api/admin/backups/settings"}, receive)
    async with isolated_sessions() as session:
        await session.execute(text("CREATE TEMP TABLE app_settings (LIKE public.app_settings INCLUDING ALL) ON COMMIT DROP"))
        await backup_service.save_backup_configuration({
            "backup_snapshot_time": "03:45", "backup_local_retention": 17,
            "backup_event_retention": 10, "gdrive_backup_dir": str(tmp_path),
        }, db=session)
        before = await backup_service.get_backup_settings(db=session)
        if retention == 7:
            assert (await api.api_save_backup_settings(request, db=session))["ok"]
            assert await backup_service.get_backup_settings(db=session) == {**before, "backup_event_retention": 7}
            assert audits == [{"backup_event_retention": 7}]
        else:
            with pytest.raises(HTTPException) as error:
                await api.api_save_backup_settings(request, db=session)
            assert error.value.status_code == 400
            assert await backup_service.get_backup_settings(db=session) == before
            assert not audits


async def test_snapshot_queue_retains_success_when_cleanup_fails(isolated_sessions, monkeypatch, tmp_path):
    from app.infra import storage

    snapshot = tmp_path / "snapshot.sql"
    snapshot.write_bytes(b"SELECT 1;")
    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(backup_service, "BACKGROUND_STATE", dict(backup_service.BACKGROUND_STATE))
    monkeypatch.setattr(storage, "get_google_drive_sync_dir", lambda: None)
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", lambda reason: snapshot)
    async with isolated_sessions() as session:
        for table in ("backup_jobs", "backup_runs", "app_settings"):
            await session.execute(text(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL) ON COMMIT DROP"))
        await backup_service._set_setting_db("gdrive_backup_dir", str(tmp_path / "offline"), session)
        await backup_service._apply_sync_folder_retention("nightly", session)
        missing = await backup_service.enqueue_backup_upload("gone", "manual", tmp_path / "gone.sql", db=session)
        pending = await backup_service.enqueue_backup_snapshot("export", db=session)
        await session.commit()

    async def unavailable(*args):
        raise OSError("directory busy")

    monkeypatch.setattr(backup_service, "_apply_local_retention", unavailable)
    assert await backup_service.run_pending_backup_jobs() == 2
    jobs = {row["id"]: row for row in await backup_service.list_backup_jobs()}
    assert jobs[missing]["status"] == "failed"
    assert "gone.sql" in jobs[missing]["error_message"]
    assert jobs[pending]["status"] == "success"
    assert jobs[pending]["local_path"] == str(snapshot)
    assert json.loads(jobs[pending]["context_json"])["sync_details"] == "local-only"


async def test_purge_only_expired_records_and_keep_pending_outbox(isolated_sessions, monkeypatch):
    from unittest.mock import AsyncMock
    from app.core import idempotency

    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    cleanup = AsyncMock(side_effect=OSError("cleanup unavailable"))
    monkeypatch.setattr(idempotency, "cleanup_expired_idempotency_keys", cleanup)
    tables = {"performance_logs": "created_at", "error_logs": "created_at", "system_logs": "created_at",
              "pubsub_events": "created_at", "outbox_events": "processed_at", "rate_limit_events": "hit_at"}
    async with isolated_sessions() as session:
        for table, field in tables.items():
            await session.execute(text(f"CREATE TEMP TABLE {table} ({field} timestamp) ON COMMIT DROP"))
            await session.execute(text(
                f"INSERT INTO {table} VALUES (now()), (now()-interval '2 days'), (now()-interval '8 days'), (NULL)"
            ))
        await session.commit()
    await backup_service._purge_old_logs()
    async with isolated_sessions() as session:
        for table in tables:
            remaining = await session.scalar(text(f"SELECT count(*) FROM pg_temp.{table}"))
            assert remaining == (2 if table == "rate_limit_events" else 3)
        assert await session.scalar(text("SELECT count(*) FROM pg_temp.outbox_events WHERE processed_at IS NULL")) == 1
        await session.execute(text("ALTER TABLE pg_temp.system_logs DROP COLUMN created_at"))
        await session.execute(text("INSERT INTO performance_logs VALUES (now()-interval '1 year')"))
        await session.commit()
    await backup_service._purge_old_logs()
    async with isolated_sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM pg_temp.performance_logs")) == 4
    assert cleanup.await_count == 2


async def test_nightly_invalid_time_defaults_and_runs_once(isolated_sessions, monkeypatch, tmp_path):
    from datetime import datetime
    from app.infra import storage

    class Clock(datetime):
        hour_now = 1

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, cls.hour_now)

    monkeypatch.setattr(backup_service, "datetime", Clock)
    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(backup_service, "audit_event", lambda **kwargs: None)
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", lambda reason: tmp_path / (reason + ".sql"))
    monkeypatch.setattr(storage, "clear_backup_needed", lambda marker: None)
    monkeypatch.setattr(storage, "read_backup_marker_value", lambda: '{"marked_at":"invalid"}')
    async with isolated_sessions() as session:
        for table in ("backup_jobs", "app_settings"):
            await session.execute(text(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL) ON COMMIT DROP"))
        await backup_service._set_setting_db("backup_snapshot_time", "bad", session)
        await session.commit()
    assert not await backup_service.trigger_nightly_snapshot_if_due()
    Clock.hour_now = 2
    assert await backup_service.trigger_nightly_snapshot_if_due()
    assert not await backup_service.trigger_nightly_snapshot_if_due()
    assert await backup_service.run_deferred_event_backup() == tmp_path / "deferred_event.sql"
    monkeypatch.setenv("FAB_EVENT_BACKUP_INTERVAL_SECONDS", "invalid")
    monkeypatch.setattr(storage, "read_backup_marker_value", lambda: '{"marked_at":"2026-12-27T01:51:00"}')
    assert await backup_service.run_deferred_event_backup() is None
    assert [row["backup_type"] for row in await backup_service.list_backup_jobs()] == ["event", "nightly"]


async def test_interrupted_backup_batch_can_resume(isolated_sessions, monkeypatch, tmp_path):
    async def interrupt(path, session, *, expected_checksum):
        raise asyncio.CancelledError

    async def settings(session):
        return {"gdrive_backup_dir": str(tmp_path), "backup_event_retention": 3}

    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(backup_service, "APP_DATA_DIR", tmp_path)
    monkeypatch.setattr(backup_service, "BACKGROUND_STATE", dict(backup_service.BACKGROUND_STATE))
    monkeypatch.setattr(backup_service, "_get_backup_settings_impl", settings)
    async with isolated_sessions() as session:
        for table in ("backup_jobs", "backup_runs"):
            await session.execute(text(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL) ON COMMIT DROP"))
        await session.commit()
    for name in ("early.sql", "late.sql"):
        path = tmp_path / name
        path.write_text("SELECT 1;", encoding="utf-8")
        await backup_service.enqueue_backup_upload("test", "manual", path)
    with monkeypatch.context() as interrupted:
        interrupted.setattr(backup_service, "_mirror_backup_to_sync_folder", interrupt)
        with pytest.raises(asyncio.CancelledError):
            await backup_service.run_pending_backup_jobs(limit=2)
    assert [row["status"] for row in await backup_service.list_backup_jobs()] == ["pending", "pending"]
    assert await backup_service.run_pending_backup_jobs(limit=2) == 2
    assert [row["status"] for row in await backup_service.list_backup_jobs()] == ["success", "success"]
    async with isolated_sessions() as session:
        assert await session.scalar(text("SELECT count(*) FROM backup_runs WHERE status='success'")) == 2


@pytest.mark.parametrize("failure", ["history", "truncated_copy"])
async def test_backup_queue_recovers_after_failure(isolated_sessions, monkeypatch, tmp_path, failure):
    mirror = tmp_path / "mirror"
    mirror.mkdir()

    async def settings(session):
        return {"gdrive_backup_dir": str(mirror), "backup_event_retention": 3}

    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(backup_service, "_get_backup_settings_impl", settings)
    monkeypatch.setattr(backup_service, "APP_DATA_DIR", tmp_path)
    monkeypatch.setattr(backup_service, "BACKGROUND_STATE", dict(backup_service.BACKGROUND_STATE))
    async with isolated_sessions() as session:
        await session.execute(text("CREATE TEMP TABLE backup_jobs (LIKE public.backup_jobs INCLUDING ALL) ON COMMIT DROP"))
        await session.execute(text("CREATE TEMP TABLE backup_runs (LIKE public.backup_runs INCLUDING ALL) ON COMMIT DROP"))
        await session.commit()
    identifiers = []
    for name in ("first.sql", "second.sql"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        identifiers.append(await backup_service.enqueue_backup_upload("test", "manual", path))
    first, second = identifiers
    if failure == "history":
        async with isolated_sessions() as session:
            await session.execute(text(
                f"ALTER TABLE pg_temp.backup_runs ADD CHECK (job_id <> {int(first)} OR status <> 'success')"
            ))
            await session.commit()
    else:
        import shutil

        original_copy = shutil.copy2
        (mirror / "first.sql").write_bytes(b"previous backup")

        def faulty_copy(source, destination):
            original_copy(source, destination)
            if source.name == "first.sql":
                destination.write_bytes(b"partial")

        monkeypatch.setattr(shutil, "copy2", faulty_copy)
    assert await backup_service.run_pending_backup_jobs(limit=2) == 2
    assert await backup_service.run_pending_backup_jobs() == 0
    jobs = {row["id"]: row for row in await backup_service.list_backup_jobs()}
    assert jobs[first]["status"] == "failed"
    assert jobs[first]["error_message"]
    if failure == "truncated_copy":
        assert "checksum mismatch" in jobs[first]["error_message"]
        assert (mirror / "first.sql").read_bytes() == b"previous backup"
        assert not list(mirror.glob("*.tmp"))
    assert jobs[second]["status"] == "success"
    assert (mirror / "second.sql").read_bytes() == b"second.sql"
    assert json.loads(jobs[second]["context_json"])["sha256"] == hashlib.sha256(b"second.sql").hexdigest()
    async with isolated_sessions() as session:
        runs = await session.execute(text("SELECT job_id, status FROM backup_runs ORDER BY job_id"))
        assert runs.all() == [(first, "failed"), (second, "success")]


async def test_new_event_during_snapshot_stays_pending(isolated_sessions, monkeypatch, tmp_path):
    from app.core.database import execute_db
    from app.infra import storage

    marker_key = "backup_test_" + uuid4().hex
    monkeypatch.setattr(storage, "BACKUP_NEEDED_SETTING", marker_key)
    monkeypatch.setattr(backup_service, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(backup_service, "audit_event", lambda **kwargs: None)
    snapshots = []

    def capture(reason):
        snapshot = tmp_path / f"{reason}-{len(snapshots)}.sql"
        snapshot.write_text("SELECT 1;", encoding="utf-8")
        snapshots.append(snapshot)
        if len(snapshots) == 1:
            storage.mark_backup_needed("sale")
        return snapshot

    monkeypatch.setattr(storage, "capture_local_backup_snapshot", capture)
    try:
        storage.mark_backup_needed("sale")
        await backup_service.run_deferred_event_backup(force=True)
        assert storage.get_pending_backup_marker()["reason"] == "sale"
        await backup_service.run_deferred_event_backup(force=True)
        assert storage.get_pending_backup_marker() == {}
        assert await backup_service.run_deferred_event_backup(force=True) is None
        assert len(snapshots) == 2
        jobs = await backup_service.list_backup_jobs(limit=2)
        assert [row["local_path"] for row in jobs] == [str(path) for path in reversed(snapshots)]
    finally:
        execute_db("DELETE FROM app_settings WHERE key = %s", (marker_key,))


async def test_worker_persists_failed_then_completed_jobs(isolated_sessions, monkeypatch, tmp_path):
    from app.core import async_db
    from app.infra import storage, worker

    monkeypatch.setattr(async_db, "get_async_sessionmaker", lambda: isolated_sessions)
    snapshot = tmp_path / "manual.sql"
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", lambda reason: snapshot.write_text(reason))
    task = "run_database_backup_task"
    async with isolated_sessions() as session:
        failed = int(await worker.enqueue_background_task(task, "invalid", db=session))
        completed = int(await worker.enqueue_background_task(task, "manual", db=session))
        await session.commit()
    await worker.execute_job(failed, "retired_task", "{}")
    async with isolated_sessions() as session:
        payload = await session.scalar(text("SELECT payload FROM background_jobs WHERE id=:id"), {"id": completed})
    await worker.execute_job(completed, task, payload)
    async with isolated_sessions() as session:
        rows = await session.execute(text(
            "SELECT id, status, completed_at FROM background_jobs WHERE id IN (:failed, :completed) ORDER BY id"
        ), {"failed": failed, "completed": completed})
        assert [(row.id, row.status, row.completed_at is not None) for row in rows] == [
            (failed, "failed", True), (completed, "completed", True),
        ]
    assert snapshot.read_text() == "manual"


async def test_cash_sale_to_mixed_document_then_edit_restores_each_stock(isolated_sessions):
    async with isolated_sessions() as session:
        raw = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=3)
        finished = FinishedProduct(name=uuid4().hex, stock_qty=12, avg_cost=4)
        session.add_all([raw, finished])
        await session.flush()
        commands = SalesCommands(session)
        _, identifier = await commands.create_sale_record(
            None, "finished", finished.id, 3, "kg", 9, "cash", date.today(), ""
        )
        await session.commit()

        def invoice(raw_qty, finished_qty):
            return SaleFormSchema(sale_type="cash", lines=[
                SaleLineSchema(item_key=f"raw:{raw.id}", quantity=raw_qty, unit_price=7),
                SaleLineSchema(item_key=f"finished:{finished.id}", quantity=finished_qty, unit_price=9),
            ])

        result = await commands.edit_single_sale_from_form("finished", identifier, invoice(2, 4))
        document_id = result["document_id"]
        assert await session.get(Sale, identifier) is None
        for raw_qty, finished_qty in [(2, 4), (5, 1)]:
            if raw_qty == 5:
                await commands.edit_sale_document_from_form(document_id, invoice(raw_qty, finished_qty))
            await session.refresh(raw)
            await session.refresh(finished)
            assert (raw.stock_qty, finished.stock_qty) == (10 - raw_qty, 12 - finished_qty)
            for model, quantity, price in [(RawSale, raw_qty, 7), (Sale, finished_qty, 9)]:
                statement = select(model).where(model.document_id == document_id)
                line = (await session.scalars(statement)).one()
                assert line.quantity == quantity
                assert line.amount_paid == line.total == quantity * price
