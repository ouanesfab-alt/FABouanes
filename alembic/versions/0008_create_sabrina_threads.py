"""0008_create_sabrina_threads - Create missing sabrina_threads table for assistant AI history.

Revision ID: 0008_sabrina_threads
Revises: 0007_supplier_payments
Create Date: 2026-12-21 23:20:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_sabrina_threads"
down_revision = "0007_supplier_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    if "sabrina_threads" not in set(inspector.get_table_names()):
        op.execute("""
            CREATE TABLE IF NOT EXISTS sabrina_threads (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT 'Nouvelle conversation',
                history JSONB NOT NULL DEFAULT '[]'::jsonb,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

    op.execute("CREATE INDEX IF NOT EXISTS idx_sabrina_threads_updated_at ON sabrina_threads (updated_at DESC)")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP TABLE IF EXISTS sabrina_threads")
