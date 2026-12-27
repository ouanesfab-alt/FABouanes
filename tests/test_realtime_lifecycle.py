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
async def test_broken_tab_does_not_interrupt_delivery_to_other_tabs():
    manager = ConnectionManager()
    deliveries = []

    async def open_tab(label, owner):
        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            if message["type"] == "websocket.send":
                if label == "broken":
                    raise OSError("closed tab")
                deliveries.append((label, message["text"]))

        channel = WebSocket({"type": "websocket"}, receive, send)
        await manager.connect(channel, user_id=owner)
        return channel

    broken = await open_tab("broken", 12)
    working = await open_tab("working", 12)
    other = await open_tab("other", 17)
    await manager._send_to_connections(manager.user_connections[12], "updated")
    assert deliveries == [("working", "updated")]
    assert broken not in manager.active_connections
    assert manager.user_connections == {12: [working], 17: [other]}
    manager.disconnect(working, user_id=12)
    manager.disconnect(other, user_id=17)
    assert not manager.active_connections and not manager.user_connections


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


@pytest.mark.asyncio
async def test_global_capacity_includes_pending_handshakes(monkeypatch):
    manager = ConnectionManager()
    monkeypatch.setattr(ws, "manager", manager)
    monkeypatch.setattr(ws, "_authenticate_websocket", lambda socket: 41)
    monkeypatch.setattr(ws, "_ws_ip_counts", defaultdict(int))
    monkeypatch.setattr(ws, "MAX_ACTIVE_WS_CONNECTIONS", 1)
    pending = asyncio.Event()
    release = asyncio.Event()
    sent = []

    async def open_socket(ip):
        messages = iter([{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1000}])

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)
            if ip == "127.0.0.1":
                pending.set()
                await release.wait()

        await ws.websocket_endpoint(WebSocket({"type": "websocket", "client": (ip, 5555), "headers": []}, receive, send))

    first = asyncio.create_task(open_socket("127.0.0.1"))
    try:
        await asyncio.wait_for(pending.wait(), 2)
        await open_socket("127.0.0.2")
        assert sent[-1]["type"] == "websocket.close" and sent[-1]["code"] == 1008
    finally:
        release.set()
        await first
    await open_socket("127.0.0.2")
    assert sent[-1]["type"] == "websocket.accept"
    assert not ws._ws_ip_counts and not manager.active_connections
