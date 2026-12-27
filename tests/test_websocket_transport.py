import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import async_db, database
from app.infra import websockets


class Inbox:
    def __init__(self):
        self.messages = asyncio.Queue()
        self.connected = False

    async def accept(self):
        self.connected = True

    async def send_text(self, message):
        if not self.connected:
            raise ConnectionError("tab closed")
        self.messages.put_nowait(message)

    async def next_message(self):
        return await asyncio.wait_for(self.messages.get(), timeout=2)


def test_manager_before_loop_start(monkeypatch):
    manager = websockets.ConnectionManager()
    monkeypatch.setattr(websockets, "manager", manager)
    websockets.startup()
    assert manager.loop is None
    websockets.shutdown()
    assert manager.loop is None


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("synchronous", [True, False])
async def test_publication_matches_local_recipient_selection(synchronous, monkeypatch):
    manager = websockets.ConnectionManager()
    first, other, closed = Inbox(), Inbox(), Inbox()
    for socket, owner in ((first, 11), (closed, 11), (other, 12)):
        await manager.connect(socket, owner)
    closed.connected = False
    ddl = "CREATE TEMP TABLE pubsub_events(id serial, channel text, payload text, sender_worker_id text) ON COMMIT DROP"
    query = "SELECT channel, payload, sender_worker_id FROM pg_temp.pubsub_events ORDER BY id"
    if synchronous:
        with database.db_transaction() as connection:
            connection.execute(ddl).close()
            manager.broadcast_to_user(11, "personal")
            assert await first.next_message() == "personal"
            manager.broadcast_sync("all")
            assert await first.next_message() == "all"
            with connection.execute(query) as cursor:
                entries = [dict(row) for row in cursor.fetchall()]
    else:
        async with async_db.get_async_engine().connect() as connection:
            await connection.begin()
            await connection.execute(text(ddl))
            factory = async_sessionmaker(connection, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(async_db, "get_async_sessionmaker", lambda: factory)
            await manager.broadcast_to_user_async(11, "personal")
            assert await first.next_message() == "personal"
            await manager.broadcast_async("all")
            assert await first.next_message() == "all"
            entries = (await connection.execute(text(query))).mappings().all()
    assert await other.next_message() == "all"
    assert first.messages.empty() and other.messages.empty() and closed.messages.empty()
    assert manager.active_connections == [first, other]
    assert manager.user_connections == {11: [first], 12: [other]}
    worker = websockets._get_worker_id()
    assert [json.loads(row["payload"]) for row in entries] == [
        {"type": "user", "message": "personal", "user_id": 11, "sender_id": worker},
        {"type": "global", "message": "all", "sender_id": worker},
    ]
    assert all(row["sender_worker_id"] == worker and row["channel"] == "fabouanes:ws_broadcast" for row in entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["insert", "notification"])
async def test_publication_failure_never_blocks_local_delivery(monkeypatch, failure):
    def write(query, *args):
        if failure == "insert" or query.startswith("NOTIFY"):
            raise OSError("offline")

    sync = Mock(side_effect=write)
    asynchronous = AsyncMock(side_effect=write)
    monkeypatch.setattr(database, "execute_db", sync)
    monkeypatch.setattr(async_db, "execute_sql_async", asynchronous)
    manager = websockets.ConnectionManager()
    active, disconnected = Inbox(), Inbox()
    await manager.connect(active, 11)
    await manager.connect(disconnected, 12)
    disconnected.connected = False
    manager.broadcast_sync("one")
    assert await active.next_message() == "one"
    manager.broadcast_to_user(11, "two")
    assert await active.next_message() == "two"
    await manager.broadcast_async("three")
    await manager.broadcast_to_user_async(11, "four")
    assert await active.next_message() == "three"
    assert await active.next_message() == "four"
    assert manager.user_connections == {11: [active]}
    assert sync.call_count == asynchronous.await_count == (2 if failure == "insert" else 4)
