"""Keep sale valuation at the same scale as inventory."""

from alembic import op

revision = "0019_sale_cost_precision"
down_revision = "0018_purchase_cost_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("sales", "raw_sales"):
        op.execute(f"ALTER TABLE {table} ALTER COLUMN cost_price_snapshot TYPE NUMERIC(17,4)")


def downgrade() -> None:
    for table in ("sales", "raw_sales"):
        op.execute(f"ALTER TABLE {table} ALTER COLUMN cost_price_snapshot TYPE NUMERIC(15,2)")
