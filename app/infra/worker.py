from __future__ import annotations

import asyncio
import json
import os
import select
import threading
import time
from typing import Any, Callable

import structlog

from app.infra.websockets import manager

logger = structlog.get_logger("fabouanes.worker")


async def update_task_progress(job_id: str, percent: int, message: str) -> None:
    """Updates job progress and broadcasts it over WebSockets."""
    logger.info("Task progress update", job_id=job_id, percent=percent, message=message)
    try:
        payload = json.dumps(
            {
                "type": "task_progress",
                "task_id": job_id,
                "percent": percent,
                "message": message,
            }
        )
        manager.broadcast_sync(payload)
    except Exception as exc:
        logger.warning("Failed to broadcast task progress over WebSockets", error=str(exc))


# --- Task Definitions ---


async def generate_invoice_pdf_task(ctx: dict[str, Any], payload: dict[str, Any], username: str) -> str:
    """Generates an invoice PDF in the background."""
    job_id = ctx.get("job_id", "direct-run")
    await update_task_progress(job_id, 10, "Initialisation de la génération PDF...")
    await asyncio.sleep(0.5)

    from app.infra.printing import generate_invoice_pdf

    await update_task_progress(job_id, 40, "Génération des layouts de facturation...")

    await asyncio.to_thread(generate_invoice_pdf, payload, username)

    await update_task_progress(job_id, 90, "Finalisation de l'écriture du flux PDF...")
    await asyncio.sleep(0.2)
    await update_task_progress(job_id, 100, "PDF généré avec succès.")
    return "pdf_generated"


async def import_excel_task(
    ctx: dict[str, Any], file_path: str, client_id: int | None, force_reimport: bool = True,
    *, original_filename: str | None = None,
) -> dict[str, Any]:
    """Imports client excel data in the background."""
    job_id = ctx.get("job_id", "direct-run")
    await update_task_progress(job_id, 10, "Lecture du fichier Excel...")
    await asyncio.sleep(0.5)

    from app.core.async_db import get_async_sessionmaker
    from app.modules.clients.service import ClientService

    await update_task_progress(job_id, 50, "Insertion et rapprochement en base de données...")

    async with get_async_sessionmaker()() as session:
        service = ClientService(session)
        result = await service.import_client_history_from_excel(
            file_path, client_id, force_reimport, original_filename=original_filename
        )

    await update_task_progress(job_id, 100, f"Import terminé. {result.get('nb_lignes', 0)} lignes insérées.")

    try:
        if os.path.exists(file_path):
            os.unlink(file_path)
    except Exception as exc:
        logger.warning("Failed to clean up temporary Excel file in worker", path=file_path, error=str(exc))

    return result


async def run_database_backup_task(ctx: dict[str, Any], reason: str) -> str:
    """Runs a database backup in the background."""
    job_id = ctx.get("job_id", "direct-run")
    await update_task_progress(job_id, 20, "Vérification de l'intégrité de la base...")
    await asyncio.sleep(0.5)

    from app.infra.storage import capture_local_backup_snapshot

    await update_task_progress(job_id, 60, "Écriture du dump PostgreSQL...")

    await asyncio.to_thread(capture_local_backup_snapshot, reason)

    await update_task_progress(job_id, 100, "Sauvegarde de la base de données terminée.")
    return "backup_completed"


async def dispatch_outbox_events_task(ctx: dict[str, Any]) -> int:
    """
    Polls the outbox_events table for unprocessed events, publishes them to DB Pub/Sub,
    runs the default local handlers, and marks them as processed.
    """
    from sqlalchemy import text as sa_text

    from app.core.async_db import get_async_sessionmaker
    from app.core.uow import _post_commit_hooks, execute_post_commit_hooks

    events_processed = 0
    pending_hooks: list[Callable[..., Any]] = []
    try:
        async with get_async_sessionmaker()() as session:
            cur = await session.execute(
                sa_text(
                    "SELECT id, event_type, payload, retry_count FROM outbox_events "
                    "WHERE processed_at IS NULL ORDER BY id ASC LIMIT 100 FOR UPDATE SKIP LOCKED"
                )
            )
            rows = cur.mappings().all()

            if not rows:
                return 0

            from app.core.events import _deserialize_event, _trigger_local_handlers

            for row in rows:
                event_id = row["id"]
                payload_str = row["payload"]
                retry_cnt = row["retry_count"] or 0
                event_type = row["event_type"]

                res = _deserialize_event(payload_str)
                success = True
                error_msg = ""
                local_hooks: list[Callable[..., Any]] = []

                if res:
                    event, _sender_id = res

                    def _run_handlers(ev=event, hooks=local_hooks) -> None:
                        token = _post_commit_hooks.set(hooks)
                        try:
                            _trigger_local_handlers(ev, skip_default=False, raise_on_error=True)
                        finally:
                            _post_commit_hooks.reset(token)

                    try:
                        async with session.begin_nested():
                            await session.execute(
                                sa_text(
                                    "INSERT INTO pubsub_events (channel, payload, sender_worker_id) "
                                    "VALUES (:channel, :payload, :sender_worker_id)"
                                ),
                                {
                                    "channel": "fabouanes:events",
                                    "payload": payload_str,
                                    "sender_worker_id": "outbox_dispatcher",
                                },
                            )
                            await asyncio.to_thread(_run_handlers)
                    except Exception as exc:
                        success = False
                        error_msg = type(exc).__name__
                        local_hooks.clear()
                        logger.error(
                            "Failed to dispatch outbox event", event_id=event_id, error=error_msg
                        )
                else:
                    success = False
                    error_msg = "Deserialization failed"
                    logger.error("Failed to deserialize event payload", event_id=event_id)

                if success:
                    await session.execute(
                        sa_text("UPDATE outbox_events SET processed_at = CURRENT_TIMESTAMP, last_error = NULL WHERE id = :id"),
                        {"id": event_id},
                    )
                    pending_hooks.extend(local_hooks)
                    events_processed += 1
                else:
                    new_retry_cnt = retry_cnt + 1
                    if new_retry_cnt >= 5:
                        await session.execute(
                            sa_text(
                                "INSERT INTO dead_letter_events (event_type, payload, reason) "
                                "VALUES (:event_type, :payload, :reason)"
                            ),
                            {"event_type": event_type, "payload": payload_str, "reason": error_msg},
                        )
                        await session.execute(
                            sa_text("DELETE FROM outbox_events WHERE id = :id"),
                            {"id": event_id},
                        )
                    else:
                        await session.execute(
                            sa_text(
                                "UPDATE outbox_events SET retry_count = :retry_count, last_error = :last_error "
                                "WHERE id = :id"
                            ),
                            {"retry_count": new_retry_cnt, "last_error": error_msg, "id": event_id},
                        )

            await session.commit()
        if pending_hooks:
            await execute_post_commit_hooks(pending_hooks)
    except Exception as exc:
        logger.error("Error in dispatch_outbox_events_task", error=str(exc))
        raise

    return events_processed


async def replay_dead_letter_events_task(ctx: dict[str, Any]) -> int:
    """Replays all events from dead_letter_events table."""
    from sqlalchemy import text as sa_text

    from app.core.async_db import get_async_sessionmaker

    events_replayed = 0
    try:
        async with get_async_sessionmaker()() as session:
            from app.core.database import is_sqlite

            lock_clause = "" if is_sqlite() else " FOR UPDATE SKIP LOCKED"
            cur = await session.execute(
                sa_text(f"SELECT id, event_type, payload FROM dead_letter_events ORDER BY id ASC{lock_clause}")
            )
            rows = cur.mappings().all()

            if not rows:
                return 0

            for row in rows:
                dlq_id = row["id"]
                event_type = row["event_type"]
                payload = row["payload"]

                await session.execute(
                    sa_text(
                        "INSERT INTO outbox_events (event_type, payload, retry_count, last_error) "
                        "VALUES (:event_type, :payload, 0, NULL)"
                    ),
                    {"event_type": event_type, "payload": payload},
                )
                await session.execute(
                    sa_text("DELETE FROM dead_letter_events WHERE id = :id"),
                    {"id": dlq_id},
                )
                events_replayed += 1

            await session.commit()
    except Exception as exc:
        logger.error("Error in replay_dead_letter_events_task", error=str(exc))
        raise

    return events_replayed


async def rebuild_catalog_embeddings_task(ctx: dict[str, Any], api_key: str = None) -> int:
    """Regenerates embeddings for all catalog items that do not have them yet."""
    job_id = ctx.get("job_id", "direct-run")
    await update_task_progress(job_id, 10, "Démarrage de la génération d'embeddings du catalogue...")

    if not api_key:
        from app.modules.assistant.schema_context import get_gemini_api_key

        api_key = get_gemini_api_key()
    if not api_key:
        logger.error("No Gemini API key available for embedding task")
        await update_task_progress(job_id, 100, "Erreur: Clé API manquante.")
        return 0

    from app.core.async_db import execute_sql_async, query_sql_async
    from app.modules.assistant.rag import get_embedding

    raw_mats = await query_sql_async("SELECT id, name, unit FROM raw_materials") or []
    fin_prods = await query_sql_async("SELECT id, name, default_unit FROM finished_products") or []

    total_items = len(raw_mats) + len(fin_prods)
    if total_items == 0:
        await update_task_progress(job_id, 100, "Catalogue vide, aucune action requise.")
        return 0

    has_vector = False
    try:
        rows_ext = await query_sql_async("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        has_vector = bool(rows_ext)
    except Exception:
        logger.debug("pgvector extension check failed, assuming unavailable")

    processed = 0
    await update_task_progress(job_id, 20, f"Traitement de {total_items} articles...")

    for item in raw_mats:
        item_id = item["id"]
        existing = await query_sql_async(
            "SELECT 1 FROM catalog_embeddings WHERE item_kind = 'raw' AND item_id = :item_id LIMIT 1",
            {"item_id": item_id},
        )
        if existing:
            continue

        text = f"Matière première: {item['name']}, unité: {item.get('unit') or 'kg'}"
        emb = await get_embedding(text, api_key)
        if emb:
            emb_val = f"[{','.join(str(x) for x in emb)}]" if has_vector else json.dumps(emb)
            emb_expr = "CAST(:embedding AS vector)" if has_vector else ":embedding"
            await execute_sql_async(
                f"INSERT INTO catalog_embeddings (item_kind, item_id, text_content, embedding) "
                f"VALUES ('raw', :item_id, :text_content, {emb_expr}) ON CONFLICT DO NOTHING",
                {"item_id": item_id, "text_content": text, "embedding": emb_val},
            )
            processed += 1
            await update_task_progress(
                job_id,
                int(20 + 80 * (processed / max(total_items, 1))),
                f"Génération: {processed}/{total_items} articles...",
            )

    for item in fin_prods:
        item_id = item["id"]
        existing = await query_sql_async(
            "SELECT 1 FROM catalog_embeddings WHERE item_kind = 'finished' AND item_id = :item_id LIMIT 1",
            {"item_id": item_id},
        )
        if existing:
            continue

        text = f"Produit fini: {item['name']}, unité: {item.get('default_unit') or 'kg'}"

        emb = await get_embedding(text, api_key)
        if emb:
            emb_val = f"[{','.join(str(x) for x in emb)}]" if has_vector else json.dumps(emb)
            emb_expr = "CAST(:embedding AS vector)" if has_vector else ":embedding"
            await execute_sql_async(
                f"INSERT INTO catalog_embeddings (item_kind, item_id, text_content, embedding) "
                f"VALUES ('finished', :item_id, :text_content, {emb_expr}) ON CONFLICT DO NOTHING",
                {"item_id": item_id, "text_content": text, "embedding": emb_val},
            )
            processed += 1
            await update_task_progress(
                job_id,
                int(20 + 80 * (processed / max(total_items, 1))),
                f"Génération: {processed}/{total_items} articles...",
            )

    # Indexer le manuel utilisateur bilingue pour la recherche vectorielle (RAG Hybride)
    from app.modules.admin.manual_web import SPECIFIC_CHAPTER_DATA

    for key, data in SPECIFIC_CHAPTER_DATA.items():
        try:
            major, minor = map(int, key.split("-"))
            m_id = major * 100 + minor
        except ValueError as exc:
            logger.debug("Skipping manual section with non-numeric key %r: %s", key, exc)
            continue
        existing = await query_sql_async(
            "SELECT 1 FROM catalog_embeddings WHERE item_kind = 'manual' AND item_id = :item_id LIMIT 1",
            {"item_id": m_id},
        )
        if existing:
            continue
        text = f"Section Manuel {key}: {data.get('fr_title')} / {data.get('ar_title')}. Usage: {' '.join(data.get('fr_usage', []))} {' '.join(data.get('ar_usage', []))}. Exemple: {data.get('fr_example')} {data.get('ar_example')}"
        emb = await get_embedding(text, api_key)
        if emb:
            emb_val = f"[{','.join(str(x) for x in emb)}]" if has_vector else json.dumps(emb)
            emb_expr = "CAST(:embedding AS vector)" if has_vector else ":embedding"
            await execute_sql_async(
                f"INSERT INTO catalog_embeddings (item_kind, item_id, text_content, embedding) "
                f"VALUES ('manual', :item_id, :text_content, {emb_expr}) ON CONFLICT DO NOTHING",
                {"item_id": m_id, "text_content": text, "embedding": emb_val},
            )
            processed += 1

    await update_task_progress(
        job_id, 100, f"Génération terminée. {processed} nouveaux articles indexés sémantiquement."
    )
    return processed


async def process_offline_staging_task(ctx: dict[str, Any]) -> int:
    """Processes pending staging entries for offline sales and payments."""
    job_id = ctx.get("job_id", "direct-run")
    await update_task_progress(job_id, 10, "Démarrage du traitement de la synchronisation hors-ligne...")

    from sqlalchemy import text as sa_text

    from app.core.async_db import execute_sql_async
    from app.core.idempotency import check_idempotency, save_idempotency
    from app.core.uow import unit_of_work
    from app.modules.payments.schemas import PaymentFormSchema
    from app.modules.payments.service import PaymentsService
    from app.modules.sales.schemas import SaleFormSchema
    from app.modules.sales.service import SalesService

    processed_count = 0
    for table in ("offline_sales_staging", "offline_payments_staging"):
        async with unit_of_work() as claim:
            claimed = await claim.execute(sa_text(f"""
                UPDATE {table}
                SET status = 'processing', locked_at = CURRENT_TIMESTAMP
                WHERE id IN (
                    SELECT id FROM {table}
                    WHERE status = 'pending'
                       OR (status = 'processing' AND processed_at IS NULL
                           AND (locked_at IS NULL OR locked_at < CURRENT_TIMESTAMP - INTERVAL '10 minutes'))
                    ORDER BY id LIMIT 50 FOR UPDATE SKIP LOCKED
                )
                RETURNING id, locked_at
            """))
            pending = claimed.mappings().all()

        for entry in sorted(pending, key=lambda row: row["id"]):
            claim_key = {"id": entry["id"], "locked": entry["locked_at"]}
            condition = "id = :id AND status = 'processing' AND locked_at = :locked"
            try:
                async with unit_of_work() as session:
                    result = await session.execute(sa_text(
                        f"SELECT user_id, idempotency_key, payload FROM {table} WHERE {condition} FOR UPDATE"
                    ), claim_key)
                    item = result.mappings().one_or_none()
                    if item is None:
                        continue
                    key = item["idempotency_key"]
                    owner = item["user_id"]
                    cached = await check_idempotency(key, db=session, user_id=owner)
                    if cached is None:
                        payload = json.loads(item["payload"])
                        receipt = {"ok": True, "mutation_id": key}
                        if table == "offline_sales_staging":
                            sale = await SalesService(session).create_sale_from_form(SaleFormSchema(**payload))
                            receipt["mode"] = sale.get("mode")
                        else:
                            payment_id, payment_type = await PaymentsService(session).create_payment_from_form(
                                PaymentFormSchema.model_validate(payload), commit=False
                            )
                            receipt.update(id=payment_id, payment_type=payment_type)
                        if key and not await save_idempotency(
                            key, {"content": receipt, "status_code": 200}, db=session, user_id=owner
                        ):
                            raise RuntimeError("Réception déjà enregistrée")
                    await session.execute(sa_text(
                        f"UPDATE {table} SET status = 'processed', processed_at = CURRENT_TIMESTAMP, "
                        f"error_message = NULL WHERE {condition}"
                    ), claim_key)
                if cached is None:
                    processed_count += 1
            except Exception as exc:
                logger.exception("Offline staging operation failed", table=table, staging_id=entry["id"])
                await execute_sql_async(
                    f"UPDATE {table} SET status = 'failed', error_message = :err, "
                    f"processed_at = CURRENT_TIMESTAMP WHERE {condition}",
                    {**claim_key, "err": type(exc).__name__},
                )

    await update_task_progress(
        job_id, 100, f"Synchronisation hors-ligne terminée. {processed_count} opérations synchronisées."
    )
    return processed_count


TASK_MAPPING: dict[str, Callable[..., Any]] = {
    "generate_invoice_pdf_task": generate_invoice_pdf_task,
    "import_excel_task": import_excel_task,
    "run_database_backup_task": run_database_backup_task,
    "dispatch_outbox_events_task": dispatch_outbox_events_task,
    "replay_dead_letter_events_task": replay_dead_letter_events_task,
    "rebuild_catalog_embeddings_task": rebuild_catalog_embeddings_task,
    "process_offline_staging_task": process_offline_staging_task,
}


async def enqueue_background_task(task_name: str, *args: Any, db=None, **kwargs: Any) -> str:
    """Inserts a task into the database background_jobs table to be executed by a worker."""
    if task_name not in TASK_MAPPING:
        logger.error("Requested background task name not found in mapping", task=task_name)
        return "invalid-task"

    from sqlalchemy import text as sa_text

    from app.core.uow import unit_of_work

    payload = json.dumps({"args": args, "kwargs": kwargs})

    async with unit_of_work(db) as session:
        res = await session.execute(
            sa_text(
                """
                INSERT INTO background_jobs (task_name, payload, status)
                VALUES (:task_name, :payload, 'pending')
                RETURNING id
                """
            ),
            {"task_name": task_name, "payload": payload},
        )
        job_id = str(res.scalar_one())
        await session.execute(sa_text("NOTIFY background_jobs_channel"))
    return job_id


_worker_thread = None
_worker_running = False


async def execute_job(job_id: int, task_name: str, payload_str: str) -> None:
    from app.core.async_db import execute_sql_async

    func = TASK_MAPPING.get(task_name)
    if not func:
        logger.error("Task not found in mapping", task=task_name, job_id=job_id)
        await execute_sql_async(
            "UPDATE background_jobs SET status = 'failed', error_message = :err, completed_at = CURRENT_TIMESTAMP "
            "WHERE id = :job_id AND status IN ('pending', 'running')",
            {"err": "Task not found in mapping", "job_id": job_id},
        )
        return

    ctx = {"job_id": str(job_id)}

    logger.info("Executing background job", job_id=job_id, task=task_name)

    try:
        import inspect

        payload = json.loads(payload_str)
        if not isinstance(payload, dict):
            raise ValueError("Invalid job payload")
        args = payload.get("args", [])
        kwargs = payload.get("kwargs", {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise ValueError("Invalid job arguments")

        if inspect.iscoroutinefunction(func):
            await func(ctx, *args, **kwargs)
        else:
            func(ctx, *args, **kwargs)

        updated = await execute_sql_async(
            "UPDATE background_jobs SET status = 'completed', completed_at = CURRENT_TIMESTAMP "
            "WHERE id = :job_id AND status IN ('pending', 'running')",
            {"job_id": job_id},
        )
        if updated:
            logger.info("Successfully completed background job", job_id=job_id, task=task_name)
        else:
            logger.warning("Ignoring late job result", job_id=job_id, task=task_name)
    except asyncio.CancelledError:
        try:
            await execute_sql_async(
                "UPDATE background_jobs SET status = 'failed', error_message = 'Worker cancelled', "
                "completed_at = CURRENT_TIMESTAMP WHERE id = :job_id AND status IN ('pending', 'running')",
                {"job_id": job_id},
            )
        except Exception:
            logger.exception("Failed recording worker cancellation", job_id=job_id)
        raise
    except Exception as exc:
        error_msg = str(exc)
        logger.exception("Failed executing background job", job_id=job_id, task=task_name)
        await execute_sql_async(
            "UPDATE background_jobs SET status = 'failed', error_message = :err, completed_at = CURRENT_TIMESTAMP "
            "WHERE id = :job_id AND status IN ('pending', 'running')",
            {"err": error_msg, "job_id": job_id},
        )


def cleanup_background_jobs():
    """Cleans up completed/failed jobs and resets stale running jobs."""
    from app.core.database import execute_db

    try:
        execute_db(
            """
            UPDATE background_jobs
            SET status = 'failed', error_message = 'Job timed out or worker crashed',
                completed_at = CURRENT_TIMESTAMP
            WHERE (status = 'running' AND started_at < CURRENT_TIMESTAMP - INTERVAL '2 hours')
               OR (status = 'failed' AND completed_at IS NULL AND error_message = 'Job timed out or worker crashed')
            """
        )
        execute_db(
            "DELETE FROM background_jobs WHERE status = 'completed' AND completed_at < CURRENT_TIMESTAMP - INTERVAL '24 hours'"
        )
        execute_db(
            "DELETE FROM background_jobs WHERE status = 'failed' AND completed_at < CURRENT_TIMESTAMP - INTERVAL '7 days'"
        )
        try:
            execute_db("DELETE FROM idempotent_requests WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '7 days'")
        except Exception as cleanup_err:
            logger.debug("Idempotent requests cleanup skipped: %s", cleanup_err)
        logger.info("Completed stale job recovery and database cleanup")
    except Exception as exc:
        logger.error("Failed to run background jobs cleanup: %s", exc)


def _worker_poll_loop():
    global _worker_running
    from app.core.config import DATABASE_URL
    from app.core.database import db_transaction, pool_manager
    from app.core.events import WORKER_ID

    listen_conn = None
    listen_fileno = None
    try:
        listen_conn = pool_manager.connect_database(DATABASE_URL)
        listen_conn.execute("LISTEN background_jobs_channel")
        listen_conn.commit()
        raw = getattr(listen_conn, "conn", None) or getattr(listen_conn, "_conn", listen_conn)
        sock = getattr(raw, "_sock", None) or getattr(raw, "sock", None)
        if sock:
            listen_fileno = sock.fileno()
            logger.info("LISTEN active on background_jobs_channel (fd=%d)", listen_fileno)
    except Exception as e:
        logger.info("LISTEN setup for jobs failed: %s", e)
        listen_conn = None

    last_cleanup = 0

    try:
        while _worker_running:
            try:
                now_ts = time.time()
                if now_ts - last_cleanup > 300:
                    cleanup_background_jobs()
                    try:
                        from app.core.async_db import dispose_current_loop_engine
                        from app.modules.admin.backup_service import trigger_nightly_snapshot_if_due

                        async def _run_nightly_and_dispose() -> None:
                            try:
                                await trigger_nightly_snapshot_if_due()
                            finally:
                                await dispose_current_loop_engine()

                        asyncio.run(_run_nightly_and_dispose())
                    except Exception:
                        logger.debug("Nightly snapshot trigger skipped (import or execution error)")
                    last_cleanup = now_ts

                job = None
                try:
                    with db_transaction() as conn:
                        cur = conn.execute(
                            """
                            UPDATE background_jobs
                            SET status = 'running', locked_by = %s, started_at = CURRENT_TIMESTAMP
                            WHERE id = (
                                SELECT id FROM background_jobs
                                WHERE status = 'pending' AND run_at <= CURRENT_TIMESTAMP
                                ORDER BY priority DESC, created_at ASC
                                FOR UPDATE SKIP LOCKED
                                LIMIT 1
                            )
                            RETURNING id, task_name, payload;
                            """,
                            (WORKER_ID,),
                        )
                        job = cur.fetchone()
                        conn.commit()
                except Exception as e:
                    err_str = str(e)
                    # Code 42P01 = relation does not exist.
                    # La table background_jobs est manquante dans cette base de donnees :
                    # elle a ete creee apres le premier bootstrap, ou le commit a echoue.
                    # On la cree ici pour auto-reparer sans intervention manuelle.
                    if "42P01" in err_str or "background_jobs" in err_str.lower():
                        try:
                            from app.core.database import execute_db

                            execute_db("""
                                CREATE TABLE IF NOT EXISTS background_jobs (
                                    id BIGSERIAL PRIMARY KEY,
                                    task_name VARCHAR(255) NOT NULL,
                                    payload TEXT NOT NULL,
                                    status VARCHAR(50) DEFAULT 'pending',
                                    priority INTEGER DEFAULT 0,
                                    run_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                                    locked_by VARCHAR(255),
                                    started_at TIMESTAMPTZ,
                                    completed_at TIMESTAMPTZ,
                                    error_message TEXT,
                                    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                                )
                            """)
                            execute_db("""
                                CREATE INDEX IF NOT EXISTS idx_background_jobs_status_run_at
                                ON background_jobs(status, run_at)
                            """)
                            logger.info("background_jobs table created automatically by worker self-healing")
                        except Exception as create_err:
                            logger.warning("Could not auto-create background_jobs table: %s", create_err)
                    else:
                        logger.error("DB error polling jobs: %s", e)
                    job = None

                if job:
                    try:
                        from app.core.async_db import dispose_current_loop_engine

                        async def _run_job_and_cleanup(current_job: dict = job) -> None:
                            try:
                                await execute_job(current_job["id"], current_job["task_name"], current_job["payload"])
                            finally:
                                await dispose_current_loop_engine()

                        loop = asyncio.new_event_loop()
                        try:
                            loop.run_until_complete(_run_job_and_cleanup())
                        finally:
                            loop.close()
                    except Exception as ex:
                        logger.error("Worker runner error: %s", ex)
                    continue

                if listen_fileno is not None:
                    try:
                        readable, _, _ = select.select([listen_fileno], [], [], 5.0)
                        if readable:
                            try:
                                listen_conn.commit()
                            except Exception:
                                logger.debug("LISTEN connection commit failed, will reconnect")
                                try:
                                    if listen_conn is not None:
                                        listen_conn.close()
                                except Exception:
                                    pass
                                listen_conn = None
                                listen_fileno = None
                                time.sleep(1.0)
                    except (OSError, ValueError):
                        try:
                            if listen_conn is not None:
                                listen_conn.close()
                        except Exception:
                            pass
                        listen_conn = None
                        listen_fileno = None
                        time.sleep(5.0)
                else:
                    time.sleep(5.0)
            except Exception as exc:
                logger.error("Error in background worker loop: %s", exc)
                time.sleep(5.0)
    finally:
        if listen_conn is not None:
            try:
                listen_conn.close()
            except Exception:
                logger.debug("Worker LISTEN connection close error")


def start_worker():
    global _worker_thread, _worker_running
    if not _worker_running:
        cleanup_background_jobs()
        _worker_running = True
        _worker_thread = threading.Thread(target=_worker_poll_loop, daemon=True)
        _worker_thread.start()
        logger.info("Background jobs worker started successfully")


def stop_worker():
    global _worker_running, _worker_thread
    _worker_running = False
    if _worker_thread is not None and _worker_thread.is_alive():
        _worker_thread.join(timeout=5.0)
    _worker_thread = None
    logger.info("Background jobs worker stop requested")
