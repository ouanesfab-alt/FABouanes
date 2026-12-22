"""0007_create_supplier_payments - Create missing supplier_payments table and indexes.

Revision ID: 0007_supplier_payments
Revises: 0006_recalc_bigint
Create Date: 2026-12-21 23:18:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_supplier_payments"
down_revision = "0006_recalc_bigint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    if "supplier_payments" not in set(inspector.get_table_names()):
        op.execute("""
            CREATE TABLE IF NOT EXISTS supplier_payments (
                id BIGSERIAL PRIMARY KEY,
                supplier_id BIGINT NOT NULL REFERENCES suppliers(id) ON DELETE RESTRICT,
                purchase_id BIGINT REFERENCES purchases(id) ON DELETE SET NULL,
                purchase_document_id BIGINT REFERENCES purchase_documents(id) ON DELETE SET NULL,
                payment_type VARCHAR(50) NOT NULL DEFAULT 'versement',
                amount NUMERIC(15, 2) NOT NULL CHECK (amount >= 0),
                payment_date DATE NOT NULL,
                notes TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_supplier_payments_supplier_date ON supplier_payments (supplier_id, payment_date)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_supplier_payments_date ON supplier_payments (payment_date)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_supplier_payments_purchase_id ON supplier_payments (purchase_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_supplier_payments_doc_id ON supplier_payments (purchase_document_id)")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP TABLE IF EXISTS supplier_payments")
