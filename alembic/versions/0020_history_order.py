"""Serve paginated statements in archive and ledger order."""

from alembic import op

revision = "0020_history_order"
down_revision = "0019_sale_cost_precision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_client_history_statement ON client_history (
            client_id,
            (CASE WHEN source = 'import_excel' THEN 0 ELSE 1 END),
            (CASE WHEN source = 'import_excel' THEN NULL ELSE operation_date END),
            ordre_import, id
        )
    """)


def downgrade() -> None:
    op.drop_index("idx_client_history_statement", table_name="client_history")
