import asyncio
import gzip
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from app.core import database
from app.infra import storage, websockets
from app.modules.admin import backup_service as backups


def test_catalog_prefers_local_and_excludes_directories(tmp_path, monkeypatch):
    drive = tmp_path / "Google Drive"
    drive.mkdir()
    monkeypatch.setattr(storage, "LOCAL_BACKUP_DIR", tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(storage, "get_setting", lambda key, default: "")
    assert storage.get_google_drive_sync_dir() == drive
    monkeypatch.setattr(storage, "get_setting", lambda key, default: str(drive))
    (tmp_path / "folder.sql").mkdir()
    for path in (tmp_path / "a.sql", drive / "a.sql", drive / "b.sql.gz"):
        path.touch()
    assert [row["value"] for row in storage.list_restore_backups()] == ["local:a.sql", "drive:b.sql.gz"]
    assert storage.resolve_backup_path("a.sql") == tmp_path / "a.sql"
    assert storage.resolve_backup_path("cloud:b.sql.gz") == drive / "b.sql.gz"
    assert storage.resolve_backup_path("local:folder.sql") is None
    assert storage.resolve_backup_path("local:") is None
    assert storage.resolve_backup_path("drive:missing.sql") is None
    assert storage.resolve_backup_path("") is None
    assert storage.resolve_backup_path("unknown:a.sql") is None
    monkeypatch.setattr(storage, "get_google_drive_sync_dir", lambda: None)
    assert storage.resolve_backup_path("cloud:b.sql.gz") is None


def test_backup_catalog_lookup_uses_exact_filename(tmp_path):
    with database.db_transaction() as connection:
        connection.execute("CREATE TEMP TABLE backup_jobs(id serial, local_path text, context_json text) ON COMMIT DROP").close()
        for filename, digest in [("batch_1.sql", "a"), ("batch_11.sql", "b"), ("other_batch_1.sql", "c")]:
            connection.execute(
                "INSERT INTO backup_jobs(local_path, context_json) VALUES (%s, %s)",
                (str(tmp_path / filename), json.dumps({"sha256": digest * 64})),
            ).close()
        assert storage._get_stored_sha256(tmp_path / "batch_1.sql") == "a" * 64
        assert storage._get_stored_sha256(tmp_path / "missing.sql") is None
        connection.execute("INSERT INTO backup_jobs(local_path, context_json) VALUES ('old.sql', 'invalid')").close()
        assert storage._get_stored_sha256(tmp_path / "old.sql") is None


def test_unavailable_catalog_and_invalid_archives(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "query_db", Mock(side_effect=OSError("offline")))
    assert storage._query_backup_sha256("old.sql") is None
    path = tmp_path / "old.sql.gz"
    with pytest.raises(RuntimeError, match="introuvable"):
        storage.verify_backup_file(path)
    path.write_bytes(b"broken")
    with pytest.raises(RuntimeError, match="lire"):
        storage.verify_backup_file(path)
    path.write_bytes(gzip.compress(b"not sql"))
    with pytest.raises(RuntimeError, match="format SQL"):
        storage.verify_backup_file(path)
    for script, error in [("BEGIN; COMMIT;", "sans instruction"), ("\\restrict abc\nSELECT 1;", "incompl")]:
        with pytest.raises(RuntimeError, match=error):
            storage._restore_statements(script)
    monkeypatch.setattr(shutil, "which", lambda binary: None)
    assert storage.validate_pg_dump_binary_path("") == "pg_dump"
    with pytest.raises(ValueError):
        storage.validate_pg_dump_binary_path(str(path))


def test_sqlite_snapshot_modes_and_integrity(tmp_path, monkeypatch):
    source = tmp_path / "fabouanes.db"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("CREATE TABLE totals AS SELECT 98 AS amount")
    target = tmp_path / "copy.db"
    assert backups.backup_sqlite_hot(source, target, compress=False) == target
    with closing(sqlite3.connect(target)) as reader:
        assert reader.execute("SELECT amount FROM totals").fetchone() == (98,)
    with pytest.raises(ValueError, match="identiques"):
        backups.backup_sqlite_hot(source, source, compress=False)
    monkeypatch.setattr(backups, "APP_DATA_DIR", tmp_path)
    monkeypatch.setattr(storage, "DATABASE_URL", "sqlite:///" + str(source))
    monkeypatch.setattr(storage, "ensure_runtime_dirs", lambda: None)
    snapshot = storage.capture_local_backup_snapshot()
    assert gzip.decompress(snapshot.read_bytes()).startswith(b"SQLite format 3")
    original_connect = sqlite3.connect

    class CorruptSnapshot(sqlite3.Connection):
        def execute(self, query, *args):
            if query == "PRAGMA integrity_check":
                return super().execute("SELECT 'corrupt'")
            return super().execute(query, *args)

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: original_connect(
        *args, **kwargs, factory=CorruptSnapshot))
    before = target.read_bytes()
    with pytest.raises(RuntimeError, match="intégrité"):
        backups.backup_sqlite_hot(source, target, compress=False)
    assert target.read_bytes() == before


def test_legacy_marker_and_notification_failure(monkeypatch):
    assert storage.get_pending_backup_marker("legacy") == {"reason": "legacy", "marked_at": ""}
    writes = Mock()
    monkeypatch.setattr(storage, "execute_db", writes)
    monkeypatch.setattr(websockets.manager, "broadcast_sync", Mock(side_effect=OSError("offline")))
    storage.mark_backup_needed("payment")
    assert json.loads(writes.call_args.args[1][1])["reason"] == "payment"


@pytest.mark.parametrize("user, expected", [(None, None), ({"id": "invalid"}, None), ({"id": "3"}, 3)])
def test_manual_snapshot_queues_before_marker_clear(monkeypatch, tmp_path, user, expected):
    target = tmp_path / "local.sql"
    monkeypatch.setattr(storage, "get_state_value", lambda key: user)
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", lambda reason: target)
    monkeypatch.setattr(storage, "read_backup_marker_value", lambda: "marker")
    clear = Mock()
    enqueue = AsyncMock()
    log = Mock()
    monkeypatch.setattr(storage, "clear_backup_needed", clear)
    monkeypatch.setattr(backups, "enqueue_backup_upload", enqueue)
    monkeypatch.setattr(storage, "write_text_log", log)
    assert storage.backup_database("report", "manual") == target
    enqueue.assert_awaited_once_with("report", "manual", target, requested_by_user_id=expected)
    clear.assert_called_once_with("marker")
    enqueue.side_effect = OSError("offline")
    assert storage.backup_database("report", "manual") == target
    clear.assert_called_once()
    assert "offline" in log.call_args.args[1]


@pytest.mark.asyncio
async def test_manual_snapshot_called_from_async_route(monkeypatch, tmp_path):
    target = tmp_path / "snapshot.sql"
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", lambda reason: target)
    monkeypatch.setattr(storage, "read_backup_marker_value", lambda: "")
    tasks = set()
    monkeypatch.setattr(storage, "_BACKGROUND_BACKUP_TASKS", tasks)
    enqueue = AsyncMock()
    monkeypatch.setattr(backups, "enqueue_backup_upload", enqueue)
    assert storage.backup_database("report", "manual") == target
    assert len(tasks) == 1
    await asyncio.gather(*tasks)
    enqueue.assert_awaited_once()
    assert not tasks
