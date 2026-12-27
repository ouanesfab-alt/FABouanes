from alembic import op
from sqlalchemy import text

revision = "0022_pending_backup_jobs"
down_revision = "0021_production_cost_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_backup_jobs_pending_id", "backup_jobs", ["id"],
        postgresql_where=text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index("ix_backup_jobs_pending_id", table_name="backup_jobs")
