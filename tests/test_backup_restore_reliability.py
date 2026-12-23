"""Tests de fiabilité pour la sauvegarde, la vérification et la restauration."""

from __future__ import annotations

import gzip
import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.infra import storage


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


def test_restore_database_clears_cache_after_commit(tmp_path: Path):
    sql_file = tmp_path / "valid.sql"
    sql_file.write_text("INSERT INTO clients (name) VALUES ('Test');\n", encoding="utf-8")

    fake_conn = MagicMock()
    with (
        patch.object(storage, "_get_stored_sha256", return_value=None),
        patch("app.core.database.connect_database", return_value=fake_conn),
        patch("app.infra.perf_cache.clear_cache") as mock_clear,
    ):
        storage.restore_database_from(str(sql_file))

    executed = [str(c.args[0]) for c in fake_conn.execute.call_args_list]
    assert "BEGIN" in executed
    assert "COMMIT" in executed
    assert mock_clear.called
    assert fake_conn.close.called


def test_restore_database_rolls_back_on_error(tmp_path: Path):
    sql_file = tmp_path / "broken.sql"
    sql_file.write_text("INSERT INTO missing_table (x) VALUES (1);\n", encoding="utf-8")

    def _side_effect(stmt):
        if "INSERT INTO missing_table" in str(stmt):
            raise ValueError("syntax boom")

    fake_conn = MagicMock()
    fake_conn.execute.side_effect = _side_effect
    with (
        patch.object(storage, "_get_stored_sha256", return_value=None),
        patch("app.core.database.connect_database", return_value=fake_conn),
        pytest.raises(RuntimeError, match="ROLLBACK"),
    ):
        storage.restore_database_from(str(sql_file))

    executed = [str(c.args[0]) for c in fake_conn.execute.call_args_list]
    assert "ROLLBACK" in executed
    assert fake_conn.close.called
