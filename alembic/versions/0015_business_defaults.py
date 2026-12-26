"""Provide creation timestamps for SQL writes and preserve backup run details."""

from alembic import op
import sqlalchemy as sa

revision = "0015_business_defaults"
down_revision = "0014_production_precision"
branch_labels = None
depends_on = None

TABLES = (
    "clients", "client_history", "suppliers", "finished_products", "raw_materials",
    "sales", "raw_sales", "sale_documents", "purchase_documents", "purchases",
    "payments", "supplier_payments", "expenses", "saved_recipes", "stock_movements",
    "imported_client_history",
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in TABLES:
        for column in inspector.get_columns(table):
            if column["name"] in {"created_at", "updated_at"} and not column["default"]:
                op.alter_column(table, column["name"], server_default=sa.text("CURRENT_TIMESTAMP"))
    op.alter_column("payments", "is_initial_payment", server_default=sa.false())
    op.execute("ALTER TABLE backup_runs ADD COLUMN IF NOT EXISTS details_json TEXT")


def downgrade() -> None:
    """Keep historical backup details on rollback."""
    op.alter_column("payments", "is_initial_payment", server_default=None)
    for table in TABLES:
        for column in sa.inspect(op.get_bind()).get_columns(table):
            if column["name"] in {"created_at", "updated_at"} and column["default"] == "CURRENT_TIMESTAMP":
                op.alter_column(table, column["name"], server_default=None)
