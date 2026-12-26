"""Preserve material consumption and production valuation on reversal."""

from alembic import op
import sqlalchemy as sa

revision = "0014_production_precision"
down_revision = "0013_indexes_and_defaults"
branch_labels = None
depends_on = None

COLUMNS = {
    "production_batches": ("output_quantity", "unit_cost", "total_raw_quantity", "waste_quantity", "production_cost"),
    "production_batch_items": ("quantity", "unit_cost_snapshot", "line_cost"),
    "saved_recipe_items": ("quantity",),
    "stock_movements": ("quantity", "stock_before", "stock_after"),
}


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns:
            scale = 8 if column in {"line_cost", "production_cost"} else 4
            op.alter_column(table, column, type_=sa.Numeric(13 + scale, scale))


def downgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns:
            loses_precision = op.get_bind().scalar(
                sa.text(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {column} <> round({column}, 2))")
            )
            if loses_precision:
                raise ValueError(f"Conversion à deux décimales impossible sans perte pour {table}.{column}")
            op.alter_column(table, column, type_=sa.Numeric(15, 2))
