"""Preserve original trade quantities and unit prices for reversals."""

import sqlalchemy as sa
from alembic import op

revision = "0016_trade_precision"
down_revision = "0015_business_defaults"
branch_labels = None
depends_on = None

TABLES = ("sales", "raw_sales", "purchases")


def upgrade() -> None:
    for table in TABLES:
        op.execute(
            f"ALTER TABLE {table} ALTER COLUMN quantity TYPE NUMERIC(19,6), "
            "ALTER COLUMN unit_price TYPE NUMERIC(19,6)"
        )


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
        if op.get_bind().scalar(sa.text(
            f"SELECT EXISTS (SELECT 1 FROM {table} WHERE quantity <> round(quantity, 2) "
            "OR unit_price <> round(unit_price, 2))"
        )):
            raise ValueError(f"Retour à deux décimales impossible sans perte dans {table}")
        op.execute(
            f"ALTER TABLE {table} ALTER COLUMN quantity TYPE NUMERIC(15,2), "
            "ALTER COLUMN unit_price TYPE NUMERIC(15,2)"
        )
