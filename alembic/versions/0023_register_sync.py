from alembic import op

revision = "0023_register_sync"
down_revision = "0022_pending_backup_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE register_links (
            book_key VARCHAR(64) PRIMARY KEY,
            sheet TEXT NOT NULL,
            client_id INTEGER NOT NULL UNIQUE REFERENCES clients(id) ON DELETE RESTRICT,
            digest VARCHAR(64) NOT NULL,
            balance NUMERIC(15,2) NOT NULL,
            history JSONB NOT NULL,
            linked_by INTEGER NOT NULL,
            linked_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE register_events (
            id BIGSERIAL PRIMARY KEY,
            token VARCHAR(36) NOT NULL UNIQUE,
            book_key VARCHAR(64) NOT NULL REFERENCES register_links(book_key),
            actor INTEGER NOT NULL,
            operation JSONB NOT NULL,
            expected_digest VARCHAR(64),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            synced_at TIMESTAMPTZ
        )
    """)
    op.execute("CREATE INDEX register_pending ON register_events(book_key, id) WHERE synced_at IS NULL")


def downgrade() -> None:
    op.drop_table("register_events")
    op.drop_table("register_links")
