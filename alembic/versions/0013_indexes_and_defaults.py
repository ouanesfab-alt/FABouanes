"""Add missing FK/partial/composite indexes and align users.token_version default to 1.

Revision ID: 0013_indexes_and_defaults
Revises: 0012_add_api_refresh_tokens
Create Date: 2026-12-24 16:10:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_indexes_and_defaults"
down_revision = "0012_add_api_refresh_tokens"
branch_labels = None
depends_on = None

_INDEX_DDLS = (
    ("client_history", "idx_client_history_sale_id", "CREATE INDEX IF NOT EXISTS idx_client_history_sale_id ON client_history (sale_id) WHERE sale_id IS NOT NULL"),
    ("client_history", "idx_client_history_raw_sale_id", "CREATE INDEX IF NOT EXISTS idx_client_history_raw_sale_id ON client_history (raw_sale_id) WHERE raw_sale_id IS NOT NULL"),
    ("client_history", "idx_client_history_payment_id", "CREATE INDEX IF NOT EXISTS idx_client_history_payment_id ON client_history (payment_id) WHERE payment_id IS NOT NULL"),
    ("imported_client_history", "idx_imported_client_history_user_id", "CREATE INDEX IF NOT EXISTS idx_imported_client_history_user_id ON imported_client_history (imported_by_user_id)"),
    ("saved_recipes", "idx_saved_recipes_created_by_user_id", "CREATE INDEX IF NOT EXISTS idx_saved_recipes_created_by_user_id ON saved_recipes (created_by_user_id)"),
    ("client_history", "idx_client_history_client_op_ord_id", "CREATE INDEX IF NOT EXISTS idx_client_history_client_op_ord_id ON client_history (client_id, operation_date, ordre_import, id)"),
)


def upgrade() -> None:
    as_sql = op.get_context().as_sql
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    tables: set[str] | None = None
    if not as_sql:
        tables = set(sa.inspect(bind).get_table_names())

    if is_pg and (tables is None or "users" in tables):
        op.execute("ALTER TABLE users ALTER COLUMN token_version SET DEFAULT 1")

    for table, _idx_name, ddl in _INDEX_DDLS:
        if tables is None or table in tables:
            op.execute(ddl)


def downgrade() -> None:
    as_sql = op.get_context().as_sql
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    tables: set[str] | None = None
    if not as_sql:
        tables = set(sa.inspect(bind).get_table_names())

    for _table, idx_name, _ddl in reversed(_INDEX_DDLS):
        op.execute(f"DROP INDEX IF EXISTS {idx_name}")

    if is_pg and (tables is None or "users" in tables):
        op.execute("ALTER TABLE users ALTER COLUMN token_version SET DEFAULT 0")
