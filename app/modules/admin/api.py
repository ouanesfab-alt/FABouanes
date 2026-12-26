# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.audit import list_audit_logs
from app.core.database import db_manager
from app.core.permissions import (
    PERMISSION_AUDIT_READ,
    PERMISSION_BACKUP_RESTORE,
    PERMISSION_SETTINGS_MANAGE,
    PERMISSION_USERS_MANAGE,
    has_permission,
)
from app.core.security import encrypt_val
from app.infra.storage import (
    LOCAL_BACKUP_DIR,
    list_restore_backups,
    resolve_backup_path,
    restore_database_from,
    validate_pg_dump_binary_path,
)
from app.modules.assistant.schema_context import get_encryption_key
from app.modules.users.repository import list_users
from app.modules.admin.activity_service import activity_filter_values, list_admin_activity
from app.modules.admin.service import (
    create_manual_backup,
    create_user_account,
    delete_user_account,
    restore_backup_by_value,
    run_database_maintenance,
    save_backup_settings_from_form,
    update_user_account,
)
from app.modules.admin.backup_service import get_backup_settings, list_backup_jobs
from app.modules.admin.system_service import get_system_status
from app.utils.api_response import APIResponse
from app.web.deps import get_current_user, verify_csrf_token

router = APIRouter(prefix="/api/admin", tags=["admin-api"], dependencies=[Depends(verify_csrf_token)])
logger = logging.getLogger(__name__)


def enforce_permission(request: Request, permission: str) -> dict[str, Any]:
    """S'assure que l'utilisateur est authentifié et possède la permission requise."""
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expirée ou non authentifiée.")
    if not has_permission(user, permission):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Accès interdit : privilèges insuffisants.")
    return user


# ==========================================
# GESTION DES UTILISATEURS
# ==========================================


@router.get("/users")
async def api_get_users(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_USERS_MANAGE)
    users = await list_users(db=db)
    return APIResponse.success(data=[dict(u) for u in users])


@router.post("/users")
async def api_create_user(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_USERS_MANAGE)
    try:
        data = await request.json()
    except Exception as exc:
        logger.warning("api_create_user invalid JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc

    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "").strip()
    role = str(data.get("role") or "operator").strip()

    if not username or not password:
        return APIResponse.error(message="Nom d'utilisateur et mot de passe requis.")

    result = await create_user_account(username, password, role, db=db)
    if result.get("ok"):
        return APIResponse.success(message="Utilisateur créé avec succès.")
    return APIResponse.error(message=result.get("message", "Erreur lors de la création."))


@router.put("/users/{user_id}")
async def api_update_user(request: Request, user_id: int, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_USERS_MANAGE)
    try:
        data = await request.json()
    except Exception as exc:
        logger.warning("api_update_user invalid JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc

    role = str(data.get("role") or "operator").strip()
    is_active = bool(data.get("is_active", True))
    new_password = str(data.get("new_password") or "").strip()

    return await update_user_account(user_id, role, is_active, new_password, db=db)


@router.delete("/users/{user_id}")
async def api_delete_user(request: Request, user_id: int, db: AsyncSession = Depends(get_async_session)):
    current_user = enforce_permission(request, PERMISSION_USERS_MANAGE)

    # Empêcher la suppression de son propre compte
    if current_user.get("id") == user_id:
        return {"ok": False, "message": "Vous ne pouvez pas supprimer votre propre compte en cours d'utilisation."}

    return await delete_user_account(user_id, db=db)


@router.post("/users/{user_id}/unlock")
async def api_unlock_user_account(request: Request, user_id: int):
    enforce_permission(request, PERMISSION_USERS_MANAGE)
    from app.core.audit import audit_event
    from app.modules.users.repository import get_user_by_id, unlock_user_account

    user = await get_user_by_id(user_id)
    if not user:
        raise HTTPException(404, "Utilisateur non trouvé")
    unlocked = await unlock_user_account(user_id)
    audit_event("account_unlock", "user", user_id, after={"username": user["username"]})
    return {"ok": True, "unlocked": unlocked, "user_id": user_id}


# ==========================================
# SAUVEGARDES & RESTAURATION
# ==========================================


@router.get("/backups")
async def api_get_backups(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)

    # Récupérer les sauvegardes locales
    backups = await asyncio.to_thread(list_restore_backups)

    jobs = await list_backup_jobs(limit=30, db=db)
    settings = await get_backup_settings(db=db)

    return {
        "ok": True,
        "backups": list(backups),
        "jobs": jobs,
        "settings": {
            "gdrive_backup_dir": settings.get("gdrive_backup_dir") or "",
            "pg_dump_path": settings.get("pg_dump_path") or "",
            "backup_snapshot_time": settings.get("backup_snapshot_time") or "02:00",
            "backup_local_retention": settings.get("backup_local_retention") or 30,
            "backup_event_retention": settings.get("backup_event_retention") or 100,
        },
    }


@router.get("/backups/list")
async def api_list_backups(request: Request):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    items = await asyncio.to_thread(list_restore_backups)
    result = []
    for item in items:
        path = resolve_backup_path(item["value"])
        size_str = f"{path.stat().st_size / (1024 * 1024):.2f} MB" if (path and path.exists()) else "N/A"
        mtime_str = (
            datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            if (path and path.exists())
            else ""
        )
        result.append({**item, "size": size_str, "modified_at": mtime_str})
    return {"ok": True, "backups": result}


@router.get("/backups/download/{filename}")
async def api_download_backup(filename: str, request: Request):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    safe_filename = Path(filename).name
    path = resolve_backup_path(f"local:{safe_filename}") or resolve_backup_path(f"drive:{safe_filename}")
    if not path or not path.exists():
        raise HTTPException(status_code=404, detail="Fichier de sauvegarde introuvable.")
    return FileResponse(path, filename=safe_filename, media_type="application/octet-stream")


@router.post("/backups/verify")
async def api_verify_backup(request: Request):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    try:
        data = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc
    backup_name = str(data.get("backup_name") or "").strip()
    if not backup_name:
        return {"ok": False, "message": "Nom du fichier de sauvegarde requis."}
    path = resolve_backup_path(backup_name)
    if not path or not path.exists():
        return {"ok": False, "message": "Sauvegarde introuvable."}
    try:
        from app.infra.storage import _get_stored_sha256, verify_backup_file

        expected = await asyncio.to_thread(_get_stored_sha256, path)
        info = await asyncio.to_thread(verify_backup_file, path, expected_sha256=expected)
        return {
            "ok": True,
            "message": "Sauvegarde intègre et lisible."
            + (" (SHA-256 vérifié)" if info.get("sha256_verified") else ""),
            "details": info,
        }
    except Exception as exc:
        return {"ok": False, "message": f"Vérification échouée : {exc}"}


@router.post("/backups/upload-restore")
async def api_upload_and_restore_backup(request: Request, file: UploadFile = File(...)):
    enforce_permission(request, PERMISSION_BACKUP_RESTORE)
    if not file.filename:
        return {"ok": False, "message": "Fichier manquant."}

    filename = Path(file.filename).name
    if not (filename.endswith(".sql") or filename.endswith(".sql.gz") or filename.endswith(".sql.gz.enc")):
        return {"ok": False, "message": "Format de fichier invalide. Extensions acceptées: .sql, .sql.gz, .sql.gz.enc"}

    dest_path = LOCAL_BACKUP_DIR / f"upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{filename}"
    max_upload_bytes = 50 * 1024 * 1024  # 50 MB hard cap
    buf = bytearray()
    try:
        LOCAL_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        while chunk := await file.read(1024 * 1024):
            buf.extend(chunk)
            if len(buf) > max_upload_bytes:
                return {"ok": False, "message": "Fichier trop volumineux (limite : 50 Mo)."}
        await asyncio.to_thread(dest_path.write_bytes, buf)
    except Exception:
        dest_path.unlink(missing_ok=True)
        return {"ok": False, "message": "Erreur lors de l'enregistrement du fichier de sauvegarde."}

    try:
        from app.infra.storage import capture_local_backup_snapshot, verify_backup_file

        # 1. Valider le fichier téléversé avant toute opération destructive
        await asyncio.to_thread(verify_backup_file, dest_path)
        # 2. Sauvegarde de sécurité automatique avant restauration
        safety_path = await asyncio.to_thread(capture_local_backup_snapshot, "before_upload_restore")
        # 3. Restauration transactionnelle + recalibrage des séquences + purge cache
        await asyncio.to_thread(restore_database_from, str(dest_path))
        return {
            "ok": True,
            "message": f"Restauration effectuée depuis {filename}. Sauvegarde de sécurité : {safety_path.name}",
            "safety_backup": safety_path.name,
        }
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        logger.warning("api_upload_and_restore_backup failed: %s", exc)
        return {"ok": False, "message": f"Restauration impossible : {exc}"}


@router.post("/backups")
async def api_trigger_backup(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    return await create_manual_backup(db=db)


@router.put("/backups/restore")
async def api_restore_backup(request: Request):
    enforce_permission(request, PERMISSION_BACKUP_RESTORE)
    try:
        data = await request.json()
    except Exception as exc:
        logger.warning("api_restore_backup invalid JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc

    backup_name = str(data.get("backup_name") or "").strip()
    if not backup_name:
        return {"ok": False, "message": "Nom du fichier de sauvegarde requis."}

    result = await restore_backup_by_value(backup_name)
    return result


@router.patch("/backups/settings")
async def api_save_backup_settings(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    try:
        data = await request.json()
    except Exception as exc:
        logger.warning("api_save_backup_settings invalid JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc

    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.")

    validated: dict[str, str | int] = {}

    for ret_key in ("backup_local_retention", "backup_event_retention"):
        if ret_key not in data:
            continue
        raw_ret = data[ret_key]
        if isinstance(raw_ret, bool) or not isinstance(raw_ret, (int, str)):
            raise HTTPException(status_code=400, detail=f"La valeur de {ret_key} doit être un entier positif.")
        try:
            ret_int = int(raw_ret)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"La valeur de {ret_key} doit être un entier positif.") from exc
        if ret_int <= 0:
            raise HTTPException(status_code=400, detail=f"La valeur de {ret_key} doit être un entier strictement positif.")
        validated[ret_key] = ret_int

    snapshot_time = str(data.get("backup_snapshot_time", "02:00") or "").strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", snapshot_time):
        raise HTTPException(status_code=400, detail="backup_snapshot_time doit être au format HH:MM (00:00 à 23:59).")
    if "backup_snapshot_time" in data:
        validated["backup_snapshot_time"] = snapshot_time

    pg_dump_path = str(data.get("pg_dump_path") or "").strip()
    if pg_dump_path:
        try:
            validated["pg_dump_path"] = validate_pg_dump_binary_path(pg_dump_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif "pg_dump_path" in data:
        validated["pg_dump_path"] = ""

    gdrive_dir = str(data.get("gdrive_backup_dir") or "").strip()
    if gdrive_dir:
        if "\x00" in gdrive_dir:
            raise HTTPException(status_code=400, detail="Chemin gdrive_backup_dir invalide.")
        gdrive_path = Path(gdrive_dir)
        if ".." in gdrive_path.parts or not gdrive_path.is_absolute():
            raise HTTPException(
                status_code=400,
                detail="gdrive_backup_dir doit être un chemin absolu sans traversal ('..').",
            )
        resolved_gdrive = gdrive_path.resolve(strict=False)
        if resolved_gdrive == resolved_gdrive.parent:
            raise HTTPException(
                status_code=400,
                detail="gdrive_backup_dir ne peut pas pointer vers la racine du système de fichiers.",
            )
        validated["gdrive_backup_dir"] = str(gdrive_path)
    elif "gdrive_backup_dir" in data:
        validated["gdrive_backup_dir"] = ""

    return await save_backup_settings_from_form(validated, db=db)


# ==========================================
# JOURNAUX & AUDIT
# ==========================================


@router.get("/audit")
async def api_get_audit_logs(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_AUDIT_READ)
    query_params = dict(request.query_params)

    # Récupérer les données avec filtrage
    data = await _get_filtered_audit_data(query_params, db)

    return {
        "ok": True,
        "audit_logs": data["audit_logs"],
        "activity_logs": data["activity_logs"],
        "filters": data["filters"],
    }


async def _get_filtered_audit_data(filters: dict[str, str], db) -> dict[str, Any]:
    audit_logs = await list_audit_logs(filters, limit=150, db=db)
    activity_logs = await list_admin_activity(filters, limit=150, db=db)

    return {"audit_logs": audit_logs, "activity_logs": activity_logs, "filters": activity_filter_values(filters)}


@router.patch("/sabrina/settings")
async def api_save_sabrina_settings(request: Request):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    try:
        data = await request.json()
    except Exception as exc:
        logger.warning("api_save_sabrina_settings invalid JSON: %s", exc)
        raise HTTPException(status_code=400, detail="Corps de requête JSON invalide.") from exc

    api_key = str(data.get("gemini_api_key") or "").strip()
    selected_model = str(data.get("gemini_model") or "").strip()
    chat_mode = str(data.get("chat_mode") or "").strip()

    if chat_mode == "local":
        db_manager.set_setting("gemini_model", "local")
    else:
        if selected_model:
            db_manager.set_setting("gemini_model", selected_model)
    if api_key:
        if not api_key.startswith("••••"):
            encrypted_key = encrypt_val(api_key, get_encryption_key())
            db_manager.set_setting("gemini_api_key", encrypted_key)

    return {"ok": True, "message": "Paramètres de l'assistant IA enregistrés avec succès."}


# ==========================================
# SYSTÈME & MAINTENANCE
# ==========================================


@router.get("/system")
async def api_get_system_status(request: Request, db: AsyncSession = Depends(get_async_session)):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)

    status_info = await get_system_status(db=db)
    error_res = await db.execute(text("SELECT * FROM error_logs ORDER BY id DESC LIMIT 30"))
    error_logs = [dict(row._mapping) for row in error_res.all()]

    perf_res = await db.execute(text("SELECT * FROM performance_logs ORDER BY id DESC LIMIT 40"))
    perf_logs = [dict(row._mapping) for row in perf_res.all()]

    sys_res = await db.execute(text("SELECT * FROM system_logs ORDER BY id DESC LIMIT 20"))
    sys_logs = [dict(row._mapping) for row in sys_res.all()]

    return {
        "ok": True,
        "status": status_info,
        "error_logs": error_logs,
        "performance_logs": perf_logs,
        "system_logs": sys_logs,
    }


@router.post("/maintenance")
async def api_run_maintenance(request: Request):
    enforce_permission(request, PERMISSION_SETTINGS_MANAGE)
    result = await asyncio.to_thread(run_database_maintenance)
    return result
