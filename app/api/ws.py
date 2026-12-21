import logging
from collections import defaultdict

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect, status

from app.core.auth_cookie import AUTH_COOKIE_NAME, read_auth_cookie_value
from app.core.jwt_auth import decode_token
from app.infra.websockets import manager
from app.utils.api_response import APIResponse

logger = logging.getLogger("fabouanes.api.ws")
router = APIRouter(prefix="/api/v1")

MAX_ACTIVE_WS_CONNECTIONS = 50
MAX_CONNECTIONS_PER_IP = 10
_ws_ip_counts: dict[str, int] = defaultdict(int)


def _authenticate_websocket(websocket: WebSocket) -> int | None:
    """Authenticate WebSocket via signed session, auth cookie, or Bearer/query JWT."""
    # 1. Starlette session cookie
    try:
        session = websocket.scope.get("session")
        if isinstance(session, dict) and session.get("user_id"):
            return int(session["user_id"])
    except Exception as exc:
        logger.debug("WebSocket session auth failed: %s", exc)
    cookie_val = websocket.cookies.get(AUTH_COOKIE_NAME)
    if cookie_val:
        try:
            from app.core.security import get_client_fingerprint

            fp = get_client_fingerprint(websocket)
            uid = read_auth_cookie_value(cookie_val, current_fingerprint=fp)
            if uid:
                return int(uid)
        except Exception as exc:
            logger.debug("WebSocket auth cookie validation failed: %s", exc)

    # 3. Authorization Bearer header or ?token= query param
    token = ""
    auth_header = websocket.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = websocket.query_params.get("token", "").strip()
    if token:
        try:
            payload = decode_token(token)
            if payload.get("type") == "access" and payload.get("sub"):
                return int(payload["sub"])
        except Exception as exc:
            logger.debug("WebSocket JWT auth failed: %s", exc)

    return None


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    client_ip = websocket.client.host if websocket.client else "unknown"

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
