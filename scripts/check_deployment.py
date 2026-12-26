"""Read-only deployment checks for an HTTPS server, without importing the ERP."""

import argparse
import json
import os
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.pool import NullPool


ROOT = Path(__file__).resolve().parents[1]


def postgres_url(value: str) -> URL | None:
    try:
        url = make_url(value.strip())
        if url.drivername not in {"postgres", "postgresql"} or not url.host or not url.database:
            return None
        if url.port is not None and not 1 <= url.port <= 65535:
            return None
        return url.set(drivername="postgresql+pg8000")
    except (ArgumentError, ValueError):
        return None


def database_status(url: URL) -> str:
    expected = set(ScriptDirectory(str(ROOT / "alembic")).get_heads())
    engine = create_engine(url, poolclass=NullPool, connect_args={"timeout": 5})
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
            actual = set(MigrationContext.configure(connection).get_current_heads())
            if not actual:
                return "unversioned"
            return "current" if actual == expected else "mismatch"
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", action="store_true", help="Compare PostgreSQL and Alembic revisions")
    args = parser.parse_args()
    errors = []
    for key, expected in {
        "FASTAPI_ENV": "production",
        "FAB_PASSWORD_MODE": "password",
        "SESSION_COOKIE_SECURE": "1",
    }.items():
        if os.getenv(key, "").strip().lower() != expected:
            errors.append(key)
    for key, expected in {"FAB_DESKTOP": "0", "FAB_TESTING": "0", "FAB_STRICT_CSP": "1"}.items():
        if os.getenv(key, expected) != expected:
            errors.append(key)
    secret = os.getenv("SECRET_KEY", "").strip()
    if len(secret) < 32 or secret.startswith("change-this"):
        errors.append("SECRET_KEY")
    if os.getenv("DEFAULT_ADMIN_PASSWORD", "").strip().lower() == "admin":
        errors.append("DEFAULT_ADMIN_PASSWORD")

    url = postgres_url(os.getenv("DATABASE_URL", ""))
    status = "not_checked"
    if url is None:
        errors.append("DATABASE_URL")
    elif args.database:
        try:
            status = database_status(url)
        except (SQLAlchemyError, OSError, TypeError, ValueError):
            status = "unavailable"
        if status != "current":
            errors.append("database")
    print(json.dumps({"ok": not errors, "errors": errors, "database": status}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
