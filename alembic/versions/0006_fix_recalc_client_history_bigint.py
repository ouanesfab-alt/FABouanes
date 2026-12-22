"""0006_fix_recalc_client_history_bigint - Fix recalc_client_history_balances signature for BIGINT client_id.

Revision ID: 0006_recalc_bigint
Revises: 0005_core_integrity
Create Date: 2026-12-21 23:15:00.000000
"""
from __future__ import annotations

from alembic import op

revision = "0006_recalc_bigint"
down_revision = "0005_core_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # Drop the narrow INT signature from 0004 (PostgreSQL does not implicitly
    # downcast BIGINT client_id values from sales/raw_sales/payments triggers).
    # A single BIGINT signature accepts both INT and BIGINT callers safely.
    op.execute("DROP FUNCTION IF EXISTS recalc_client_history_balances(INT)")
    op.execute("""
        CREATE OR REPLACE FUNCTION recalc_client_history_balances(p_client_id BIGINT)
        RETURNS VOID AS $$
        DECLARE
            v_opening NUMERIC(15, 4) := 0;
        BEGIN
            IF p_client_id IS NULL THEN
                RETURN;
            END IF;
            PERFORM id FROM clients WHERE id = p_client_id FOR UPDATE;
            SELECT COALESCE(opening_credit, 0) INTO v_opening FROM clients WHERE id = p_client_id;

            WITH ordered AS (
                SELECT
                    id,
                    v_opening + SUM(COALESCE(montant_achat, 0) - COALESCE(montant_verse, 0))
                        OVER (ORDER BY operation_date ASC, ordre_import ASC, id ASC) AS new_solde
                FROM client_history
                WHERE client_id = p_client_id
            )
            UPDATE client_history ch
            SET solde_cumule = ordered.new_solde
            FROM ordered
            WHERE ch.id = ordered.id;
        END;
        $$ LANGUAGE plpgsql;
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP FUNCTION IF EXISTS recalc_client_history_balances(BIGINT)")
    op.execute("""
        CREATE OR REPLACE FUNCTION recalc_client_history_balances(p_client_id INT)
        RETURNS VOID AS $$
        DECLARE
            v_opening NUMERIC(15, 4) := 0;
        BEGIN
            IF p_client_id IS NULL THEN
                RETURN;
            END IF;
            PERFORM id FROM clients WHERE id = p_client_id FOR UPDATE;
            SELECT COALESCE(opening_credit, 0) INTO v_opening FROM clients WHERE id = p_client_id;

            WITH ordered AS (
                SELECT
                    id,
                    v_opening + SUM(COALESCE(montant_achat, 0) - COALESCE(montant_verse, 0))
                        OVER (ORDER BY operation_date ASC, ordre_import ASC, id ASC) AS new_solde
                FROM client_history
                WHERE client_id = p_client_id
            )
            UPDATE client_history ch
            SET solde_cumule = ordered.new_solde
            FROM ordered
            WHERE ch.id = ordered.id;
        END;
        $$ LANGUAGE plpgsql;
    """)
