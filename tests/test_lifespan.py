from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import patch

import pytest
from fastapi import FastAPI

from app.core.lifespan import lifespan


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown_failure", [False, True])
async def test_lifespan_startup_and_shutdown(monkeypatch, shutdown_failure):
    app = FastAPI()
    monkeypatch.setenv("FAB_DISABLE_BACKGROUND_JOBS", "0")
    with ExitStack() as stack:
        services = {
            name: stack.enter_context(patch(f"app.core.lifespan.{name}"))
            for name in (
                "validate_single_worker_runtime", "ensure_runtime_dirs", "configure_logging",
                "setup_observability", "instrument_app", "shutdown_observability",
                "bootstrap_and_migrate", "start_audit_worker", "stop_audit_worker",
                "start_worker", "stop_worker", "start_background_services", "shutdown_background_services",
                "events_startup", "events_shutdown", "ws_startup", "ws_shutdown", "close_http_clients",
                "warm_cache", "preload_static_files", "preload_templates",
            )
        }
        services["preload_static_files"].return_value = 0
        services["preload_templates"].return_value = 0
        if shutdown_failure:
            services["shutdown_background_services"].side_effect = RuntimeError("shutdown fail")
            services["stop_audit_worker"].side_effect = RuntimeError("stop fail")
        async with lifespan(app):
            services["bootstrap_and_migrate"].assert_called_once_with()
            services["start_background_services"].assert_called_once_with(app)
            services["start_audit_worker"].assert_called_once_with()
            services["stop_audit_worker"].assert_not_called()
        services["stop_worker"].assert_called_once_with()
        services["shutdown_background_services"].assert_called_once_with(app)
        services["close_http_clients"].assert_awaited_once_with()
        services["stop_audit_worker"].assert_awaited_once_with()
        services["shutdown_observability"].assert_called_once_with()
        assert all(task.done() for task in app.state.startup_tasks)


@pytest.mark.asyncio
async def test_migration_failure_prevents_worker_startup():
    with (
        patch("app.core.lifespan.configure_logging"),
        patch("app.core.lifespan.setup_observability"),
        patch("app.core.lifespan.instrument_app"),
        patch("app.core.lifespan.bootstrap_and_migrate", side_effect=RuntimeError("migration failed")),
        patch("app.core.lifespan.start_audit_worker") as start_audit,
        patch("app.core.lifespan.start_worker") as start_worker,
        pytest.raises(RuntimeError, match="migration failed"),
    ):
        async with lifespan(FastAPI()):
            pytest.fail("Application started without a usable schema")
    start_audit.assert_not_called()
    start_worker.assert_not_called()
