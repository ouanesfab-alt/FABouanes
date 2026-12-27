"""Tests de fiabilité pour la sauvegarde, la vérification et la restauration."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from app.core.database import get_database_engine
from app.infra import storage


@pytest.mark.integration
def test_fallback_restores_dependents_and_typed_data(isolated_restore, monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "get_setting", lambda key, default: str(tmp_path / "missing"))
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("""
            CREATE TABLE details (
                receipt integer REFERENCES receipts(id), optional text, paid boolean, payload bytea,
                amount float8, special float8 NOT NULL, extra jsonb, issued date
            )
        """)
    try:
        with isolated_restore.begin() as writer:
            writer.exec_driver_sql("INSERT INTO receipts (label) VALUES ('invoice')")
            writer.exec_driver_sql("""
                INSERT INTO details VALUES
                (1, NULL, TRUE, decode('00ff', 'hex'), 2.75, 'Infinity', '{"name":"l''été"}', '2026-01-02')
            """)
        snapshot = storage.capture_local_backup_snapshot("types")
        with isolated_restore.begin() as writer:
            writer.exec_driver_sql("DELETE FROM details")
            writer.exec_driver_sql("DELETE FROM receipts")
        storage.restore_database_from(str(snapshot))
        with isolated_restore.connect() as observer:
            row = observer.exec_driver_sql("""
                SELECT label, optional, paid, encode(payload, 'hex'), amount, special::text,
                       extra->>'name', issued::text FROM details JOIN receipts ON id=receipt
            """).one()
            assert tuple(row) == ("invoice", None, True, "00ff", 2.75, "Infinity", "l'été", "2026-01-02")
    finally:
        with isolated_restore.begin() as writer:
            writer.exec_driver_sql("DROP TABLE details")


@pytest.mark.parametrize("suffix", [".sql.gz", ".sql.enc"])
def test_legacy_restore_survives_cache_outage(isolated_restore, tmp_path, suffix):
    raw = tmp_path / "snapshot.sql"
    raw.write_text("INSERT INTO receipts(label) VALUES ('restored');", encoding="utf-8")
    archive = tmp_path / ("legacy" + suffix)
    if suffix.endswith(".enc"):
        storage._encrypt_file(raw, archive)
    else:
        archive.write_bytes(gzip.compress(raw.read_bytes()))
    with patch("app.infra.perf_cache.clear_cache", side_effect=OSError("offline")):
        storage.restore_database_from(str(archive))
    with isolated_restore.connect() as observer:
        assert observer.exec_driver_sql("SELECT label FROM receipts").scalar_one() == "restored"


def test_failed_fallback_removes_staging_files(isolated_restore, monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "get_setting", lambda key, default: str(tmp_path / "missing"))
    with patch.object(storage, "_encrypt_file", side_effect=OSError("disk full")):
        with pytest.raises(RuntimeError, match="disk full"):
            storage.capture_local_backup_snapshot()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_weekly_maintenance_disposes_engine_and_records_only_success(restore_engine, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    import sqlalchemy
    from app.core import config
    from app.modules.admin import backup_service as backups

    class Clock(datetime):
        instant = datetime(2026, 12, 26, 4)

        @classmethod
        def now(cls, tz=None):
            return cls.instant

    monkeypatch.setattr(backups, "datetime", Clock)
    monkeypatch.setattr(config, "DATABASE_URL", restore_engine[1])
    read = AsyncMock(return_value="")
    record = AsyncMock()
    monkeypatch.setattr(backups, "_get_setting_db", read)
    monkeypatch.setattr(backups, "_set_setting_db", record)
    await backups._weekly_vacuum()
    read.assert_not_awaited()
    Clock.instant = datetime(2026, 12, 27, 2)
    await backups._weekly_vacuum()
    record.assert_not_awaited()
    Clock.instant = datetime(2026, 12, 27, 3)
    await backups._weekly_vacuum()
    assert record.await_args.args[:2] == ("last_vacuum_date", "2026-12-27")
    read.return_value = "2026-12-27"
    await backups._weekly_vacuum()
    record.assert_awaited_once()
    Clock.instant = datetime(2027, 1, 3, 5)
    engine = Mock()
    engine.connect.side_effect = OSError("offline")
    monkeypatch.setattr(config, "DATABASE_URL", "postgres://localhost/test")
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url, **kwargs: engine)
    await backups._weekly_vacuum()
    record.assert_awaited_once()
    engine.dispose.assert_called_once()


def test_encryption_key_is_cached_per_secret():
    storage._ENCRYPTION_KEY_CACHE.clear()
    k1 = storage._get_encryption_key()
    k2 = storage._get_encryption_key()
    assert k1 == k2
    assert len(k1) == 32
    assert len(storage._ENCRYPTION_KEY_CACHE) == 1


def test_verify_backup_file_rejects_fake_error_dump(tmp_path: Path):
    fake = tmp_path / "bad.sql.gz"
    with gzip.open(fake, "wt", encoding="utf-8") as f:
        f.write("-- PostgreSQL backup failed.\n-- fallback error: boom\n")

    with pytest.raises(RuntimeError, match="marqueur d'erreur"):
        storage.verify_backup_file(fake)


def test_verify_backup_file_validates_encrypted_and_sha256(tmp_path: Path):
    raw = tmp_path / "dump.sql"
    raw.write_text("BEGIN;\nINSERT INTO clients (name) VALUES ('Ali');\nCOMMIT;\n", encoding="utf-8")
    gz = tmp_path / "dump.sql.gz"
    with open(raw, "rb") as fi, gzip.open(gz, "wb") as fo:
        fo.write(fi.read())
    enc = tmp_path / "dump.sql.gz.enc"
    storage._encrypt_file(gz, enc)

    expected = hashlib.sha256(enc.read_bytes()).hexdigest()
    info = storage.verify_backup_file(enc, expected_sha256=expected)
    assert info["ok"] is True
    assert info["sha256_verified"] is True
    assert info["compressed"] is True
    assert info["sha256"] == expected
    assert info["size_bytes"] == enc.stat().st_size

    with pytest.raises(RuntimeError, match="Intégrité corrompue"):
        storage.verify_backup_file(enc, expected_sha256="0" * 64)


@pytest.fixture(scope="module")
def restore_engine():
    source = make_url(os.environ["DATABASE_URL"])
    if source.host not in ("localhost", "127.0.0.1", "::1") or "test" not in source.database:
        pytest.skip("Disposable restore tests require a local test cluster")
    name = "fab_restore_" + uuid4().hex
    admin = create_engine(source.set(drivername="postgresql+pg8000", database="postgres"), isolation_level="AUTOCOMMIT")
    url = source.set(database=name).render_as_string(hide_password=False)
    try:
        with admin.connect() as control:
            control.exec_driver_sql(f'CREATE DATABASE "{name}"')
            try:
                engine = get_database_engine(url)
                with engine.begin() as writer:
                    writer.exec_driver_sql("CREATE TABLE receipts (id bigserial PRIMARY KEY, label text NOT NULL)")
                yield engine, url
            finally:
                get_database_engine(url).dispose()
                control.exec_driver_sql(f'DROP DATABASE "{name}"')
    finally:
        admin.dispose()


@pytest.fixture
def isolated_restore(restore_engine, monkeypatch, tmp_path):
    engine, url = restore_engine
    monkeypatch.setattr(storage, "DATABASE_URL", url)
    monkeypatch.setattr(storage, "LOCAL_BACKUP_DIR", tmp_path)
    monkeypatch.setattr(storage, "_get_stored_sha256", lambda path: None)
    with engine.begin() as writer:
        writer.exec_driver_sql("TRUNCATE receipts RESTART IDENTITY")
    return engine


@pytest.mark.integration
def test_restore_database_clears_cache_after_commit(tmp_path, isolated_restore):
    sql_file = tmp_path / "valid.sql"
    sql_file.write_text("INSERT INTO receipts (id, label) VALUES (42, 'Test');", encoding="utf-8")
    with patch("app.infra.perf_cache.clear_cache") as clear:
        storage.restore_database_from(str(sql_file))
    with isolated_restore.begin() as observer:
        assert observer.exec_driver_sql("SELECT id, label FROM receipts").all() == [(42, "Test")]
        assert observer.exec_driver_sql("INSERT INTO receipts (label) VALUES ('next') RETURNING id").scalar_one() == 43
    clear.assert_called_once()


@pytest.mark.integration
def test_restore_database_rolls_back_on_error(tmp_path, isolated_restore):
    sql_file = tmp_path / "broken.sql"
    sql_file.write_text("INSERT INTO receipts VALUES (1, 'partial'); INSERT INTO missing_table VALUES (1);", encoding="utf-8")
    with patch("app.infra.perf_cache.clear_cache") as clear, pytest.raises(RuntimeError, match="ROLLBACK"):
        storage.restore_database_from(str(sql_file))
    with isolated_restore.connect() as observer:
        assert observer.exec_driver_sql("SELECT count(*) FROM receipts").scalar_one() == 0
    clear.assert_not_called()


@pytest.mark.integration
def test_internal_commit_cannot_leave_partial_restore(tmp_path, isolated_restore):
    sql_file = tmp_path / "interrupted.sql"
    sql_file.write_text("INSERT INTO receipts VALUES (1, 'partial'); COMMIT; INSERT INTO missing_table VALUES (1);", encoding="utf-8")
    with pytest.raises(RuntimeError):
        storage.restore_database_from(str(sql_file))
    with isolated_restore.connect() as observer:
        assert observer.exec_driver_sql("SELECT count(*) FROM receipts").scalar_one() == 0


@pytest.mark.integration
def test_restore_preserves_quoted_notes_and_refreshes_balances(tmp_path, isolated_restore):
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("CREATE MATERIALIZED VIEW mv_client_balances AS SELECT count(*) AS total FROM receipts")
    sql_file = tmp_path / "quoted.sql"
    sql_file.write_text("""
        BEGIN;
        INSERT INTO receipts (label) VALUES ('Câble 12" ; l''été');
        INSERT INTO receipts (label) VALUES ('Avoir -- n°2');
        COMMIT;
    """, encoding="utf-8")
    storage.restore_database_from(str(sql_file))
    with isolated_restore.connect() as observer:
        assert observer.exec_driver_sql("SELECT total FROM mv_client_balances").scalar_one() == 2
        assert observer.exec_driver_sql("SELECT label FROM receipts ORDER BY id").scalars().all() == [
            "Câble 12\" ; l'été", "Avoir -- n°2"
        ]


@pytest.mark.integration
def test_native_encrypted_dump_round_trip(isolated_restore, monkeypatch):
    binary = shutil.which("pg_dump")
    if not binary:
        windows_binary = Path("C:/Program Files/PostgreSQL/18/bin/pg_dump.exe")
        if not windows_binary.is_file():
            pytest.skip("pg_dump is not installed")
        binary = str(windows_binary)
    monkeypatch.setattr(storage, "get_setting", lambda key, default: binary if key == "pg_dump_path" else default)
    label = "Farine d'été ; 100% bio"
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("INSERT INTO receipts (label) VALUES (%s)", (label,))
        writer.exec_driver_sql("SELECT setval('receipts_id_seq', 99)")
        writer.exec_driver_sql("CREATE FUNCTION public.test_receipt() RETURNS text LANGUAGE plpgsql AS $$ BEGIN RETURN 'OK'; END; $$")
    snapshot = storage.capture_local_backup_snapshot("roundtrip")
    assert b"PostgreSQL database dump" in gzip.decompress(storage._decrypt_file_content(snapshot))
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("DELETE FROM receipts")
    storage.restore_database_from(str(snapshot))
    with isolated_restore.connect() as observer:
        assert observer.exec_driver_sql("SELECT label FROM receipts").scalar_one() == label
        assert observer.exec_driver_sql("SELECT public.test_receipt()").scalar_one() == "OK"
        assert observer.exec_driver_sql("SELECT nextval('receipts_id_seq')").scalar_one() == 100


@pytest.mark.integration
def test_fallback_keeps_both_snapshots_with_same_timestamp(isolated_restore, monkeypatch, tmp_path):
    class FrozenTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 26, 10, 0, 0, tzinfo=tz)

    monkeypatch.setattr(storage, "datetime", FrozenTime)
    monkeypatch.setattr(storage, "get_setting", lambda key, default: str(tmp_path / "missing" / "pg_dump"))
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("INSERT INTO receipts (label) VALUES ('premier')")
    first = storage.capture_local_backup_snapshot("manual")
    first_hash = storage.verify_backup_file(first)["sha256"]
    with isolated_restore.begin() as writer:
        writer.exec_driver_sql("INSERT INTO receipts (label) VALUES ('deuxième')")
    second = storage.capture_local_backup_snapshot("manual")
    assert first != second
    assert storage.verify_backup_file(first)["sha256"] == first_hash
    assert set(tmp_path.iterdir()) == {first, second}
    for snapshot, expected in [(first, ["premier"]), (second, ["premier", "deuxième"])]:
        storage.restore_database_from(str(snapshot))
        with isolated_restore.connect() as observer:
            assert observer.exec_driver_sql("SELECT label FROM receipts ORDER BY id").scalars().all() == expected
