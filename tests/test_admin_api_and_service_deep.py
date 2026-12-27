"""Deep RBAC, validation, fail-closed, and backup-settings tests for admin API and service."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.core.config import DEFAULT_ADMIN_USERNAME
from app.modules.admin import api as admin_api
from app.modules.admin import service as admin_svc


def _make_request(method: str = "GET", path: str = "/api/admin/users") -> Request:
    return Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b""})


def test_enforce_permission_401_and_403():
    req = _make_request()
    with patch.object(admin_api, "get_current_user", return_value=None):
        with pytest.raises(HTTPException) as exc:
            admin_api.enforce_permission(req, "users:manage")
        assert exc.value.status_code == 401

    with (
        patch.object(admin_api, "get_current_user", return_value={"id": 2, "role": "operator"}),
        patch.object(admin_api, "has_permission", return_value=False),
    ):
        with pytest.raises(HTTPException) as exc:
            admin_api.enforce_permission(req, "users:manage")
        assert exc.value.status_code == 403

    with (
        patch.object(admin_api, "get_current_user", return_value={"id": 1, "role": "admin"}),
        patch.object(admin_api, "has_permission", return_value=True),
    ):
        assert admin_api.enforce_permission(req, "users:manage")["id"] == 1


def test_admin_service_user_guards_fail_closed_and_backup_flows():
    async def run():
        # create_user_account: invalid payload & duplicate
        assert (await admin_svc.create_user_account("", "", "operator"))["ok"] is False
        with patch.object(admin_svc, "user_exists", new=AsyncMock(return_value=True)):
            dup = await admin_svc.create_user_account("dupuser", "8392", "operator")
            assert dup["ok"] is False and "existe" in dup["message"]

        # create_user_account: success even if mark_backup_needed throws
        with (
            patch.object(admin_svc, "user_exists", new=AsyncMock(return_value=False)),
            patch.object(admin_svc, "create_user", new=AsyncMock(return_value=77)),
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value={"id": 77, "username": "u77", "role": "operator", "is_active": True})),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
            patch.object(admin_svc, "invalidate_cache_domains"),
            patch.object(admin_svc, "mark_backup_needed", side_effect=RuntimeError("marker fail")),
        ):
            ok = await admin_svc.create_user_account("u77", "8392", "operator")
            assert ok["ok"] is True

        # update_user_account: missing user & weak password
        with patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=None)):
            assert (await admin_svc.update_user_account(9, "operator", True))["ok"] is False
        with patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value={"id": 9, "username": "u9", "role": "operator", "is_active": True})):
            assert (await admin_svc.update_user_account(9, "operator", True, "123"))["ok"] is False

        # update_user_account: last active admin refused AND fail-closed on list_users exception
        admin_user = {"id": 1, "username": "onlyadmin", "role": "admin", "is_active": True}
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=admin_user)),
            patch.object(admin_svc, "list_users", new=AsyncMock(return_value=[admin_user])),
        ):
            res = await admin_svc.update_user_account(1, "operator", False)
            assert res["ok"] is False and "dernier administrateur" in res["message"]

        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=admin_user)),
            patch.object(admin_svc, "list_users", new=AsyncMock(side_effect=RuntimeError("db blip"))),
        ):
            res = await admin_svc.update_user_account(1, "operator", True)
            assert res["ok"] is False and "sécurité" in res["message"]

        # update_user_account: password change on default admin clears password file & revokes tokens
        default_admin = {"id": 1, "username": DEFAULT_ADMIN_USERNAME, "role": "admin", "is_active": True}
        fake_session = AsyncMock()
        fake_uow = MagicMock()
        fake_uow.__aenter__ = AsyncMock(return_value=fake_session)
        fake_uow.__aexit__ = AsyncMock(return_value=False)
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(side_effect=[default_admin, default_admin])),
            patch.object(admin_svc, "list_users", new=AsyncMock(return_value=[default_admin, {"id": 2, "role": "admin", "is_active": True}])),
            patch.object(admin_svc, "update_user_role_and_status", new=AsyncMock()),
            patch("app.core.uow.unit_of_work", return_value=fake_uow),
            patch.object(admin_svc, "update_password", new=AsyncMock()),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
            patch.object(admin_svc, "invalidate_cache_domains"),
            patch.object(admin_svc, "mark_backup_needed"),
        ):
            res = await admin_svc.update_user_account(1, "admin", True, "7391")
            assert res["ok"] is True and "mot de passe" in res["message"]
            assert fake_session.execute.call_count == 2

        # delete_user_account: missing, default admin, last admin, fail-closed, IntegrityError, success
        with patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=None)):
            assert (await admin_svc.delete_user_account(5))["ok"] is False
        with patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=default_admin)):
            assert (await admin_svc.delete_user_account(1))["ok"] is False
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=admin_user)),
            patch.object(admin_svc, "list_users", new=AsyncMock(return_value=[admin_user])),
        ):
            assert (await admin_svc.delete_user_account(1))["ok"] is False
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=admin_user)),
            patch.object(admin_svc, "list_users", new=AsyncMock(side_effect=RuntimeError("db"))),
        ):
            assert (await admin_svc.delete_user_account(1))["ok"] is False
        op_user = {"id": 8, "username": "op8", "role": "operator", "is_active": True}
        fake_db = AsyncMock()
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=op_user)),
            patch.object(admin_svc, "delete_user", new=AsyncMock(side_effect=IntegrityError("stmt", {}, Exception("fk")))),
        ):
            fk_res = await admin_svc.delete_user_account(8, db=fake_db)
            assert fk_res["ok"] is False and "désactiver" in fk_res["message"]
            assert fake_db.rollback.called
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=op_user)),
            patch.object(admin_svc, "delete_user", new=AsyncMock(return_value=False)),
        ):
            assert (await admin_svc.delete_user_account(8))["ok"] is False
        with (
            patch.object(admin_svc, "get_user_by_id", new=AsyncMock(return_value=op_user)),
            patch.object(admin_svc, "delete_user", new=AsyncMock(return_value=True)),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
            patch.object(admin_svc, "invalidate_cache_domains"),
            patch.object(admin_svc, "mark_backup_needed"),
        ):
            assert (await admin_svc.delete_user_account(8))["ok"] is True

        # restore_backup_by_value: missing, error, and success
        with patch.object(admin_svc, "resolve_backup_path", return_value=None):
            assert (await admin_svc.restore_backup_by_value("local:missing.sql"))["ok"] is False

        tmp_bkp = Path(__file__).resolve()
        with (
            patch.object(admin_svc, "resolve_backup_path", return_value=tmp_bkp),
            patch.object(admin_svc, "read_backup_marker_value", return_value="m1"),
            patch.object(admin_svc, "capture_local_backup_snapshot", return_value=tmp_bkp),
            patch.object(admin_svc, "enqueue_backup_upload", new=AsyncMock(side_effect=RuntimeError("queue off"))),
            patch.object(admin_svc, "restore_database_from", side_effect=RuntimeError("corrupt")),
            patch.object(admin_svc, "audit_event"),
        ):
            err_res = await admin_svc.restore_backup_by_value("local:bad.sql")
            assert err_res["ok"] is False and "corrupt" in err_res["message"]

        with (
            patch.object(admin_svc, "resolve_backup_path", return_value=tmp_bkp),
            patch.object(admin_svc, "read_backup_marker_value", return_value="m1"),
            patch.object(admin_svc, "capture_local_backup_snapshot", return_value=tmp_bkp),
            patch.object(admin_svc, "enqueue_backup_upload", new=AsyncMock()),
            patch.object(admin_svc, "clear_backup_needed"),
            patch.object(admin_svc, "restore_database_from"),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
        ):
            assert (await admin_svc.restore_backup_by_value("local:ok.sql"))["ok"] is True

        with (
            patch.object(admin_svc, "save_backup_configuration", new=AsyncMock()),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
        ):
            assert (await admin_svc.save_backup_settings_from_form({"backup_local_retention": 10}))["ok"] is True

        with (
            patch.object(admin_svc, "enqueue_backup_snapshot", new=AsyncMock(return_value=12)),
            patch.object(admin_svc, "log_activity"),
            patch.object(admin_svc, "audit_event"),
        ):
            assert (await admin_svc.create_manual_backup())["ok"] is True

        assert admin_svc.run_database_maintenance()["ok"] is True

    asyncio.run(run())


def test_admin_api_validation_and_backup_endpoints(erp_client):
    me_page = erp_client.get("/admin")
    assert me_page.status_code == 200
    import re

    m = re.search(r'name="csrf-token" content="([^"]+)"', me_page.text)
    assert m
    csrf_headers = {"X-CSRF-Token": m.group(1)}

    # Invalid JSON rejected with 400
    for method, url in (
        ("POST", "/api/admin/users"),
        ("PUT", "/api/admin/users/1"),
        ("POST", "/api/admin/backups/verify"),
        ("PUT", "/api/admin/backups/restore"),
        ("PATCH", "/api/admin/backups/settings"),
        ("PATCH", "/api/admin/sabrina/settings"),
    ):
        resp = erp_client.request(method, url, content=b"{bad", headers={**csrf_headers, "Content-Type": "application/json"})
        assert resp.status_code == 400, (method, url, resp.status_code)

    # Create user missing fields
    missing = erp_client.post("/api/admin/users", json={}, headers=csrf_headers)
    assert missing.status_code == 400 and missing.json()["ok"] is False

    # Unlock nonexistent user -> 404
    assert erp_client.post("/api/admin/users/9999999/unlock", headers=csrf_headers).status_code == 404

    # Backup list & download missing
    assert erp_client.get("/api/admin/backups/list").status_code == 200
    assert erp_client.get("/api/admin/backups/download/definitely_missing_xyz.sql").status_code == 404

    # Verify missing backup
    v_missing = erp_client.post("/api/admin/backups/verify", json={"backup_name": "local:missing.sql"}, headers=csrf_headers)
    assert v_missing.json()["ok"] is False

    # Upload restore rejects bad extension
    bad_upload = erp_client.post(
        "/api/admin/backups/upload-restore",
        files={"file": ("evil.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
        headers=csrf_headers,
    )
    assert bad_upload.json()["ok"] is False and "Format de fichier invalide" in bad_upload.json()["message"]

    # Backup settings validation rejects bad retention, bad time, traversal & root
    for bad_payload in (
        {"backup_local_retention": True},
        {"backup_local_retention": "abc"},
        {"backup_local_retention": 0},
        {"backup_local_retention": 1.5},
        {"backup_snapshot_time": "25:99"},
        {"gdrive_backup_dir": "relative/path"},
        {"gdrive_backup_dir": "C:/safe/../evil"},
        {"gdrive_backup_dir": "C:/"},
    ):
        resp = erp_client.patch("/api/admin/backups/settings", json=bad_payload, headers=csrf_headers)
        assert resp.status_code == 400, (bad_payload, resp.status_code, resp.text)

    # Sabrina settings: masked key ignored, chat_mode local handled cleanly
    with patch.object(admin_api.db_manager, "set_setting") as mock_set:
        sab = erp_client.patch(
            "/api/admin/sabrina/settings",
            json={"chat_mode": "local", "gemini_api_key": "••••masked"},
            headers=csrf_headers,
        )
        assert sab.status_code == 200 and sab.json()["ok"] is True
        assert mock_set.call_args[0] == ("gemini_model", "local")

    # Audit endpoint & system status
    assert erp_client.get("/api/admin/audit?actor=nobody_" + uuid4().hex[:6]).status_code == 200
    assert erp_client.get("/api/admin/system").status_code == 200

    # Happy-path user CRUD & backup list/settings (mocked destructive side effects)
    tmp_u = f"admapi_{uuid4().hex[:6]}"
    with patch.object(admin_api, "create_user_account", new=AsyncMock(return_value={"ok": True})):
        r_ok = erp_client.post("/api/admin/users", json={"username": tmp_u, "password": "8392", "role": "operator"}, headers=csrf_headers)
        assert r_ok.status_code == 200
    with patch.object(admin_api, "create_user_account", new=AsyncMock(return_value={"ok": False, "message": "dup"})):
        r_err = erp_client.post("/api/admin/users", json={"username": tmp_u, "password": "8392", "role": "operator"}, headers=csrf_headers)
        assert r_err.status_code == 400 and r_err.json()["error"] == "dup"
    assert erp_client.get("/api/admin/users").status_code == 200
    with patch.object(admin_api, "update_user_account", new=AsyncMock(return_value={"ok": True})):
        assert erp_client.put("/api/admin/users/99", json={"role": "operator", "is_active": True}, headers=csrf_headers).json()["ok"] is True
    with patch.object(admin_api, "delete_user_account", new=AsyncMock(return_value={"ok": True})):
        assert erp_client.delete("/api/admin/users/99", headers=csrf_headers).json()["ok"] is True
    assert erp_client.get("/api/admin/backups").status_code == 200
    with patch.object(admin_api, "create_manual_backup", new=AsyncMock(return_value={"ok": True, "message": "queued"})):
        assert erp_client.post("/api/admin/backups", headers=csrf_headers).json()["ok"] is True
    with patch.object(admin_api, "restore_backup_by_value", new=AsyncMock(return_value={"ok": False, "message": "missing"})):
        assert erp_client.put("/api/admin/backups/restore", json={"backup_name": "local:x.sql"}, headers=csrf_headers).json()["ok"] is False
    assert erp_client.put("/api/admin/backups/restore", json={}, headers=csrf_headers).json()["ok"] is False
    with patch.object(admin_api, "save_backup_settings_from_form", new=AsyncMock(return_value={"ok": True})):
        assert erp_client.patch(
            "/api/admin/backups/settings",
            json={"backup_local_retention": 14, "backup_snapshot_time": "03:30", "pg_dump_path": "", "gdrive_backup_dir": ""},
            headers=csrf_headers,
        ).json()["ok"] is True
