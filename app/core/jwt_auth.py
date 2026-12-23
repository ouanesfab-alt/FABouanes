"""
Authentification JWT pour l'API mobile.
Séparée des cookies de session web pour ne pas interférer.
"""
# Choix importants :
# 1. Utilisation de PyJWT pour la génération et validation sécurisée de jetons JWT autonomes.
# 2. Utilisation de la dépendance HTTPBearer de FastAPI pour une extraction transparente du token depuis l'en-tête Authorization.

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt as pyjwt
from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import PyJWTError

from app.core import database
from app.core.permissions import has_permission


def execute_db(*args, **kwargs):
    return database.execute_db(*args, **kwargs)


def query_db(*args, **kwargs):
    return database.query_db(*args, **kwargs)

logger = logging.getLogger("fabouanes.auth")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 7

security = HTTPBearer(auto_error=False)


def _jwt_key() -> bytes:
    from app.core.security import derive_subkey

    return derive_subkey("jwt_auth")


def create_access_token(user_id: int, role: str, token_version: int | None = None) -> str:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    if token_version is None:
        try:
            row = query_db("SELECT token_version FROM users WHERE id = %s", (int(user_id),), one=True)
            resolved_tv = int(row.get("token_version", 1) or 1) if row else 1
        except Exception:
            resolved_tv = 1
    else:
        resolved_tv = int(token_version)
    return pyjwt.encode(
        {
            "sub": str(user_id),
            "role": role,
            "tv": resolved_tv,
            "iat": now,
            "exp": expires,
            "jti": uuid.uuid4().hex,
            "type": "access",
        },
        _jwt_key(),
        ALGORITHM,
    )


def create_refresh_token(user_id: int) -> str:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    jti = uuid.uuid4().hex
    token = pyjwt.encode(
        {"sub": str(user_id), "iat": now, "exp": expires, "type": "refresh", "jti": jti},
        _jwt_key(),
        ALGORITHM,
    )

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_str = expires.strftime("%Y-%m-%d %H:%M:%S")
    try:
        execute_db(
            """
            INSERT INTO api_refresh_tokens (user_id, token_hash, token_hint, expires_at)
            VALUES (%s, %s, %s, %s)
            """,
            (user_id, token_hash, token[-8:], expires_str),
        )
    except Exception as exc:
        logger.error(
            "Could not persist mobile refresh token in DB: %s", exc, exc_info=True
        )
        raise HTTPException(500, "Impossible de sécuriser la session mobile") from exc

    return token


def decode_token(token: str) -> dict[str, Any]:
    try:
        payload = pyjwt.decode(token, _jwt_key(), algorithms=[ALGORITHM])
        return payload
    except PyJWTError as exc:
        raise HTTPException(401, "Token invalide ou expiré") from exc


class _RefreshTokenReplayError(Exception):
    """Internal signal raised after committing replay revocation so db_transaction does not roll it back."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _validate_refresh_core(token: str, *, raise_http: bool = True) -> dict[str, Any]:
    # 1. Decode to verify expiration and signature
    payload = decode_token(token)
    if payload.get("type") != "refresh":
        raise HTTPException(401, "Jeton de rafraîchissement requis")

    # 2. Check in database (FOR UPDATE prevents concurrent double-rotation on PostgreSQL)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    for_update = "" if database.is_sqlite() else " FOR UPDATE"

    all_row = query_db(
        f"SELECT id, user_id, revoked_at FROM api_refresh_tokens WHERE token_hash = %s{for_update}",
        (token_hash,),
        one=True,
    )

    if not all_row:
        raise HTTPException(401, "Jeton inconnu ou invalide")

    user_id = int(all_row["user_id"])

    if all_row.get("revoked_at") is not None:
        execute_db(
            "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL",
            (user_id,),
        )
        msg = "Tentative de rejeu de jeton détectée, toutes les sessions ont été invalidées"
        if raise_http:
            raise HTTPException(401, msg)
        raise _RefreshTokenReplayError(msg)

    user_row = query_db("SELECT id, is_active FROM users WHERE id = %s", (user_id,), one=True)
    if user_row is None or not bool(user_row.get("is_active", 1)):
        raise HTTPException(401, "Compte utilisateur inactif ou désactivé")

    execute_db(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP, last_used_at = CURRENT_TIMESTAMP WHERE id = %s",
        (int(all_row["id"]),),
    )
    return payload


def validate_mobile_refresh_token(token: str) -> dict[str, Any]:
    replay_detail: str | None = None
    payload: dict[str, Any] | None = None
    with database.db_manager.db_transaction():
        try:
            payload = _validate_refresh_core(token, raise_http=False)
        except _RefreshTokenReplayError as replay_exc:
            replay_detail = replay_exc.detail
    if replay_detail is not None:
        raise HTTPException(401, replay_detail)
    assert payload is not None
    return payload


def rotate_mobile_refresh_token(token: str) -> tuple[dict[str, Any], str]:
    """Atomically validate the existing refresh token, mark it revoked, and issue a new refresh token.

    Returns (user_dict, new_refresh_token).
    If a replay attack is detected, the revocation of all sessions is COMMITTED before raising HTTP 401.
    """
    replay_detail: str | None = None
    result: tuple[dict[str, Any], str] | None = None
    with database.db_manager.db_transaction():
        try:
            payload = _validate_refresh_core(token, raise_http=False)
        except _RefreshTokenReplayError as replay_exc:
            # Let db_transaction() commit the revocation UPDATE cleanly before raising 401.
            replay_detail = replay_exc.detail
        else:
            user_id = int(payload["sub"])
            user_row = query_db("SELECT id, username, role, is_active FROM users WHERE id = %s", (user_id,), one=True)
            if not user_row or not user_row.get("is_active"):
                raise HTTPException(401, "Compte utilisateur inactif ou introuvable")
            user_dict = dict(user_row)
            new_token = create_refresh_token(user_id)
            result = (user_dict, new_token)

    if replay_detail is not None:
        raise HTTPException(401, replay_detail)
    assert result is not None
    return result


def get_current_user_id(
    credentials: HTTPAuthorizationCredentials | None = Security(security),
) -> int:
    """Dépendance FastAPI pour obtenir l'ID utilisateur mobile."""
    if not credentials:
        raise HTTPException(401, "Token Bearer requis")
    payload = decode_token(credentials.credentials)
    if payload.get("type") != "access":
        raise HTTPException(401, "Token d'accès requis")

    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(401, "Token invalide ou expiré") from exc
    user_row = query_db("SELECT id, is_active, token_version FROM users WHERE id = %s", (user_id,), one=True)
    if not user_row or not user_row.get("is_active"):
        raise HTTPException(401, "Compte utilisateur inactif ou désactivé")
    if "tv" in payload:
        current_tv = int(user_row.get("token_version", 1) or 1)
        try:
            token_tv = int(payload["tv"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(401, "Token invalide ou expiré") from exc
        if token_tv != current_tv:
            raise HTTPException(401, "Token révoqué")
    return user_id


def require_mobile_permission(permission: str):
    """Dépendance pour vérifier une permission fine sur une route mobile."""

    def dependency(user_id: int = Security(get_current_user_id)) -> dict[str, Any]:
        user_row = query_db(
            "SELECT id, username, role, is_active, custom_permissions_json FROM users WHERE id = %s",
            (int(user_id),),
            one=True,
        )
        if not user_row or not user_row.get("is_active"):
            raise HTTPException(401, "Compte utilisateur inactif ou introuvable")
        user = dict(user_row)
        if not has_permission(user, permission):
            raise HTTPException(403, "Accès refusé pour cette ressource mobile")
        return user

    return dependency
