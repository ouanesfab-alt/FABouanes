from __future__ import annotations

import asyncio
import json
import logging

from fastapi import WebSocket

logger = logging.getLogger("fabouanes.websockets")


def _get_worker_id() -> str:
    # Lazy import avoids circular import with app.core.events
    from app.core.events import WORKER_ID

    return WORKER_ID


class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.user_connections: dict[int, list[WebSocket]] = {}
        self.loop = None

    def startup(self):
        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def shutdown(self):
        self.loop = None

    async def connect(self, websocket: WebSocket, user_id: int | None = None):
        await websocket.accept()
        self.active_connections.append(websocket)
        if user_id:
            self.user_connections.setdefault(user_id, []).append(websocket)
        self.loop = asyncio.get_running_loop()

    def disconnect(self, websocket: WebSocket, user_id: int | None = None):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        if user_id:
            conns = self.user_connections.get(user_id, [])
            if websocket in conns:
                conns.remove(websocket)
            if not conns and user_id in self.user_connections:
                del self.user_connections[user_id]
        else:
            for uid, conns in list(self.user_connections.items()):
                if websocket in conns:
                    conns.remove(websocket)
                    if not conns:
                        del self.user_connections[uid]

    async def _send_to_connections(self, connections: list[WebSocket], message: str):
        for conn in list(connections):
            try:
                await conn.send_text(message)
            except Exception:
                self.disconnect(conn)

    def _local_broadcast_global(self, message: str):
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._send_to_connections(self.active_connections, message),
                self.loop,
            )

    def _local_broadcast_user(self, user_id: int, message: str):
        conns = self.user_connections.get(user_id, [])
        if conns and self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._send_to_connections(conns, message),
                self.loop,
            )

    def broadcast_sync(self, message: str):
        """Broadcast global (synchrone)."""
        try:
            from app.core.database import execute_db

            worker_id = _get_worker_id()
            payload = json.dumps({"type": "global", "message": message, "sender_id": worker_id})
            execute_db(
                "INSERT INTO pubsub_events (channel, payload, sender_worker_id) VALUES (%s, %s, %s)",
                ("fabouanes:ws_broadcast", payload, worker_id),
            )
            try:
                execute_db("NOTIFY fabouanes_events")
            except Exception as notify_exc:
                logger.debug("NOTIFY fabouanes_events best-effort skipped: %s", notify_exc)
        except Exception as e:
            logger.warning("DB pubsub websocket publish failed: %s", e)

        # Fallback local / run locally immediately
        self._local_broadcast_global(message)

    async def broadcast_async(self, message: str):
        """Broadcast global (asynchrone non-bloquant)."""
        try:
            from app.core.async_db import execute_sql_async

            worker_id = _get_worker_id()
            payload = json.dumps({"type": "global", "message": message, "sender_id": worker_id})
            await execute_sql_async(
                "INSERT INTO pubsub_events (channel, payload, sender_worker_id) VALUES (:channel, :payload, :sender_worker_id)",
                {"channel": "fabouanes:ws_broadcast", "payload": payload, "sender_worker_id": worker_id},
            )
            try:
                await execute_sql_async("NOTIFY fabouanes_events")
            except Exception as notify_exc:
                logger.debug("NOTIFY fabouanes_events best-effort skipped: %s", notify_exc)
        except Exception as e:
            logger.warning("DB pubsub websocket publish async failed: %s", e)

        await self._send_to_connections(self.active_connections, message)

    def broadcast_to_user(self, user_id: int, message: str):
        """Envoie un message uniquement aux connexions de cet utilisateur (synchrone)."""
        try:
            from app.core.database import execute_db

            worker_id = _get_worker_id()
            payload = json.dumps({"type": "user", "user_id": user_id, "message": message, "sender_id": worker_id})
            execute_db(
                "INSERT INTO pubsub_events (channel, payload, sender_worker_id) VALUES (%s, %s, %s)",
                ("fabouanes:ws_broadcast", payload, worker_id),
            )
            try:
                execute_db("NOTIFY fabouanes_events")
            except Exception as notify_exc:
                logger.debug("NOTIFY fabouanes_events best-effort skipped: %s", notify_exc)
        except Exception as e:
            logger.warning("DB pubsub websocket user publish failed: %s", e)

        # Fallback local / run locally immediately
        self._local_broadcast_user(user_id, message)

    async def broadcast_to_user_async(self, user_id: int, message: str):
        """Envoie un message uniquement aux connexions de cet utilisateur (asynchrone)."""
        try:
            from app.core.async_db import execute_sql_async

            worker_id = _get_worker_id()
            payload = json.dumps({"type": "user", "user_id": user_id, "message": message, "sender_id": worker_id})
            await execute_sql_async(
                "INSERT INTO pubsub_events (channel, payload, sender_worker_id) VALUES (:channel, :payload, :sender_worker_id)",
                {"channel": "fabouanes:ws_broadcast", "payload": payload, "sender_worker_id": worker_id},
            )
            try:
                await execute_sql_async("NOTIFY fabouanes_events")
            except Exception as notify_exc:
                logger.debug("NOTIFY fabouanes_events best-effort skipped: %s", notify_exc)
        except Exception as e:
            logger.warning("DB pubsub websocket user publish async failed: %s", e)

        conns = self.user_connections.get(user_id, [])
        if conns:
            await self._send_to_connections(conns, message)


manager = ConnectionManager()


def startup():
    manager.startup()


def shutdown():
    manager.shutdown()
