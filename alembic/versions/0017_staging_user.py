"""Scope queued operations by user while retaining legacy unowned entries."""

from alembic import op

revision = "0017_staging_user"
down_revision = "0016_trade_precision"
branch_labels = None
depends_on = None

TABLES = ("offline_sales_staging", "offline_payments_staging")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ADD COLUMN user_id BIGINT")
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {table}_idempotency_key_key")
        op.execute(f"CREATE UNIQUE INDEX {table}_owner_key ON {table} (user_id, idempotency_key)")
        op.execute(f"CREATE UNIQUE INDEX {table}_legacy_key ON {table} (idempotency_key) WHERE user_id IS NULL")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ADD UNIQUE (idempotency_key)")
        op.execute(f"ALTER TABLE {table} DROP COLUMN user_id")
