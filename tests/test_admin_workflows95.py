from __future__ import annotations

import gzip
import hashlib
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request, UploadFile
from fastapi.testclient import TestClient

from app.core.security import decrypt_val
from app.infra import storage
from app.modules.admin import api, service
from app.modules.users import repository


@pytest.fixture(scope="module")
def client():
    app = FastAPI()
    app.include_router(api.router)

    @app.middleware("http")
    async def session(request, call_next):
        request.scope["session"] = {"csrf_token": "workflow95"}
        request.state.user = {"id": -1, "role": request.headers.get("role", "admin")}
        return await call_next(request)

    with TestClient(app, headers={"X-CSRF-Token": "workflow95"}, base_url="http://testserver/api/admin/") as admin:
        yield admin


def test_permissions(client):
    with patch.object(api, "get_current_user", return_value=None):
        assert client.get("users").status_code == 401
    assert client.get("users", headers={"role": "operator"}).status_code == 403
    assert client.delete("users/-1").json()["ok"] is False


@pytest.mark.parametrize(
    "method,route",
    [
        ("POST", "users"),
        ("PUT", "users/1"),
        ("POST", "backups/verify"),
        ("PUT", "backups/restore"),
        ("PATCH", "backups/settings"),
        ("PATCH", "sabrina/settings"),
    ],
)
@pytest.mark.parametrize("body", [b"{", b"[]"])
def test_invalid_json(client, method, route, body):
    response = client.request(method, route, content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert "JSON" in response.json()["detail"]


def test_user_lifecycle(client, monkeypatch):
    monkeypatch.setattr(service, "mark_backup_needed", Mock())
    assert client.post("users", json={}).status_code == 400
    username = "workflow_" + uuid4().hex[:12]
    payload = {"username": f" {username} ", "password": "6384"}
    try:
        created = client.post("users", json=payload)
        assert created.status_code == 200 and created.json()["ok"]
        duplicate = client.post("users", json=payload)
        assert duplicate.status_code == 400 and "existe" in duplicate.json()["error"]
        users = client.get("users").json()["data"]
        account = next(user for user in users if user["username"] == username)
        assert account["role"] == "operator"
        user_id = account["id"]
        route = f"users/{user_id}"
        updated = client.put(route, json={"role": " operator ", "is_active": False, "new_password": " 7493 "})
        assert updated.json()["ok"]
        assert not client.portal.call(repository.get_user_by_id, user_id)["is_active"]
        assert client.portal.call(repository.record_account_login_failure, user_id, 1) == (1, True)
        unlocked = client.post(route + "/unlock")
        assert unlocked.json() == {"ok": True, "unlocked": True, "user_id": user_id}
        reset = client.portal.call(repository.get_user_by_id, user_id)
        assert reset["failed_login_count"] == 0 and reset["locked_until"] is None
        assert client.delete(route).json()["ok"]
        assert client.post(route + "/unlock").status_code == 404
    finally:
        remaining = client.portal.call(repository.get_user_by_username, username)
        if remaining:
            client.portal.call(repository.delete_user, remaining["id"])


@pytest.fixture
def backups(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "LOCAL_BACKUP_DIR", tmp_path)
    monkeypatch.setattr(storage, "LOCAL_BACKUP_DIR", tmp_path)
    monkeypatch.setattr(storage, "get_google_drive_sync_dir", lambda: tmp_path / "drive")
    return tmp_path


def test_backup_inventory_download_and_integrity(client, backups, monkeypatch):
    archive = backups / "sample.sql.gz"
    content = gzip.compress(b"-- PostgreSQL\nBEGIN;\n")
    archive.write_bytes(content)
    name = "local:" + archive.name
    overview = client.get("backups").json()
    assert overview["backups"][0]["value"] == name
    assert overview["settings"]["backup_local_retention"] > 0
    assert len(overview["jobs"]) <= 30
    (item,) = client.get("backups/list").json()["backups"]
    assert item["value"] == name and item["size"] == "0.00 MB"
    assert item["modified_at"] == datetime.fromtimestamp(archive.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    assert client.get("backups/download/sample.sql.gz").content == content
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(storage, "_get_stored_sha256", lambda path: digest)
    verified = client.post("backups/verify", json={"backup_name": name}).json()
    assert verified["ok"] and verified["details"]["sha256_verified"]
    assert verified["details"]["sha256"] == digest
    archive.write_bytes(content + b"changed")
    failed = client.post("backups/verify", json={"backup_name": name}).json()
    assert not failed["ok"] and "SHA-256" in failed["message"]
    archive.unlink()
    assert client.get("backups/download/sample.sql.gz").status_code == 404
    for method, route in [("POST", "backups/verify"), ("PUT", "backups/restore")]:
        assert "requis" in client.request(method, route, json={}).json()["message"]
        missing = client.request(method, route, json={"backup_name": name}).json()
        assert not missing["ok"] and "introuvable" in missing["message"]


@pytest.fixture
def restore_boundary(backups, monkeypatch):
    calls = Mock()
    calls.snapshot.return_value = backups / "safety.sql"
    monkeypatch.setattr(storage, "capture_local_backup_snapshot", calls.snapshot)
    monkeypatch.setattr(api, "restore_database_from", calls.restore)
    return calls


def test_upload_restore(client, backups, restore_boundary, monkeypatch):
    clock = Mock()
    clock.now.return_value = datetime(2026, 1, 2)
    monkeypatch.setattr(api, "datetime", clock)
    route = "backups/upload-restore"
    assert not client.post(route, files={"file": ("bad.txt", b"BEGIN;")}).json()["ok"]
    bad = client.post(route, files={"file": ("copy.sql", b"invalid")}).json()
    assert not bad["ok"] and "SQL" in bad["message"]
    assert not list(backups.iterdir())
    restore_boundary.snapshot.assert_not_called()
    payload = {"file": ("folder/copy.sql", b"BEGIN;")}
    result = client.post(route, files=payload).json()
    assert result["ok"] and result["safety_backup"] == "safety.sql"
    (saved,) = backups.iterdir()
    assert saved.name.endswith("_copy.sql") and saved.read_bytes() == b"BEGIN;"
    assert [entry[0] for entry in restore_boundary.mock_calls] == ["snapshot", "restore"]
    restore_boundary.snapshot.assert_called_once_with("before_upload_restore")
    restore_boundary.restore.assert_called_once_with(str(saved))
    restore_boundary.restore.side_effect = RuntimeError("restore failed")
    failed = client.post(route, files=payload).json()
    assert not failed["ok"] and "restore failed" in failed["message"]
    assert list(backups.iterdir()) == [saved]


@pytest.mark.asyncio
async def test_upload_limits_and_io_failure(backups, restore_boundary):
    request = Request({"type": "http", "state": {"user": {"role": "admin"}}})
    upload = UploadFile(BytesIO())
    assert "manquant" in (await api.api_upload_and_restore_backup(request, upload))["message"]
    upload.filename = "copy.sql"
    with patch.object(upload, "read", side_effect=OSError("read failed")):
        result = await api.api_upload_and_restore_backup(request, upload)
        assert not result["ok"] and "enregistrement" in result["message"]
    with patch.object(upload, "read", side_effect=[b"x" * (1024 * 1024)] * 51) as read:
        result = await api.api_upload_and_restore_backup(request, upload)
        assert not result["ok"] and "50 Mo" in result["message"]
        assert read.await_count == 51
    assert not list(backups.iterdir())
    restore_boundary.snapshot.assert_not_called()
    restore_boundary.restore.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("backup_event_retention", True),
        ("backup_local_retention", "none"),
        ("backup_local_retention", 0),
        ("backup_snapshot_time", "24:00"),
        ("pg_dump_path", "missing95.exe"),
        ("gdrive_backup_dir", "bad\x00path"),
        ("gdrive_backup_dir", "relative"),
        ("gdrive_backup_dir", Path.cwd().anchor),
    ],
)
def test_invalid_settings(client, field, value):
    with patch.object(api, "save_backup_settings_from_form") as save:
        response = client.patch("backups/settings", json={field: value})
        assert response.status_code == 400
        expected = "pg_dump" if field == "pg_dump_path" else field
        assert expected in response.json()["detail"]
        save.assert_not_awaited()


def test_backup_settings(client, tmp_path):
    binary = tmp_path / "pg_dump.exe"
    binary.touch()
    payload = {
        "backup_local_retention": "14",
        "backup_event_retention": 30,
        "backup_snapshot_time": " 23:59 ",
        "pg_dump_path": str(binary),
        "gdrive_backup_dir": str(tmp_path),
    }
    with patch.object(service, "save_backup_configuration", new_callable=AsyncMock) as save:
        assert client.patch("backups/settings", json=payload).json()["ok"]
        assert save.await_args.args[0] == {**payload, "backup_local_retention": 14, "backup_snapshot_time": "23:59"}
        clear = {"pg_dump_path": "", "gdrive_backup_dir": ""}
        assert client.patch("backups/settings", json=clear).json()["ok"]
        assert save.await_args.args[0] == clear


def test_sabrina_secret_roundtrip(client, monkeypatch):
    settings = {}
    monkeypatch.setattr(api.db_manager, "set_setting", settings.__setitem__)
    key = b"k" * 32
    monkeypatch.setattr(api, "get_encryption_key", lambda: key)
    route = "sabrina/settings"
    response = client.patch(route, json={"gemini_model": " cloud ", "gemini_api_key": " private "})
    assert response.json()["ok"] and "private" not in response.text
    encrypted = settings["gemini_api_key"]
    assert settings["gemini_model"] == "cloud" and encrypted != "private"
    assert decrypt_val(encrypted, key) == "private"
    assert client.patch(route, json={"chat_mode": "local", "gemini_api_key": "••••masked"}).json()["ok"]
    assert settings == {"gemini_model": "local", "gemini_api_key": encrypted}
    monkeypatch.setattr(api, "encrypt_val", lambda value, secret: None)
    failed = client.patch(route, json={"gemini_model": "cloud", "gemini_api_key": "replacement"})
    assert failed.status_code == 500 and "replacement" not in failed.text
    assert settings == {"gemini_model": "local", "gemini_api_key": encrypted}


def test_diagnostics_and_jobs(client):
    audit = client.get("audit", params={"activity_action": " absent95 "}).json()
    assert audit["filters"]["activity_action"] == "absent95" and audit["activity_logs"] == []
    status = client.get("system").json()
    assert status["status"]["database"]["ok"]
    assert (
        len(status["error_logs"]) <= 30 and len(status["performance_logs"]) <= 40 and len(status["system_logs"]) <= 20
    )
    with patch.object(service, "enqueue_backup_snapshot", return_value=95) as enqueue:
        result = client.post("backups").json()
        assert result["ok"] and "#95" in result["message"]
        assert enqueue.await_args.args == ("manual", "manual")
    with patch.object(api, "run_database_maintenance", return_value={"ok": True}) as maintenance:
        assert client.post("maintenance").json() == {"ok": True}
        maintenance.assert_called_once_with()
