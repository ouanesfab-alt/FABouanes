"""
Event Bus interne léger — découple les services des effets secondaires.

Usage:
    from app.core.events import emit, DomainEvent

    # Dans un service:
    emit(DomainEvent("create", "raw_material", item_id, name, after=created))

    # Enregistrer un listener custom:
    from app.core.events import on
    on("create.raw_material", my_handler)
"""

from __future__ import annotations

import asyncio
import datetime
import decimal
import json
import logging
import os
import select
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from app.modules.admin.activity_service import log_activity
from app.core.audit import audit_event
from app.core.config import DATABASE_URL
from app.core.database import execute_db, pool_manager, postgres_listener_fileno, query_db
from app.core.uow import register_post_commit_hook
from app.infra.perf_cache import _BACKEND, invalidate_cache_domains
from app.infra.storage import backup_database
from app.infra.websockets import manager
from app.infra.worker import enqueue_background_task
from app.modules.reports.repository import refresh_client_balances_view
from app.modules.admin.alert_service import broadcast_overdue_alerts, check_stock_alerts

logger = logging.getLogger("fabouanes.events")

WORKER_ID = uuid.uuid4().hex


@dataclass
class DomainEvent:
    """Événement métier standardisé."""

    action: str  # "create", "update", "delete"
    entity_type: str  # "raw_material", "sale", "client", ...
    entity_id: int | None = None
    label: str = ""
    before: Any = None
    after: Any = None
    source: str = "web"
    extra: dict = field(default_factory=dict)


class EventJSONEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, (datetime.date, datetime.datetime)):
            return obj.isoformat()
        if isinstance(obj, decimal.Decimal):
            return str(obj)
        if isinstance(obj, set):
            return list(obj)
        try:
            return super().default(obj)
        except TypeError:
            return str(obj)


def _serialize_event(event: DomainEvent, sender_id: str) -> str:
    data = {
        "action": event.action,
        "entity_type": event.entity_type,
        "entity_id": event.entity_id,
        "label": event.label,
        "before": event.before,
        "after": event.after,
        "source": event.source,
        "extra": event.extra,
        "sender_id": sender_id,
    }
    return json.dumps(data, cls=EventJSONEncoder)


def _deserialize_event(json_str: str) -> tuple[DomainEvent, str] | None:
    try:
        data = json.loads(json_str)
        event = DomainEvent(
            action=data["action"],
            entity_type=data["entity_type"],
            entity_id=data.get("entity_id"),
            label=data.get("label", ""),
            before=data.get("before"),
            after=data.get("after"),
            source=data.get("source", "web"),
            extra=data.get("extra", {}),
        )
        return event, data.get("sender_id", "")
    except Exception as e:
        logger.warning("Failed to deserialize domain event: %s", e)
        return None


# ── Registre global des listeners (protégé par RLock) ──
_listeners: dict[str, list[Callable]] = defaultdict(list)
_listeners_lock = threading.RLock()
_background_tasks: set[asyncio.Task[Any]] = set()


def on(event_pattern: str, handler: Callable) -> None:
    """Enregistre un listener.

    Patterns supportés:
        '*'                → tous les événements
        'create.*'         → toutes les créations
        '*.client'         → tout ce qui touche aux clients
        'create.client'    → création de client uniquement
    """
    with _listeners_lock:
        _listeners[event_pattern].append(handler)


def off(event_pattern: str, handler: Callable) -> None:
    """Supprime un listener."""
    with _listeners_lock:
        handlers = _listeners.get(event_pattern, [])
        if handler in handlers:
            handlers.remove(handler)


def _trigger_local_handlers(
    event: DomainEvent, skip_default: bool = False, raise_on_error: bool = False
) -> None:
    patterns = [
        "*",
        f"{event.action}.*",
        f"*.{event.entity_type}",
        f"{event.action}.{event.entity_type}",
    ]
    # Avoid duplicate DB/background side-effects when distributing events across workers
    default_names = {
        "_auto_audit",
        "_auto_activity",
        "_auto_backup",
        "_auto_websocket",
        "_auto_refresh_balances",
        "_auto_check_stock_alert",
        "_auto_domain_cache_invalidation",
        "_auto_rebuild_catalog_embeddings",
    }
    for pattern in patterns:
        with _listeners_lock:
            handlers_snapshot = list(_listeners.get(pattern, []))
        for handler in handlers_snapshot:
            handler_name = getattr(handler, "__name__", type(handler).__name__)
            if skip_default and handler_name in default_names:
                continue
            try:
                handler(event)
            except Exception:
                logger.exception(
                    "Event handler error: %s on pattern '%s' for event %s.%s",
                    handler_name,
                    pattern,
                    event.action,
                    event.entity_type,
                )
                if raise_on_error:
                    raise


def emit(event: DomainEvent) -> None:
    """Publie un événement à tous les listeners concernés (via Outbox si configuré, sinon inline)."""
    is_testing = bool(
        os.getenv("PYTEST_CURRENT_TEST") or os.getenv("FAB_TESTING") == "1" or os.getenv("FASTAPI_ENV") == "test"
    )
    force_outbox = os.getenv("FAB_FORCE_OUTBOX") == "1"
    if force_outbox:
        try:
            payload = _serialize_event(event, WORKER_ID)
            execute_db(
                "INSERT INTO outbox_events (event_type, payload) VALUES (%s, %s)",
                (f"{event.action}.{event.entity_type}", payload),
            )
            logger.debug("Event written to outbox table: %s.%s", event.action, event.entity_type)
            return
        except Exception as e:
            logger.error("Failed to write event to outbox table, falling back inline: %s", e)

    # Fallback to legacy inline behavior (run immediately in request thread)
    # 1. Run local handlers immediately
    _trigger_local_handlers(event)

    # 2. Publish to DB Pub/Sub
    if not is_testing:
        try:
            payload = _serialize_event(event, WORKER_ID)
            execute_db(
                "INSERT INTO pubsub_events (channel, payload, sender_worker_id) VALUES (%s, %s, %s)",
                ("fabouanes:events", payload, WORKER_ID),
            )
            # Notifier les autres workers via PostgreSQL LISTEN/NOTIFY
            try:
                execute_db("NOTIFY fabouanes_events")
            except Exception as notify_exc:
                logger.debug("NOTIFY fabouanes_events best-effort skipped: %s", notify_exc)
        except Exception as e:
            logger.debug("Failed to publish domain event to DB pubsub: %s", e)


# ── Listeners par défaut (remplacent les appels manuels copié-collés) ──


def _auto_audit(event: DomainEvent) -> None:
    """Enregistre automatiquement un événement d'audit."""
    if event.action == "invalidate":
        return
    audit_event(
        f"{event.action}_{event.entity_type}",
        event.entity_type,
        event.entity_id,
        source=event.source,
        before=event.before,
        after=event.after,
    )


def _auto_activity(event: DomainEvent) -> None:
    """Log l'activité utilisateur automatiquement."""
    if event.action == "invalidate":
        return
    log_activity(
        f"{event.action}_{event.entity_type}",
        event.entity_type,
        event.entity_id,
        event.label,
    )


def _auto_backup(event: DomainEvent) -> None:
    """Déclenche un backup après les mutations (create/update/delete)."""
    reason = f"{event.action}_{event.entity_type}"
    register_post_commit_hook(lambda: backup_database(reason))


def _auto_websocket(event: DomainEvent) -> None:
    """Diffuse un message WebSocket lors d'une modification d'opération (déchargé post-commit)."""
    if event.entity_type in ("sale", "purchase", "payment", "sale_document", "purchase_document"):
        register_post_commit_hook(lambda: manager.broadcast_sync("refresh_operations"))


def _auto_refresh_balances(event: DomainEvent) -> None:
    """Refresh the mv_client_balances materialized view after financial mutations (déchargé post-commit)."""
    if event.entity_type in ("sale", "raw_sale", "payment", "client", "sale_document"):
        register_post_commit_hook(refresh_client_balances_view)


def _auto_check_stock_alert(event: DomainEvent) -> None:
    """Déclenche la vérification des alertes de stock après une modification d'inventaire (déchargé post-commit)."""
    if event.action == "invalidate":
        return
    if event.entity_type in (
        "sale", "raw_sale", "sale_document", "purchase", "purchase_document",
        "production_batch", "production", "raw_material", "finished_product",
    ):
        register_post_commit_hook(check_stock_alerts)


def _auto_domain_cache_invalidation(event: DomainEvent) -> None:
    """Invalidation chirurgicale du cache basée sur les tags/domaines métier concernés."""
    if event.action == "invalidate":
        return

    domains = set()
    et = event.entity_type
    if et in ("sale", "raw_sale", "sale_document"):
        domains.update(["sales", "stock", "dashboard", "clients", "client_detail", "contacts_context"])
    elif et in ("purchase", "purchase_document"):
        domains.update(["purchases", "dashboard", "stock", "productions_context"])
    elif et in ("payment",):
        domains.update(["sales", "purchases", "clients", "client_detail", "contacts_context", "dashboard"])
    elif et in ("raw_material", "finished_product", "production_batch", "production", "stock", "inventory"):
        domains.update(["stock", "dashboard", "productions_context"])
    elif et in ("client",):
        domains.update(["clients", "client_detail", "contacts_context", "dashboard"])
    elif et in ("supplier",):
        domains.update(["clients", "contacts_context", "supplier_detail_context", "dashboard"])
    elif et in ("expense",):
        domains.update(["dashboard"])
    else:
        domains.add("dashboard")

    if domains:
        d_list = list(domains)
        register_post_commit_hook(lambda d=d_list: invalidate_cache_domains(*d))


def _auto_invalidate_cache(event: DomainEvent) -> None:
    if event.action == "invalidate" and event.entity_type == "cache":
        domains = event.extra.get("domains") or []
        if domains:
            try:
                _BACKEND.invalidate_domains(*domains)
            except Exception as e:
                logger.debug("Failed to handle remote cache invalidation: %s", e)


def _auto_invalidate_client_cache(event: DomainEvent) -> None:
    if event.action == "invalidate" and event.entity_type == "client_cache":
        client_id = event.extra.get("client_id")
        if client_id is not None:
            try:
                keys_to_delete = [
                    ("client_detail", client_id),
                    ("client_history", client_id),
                    ("client_account", client_id),
                    ("client_detail_context", client_id),
                    ("client_history_context", client_id),
                ]
                if hasattr(_BACKEND, "invalidate_keys"):
                    _BACKEND.invalidate_keys(*keys_to_delete)
                else:
                    _BACKEND.invalidate_domains("client_detail", "client_history", "client_account")
            except Exception as e:
                logger.debug("Failed to handle remote client cache invalidation: %s", e)


def _auto_invalidate_all_cache(event: DomainEvent) -> None:
    if event.action == "invalidate" and event.entity_type == "all_cache":
        try:
            _BACKEND.clear()
        except Exception as e:
            logger.debug("Failed to clear remote cache: %s", e)


def _auto_rebuild_catalog_embeddings(event: DomainEvent) -> None:
    """Déclenche la regénération des embeddings après une modification du catalogue."""
    if event.action == "invalidate":
        return
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            task = loop.create_task(enqueue_background_task("rebuild_catalog_embeddings_task"))
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)
        else:
            from app.core.async_db import dispose_current_loop_engine

            async def _enqueue_and_dispose() -> None:
                try:
                    await enqueue_background_task("rebuild_catalog_embeddings_task")
                finally:
                    await dispose_current_loop_engine()

            try:
                asyncio.run(_enqueue_and_dispose())
            except Exception:
                logger.debug("Catalog embedding enqueue fallback failed (non-critical)")
    except Exception:
        logger.debug("Catalog embedding rebuild trigger failed (non-critical)")


def reset_default_listeners() -> None:
    """Enregistre tous les listeners par défaut sur l'Event Bus."""
    _listeners.clear()
    on("invalidate.cache", _auto_invalidate_cache)
    on("invalidate.client_cache", _auto_invalidate_client_cache)
    on("invalidate.all_cache", _auto_invalidate_all_cache)
    on("*", _auto_audit)
    on("*", _auto_activity)
    on("create.*", _auto_backup)
    on("update.*", _auto_backup)
    on("delete.*", _auto_backup)

    on("create.*", _auto_websocket)
    on("update.*", _auto_websocket)
    on("delete.*", _auto_websocket)

    on("create.*", _auto_refresh_balances)
    on("update.*", _auto_refresh_balances)
    on("delete.*", _auto_refresh_balances)

    on("create.*", _auto_check_stock_alert)
    on("update.*", _auto_check_stock_alert)
    on("delete.*", _auto_check_stock_alert)

    on("create.*", _auto_domain_cache_invalidation)
    on("update.*", _auto_domain_cache_invalidation)
    on("delete.*", _auto_domain_cache_invalidation)

    on("*.raw_material", _auto_rebuild_catalog_embeddings)
    on("*.finished_product", _auto_rebuild_catalog_embeddings)


reset_default_listeners()


# Choix importants :
# 1. Utilisation de BackgroundScheduler pour exécuter des tâches récurrentes de façon asynchrone sans bloquer l'application.
# 2. Enregistrement de la tâche daily_overdue_alerts à 8h chaque jour avec replace_existing=True pour éviter les doublons au redémarrage.

try:
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
except ImportError:
    scheduler = None


_db_listener_thread = None
_db_listener_running = False
_last_seen_pubsub_id = 0


def _open_pubsub_listen_conn():
    """Open a dedicated PostgreSQL LISTEN connection for fabouanes_events."""
    conn = pool_manager.connect_database(DATABASE_URL)
    try:
        conn.execute("LISTEN fabouanes_events").close()
        conn.commit()
        fileno = postgres_listener_fileno(conn)
    except Exception:
        _close_pubsub_listen_conn(conn)
        raise
    if fileno is not None:
        logger.info("LISTEN/NOTIFY active on fabouanes_events (fd=%d)", fileno)
        return conn, fileno
    logger.info("LISTEN/NOTIFY setup: no socket found, falling back to polling")
    return conn, None


def _close_pubsub_listen_conn(listen_conn) -> None:
    if listen_conn is not None:
        try:
            listen_conn.execute("UNLISTEN fabouanes_events").close()
            listen_conn.commit()
        except Exception as exc:
            logger.debug("UNLISTEN failed: %s", exc)
        try:
            listen_conn.close()
        except Exception as close_exc:
            logger.debug("LISTEN connection close error: %s", close_exc)


def _db_event_listener_loop():
    global _db_listener_running, _last_seen_pubsub_id

    # Initialize last seen ID to current max
    try:
        max_row = query_db("SELECT MAX(id) as max_id FROM pubsub_events", one=True)
        if max_row and max_row.get("max_id"):
            _last_seen_pubsub_id = int(max_row["max_id"])
    except Exception:
        logger.debug("Initial pubsub max_id fetch failed (will start from 0)")

    # Try to set up a dedicated LISTEN connection
    listen_conn = None
    listen_fileno = None
    last_reconnect_attempt = time.monotonic()
    try:
        listen_conn, listen_fileno = _open_pubsub_listen_conn()
    except Exception as e:
        logger.info("LISTEN/NOTIFY setup failed (%s), falling back to polling", e)
        listen_conn = None
        listen_fileno = None

    while _db_listener_running:
        try:
            # Attempt periodic reconnect when LISTEN connection is missing
            if listen_conn is None and (time.monotonic() - last_reconnect_attempt) >= 5.0:
                last_reconnect_attempt = time.monotonic()
                try:
                    listen_conn, listen_fileno = _open_pubsub_listen_conn()
                except Exception as e:
                    logger.debug("LISTEN/NOTIFY reconnect failed (%s), continuing with polling", e)
                    listen_conn = None
                    listen_fileno = None

            # Wait for notification (1.0s interval so shutdown() joins cleanly)
            if listen_fileno is not None:
                try:
                    readable, _, _ = select.select([listen_fileno], [], [], 1.0)
                    if readable:
                        # Drain notifications from pg8000
                        try:
                            listen_conn.execute("SELECT 1").close()
                            listen_conn.commit()
                        except Exception:
                            logger.debug("LISTEN commit failed, resetting connection for reconnect")
                            _close_pubsub_listen_conn(listen_conn)
                            listen_conn = None
                            listen_fileno = None
                            last_reconnect_attempt = time.monotonic()
                except (OSError, ValueError):
                    # Socket closed, reset connection and reconnect on subsequent iteration
                    _close_pubsub_listen_conn(listen_conn)
                    listen_conn = None
                    listen_fileno = None
                    last_reconnect_attempt = time.monotonic()
                    time.sleep(1.0)
            else:
                time.sleep(1.0)

            if not _db_listener_running:
                break

            # Poll for new events from other workers
            rows = query_db(
                """
                SELECT id, channel, payload
                FROM pubsub_events
                WHERE sender_worker_id != %s AND id > %s
                ORDER BY id ASC
                """,
                (WORKER_ID, _last_seen_pubsub_id),
            )
            for row in rows or []:
                _last_seen_pubsub_id = max(_last_seen_pubsub_id, int(row["id"]))
                if row["channel"] == "fabouanes:ws_broadcast":
                    try:
                        data = json.loads(row["payload"])
                        msg_type = data.get("type")
                        msg = data.get("message")
                        if msg_type == "global":
                            manager._local_broadcast_global(msg)
                        elif msg_type == "user":
                            user_id = data.get("user_id")
                            if user_id is not None:
                                manager._local_broadcast_user(int(user_id), msg)
                    except Exception as e:
                        logger.warning("Failed to process remote websocket broadcast: %s", e)
                else:
                    res = _deserialize_event(row["payload"])
                    if res:
                        event, sender_id = res
                        _trigger_local_handlers(event, skip_default=True)

            # Prune events older than 10 minutes
            execute_db("DELETE FROM pubsub_events WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '10 minutes'")
        except Exception as e:
            logger.debug("Failed to poll/prune pubsub_events: %s", e)
            time.sleep(1.0)  # Rate-limit en cas d'erreur

    # Cleanup LISTEN connection
    _close_pubsub_listen_conn(listen_conn)


def _run_overdue_alerts_job() -> None:
    """Sync wrapper for APScheduler BackgroundScheduler to run broadcast_overdue_alerts()."""
    from app.core.async_db import dispose_current_loop_engine

    async def _run() -> None:
        try:
            await broadcast_overdue_alerts()
        finally:
            await dispose_current_loop_engine()

    asyncio.run(_run())


def startup():
    """Démarre le planificateur de tâches en arrière-plan et le listener de base de données Pub/Sub."""
    global _db_listener_thread, _db_listener_running

    # Start DB Pub/Sub listener
    if not _db_listener_running:
        # Nettoyer les anciens événements au démarrage pour garder la table légère
        try:
            execute_db("DELETE FROM pubsub_events WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '10 minutes'")
        except Exception:
            logger.debug("Startup pubsub cleanup failed (non-critical)")
        _db_listener_running = True
        _db_listener_thread = threading.Thread(target=_db_event_listener_loop, daemon=True)
        _db_listener_thread.start()
        logger.info("DB Pub/Sub Event Bus listener started (worker_id=%s, mode=LISTEN/NOTIFY+fallback)", WORKER_ID)

    if scheduler:
        try:
            if not scheduler.running:
                scheduler.start()
            scheduler.add_job(
                _run_overdue_alerts_job,
                "cron",
                hour=8,
                minute=0,  # Chaque jour à 8h
                id="daily_overdue_alerts",
                replace_existing=True,
            )
            logger.info("Scheduler APScheduler démarré et tâche d'alertes enregistrée.")
        except Exception as e:
            logger.error("Erreur lors du démarrage du scheduler : %s", e)


def shutdown():
    """Arrête le planificateur et le listener DB Pub/Sub."""
    global _db_listener_running, _db_listener_thread
    if scheduler and scheduler.running:
        try:
            scheduler.shutdown()
            logger.info("Scheduler APScheduler arrêté.")
        except Exception as e:
            logger.error("Erreur lors de l'arrêt du scheduler : %s", e)

    if _db_listener_running:
        _db_listener_running = False
        if _db_listener_thread is not None and _db_listener_thread.is_alive():
            _db_listener_thread.join(timeout=2.0)
        logger.info("DB Pub/Sub Event Bus listener arrêté.")
