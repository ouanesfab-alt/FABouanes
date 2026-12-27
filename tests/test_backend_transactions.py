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


async def test_admin_user_lifecycle_and_audit_csv(isolated_sessions, monkeypatch):
    from app.core import audit
    from app.modules.admin import service
    from app.modules.users import repository

    actor = "operator-" + uuid4().hex
    monkeypatch.setattr(audit, "get_async_sessionmaker", lambda: isolated_sessions)
    monkeypatch.setattr(service, "log_activity", lambda *args: None)
    monkeypatch.setattr(service, "mark_backup_needed", lambda *args: None)
    recorded = []

    def record(action, entity_type, entity_id, **kwargs):
        recorded.append((action, entity_type, entity_id))

    monkeypatch.setattr(service, "audit_event", record)
    async with isolated_sessions() as session:
        await session.execute(text("""
            CREATE TEMP TABLE audit_logs (
                id serial, actor_username text, entity_type text, entity_id int, action text, status text,
                before_json text, after_json text, created_at timestamp
            ) ON COMMIT DROP
        """))
        identifier = await repository.create_user(actor, "unused", db=session)
        assert await repository.user_exists(actor, db=session)
        assert (await service.update_user_account(identifier, "operator", False, db=session))["ok"]
        assert not (await repository.get_user_by_id(identifier, db=session))["is_active"]
        assert (await service.delete_user_account(identifier, db=session))["ok"]
        assert await repository.get_user_by_id(identifier, db=session) is None
        assert recorded == [("update_user", "user", identifier), ("delete_user", "user", identifier)]
        for action, entity_type, entity_id in recorded:
            await session.execute(text("""
                INSERT INTO audit_logs(actor_username, entity_type, entity_id, action, status, created_at)
                VALUES (:actor, :entity, :id, :action, 'success', '2026-12-27 23:59:59')
            """), {"actor": actor, "entity": entity_type, "id": entity_id, "action": action})
        await session.commit()
    filters = {"actor": actor, "action": "user", "entity_type": "user", "status": "success",
               "date_from": "27/12/2026", "date_to": "2026-12-27", "q": "USER"}
    rows = await audit.list_audit_logs(filters, limit=1)
    assert [row["action"] for row in rows] == ["delete_user"]
    exported = await audit.export_audit_logs_csv(filters)
    parsed = list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig"))))
    assert [row["action"] for row in parsed] == ["delete_user", "update_user"]
    assert all(row["entity_id"] == str(identifier) for row in parsed)
    assert not await audit.list_audit_logs({**filters, "date_from": "2026-12-28"})


async def test_retention_separates_backup_families_and_preserves_unrelated_sql(isolated_sessions, tmp_path):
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


async def test_interrupted_backup_batch_can_resume(isolated_sessions, monkeypatch, tmp_path):
    async def interrupt(path, session):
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


async def test_backup_queue_recovers_after_failed_run_insert(isolated_sessions, monkeypatch, tmp_path):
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
    async with isolated_sessions() as session:
        await session.execute(text(
            f"ALTER TABLE pg_temp.backup_runs ADD CHECK (job_id <> {int(first)} OR status <> 'success')"
        ))
        await session.commit()
    assert await backup_service.run_pending_backup_jobs(limit=2) == 2
    assert await backup_service.run_pending_backup_jobs() == 0
    jobs = {row["id"]: row for row in await backup_service.list_backup_jobs()}
    assert jobs[first]["status"] == "failed"
    assert jobs[first]["error_message"]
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
