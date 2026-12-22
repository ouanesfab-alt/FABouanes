"""0010_fix_recalc_exclude_import_double_count - Prevent double-counting import_excel rows in recalc_client_history_balances.

Revision ID: 0010_fix_import_recalc
Revises: 0009_business_logic_fixes
Create Date: 2026-12-22 20:30:00.000000
"""
from __future__ import annotations

from alembic import op

revision = "0010_fix_import_recalc"
down_revision = "0009_business_logic_fixes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # clients.opening_credit holds the final imported balance (rows[-1].solde_cumule)
    # so clients_with_stats and mv_client_balances stay exact.
    # Therefore recalc_client_history_balances must preserve imported archival rows
    # (source = 'import_excel') and accumulate running balances strictly on app rows
    # (source <> 'import_excel') starting from clients.opening_credit.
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
                  AND COALESCE(source, 'app') <> 'import_excel'
            )
            UPDATE client_history ch
            SET solde_cumule = ordered.new_solde
            FROM ordered
            WHERE ch.id = ordered.id;
        END;
        $$ LANGUAGE plpgsql;
    """)

    op.execute("""
        DO $$
        DECLARE
            r RECORD;
        BEGIN
            FOR r IN SELECT DISTINCT client_id FROM client_history WHERE client_id IS NOT NULL LOOP
                PERFORM recalc_client_history_balances(r.client_id);
            END LOOP;
        END $$;
    """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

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
