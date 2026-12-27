from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from starlette.requests import Request


try:
    from prometheus_fastapi_instrumentator import Instrumentator
except Exception:
    Instrumentator = None

try:
    from slowapi.errors import RateLimitExceeded
except Exception:
    RateLimitExceeded = None

from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

if sys.platform == "win32":
    try:
        from asyncio.proactor_events import _ProactorBasePipeTransport

        _connection_lost_hook = "_call_connection_lost"
        _old_call_connection_lost = getattr(_ProactorBasePipeTransport, _connection_lost_hook)

        def _call_connection_lost_patched(self, exc):
            try:
                _old_call_connection_lost(self, exc)
            except (ConnectionResetError, AttributeError, OSError):
                pass

        setattr(_ProactorBasePipeTransport, _connection_lost_hook, _call_connection_lost_patched)
    except Exception as exc:
        logging.getLogger("fabouanes").debug("Proactor patch skipped: %s", exc)

from app.api.router import router as api_router
from app.core.config import settings
from app.web.exception_handlers import register_exception_handlers
from app.core.lifespan import lifespan
from app.core.middleware import CachedStaticFiles, RequestContextMiddleware
from app.core.rate_limit import limiter, rate_limit_exceeded_handler
from app.core.registry import discover_modules, mount_api_routes, mount_web_routes
from app.core.runtime_paths import paths
from app.core.timeout_middleware import RequestTimeoutMiddleware
from app.modules.admin.backup_service import BACKGROUND_STATE
from app.version import APP_VERSION
from app.web.router import router as web_router

logger = logging.getLogger("fabouanes")

app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    docs_url=None if (settings.env == "production" and not settings.desktop_mode) else "/docs",
    redoc_url=None if (settings.env == "production" and not settings.desktop_mode) else "/redoc",
    openapi_url=None if (settings.env == "production" and not settings.desktop_mode) else "/openapi.json",
)
if limiter and RateLimitExceeded:
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)


def _verify_metrics_access(request: Request):
    client_host = getattr(getattr(request, "client", None), "host", "unknown")
    if client_host in ("127.0.0.1", "localhost", "::1"):
        return
    scrape_token = os.environ.get("METRICS_SCRAPE_TOKEN", "").strip()
    if scrape_token:
        import hmac

        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
            if hmac.compare_digest(supplied, scrape_token):
                return
    try:
        from app.core.permissions import PERMISSION_AUDIT_READ, has_permission
        from app.core.request_state import get_state_value

        user = get_state_value("user")
        if user and has_permission(user, PERMISSION_AUDIT_READ):
            return
    except Exception as exc:
        logger.debug("Metrics permission check failed: %s", exc)
    raise HTTPException(status_code=403, detail="Accès refusé aux métriques Prometheus.")


if Instrumentator is not None:
    try:
        Instrumentator().instrument(app).expose(
            app, include_in_schema=False, dependencies=[Depends(_verify_metrics_access)]
        )
    except Exception as exc:
        logger.warning("Skipped Prometheus instrumentation: %s", exc)


# CORS : en mode desktop/local, aucune origine externe n'est autorisée.
# En mode serveur réseau, définir FAB_CORS_ORIGINS=http://ip:port,https://domaine.com
_CORS_ORIGINS: list[str] = [o.strip() for o in os.environ.get("FAB_CORS_ORIGINS", "").split(",") if o.strip()] or [
    "http://localhost",
    "http://127.0.0.1",
    f"http://127.0.0.1:{settings.port}",
]
if "*" in _CORS_ORIGINS:
    logger.warning("[SECURITY] CORS origins contain '*' wildcard! Avoid wildcard origins in production environments.")
# Starlette executes middlewares in LIFO order (last added = outermost):
# CORSMiddleware -> SessionMiddleware -> RequestContextMiddleware -> GZipMiddleware -> RequestTimeoutMiddleware -> Route
app.add_middleware(RequestTimeoutMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="fabouanes_session",
    same_site="lax",
    https_only=settings.session_cookie_secure,
    max_age=settings.session_max_age,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=bool(os.environ.get("FAB_CORS_ORIGINS", "").strip()) and "*" not in _CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token", "X-CSRFToken", "X-API-Key"],
)

register_exception_handlers(app)


@app.get("/health")
@app.get("/readiness")
async def health_check():
    checks: dict[str, str] = {"db": "ok", "scheduler": "ok", "disk": "ok", "version": APP_VERSION}
    now = time.time()

    # Database connectivity (native async check)
    try:
        from app.core.async_db import async_healthcheck

        is_ok = await asyncio.wait_for(async_healthcheck(), timeout=3.0)
        checks["db"] = "ok" if is_ok else "error"
    except asyncio.TimeoutError:
        checks["db"] = "timeout"
    except Exception:
        checks["db"] = "error"

    # Backup scheduler status
    last_run = BACKGROUND_STATE.get("last_run_ts", 0)
    last_backup = BACKGROUND_STATE.get("last_backup_ts", 0)

    if not BACKGROUND_STATE.get("started"):
        checks["scheduler"] = "stopped"
    elif last_run > 0 and (now - last_run) > 300:  # 5 minutes threshold
        checks["scheduler"] = "stalled"

    if last_run > 0:
        checks["last_run_age_s"] = str(int(now - last_run))
    if last_backup > 0:
        checks["last_backup_age_h"] = str(round((now - last_backup) / 3600, 1))

    # Disk space (warn if < 100 MB free)
    try:
        usage = shutil.disk_usage(str(settings.app_data_dir))
        free_mb = usage.free / (1024 * 1024)
        checks["disk_free_mb"] = str(int(free_mb))
        if free_mb < 100:
            checks["disk"] = "low"
    except Exception:
        checks["disk"] = "unknown"

    # Cache and Performance queue stats
    try:
        from app.infra.perf_cache import cache_entry_count

        checks["cache_entries"] = str(cache_entry_count())
    except Exception:
        checks["cache_entries"] = "unknown"

    try:
        from app.core.database import db_manager

        checks["perf_queue_size"] = str(db_manager.pending_performance_event_count())
    except Exception:
        checks["perf_queue_size"] = "unknown"

    # Audit queue health
    try:
        from app.core.audit import get_audit_stats

        audit_stats = get_audit_stats()
        checks["audit_queue_size"] = str(audit_stats["audit_queue_size"])
        checks["audit_dropped"] = str(audit_stats["audit_dropped"])
    except Exception:
        checks["audit_queue_size"] = "unknown"
        checks["audit_dropped"] = "unknown"

    _info_keys = {
        "disk_free_mb",
        "last_run_age_s",
        "last_backup_age_h",
        "version",
        "cache_entries",
        "perf_queue_size",
        "audit_queue_size",
        "audit_dropped",
    }
    status = "ok" if all(v == "ok" for k, v in checks.items() if k not in _info_keys) else "degraded"
    code = 200 if status == "ok" else 503
    return JSONResponse({"status": status, **checks}, status_code=code)


# ── Auto-discover feature modules ──
try:
    modules_dir = Path(__file__).resolve().parent / "modules"
    discover_modules(modules_dir)
    mount_web_routes(web_router)
    mount_api_routes(api_router)
except Exception as e:
    logger.critical("Erreur critique lors de la decouverte/montage des modules: %s", e, exc_info=True)


@app.get("/api/version")
@app.get("/api/v1/version")
async def get_version():
    from app.core.registry import get_enabled_modules
    from app.version import APP_VERSION

    return {
        "version": APP_VERSION,
        "app": "FABOuanes",
        "env": settings.env,
        "modules": [m.name for m in get_enabled_modules()],
    }


app.mount("/static", CachedStaticFiles(directory=str(paths.static_dir)), name="static")
app.include_router(web_router)
app.include_router(api_router)
