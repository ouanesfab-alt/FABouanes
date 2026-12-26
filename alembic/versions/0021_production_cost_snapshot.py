from alembic import op

revision = "0021_production_cost_snapshot"
down_revision = "0020_history_order"
branch_labels = None
depends_on = None

FIELDS = ("stock_qty_before", "avg_cost_before", "avg_cost_after")


def upgrade() -> None:
    for field in FIELDS:
        op.execute(f"ALTER TABLE production_batches ADD COLUMN IF NOT EXISTS {field} NUMERIC(15,4)")


def downgrade() -> None:
    for field in FIELDS:
        op.drop_column("production_batches", field)
