import asyncio
from collections import defaultdict
from uuid import uuid4

import pytest
from starlette.websockets import WebSocket, WebSocketDisconnect

from app.api import ws
from app.infra.websockets import ConnectionManager


pytestmark = pytest.mark.integration


@pytest.mark.parametrize("limit", ["MAX_CONNECTIONS_PER_IP", "MAX_ACTIVE_WS_CONNECTIONS"])
def test_realtime_capacity_recovers_after_tab_closes(erp_client, monkeypatch, limit):
    monkeypatch.setattr(ws, limit, 1)
    counters = dict(ws._ws_ip_counts)
    with erp_client.websocket_connect("/api/v1/ws") as first:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with erp_client.websocket_connect("/api/v1/ws"):
                pytest.fail("A second tab exceeded the configured capacity")
        assert rejected.value.code == 1008
        first.send_text("ping")
    assert dict(ws._ws_ip_counts) == counters
    with erp_client.websocket_connect("/api/v1/ws") as reopened:
        reopened.send_text("ping")
    assert dict(ws._ws_ip_counts) == counters


def test_real_session_reconnects_and_receives_targeted_messages(erp_client):
    manager = ws.manager
    before = list(manager.active_connections)
    counters = dict(ws._ws_ip_counts)
    assert erp_client.get("/api/v1/session/ping").json()["data"]["active"] is True
    for _ in range(2):
        with erp_client.websocket_connect("/api/v1/ws") as channel:
            assert len(manager.active_connections) == len(before) + 1
            connection = manager.active_connections[-1]
            user_id, = [identifier for identifier, channels in manager.user_connections.items() if connection in channels]
            marker = uuid4().hex
            channel.send_text("ping")
            erp_client.portal.call(manager.broadcast_to_user_async, user_id, marker)
            assert channel.receive_text() == marker
        assert manager.active_connections == before
        assert connection not in manager.user_connections.get(user_id, [])
        assert dict(ws._ws_ip_counts) == counters


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["open", "receive"])
async def test_cancelled_transport_releases_all_registrations(monkeypatch, stage):
    manager = ConnectionManager()
    monkeypatch.setattr(ws, "manager", manager)
    monkeypatch.setattr(ws, "_authenticate_websocket", lambda socket: 41)
    monkeypatch.setattr(ws, "_ws_ip_counts", defaultdict(int))

    async def receive():
        if stage == "open" or manager.active_connections:
            raise asyncio.CancelledError
        return {"type": "websocket.connect"}

    async def send(message):
        assert message["type"] == "websocket.accept"

    socket = WebSocket({"type": "websocket", "client": ("127.0.0.1", 5555), "headers": []}, receive, send)
    with pytest.raises(asyncio.CancelledError):
        await ws.websocket_endpoint(socket)
    assert not manager.active_connections
    assert not manager.user_connections
    assert not ws._ws_ip_counts
