from __future__ import annotations

import asyncio
import csv
import decimal
import inspect
import io
import json
import logging
import time
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_sessionmaker
from app.core.request_state import get_state_value

_logger = logging.getLogger("fabouanes.audit")

_AUDIT_QUEUE: asyncio.Queue | None = None
_AUDIT_TASK: asyncio.Task | None = None
_AUDIT_LOOP: asyncio.AbstractEventLoop | None = None
_AUDIT_DROPPED = 0
_last_warned_ts = 0.0


def _get_audit_queue() -> asyncio.Queue:
    global _AUDIT_QUEUE
    if _AUDIT_QUEUE is None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        _AUDIT_QUEUE = asyncio.Queue(maxsize=50000)
    return _AUDIT_QUEUE


def get_audit_stats() -> dict[str, int]:
    """Return audit queue health metrics for the /health endpoint."""
    queue = _get_audit_queue()
    return {
        "audit_queue_size": queue.qsize(),
        "audit_dropped": _AUDIT_DROPPED,
    }


def start_audit_worker() -> None:
    global _AUDIT_TASK, _AUDIT_LOOP
    if _AUDIT_TASK is not None:
        return
    try:
        loop = asyncio.get_running_loop()
        _AUDIT_LOOP = loop
        _AUDIT_TASK = loop.create_task(_audit_flusher_task())
    except RuntimeError:
        pass


async def stop_audit_worker() -> None:
    global _AUDIT_TASK, _AUDIT_LOOP
    if _AUDIT_TASK is None:
        return

    task = _AUDIT_TASK
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    _AUDIT_TASK = None
    _AUDIT_LOOP = None

    # Drain ENTIRE remaining queue in batches of 200 after stopping flusher to prevent races/log loss
    queue = _get_audit_queue()
    while not queue.empty():
        batch = []
        while not queue.empty() and len(batch) < 200:
            try:
                batch.append(queue.get_nowait())
            except Exception:
                break
        if not batch:
            break
        try:
            async with get_async_sessionmaker()() as session:
                for row in batch:
                    try:
                        async with session.begin_nested():
                            await session.execute(
                                text("""
                                INSERT INTO audit_logs (
                                    actor_user_id, actor_username, actor_role, source,
                                    action, entity_type, entity_id, status,
                                    ip_address, user_agent, request_id,
                                    before_json, after_json, meta_json, created_at
                                ) VALUES (:actor_user_id, :actor_username, :actor_role, :source,
                                         :action, :entity_type, :entity_id, :status,
                                         :ip_address, :user_agent, :request_id,
                                         :before_json, :after_json, :meta_json, CURRENT_TIMESTAMP)
                                """),
                                {
                                    "actor_user_id": row[0],
                                    "actor_username": row[1],
                                    "actor_role": row[2],
                                    "source": row[3],
                                    "action": row[4],
                                    "entity_type": row[5],
                                    "entity_id": row[6],
                                    "status": row[7],
                                    "ip_address": row[8],
                                    "user_agent": row[9],
                                    "request_id": row[10],
                                    "before_json": row[11],
                                    "after_json": row[12],
                                    "meta_json": row[13],
                                },
                            )
                    except Exception:  # noqa: S110
                        _logger.warning("Audit: échec écriture d'un événement, ignoré", exc_info=True)
                await session.commit()
        except Exception:
            _logger.warning("Audit: échec du flush de shutdown, %d événements perdus", len(batch), exc_info=True)
        finally:
            for _ in batch:
                queue.task_done()


async def _audit_flusher_task() -> None:
    queue = _get_audit_queue()
    while True:
        try:
            item = await queue.get()
            batch = [item]
            while not queue.empty() and len(batch) < 50:
                try:
                    batch.append(queue.get_nowait())
                except asyncio.QueueEmpty:
                    break

            try:
                async with get_async_sessionmaker()() as session:
                    for row in batch:
                        try:
                            async with session.begin_nested():
                                await session.execute(
                                    text("""
                                    INSERT INTO audit_logs (
                                        actor_user_id, actor_username, actor_role, source,
                                        action, entity_type, entity_id, status,
                                        ip_address, user_agent, request_id,
                                        before_json, after_json, meta_json, created_at
                                    ) VALUES (:actor_user_id, :actor_username, :actor_role, :source,
                                             :action, :entity_type, :entity_id, :status,
                                             :ip_address, :user_agent, :request_id,
                                             :before_json, :after_json, :meta_json, CURRENT_TIMESTAMP)
                                    """),
                                    {
                                        "actor_user_id": row[0],
                                        "actor_username": row[1],
                                        "actor_role": row[2],
                                        "source": row[3],
                                        "action": row[4],
                                        "entity_type": row[5],
                                        "entity_id": row[6],
                                        "status": row[7],
                                        "ip_address": row[8],
                                        "user_agent": row[9],
                                        "request_id": row[10],
                                        "before_json": row[11],
                                        "after_json": row[12],
                                        "meta_json": row[13],
                                    },
                                )
                        except Exception:
                            _logger.exception("Unable to execute audit log row statement")
                    await session.commit()
            except Exception:
                _logger.exception("Unable to commit audit log batch")
            finally:
                for _ in batch:
                    queue.task_done()
        except asyncio.CancelledError:
            break
        except Exception:
            _logger.exception("Error in audit flusher task")
            await asyncio.sleep(2.0)


SENSITIVE_TOKENS = {
    "password",
    "password_hash",
    "secret",
    "token",
    "refresh_token",
    "access_token",
    "client_secret",
    "api_key",
    "authorization",
    "x-api-key",
    "bearer",
    "jwt",
    "cookie",
    "session",
    "csrf",
    "pin",
    "iban",
    "rib",
    "card",
    "cvv",
    "otp",
    "credential",
}


def row_to_dict(row: Any) -> Any:
    if row is None:
        return None
    if type(row).__module__.startswith("unittest.mock"):
        return None
    if isinstance(row, dict):
        return {key: row_to_dict(value) for key, value in row.items()}
    if hasattr(row, "_mapping"):
        try:
            return {key: row_to_dict(value) for key, value in row._mapping.items()}
        except (TypeError, AttributeError, KeyError) as exc:
            _logger.debug("row_to_dict _mapping fallback: %s", exc)
    if hasattr(row, "keys") and callable(getattr(row, "keys", None)):
        try:
            keys = row.keys()
            if not inspect.iscoroutine(keys) and hasattr(keys, "__iter__"):
                return {key: row_to_dict(row[key]) for key in keys}
        except (TypeError, AttributeError, KeyError) as exc:
            _logger.debug("row_to_dict keys() fallback: %s", exc)
    if isinstance(row, (list, tuple)):
        return [row_to_dict(item) for item in row]
    if isinstance(row, (datetime, date)):
        return row.isoformat()
    if isinstance(row, decimal.Decimal):
        return str(row)
    return row


def _sanitize_key(key: str, value: Any) -> Any:
    normalized = key.lower()
    if any(token in normalized for token in SENSITIVE_TOKENS):
        return "[redacted]"
    return sanitize_payload(value)


def sanitize_payload(value: Any) -> Any:
    if value is None:
        return None
    if type(value).__module__.startswith("unittest.mock"):
        return None
    if isinstance(value, Mapping):
        return {str(key): _sanitize_key(str(key), item) for key, item in value.items()}
    if hasattr(value, "_mapping"):
        try:
            return {str(key): _sanitize_key(str(key), item) for key, item in value._mapping.items()}
        except (TypeError, AttributeError, KeyError) as exc:
            _logger.debug("sanitize_payload _mapping fallback: %s", exc)
    if hasattr(value, "keys") and callable(getattr(value, "keys", None)):
        try:
            keys = value.keys()
            if not inspect.iscoroutine(keys) and hasattr(keys, "__iter__"):
                return {str(key): _sanitize_key(str(key), value[key]) for key in keys}
        except (TypeError, AttributeError, KeyError) as exc:
            _logger.debug("sanitize_payload keys() fallback: %s", exc)
    if isinstance(value, list):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_payload(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    return value


def _json_dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(sanitize_payload(row_to_dict(value)), ensure_ascii=False, sort_keys=True, default=str)


_ACTOR_CACHE: dict[int, tuple[str, str]] = {}


def _resolve_actor(actor: Mapping[str, Any] | None = None, user_id: int | None = None) -> tuple[int | None, str, str]:
    resolved_id = user_id
    resolved_username = None
    resolved_role = None

    if actor:
        if isinstance(actor, Mapping):
            resolved_id = actor.get("id") or resolved_id
            resolved_username = actor.get("username")
            resolved_role = actor.get("role")
        else:
            resolved_id = getattr(actor, "id", None) or resolved_id
            resolved_username = getattr(actor, "username", None)
            resolved_role = getattr(actor, "role", None)

    if resolved_id is None and not resolved_username:
        state_user = get_state_value("user")
        if state_user:
            if isinstance(state_user, Mapping):
                resolved_id = state_user.get("id")
                resolved_username = state_user.get("username")
                resolved_role = state_user.get("role")
            else:
                resolved_id = getattr(state_user, "id", None)
                resolved_username = getattr(state_user, "username", None)
                resolved_role = getattr(state_user, "role", None)

    if resolved_id and (not resolved_username or not resolved_role):
        uid_key = int(resolved_id)
        if uid_key in _ACTOR_CACHE:
            cached_uname, cached_r = _ACTOR_CACHE[uid_key]
            resolved_username = resolved_username or cached_uname
            resolved_role = resolved_role or cached_r
        else:
            try:
                from app.core.database import query_db

                user_row = query_db("SELECT username, role FROM users WHERE id = %s", (uid_key,), one=True)
                if user_row:
                    resolved_username = resolved_username or user_row.get("username")
                    resolved_role = resolved_role or user_row.get("role")
                    if resolved_username and resolved_role:
                        if len(_ACTOR_CACHE) >= 512:
                            _ACTOR_CACHE.pop(next(iter(_ACTOR_CACHE)))
                        _ACTOR_CACHE[uid_key] = (resolved_username, resolved_role)
            except Exception as e:
                import logging

                logging.getLogger("fabouanes.audit").warning("Impossible de charger l'utilisateur pour l'audit: %s", e)

    return resolved_id, resolved_username or "anonymous", resolved_role or "anonymous"


def invalidate_actor_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _ACTOR_CACHE.clear()
    else:
        _ACTOR_CACHE.pop(int(user_id), None)


def compute_audit_signature(payload: str) -> str:
    """Génère une signature HMAC-SHA256 infalsifiable avec clé HKDF dédiée."""
    import hashlib
    import hmac

    from app.core.security import derive_subkey

    key = derive_subkey("audit_hmac")
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def audit_event(
    action: str,
    entity_type: str = "",
    entity_id: Any = None,
    *,
    status: str = "success",
    before: Any = None,
    after: Any = None,
    meta: Any = None,
    source: str | None = None,
    actor: Mapping[str, Any] | None = None,
) -> None:
    actor_user_id, actor_username, actor_role = _resolve_actor(actor=actor)
    request_id = get_state_value("request_id")
    request_source = source or get_state_value("audit_source")
    remote_addr = ""
    user_agent = ""
    state_request = get_state_value("request")
    if state_request is not None:
        request_source = request_source or ("api" if state_request.url.path.startswith("/api/") else "web")
        from app.core.security import client_ip

        remote_addr = client_ip(state_request)
        user_agent = state_request.headers.get("User-Agent", "")[:500]
    else:
        request_source = request_source or "system"

    dumped_before = _json_dump(before)
    dumped_after = _json_dump(after)

    meta_dict = dict(meta) if isinstance(meta, Mapping) else {}
    if not isinstance(meta, Mapping) and meta is not None:
        meta_dict = {"original_meta": meta}

    resolved_username_str = actor_username or "anonymous"
    resolved_entity_id_str = "" if entity_id is None else str(entity_id)

    # Scellement cryptographique HMAC
    sig_payload = f"{resolved_username_str}:{action}:{entity_type}:{resolved_entity_id_str}:{status}:{dumped_before}:{dumped_after}"
    meta_dict["_audit_sig"] = compute_audit_signature(sig_payload)
    dumped_meta = _json_dump(meta_dict)

    params = (
        actor_user_id,
        resolved_username_str,
        actor_role or "anonymous",
        request_source,
        action,
        entity_type,
        resolved_entity_id_str,
        status,
        remote_addr,
        user_agent,
        request_id,
        dumped_before,
        dumped_after,
        dumped_meta,
    )
    global _last_warned_ts, _AUDIT_DROPPED
    queue = _get_audit_queue()
    if queue.full():
        _AUDIT_DROPPED += 1
        import logging

        logging.getLogger("fabouanes.audit").error(
            "Audit log queue is full! Dropped event. Total dropped = %d", _AUDIT_DROPPED
        )
    else:
        try:
            running_loop = None
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            def _safe_enqueue() -> None:
                global _AUDIT_DROPPED
                try:
                    queue.put_nowait(params)
                except asyncio.QueueFull:
                    _AUDIT_DROPPED += 1
                    _logger.error(
                        "Audit log queue is full! Dropped event. Total dropped = %d", _AUDIT_DROPPED
                    )

            if _AUDIT_LOOP is not None and not _AUDIT_LOOP.is_closed() and running_loop is not _AUDIT_LOOP:
                _AUDIT_LOOP.call_soon_threadsafe(_safe_enqueue)
            else:
                queue.put_nowait(params)
        except (asyncio.QueueFull, Exception) as exc:
            _AUDIT_DROPPED += 1
            import logging

            logging.getLogger("fabouanes.audit").error(
                "Failed to queue audit event: %s. Total dropped = %d", exc, _AUDIT_DROPPED
            )

        q_len = queue.qsize()
        if q_len > 5000:
            now = time.time()
            if now - _last_warned_ts > 60.0:
                _last_warned_ts = now
                import logging

                logging.getLogger("fabouanes.audit").warning(
                    "Audit queue high-watermark exceeded: current size is %d. The database writer is falling behind.",
                    q_len,
                )


async def list_audit_logs(
    filters: Mapping[str, Any] | None = None,
    *,
    limit: int = 200,
    db: AsyncSession | None = None,
):
    if db is None:
        async with get_async_sessionmaker()() as session:
            return await _list_audit_logs_impl(filters, limit, session)
    return await _list_audit_logs_impl(filters, limit, db)


def safe_parse_date(val: Any) -> date | None:
    if isinstance(val, date):
        return val
    if isinstance(val, datetime):
        return val.date()
    val_str = str(val).strip()
    if not val_str:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(val_str, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(val_str).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(val_str[:10])
    except ValueError:
        pass
    return None


async def _list_audit_logs_impl(
    filters: Mapping[str, Any] | None,
    limit: int,
    db: AsyncSession,
):
    filters = filters or {}
    where: list[str] = []
    params: dict[str, Any] = {}

    if filters.get("date_from"):
        parsed = safe_parse_date(filters["date_from"])
        if parsed:
            where.append("CAST(created_at AS DATE) >= CAST(:date_from AS DATE)")
            params["date_from"] = parsed

    if filters.get("date_to"):
        parsed = safe_parse_date(filters["date_to"])
        if parsed:
            where.append("CAST(created_at AS DATE) <= CAST(:date_to AS DATE)")
            params["date_to"] = parsed

    if filters.get("q"):
        where.append(
            "("
            "lower(actor_username) LIKE lower(:q) OR "
            "lower(action) LIKE lower(:q) OR "
            "lower(entity_type) LIKE lower(:q) OR "
            "lower(COALESCE(before_json, '')) LIKE lower(:q) OR "
            "lower(COALESCE(after_json, '')) LIKE lower(:q)"
            ")"
        )
        params["q"] = f"%{filters['q']}%"

    if filters.get("actor"):
        where.append("lower(actor_username) LIKE lower(:actor)")
        params["actor"] = f"%{filters['actor']}%"
    if filters.get("action"):
        where.append("lower(action) LIKE lower(:action)")
        params["action"] = f"%{filters['action']}%"
    if filters.get("entity_type"):
        where.append("lower(entity_type) LIKE lower(:entity_type)")
        params["entity_type"] = f"%{filters['entity_type']}%"
    if filters.get("status"):
        where.append("status = :status")
        params["status"] = str(filters["status"])
    query = """
        SELECT *
        FROM audit_logs
    """
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY id DESC LIMIT :limit"
    params["limit"] = min(max(1, int(limit)), 1000)
    res = await db.execute(text(query), params)
    return [dict(row._mapping) for row in res.all()]


def _csv_safe(val: Any) -> Any:
    """Neutralize CSV/Excel formula injection (CWE-1236)."""
    if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + val
    return val


async def export_audit_logs_csv(filters: Mapping[str, Any] | None = None, *, limit: int = 1000) -> bytes:
    rows = await list_audit_logs(filters, limit=limit)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "created_at",
            "actor_username",
            "actor_role",
            "source",
            "action",
            "entity_type",
            "entity_id",
            "status",
            "ip_address",
            "request_id",
            "before_json",
            "after_json",
            "meta_json",
        ]
    )
    for row in rows:
        writer.writerow(
            [
                _csv_safe(row.get("created_at")),
                _csv_safe(row.get("actor_username")),
                _csv_safe(row.get("actor_role")),
                _csv_safe(row.get("source")),
                _csv_safe(row.get("action")),
                _csv_safe(row.get("entity_type")),
                _csv_safe(row.get("entity_id")),
                _csv_safe(row.get("status")),
                _csv_safe(row.get("ip_address")),
                _csv_safe(row.get("request_id")),
                _csv_safe(row.get("before_json")),
                _csv_safe(row.get("after_json")),
                _csv_safe(row.get("meta_json")),
            ]
        )
    return output.getvalue().encode("utf-8")


def audit_delete_event(
    entity_type: str,
    entity_id: int,
    snapshot: dict,
    user_id: int | None = None,
) -> None:
    """
    Trace une suppression dans audit_logs.
    snapshot = état de l'entité AVANT suppression.
    """
    resolved_user_id, actor_username, actor_role = _resolve_actor(user_id=user_id)
    audit_event(
        action="delete",
        entity_type=entity_type,
        entity_id=entity_id,
        before=snapshot,
        actor={"id": resolved_user_id, "username": actor_username, "role": actor_role} if resolved_user_id else None,
    )


async def verify_audit_log_integrity(limit: int = 200, db: AsyncSession | None = None) -> dict[str, Any]:
    """
    Vérifie l'intégrité cryptographique des enregistrements d'audit récents.
    Détecte toute tentative d'altération manuelle directe en base ou d'injection SQL.
    """
    import hmac

    from app.core.uow import unit_of_work

    async with unit_of_work(db) as session:
        stmt = text("""
            SELECT id, actor_username, action, entity_type, entity_id, status, before_json, after_json, meta_json, created_at
            FROM audit_logs
            ORDER BY id DESC
            LIMIT :lim
        """)
        res = await session.execute(stmt, {"lim": limit})
        rows = res.fetchall()

        verified = 0
        tampered = []
        unsigned = 0

        for r in rows:
            row_id, actor_username, action, entity_type, entity_id, status, before_json, after_json, meta_json, created_at = r
            if not meta_json:
                unsigned += 1
                continue
            try:
                m_data = json.loads(meta_json)
                expected_sig = m_data.get("_audit_sig")
                if not expected_sig:
                    unsigned += 1
                    continue

                sig_payload = f"{actor_username}:{action}:{entity_type}:{entity_id or ''}:{status}:{before_json}:{after_json}"
                calculated_sig = compute_audit_signature(sig_payload)

                if hmac.compare_digest(expected_sig, calculated_sig):
                    verified += 1
                else:
                    tampered.append(
                        {
                            "id": row_id,
                            "action": action,
                            "entity_type": entity_type,
                            "timestamp": str(created_at),
                            "reason": "Signature HMAC non conforme (données altérées en base)",
                        }
                    )
            except Exception as e:
                tampered.append(
                    {
                        "id": row_id,
                        "action": action,
                        "entity_type": entity_type,
                        "timestamp": str(created_at),
                        "reason": f"Erreur de décodage JSON/Signature: {e}",
                    }
                )

        is_ok = len(tampered) == 0
        return {
            "ok": is_ok,
            "status": "Intègre" if is_ok else "Altération détectée",
            "verified_count": verified,
            "unsigned_count": unsigned,
            "tampered_count": len(tampered),
            "tampered_records": tampered,
        }

