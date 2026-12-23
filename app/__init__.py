"""Package root for FABOuanes with lazy exports to prevent circular imports during Alembic/CLI startup."""

from __future__ import annotations

__all__ = ["app", "bootstrap_and_migrate", "init_db", "ensure_runtime_dirs", "log_server_start"]


def __getattr__(name: str):
    if name in ("bootstrap_and_migrate", "init_db"):
        from app.core.database import bootstrap_and_migrate

        return bootstrap_and_migrate
    if name == "log_server_start":
        from app.core.logging import log_server_start

        return log_server_start
    if name == "ensure_runtime_dirs":
        from app.core.runtime_paths import ensure_runtime_dirs

        return ensure_runtime_dirs
    if name == "app":
        from app.main import app

        return app
    raise AttributeError(f"module 'app' has no attribute {name!r}")
