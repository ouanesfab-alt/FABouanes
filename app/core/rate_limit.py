import logging

from fastapi.responses import JSONResponse

from app.core.config import settings

logger = logging.getLogger("fabouanes.rate_limit")

try:
    from slowapi import Limiter

    def _rate_limit_key(request) -> str:
        from app.core.security import client_ip

        return client_ip(request)

    limiter = Limiter(
        key_func=_rate_limit_key,
        default_limits=["200/minute"],
        storage_uri=settings.redis_url or "memory://",
        enabled=(not settings.desktop_mode) and settings.env != "test",
    )
except Exception as exc:
    logger.critical("Failed to initialize slowapi rate limiter: %s", exc)
    if settings.env == "production" and not settings.desktop_mode:
        raise RuntimeError(f"Rate limiter obligatoire indisponible en production : {exc}") from exc

    class DummyLimiter:
        def limit(self, *args, **kwargs):
            return lambda func: func

    limiter = DummyLimiter()


async def rate_limit_exceeded_handler(request, exc):
    retry_after = getattr(exc, "retry_after", None) or 60
    return JSONResponse(
        {"error": "Trop de tentatives. Réessayez dans quelques minutes."},
        status_code=429,
        headers={"Retry-After": str(int(retry_after))},
    )
