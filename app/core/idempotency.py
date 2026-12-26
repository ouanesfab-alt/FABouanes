from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app.core.uow import unit_of_work

logger = logging.getLogger("fabouanes.idempotency")

MAX_IDEMPOTENCY_KEY_LENGTH = 128


def _normalize_key(key: str | None, user_id: int | None = None) -> str | None:
    if not key:
        return None
    cleaned = str(key).strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(f"Clé d'idempotence trop longue (max {MAX_IDEMPOTENCY_KEY_LENGTH} caractères).")
    if user_id is not None:
        return f"u{int(user_id)}:{cleaned}"
    return cleaned


async def check_idempotency(key: str | None, db=None, *, user_id: int | None = None) -> dict[str, Any] | None:
    """With a caller-owned transaction, serialize retries until the receipt is committed."""
    scoped_key = _normalize_key(key, user_id=user_id)
    if not scoped_key:
        return None

    async with unit_of_work(db) as session:
        if db is not None:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": scoped_key},
            )
        stmt = text("SELECT response_json FROM idempotent_requests WHERE key = :key")
        res = await session.execute(stmt, {"key": scoped_key})
        val = res.scalar_one_or_none()
        if val:
            logger.info("Idempotency key hit in database: %s", scoped_key)
            return json.loads(val)
    return None


async def save_idempotency(
    key: str | None,
    response: dict[str, Any],
    db=None,
    *,
    user_id: int | None = None,
) -> bool:
    """Atomically stores the processed response once (DO NOTHING on conflict to prevent overwrites).

    Returns True if inserted, False if the key already existed.
    """
    scoped_key = _normalize_key(key, user_id=user_id)
    if not scoped_key:
        return False

    response_json = json.dumps(response, ensure_ascii=False, default=str)

    async with unit_of_work(db, auto_commit=(db is None)) as session:
        stmt = text(
            """
            INSERT INTO idempotent_requests (key, response_json, created_at)
            VALUES (:key, :response_json, CURRENT_TIMESTAMP)
            ON CONFLICT (key) DO NOTHING
            RETURNING key
            """
        )
        res = await session.execute(stmt, {"key": scoped_key, "response_json": response_json})
        inserted = res.scalar_one_or_none() is not None
        if inserted:
            logger.info("Saved idempotency key in database: %s", scoped_key)
        return inserted


async def cleanup_expired_idempotency_keys(max_age_days: int = 7, db=None) -> int:
    """Supprime les entrées d'idempotence plus vieilles que `max_age_days` jours."""
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=int(max_age_days))
        async with unit_of_work(db, auto_commit=(db is None)) as session:
            stmt = text("DELETE FROM idempotent_requests WHERE created_at < :cutoff")
            res = await session.execute(stmt, {"cutoff": cutoff})
            deleted = res.rowcount if hasattr(res, "rowcount") else 0
            logger.info(
                "Idempotency cleanup: deleted %d expired entries (older than %d days)",
                deleted,
                max_age_days,
            )
            return deleted
    except Exception as exc:
        logger.error("Failed to cleanup expired idempotency keys: %s", exc)
        return 0
