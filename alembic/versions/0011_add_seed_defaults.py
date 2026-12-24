"""Valeurs par défaut manquantes : création du compte admin sur une base neuve."""

from alembic import op

revision = "0011_seed_defaults"
down_revision = "0010_fix_import_recalc"
branch_labels = None
depends_on = None

DEFAULTS = (
    ("users", "custom_permissions_json", "'[]'"),
    ("users", "failed_login_count", "0"),
    ("users", "token_version", "1"),
    ("users", "created_at", "now()"),
    ("users", "xp", "0"),
    ("users", "level", "1"),
    ("raw_materials", "updated_at", "now()"),
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column, value in DEFAULTS:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT {value}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column, _ in DEFAULTS:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP DEFAULT")
