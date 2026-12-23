"""Create missing api_refresh_tokens table for API & mobile JWT refresh rotation."""

from alembic import op
import sqlalchemy as sa

revision = "0012_add_api_refresh_tokens"
down_revision = "0011_seed_defaults"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "api_refresh_tokens" in inspector.get_table_names():
        return

    op.create_table(
        "api_refresh_tokens",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("token_hint", sa.String(length=16), nullable=True),
        sa.Column("created_ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=500), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )
    op.create_index("idx_api_refresh_tokens_token_hash", "api_refresh_tokens", ["token_hash"], unique=True)
    op.create_index("idx_api_refresh_tokens_user_id", "api_refresh_tokens", ["user_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "api_refresh_tokens" not in inspector.get_table_names():
        return
    op.drop_index("idx_api_refresh_tokens_user_id", table_name="api_refresh_tokens")
    op.drop_index("idx_api_refresh_tokens_token_hash", table_name="api_refresh_tokens")
    op.drop_table("api_refresh_tokens")
