from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.async_db import close_async_engine
from app.core.audit import start_audit_worker, stop_audit_worker
from app.core.config import settings, validate_security_runtime, validate_single_worker_runtime
from app.core.database import bootstrap_and_migrate, db_manager
from app.core.events import shutdown as events_shutdown, startup as events_startup
from app.core.logging import configure_logging
from app.core.middleware import preload_static_files
from app.core.observability import instrument_app, setup_observability, shutdown_observability
from app.core.registry import get_enabled_modules
from app.core.runtime_paths import ensure_runtime_dirs, paths
from app.infra.perf_cache import warm_cache
from app.infra.websockets import shutdown as ws_shutdown, startup as ws_startup
from app.infra.worker import start_worker, stop_worker
from app.modules.admin.backup_service import shutdown_background_services, start_background_services
from app.modules.assistant.service import close_http_clients
from app.web.deps import preload_templates

logger = logging.getLogger("fabouanes")


@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_single_worker_runtime()
    validate_security_runtime()
    ensure_runtime_dirs()
    configure_logging()

    # Initialize Observability (OpenTelemetry & structlog)
    try:
        setup_observability("fabouanes")
        instrument_app(app)
    except Exception as exc:
        logger.warning("Failed to initialize observability: %s", exc)

    # Ensure database schema and migrations are ready BEFORE starting background/audit workers
    await asyncio.to_thread(bootstrap_and_migrate)
    db_manager.startup()
    start_audit_worker()

    logger.info("Modules loaded: %s", [m.name for m in get_enabled_modules()])

    # Honor FAB_DISABLE_BACKGROUND_JOBS (e.g., pytest / maintenance mode)
    import os as _os

    bg_disabled = _os.environ.get("FAB_DISABLE_BACKGROUND_JOBS", "0").strip().lower() in ("1", "true", "yes", "on")
    if not bg_disabled:
        try:
            start_worker()
        except Exception as e:
            logger.warning("Erreur au démarrage du worker des tâches de fond: %s", e)

        start_background_services(app)
        try:
            events_startup()
        except Exception as e:
            logger.warning("Erreur au démarrage du service d'événements: %s", e)
    else:
        logger.info("Background jobs disabled (FAB_DISABLE_BACKGROUND_JOBS=1).")

    try:
        ws_startup()
    except Exception as e:
        logger.warning("Erreur au démarrage du service WebSockets: %s", e)

    try:
        static_count = preload_static_files(paths.static_dir)
        logger.info("RAM Static Cache: %d assets loaded into memory.", static_count)
    except Exception as e:
        logger.warning("Erreur préchargement des fichiers statiques en RAM: %s", e)

    try:
        template_count = preload_templates()
        logger.info("RAM Template Cache: %d templates pre-compiled into memory.", template_count)
    except Exception as e:
        logger.warning("Erreur pré-compilation des templates HTML en RAM: %s", e)

    # Track startup background tasks so they are never GC'd and are cancelled cleanly on shutdown
    startup_tasks: set[asyncio.Task] = set()
    app.state.startup_tasks = startup_tasks
    try:
        warm_task = asyncio.create_task(warm_cache())
        startup_tasks.add(warm_task)

        def _on_warm_done(task: asyncio.Task) -> None:
            startup_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.warning("Cache warming failed: %s", task.exception())

        warm_task.add_done_callback(_on_warm_done)
    except Exception:
        logger.warning("Cache warming skipped", exc_info=True)

    logger.info(
        "FABOuanes started | env=%s desktop=%s host=%s port=%s modules=%s",
        settings.env,
        settings.desktop_mode,
        settings.host,
        settings.port,
        [m.name for m in get_enabled_modules()],
    )

    try:
        yield
    finally:
        logger.info("Arrêt en cours, arrêt des services...")
        for task in list(startup_tasks):
            task.cancel()
        if startup_tasks:
            await asyncio.gather(*startup_tasks, return_exceptions=True)

        try:
            stop_worker()
        except Exception as e:
            logger.warning("Erreur à l'arrêt du worker des tâches de fond: %s", e)

        try:
            events_shutdown()
        except Exception as e:
            logger.warning("Erreur à l'arrêt du service d'événements: %s", e)

        try:
            ws_shutdown()
        except Exception as e:
            logger.warning("Erreur à l'arrêt du service WebSockets: %s", e)

        try:
            shutdown_background_services(app)
        except Exception as e:
            logger.warning("Erreur pendant le shutdown: %s", e)

        try:
            await close_http_clients()
        except Exception as e:
            logger.warning("Erreur lors de la fermeture des clients HTTP assistant IA: %s", e)

        # Drain and stop audit worker AFTER all producers have stopped
        try:
            await stop_audit_worker()
        except Exception as e:
            logger.warning("Erreur à l'arrêt du worker d'audit: %s", e)

        try:
            shutdown_observability()
        except Exception as e:
            logger.warning("Erreur lors du flush OpenTelemetry: %s", e)

        try:
            await asyncio.to_thread(db_manager.shutdown)
        except Exception as e:
            logger.warning("Erreur lors de l'arrêt du db_manager: %s", e)

        try:
            await close_async_engine()
        except Exception as e:
            logger.warning("Erreur lors de la fermeture du moteur asynchrone: %s", e)
        logger.info("Shutdown terminé.")
