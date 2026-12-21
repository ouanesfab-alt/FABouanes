"""0005_core_integrity_indexes_and_checks - Missing FK indexes, NOT VALID checks, production_batches.created_at.

Revision ID: 0005_core_integrity
Revises: 0004_integrity_and_history_fix
Create Date: 2026-12-21 22:20:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_core_integrity"
down_revision = "0004_integrity_and_history_fix"
branch_labels = None
depends_on = None


_INDEX_SPECS = [
    ("idx_purchases_document_id", "purchases", "document_id"),
    ("idx_supplier_payments_purchase_id", "supplier_payments", "purchase_id"),
    ("idx_supplier_payments_doc_id", "supplier_payments", "purchase_document_id"),
    ("idx_sales_document_id", "sales", "document_id"),
    ("idx_raw_sales_document_id", "raw_sales", "document_id"),
    ("idx_imported_client_history_client_id", "imported_client_history", "client_id"),
    ("idx_saved_recipes_finished_product_id", "saved_recipes", "finished_product_id"),
    ("idx_saved_recipe_items_recipe_id", "saved_recipe_items", "recipe_id"),
    ("idx_client_history_client_op_id", "client_history", "client_id, operation_date, id"),
]

_CHECK_SPECS = [
    ("payments", "ck_payments_amount_non_negative", "amount >= 0"),
    ("expenses", "ck_expenses_amount_non_negative", "amount >= 0"),
    ("production_batches", "ck_production_batches_output_non_negative", "output_quantity >= 0"),
]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. Missing FK & composite indexes (idempotent)
    for idx_name, table, cols in _INDEX_SPECS:
        if table in tables:
            op.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({cols})")

    # 2. Ensure production_batches has created_at timestamp (TIMESTAMPTZ)
    if "production_batches" in tables:
        cols = {c["name"] for c in inspector.get_columns("production_batches")}
        if "created_at" not in cols:
            op.execute(
                "ALTER TABLE production_batches ADD COLUMN created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP"
            )

    # 3. Domain CHECK constraints added NOT VALID (safe on legacy rows, enforced on all new writes)
    for table, cname, expr in _CHECK_SPECS:
        if table in tables:
            op.execute(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = '{cname}'
                    ) THEN
                        ALTER TABLE {table} ADD CONSTRAINT {cname} CHECK ({expr}) NOT VALID;
                    END IF;
                END $$;
                """
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table, cname, _ in _CHECK_SPECS:
        if table in tables:
            op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {cname}")

    if "production_batches" in tables:
        cols = {c["name"] for c in inspector.get_columns("production_batches")}
        if "created_at" in cols:
            op.execute("ALTER TABLE production_batches DROP COLUMN IF EXISTS created_at")

    for idx_name, _, _ in _INDEX_SPECS:
        op.execute(f"DROP INDEX IF EXISTS {idx_name}")
