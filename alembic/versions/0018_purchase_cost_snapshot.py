"""Preserve original stock valuation for reversible purchases."""

from alembic import op

revision = "0018_purchase_cost_snapshot"
down_revision = "0017_staging_user"
branch_labels = None
depends_on = None

FIELDS = ("stock_qty_before", "avg_cost_before", "avg_cost_after")


def upgrade() -> None:
    for field in FIELDS:
        op.execute(f"ALTER TABLE purchases ADD COLUMN IF NOT EXISTS {field} NUMERIC(15,4)")


def downgrade() -> None:
    for field in FIELDS:
        op.drop_column("purchases", field)
