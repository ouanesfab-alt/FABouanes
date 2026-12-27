from collections import defaultdict
from datetime import datetime, timezone
from unittest.mock import ANY, AsyncMock, Mock

import pytest
from fastapi import WebSocket, WebSocketDisconnect

from app.api import ws
from app.core.auth_cookie import build_auth_cookie_value
from app.core.jwt_auth import create_access_token
from app.infra.websockets import ConnectionManager

pytestmark = pytest.mark.integration


def socket_for(*, session=None, query="", **headers):
    return WebSocket(
        {
            "type": "websocket",
            "client": ("192.0.2.1", 5000),
            "session": session,
            "headers": [(name.encode(), value.encode()) for name, value in headers.items()],
            "query_string": query.encode(),
        },
        AsyncMock(),
        AsyncMock(),
    )


@pytest.fixture
def account(monkeypatch):
    row = {"id": 41, "is_active": True, "token_version": 3}
    monkeypatch.setattr(ws, "query_db", Mock(return_value=row))
    return row


def test_two_tabs_share_delivery_and_release_capacity(erp_client, monkeypatch):
    monkeypatch.setattr(ws, "manager", ConnectionManager())
    monkeypatch.setattr(ws, "_ws_ip_counts", defaultdict(int))
    monkeypatch.setattr(ws, "MAX_CONNECTIONS_PER_IP", 2)
    monkeypatch.setattr(ws, "MAX_ACTIVE_WS_CONNECTIONS", 3)
    assert erp_client.get("/api/v1/session/ping").json()["data"]["active"] is True
    with erp_client.websocket_connect("/api/v1/ws") as first:
        with erp_client.websocket_connect("/api/v1/ws") as second:
            (owner,) = ws.manager.user_connections
            assert len(ws.manager.user_connections[owner]) == 2
            for limit, reason in [(3, "Per-IP"), (2, "Global")]:
                monkeypatch.setattr(ws, "MAX_ACTIVE_WS_CONNECTIONS", limit)
                with pytest.raises(WebSocketDisconnect) as rejected:
                    with erp_client.websocket_connect("/api/v1/ws"):
                        pytest.fail("Third tab admitted")
                assert rejected.value.code == 1008
                assert rejected.value.reason == f"{reason} connection limit reached."
                assert list(ws._ws_ip_counts.values()) == [2]
            first.send_text("ping")
            erp_client.portal.call(ws.manager.broadcast_to_user_async, owner, "updated")
            assert first.receive_text() == second.receive_text() == "updated"
        assert list(ws._ws_ip_counts.values()) == [1]
        assert len(ws.manager.user_connections[owner]) == 1
    assert not ws._ws_ip_counts
    assert not ws.manager.active_connections
    assert not ws.manager.user_connections


@pytest.mark.parametrize("source", ["session", "cookie"])
@pytest.mark.parametrize("host,origin", [("", "https://erp"), ("erp", "https://other"), ("erp", "https://[")])
def test_invalid_origin_rejects_cookie_identity_without_fallback(account, source, host, origin):
    headers = {"host": host, "origin": origin, "authorization": "Bearer " + create_access_token(41, "admin", 3)}
    if source == "cookie":
        headers["cookie"] = f"{ws.AUTH_COOKIE_NAME}={build_auth_cookie_value(41)}"
    channel = socket_for(session={"user_id": 41} if source == "session" else None, **headers)
    assert ws._authenticate_websocket(channel) is None
    ws.query_db.assert_not_called()


def test_fingerprint_mismatch_rejects_even_with_valid_cookie(account):
    channel = socket_for(
        session={"user_id": 41, "fingerprint": "other"},
        cookie=f"{ws.AUTH_COOKIE_NAME}={build_auth_cookie_value(41)}",
    )
    assert ws._authenticate_websocket(channel) is None
    ws.query_db.assert_not_called()


@pytest.mark.parametrize("age,expected", [(5, 41), (6, None)])
def test_signed_cookie_password_change_grace_after_bad_session(account, age, expected):
    changed = datetime(2024, 1, 1, tzinfo=timezone.utc)
    account["last_password_change_at"] = changed.isoformat()
    value = build_auth_cookie_value(41, auth_time=int(changed.timestamp()) - age)
    channel = socket_for(
        session={"user_id": "bad"}, host="ERP:443", origin="https://erp:443", cookie=f"{ws.AUTH_COOKIE_NAME}={value}"
    )
    assert ws._authenticate_websocket(channel) == expected


def test_cookie_reader_failure_falls_back_to_query_token(account, monkeypatch):
    monkeypatch.setattr(ws, "read_auth_cookie_payload", Mock(side_effect=ValueError("serializer")))
    token = create_access_token(41, "admin", 3)
    channel = socket_for(cookie=f"{ws.AUTH_COOKIE_NAME}=broken", query=f"token={token}")
    assert ws._authenticate_websocket(channel) == 41
    ws.query_db.assert_called_once_with(ANY, (41,), one=True)


def test_revoked_bearer_takes_precedence_over_query(account):
    revoked = create_access_token(41, "admin", 2)
    valid = create_access_token(41, "admin", 3)
    assert ws._authenticate_websocket(socket_for(authorization=f"Bearer {revoked}", query=f"token={valid}")) is None
    assert ws._authenticate_websocket(socket_for(authorization=f"bEaReR {valid}")) == 41


@pytest.mark.parametrize("claims", [{"tv": "invalid"}, {"iat": 1}, {}])
def test_invalid_version_or_missing_or_stale_issue_time(account, monkeypatch, claims):
    account["last_password_change_at"] = datetime(2024, 1, 1)
    monkeypatch.setattr(ws, "decode_token", lambda token: {"type": "access", "sub": "41", **claims})
    assert ws._authenticate_websocket(socket_for(query="token=access")) is None


@pytest.mark.parametrize("row", [None, {"is_active": False}, {"is_active": True, "last_password_change_at": "bad"}])
def test_invalid_account_rejected(monkeypatch, row):
    monkeypatch.setattr(ws, "query_db", Mock(return_value=row))
    assert ws._authenticate_websocket(socket_for(session={"user_id": 41})) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("query,lookups", [("token=broken", 0), ("", 1)])
async def test_auth_failure_closes_before_accept(monkeypatch, query, lookups):
    lookup = Mock(side_effect=OSError("database offline"))
    monkeypatch.setattr(ws, "query_db", lookup)
    channel = socket_for(query=query, session=None if query else {"user_id": 41})
    send = AsyncMock()
    monkeypatch.setattr(channel, "send", send)
    await ws.websocket_endpoint(channel)
    send.assert_awaited_once_with({"type": "websocket.close", "code": 1008, "reason": "Authentication required."})
    assert lookup.call_count == lookups


@pytest.mark.asyncio
async def test_transport_failure_unregisters_user_and_ip(account, monkeypatch):
    monkeypatch.setattr(ws, "manager", ConnectionManager())
    monkeypatch.setattr(ws, "_ws_ip_counts", defaultdict(int))
    channel = socket_for(session={"user_id": 41})
    receive = AsyncMock(side_effect=[{"type": "websocket.connect"}, OSError("lost")])
    monkeypatch.setattr(channel, "_receive", receive)
    await ws.websocket_endpoint(channel)
    assert receive.await_count == 2
    assert not ws.manager.active_connections
    assert not ws.manager.user_connections
    assert not ws._ws_ip_counts
