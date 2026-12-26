import logging
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect, status

from app.core.auth_cookie import AUTH_COOKIE_NAME, read_auth_cookie_payload
from app.core.database import query_db
from app.core.jwt_auth import decode_token
from app.core.request_state import isolated_connection_scope
from app.core.security import client_ip as get_client_ip
from app.core.security import get_client_fingerprint
from app.infra.websockets import manager
from app.utils.api_response import APIResponse

logger = logging.getLogger("fabouanes.api.ws")
router = APIRouter(prefix="/api/v1")

MAX_ACTIVE_WS_CONNECTIONS = 50
MAX_CONNECTIONS_PER_IP = 10
_ws_ip_counts: dict[str, int] = defaultdict(int)


def _is_valid_cookie_origin(websocket: WebSocket) -> bool:
    """Verify Origin matches Host when present on cookie-authenticated WebSocket upgrades."""
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    host = (websocket.headers.get("host") or "").strip().lower()
    if not host:
        return False
    origin_netloc = (urlparse(origin).netloc or "").strip().lower()
    return bool(origin_netloc) and origin_netloc == host


def _authenticate_websocket(websocket: WebSocket) -> int | None:
    """Authenticate WebSocket via signed session, auth cookie, or Bearer/query JWT."""
    user_id: int | None = None
    auth_source: str | None = None
    auth_time: float | int | None = None
    token_tv: int | None = None
    token_iat: float | int | None = None

    # 1. Starlette session cookie
    try:
        session = websocket.scope.get("session")
        if isinstance(session, dict) and session.get("user_id"):
            expected_fp = session.get("fingerprint")
            current_fp = get_client_fingerprint(websocket)
            if expected_fp and expected_fp != current_fp:
                logger.warning("WebSocket session fingerprint mismatch")
                return None
            if not _is_valid_cookie_origin(websocket):
                logger.warning("WebSocket Rejected: Origin mismatch on session cookie auth")
                return None
            user_id = int(session["user_id"])
            auth_source = "cookie"
            auth_time = session.get("auth_time")
    except Exception as exc:
        logger.debug("WebSocket session auth failed: %s", exc)

    # 2. Signed auth cookie
    if user_id is None:
        cookie_val = websocket.cookies.get(AUTH_COOKIE_NAME)
        if cookie_val:
            try:
                fp = get_client_fingerprint(websocket)
                payload = read_auth_cookie_payload(cookie_val, current_fingerprint=fp)
                if payload and payload.get("user_id"):
                    if not _is_valid_cookie_origin(websocket):
                        logger.warning("WebSocket Rejected: Origin mismatch on auth cookie")
                        return None
                    user_id = int(payload["user_id"])
                    auth_source = "cookie"
                    auth_time = payload.get("auth_time")
            except Exception as exc:
                logger.debug("WebSocket auth cookie validation failed: %s", exc)

    # 3. Authorization Bearer header or ?token= query param
    if user_id is None:
        token = ""
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        if not token:
            token = websocket.query_params.get("token", "").strip()
        if token:
            try:
                payload = decode_token(token)
                if payload.get("type") == "access" and payload.get("sub") is not None:
                    user_id = int(payload["sub"])
                    auth_source = "bearer"
                    token_tv = payload.get("tv")
                    token_iat = payload.get("iat")
            except Exception as exc:
                logger.debug("WebSocket JWT auth failed: %s", exc)

    if user_id is None:
        return None

    # Validate user existence, active status, token_version, and last_password_change_at
    try:
        user_row = query_db(
            "SELECT id, is_active, last_password_change_at, token_version FROM users WHERE id = %s",
            (user_id,),
            one=True,
        )
    except Exception as exc:
        logger.warning("WebSocket user DB lookup failed for user %s: %s", user_id, exc)
        return None

    if not user_row or not bool(user_row.get("is_active", 0)):
        return None

    if token_tv is not None:
        current_tv = int(user_row.get("token_version", 1) or 1)
        try:
            if int(token_tv) != current_tv:
                return None
        except (TypeError, ValueError):
            return None

    last_change = user_row.get("last_password_change_at")
    if last_change is not None:
        try:
            if isinstance(last_change, str):
                last_change_dt = datetime.fromisoformat(last_change)
            else:
                last_change_dt = last_change
            if last_change_dt.tzinfo is None:
                last_change_dt = last_change_dt.replace(tzinfo=timezone.utc)
            last_change_ts = last_change_dt.timestamp()
            if auth_source == "cookie":
                if auth_time is None or float(auth_time) < (last_change_ts - 5):
                    return None
            elif token_iat is not None and float(token_iat) < (last_change_ts - 5):
                return None
        except (ValueError, TypeError, OSError) as exc:
            logger.warning("Failed to parse last_password_change_at in WebSocket auth: %s", exc)
            return None

    return user_id


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    client_ip = get_client_ip(websocket)

    with isolated_connection_scope():
        user_id = _authenticate_websocket(websocket)
    if user_id is None:
        logger.warning("WebSocket Rejected: Unauthenticated connection from %s", client_ip)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Authentication required.")
        return

    # Enforce global and per-IP connection limits
    if len(manager.active_connections) >= MAX_ACTIVE_WS_CONNECTIONS:
        logger.warning("WebSocket Rejected: Global connection limit reached (%s)", MAX_ACTIVE_WS_CONNECTIONS)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Global connection limit reached.")
        return

    if _ws_ip_counts[client_ip] >= MAX_CONNECTIONS_PER_IP:
        logger.warning("WebSocket Rejected: IP %s connection limit reached (%s)", client_ip, MAX_CONNECTIONS_PER_IP)
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Per-IP connection limit reached.")
        return

    _ws_ip_counts[client_ip] += 1
    await manager.connect(websocket, user_id=user_id)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        logger.error("WebSocket error for %s: %s", client_ip, e)
        manager.disconnect(websocket)
    finally:
        remaining = _ws_ip_counts.get(client_ip, 1) - 1
        if remaining <= 0:
            _ws_ip_counts.pop(client_ip, None)
        else:
            _ws_ip_counts[client_ip] = remaining


@router.get("/session/ping")
async def session_ping(request: Request):
    """Silent keep-alive endpoint for updating session cookies during user activity."""
    user_id = request.session.get("user_id")
    return APIResponse.success(data={"active": bool(user_id)})
