"""0009_fix_history_triggers_and_views - Fix cash sale trigger debt bug, custom_item_name, credit_limit view, opening_credit trigger.

Revision ID: 0009_business_logic_fixes
Revises: 0008_sabrina_threads
Create Date: 2026-12-22 20:05:00.000000
"""
from __future__ import annotations

from alembic import op

revision = "0009_business_logic_fixes"
down_revision = "0008_sabrina_threads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Recreate clients_with_stats view including c.credit_limit (added in 0003)
    op.execute("DROP VIEW IF EXISTS clients_with_stats")
    op.execute("""
        CREATE VIEW clients_with_stats AS
        WITH finished_totals AS (
            SELECT client_id,
                   SUM(total) AS total_sales,
                   SUM(CASE WHEN sale_type = 'credit' THEN total ELSE 0 END) AS credit_total
            FROM sales
            WHERE client_id IS NOT NULL
            GROUP BY client_id
        ),
        raw_totals AS (
            SELECT client_id,
                   SUM(total) AS total_sales,
                   SUM(CASE WHEN sale_type = 'credit' THEN total ELSE 0 END) AS credit_total
            FROM raw_sales
            WHERE client_id IS NOT NULL
            GROUP BY client_id
        ),
        payment_totals AS (
            SELECT client_id,
                   SUM(CASE WHEN payment_type = 'versement' THEN amount ELSE 0 END) AS versements,
                   SUM(CASE WHEN payment_type = 'avance' THEN amount ELSE 0 END) AS avances
            FROM payments
            GROUP BY client_id
        )
        SELECT c.id,
               c.name,
               c.phone,
               c.address,
               c.notes,
               c.opening_credit,
               c.credit_limit,
               c.created_at,
               c.updated_at,
               COALESCE(ft.total_sales, 0) + COALESCE(rt.total_sales, 0) AS total_sales,
               COALESCE(ft.credit_total, 0) + COALESCE(rt.credit_total, 0) AS total_credit_sales,
               COALESCE(pt.versements, 0) AS total_versements,
               COALESCE(pt.avances, 0) AS total_avances,
               c.opening_credit
                   + COALESCE(ft.credit_total, 0)
                   + COALESCE(rt.credit_total, 0)
                   - COALESCE(pt.versements, 0)
                   - COALESCE(pt.avances, 0) AS current_balance,
               c.opening_credit
                   + COALESCE(ft.credit_total, 0)
                   + COALESCE(rt.credit_total, 0)
                   - COALESCE(pt.versements, 0)
                   - COALESCE(pt.avances, 0) AS current_debt
        FROM clients c
        LEFT JOIN finished_totals ft ON ft.client_id = c.id
        LEFT JOIN raw_totals rt ON rt.client_id = c.id
        LEFT JOIN payment_totals pt ON pt.client_id = c.id
    """)

    # 2. Fix sync_sale_to_client_history: cash sales have NO Payment row, so montant_verse = NEW.total
    op.execute("""
        CREATE OR REPLACE FUNCTION sync_sale_to_client_history()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.client_id IS NULL THEN
                    RETURN NEW;
                END IF;
                PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                INSERT INTO client_history (
                    client_id, operation_date, designation,
                    montant_achat, montant_verse, solde_cumule,
                    ordre_import, source, sale_id, created_at
                ) VALUES (
                    NEW.client_id,
                    NEW.sale_date,
                    COALESCE((SELECT fp.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM finished_products fp WHERE fp.id = NEW.finished_product_id), 'Vente'),
                    NEW.total,
                    CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END,
                    0,
                    (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                    'app',
                    NEW.id,
                    NEW.created_at
                );
                PERFORM recalc_client_history_balances(NEW.client_id);
                RETURN NEW;
            ELSIF TG_OP = 'UPDATE' THEN
                IF OLD.client_id IS DISTINCT FROM NEW.client_id THEN
                    DELETE FROM client_history WHERE sale_id = OLD.id;
                    PERFORM recalc_client_history_balances(OLD.client_id);
                    IF NEW.client_id IS NOT NULL THEN
                        PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                        INSERT INTO client_history (
                            client_id, operation_date, designation,
                            montant_achat, montant_verse, solde_cumule,
                            ordre_import, source, sale_id, created_at
                        ) VALUES (
                            NEW.client_id, NEW.sale_date,
                            COALESCE((SELECT fp.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM finished_products fp WHERE fp.id = NEW.finished_product_id), 'Vente'),
                            NEW.total,
                            CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END,
                            0,
                            (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                            'app', NEW.id, NEW.created_at
                        );
                        PERFORM recalc_client_history_balances(NEW.client_id);
                    END IF;
                ELSIF NEW.client_id IS NOT NULL THEN
                    UPDATE client_history
                    SET operation_date = NEW.sale_date,
                        designation = COALESCE((SELECT fp.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM finished_products fp WHERE fp.id = NEW.finished_product_id), 'Vente'),
                        montant_achat = NEW.total,
                        montant_verse = CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END
                    WHERE sale_id = NEW.id;
                    PERFORM recalc_client_history_balances(NEW.client_id);
                END IF;
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                DELETE FROM client_history WHERE sale_id = OLD.id;
                PERFORM recalc_client_history_balances(OLD.client_id);
                RETURN OLD;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
    """)

    # 3. Fix sync_raw_sale_to_client_history: cash sales neutral + preserve custom_item_name
    op.execute("""
        CREATE OR REPLACE FUNCTION sync_raw_sale_to_client_history()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.client_id IS NULL THEN
                    RETURN NEW;
                END IF;
                PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                INSERT INTO client_history (
                    client_id, operation_date, designation,
                    montant_achat, montant_verse, solde_cumule,
                    ordre_import, source, raw_sale_id, created_at
                ) VALUES (
                    NEW.client_id,
                    NEW.sale_date,
                    COALESCE((SELECT COALESCE(NULLIF(NEW.custom_item_name, ''), rm.name) || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), COALESCE(NULLIF(NEW.custom_item_name, ''), 'Vente matière')),
                    NEW.total,
                    CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END,
                    0,
                    (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                    'app',
                    NEW.id,
                    NEW.created_at
                );
                PERFORM recalc_client_history_balances(NEW.client_id);
                RETURN NEW;
            ELSIF TG_OP = 'UPDATE' THEN
                IF OLD.client_id IS DISTINCT FROM NEW.client_id THEN
                    DELETE FROM client_history WHERE raw_sale_id = OLD.id;
                    PERFORM recalc_client_history_balances(OLD.client_id);
                    IF NEW.client_id IS NOT NULL THEN
                        PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                        INSERT INTO client_history (
                            client_id, operation_date, designation,
                            montant_achat, montant_verse, solde_cumule,
                            ordre_import, source, raw_sale_id, created_at
                        ) VALUES (
                            NEW.client_id, NEW.sale_date,
                            COALESCE((SELECT COALESCE(NULLIF(NEW.custom_item_name, ''), rm.name) || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), COALESCE(NULLIF(NEW.custom_item_name, ''), 'Vente matière')),
                            NEW.total,
                            CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END,
                            0,
                            (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                            'app', NEW.id, NEW.created_at
                        );
                        PERFORM recalc_client_history_balances(NEW.client_id);
                    END IF;
                ELSIF NEW.client_id IS NOT NULL THEN
                    UPDATE client_history
                    SET operation_date = NEW.sale_date,
                        designation = COALESCE((SELECT COALESCE(NULLIF(NEW.custom_item_name, ''), rm.name) || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), COALESCE(NULLIF(NEW.custom_item_name, ''), 'Vente matière')),
                        montant_achat = NEW.total,
                        montant_verse = CASE WHEN NEW.sale_type = 'cash' THEN NEW.total ELSE 0 END
                    WHERE raw_sale_id = NEW.id;
                    PERFORM recalc_client_history_balances(NEW.client_id);
                END IF;
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                DELETE FROM client_history WHERE raw_sale_id = OLD.id;
                PERFORM recalc_client_history_balances(OLD.client_id);
                RETURN OLD;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
    """)

    # 4. Fix sync_payment_to_client_history: also refresh designation on UPDATE
    op.execute("""
        CREATE OR REPLACE FUNCTION sync_payment_to_client_history()
        RETURNS TRIGGER AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.client_id IS NULL THEN
                    RETURN NEW;
                END IF;
                PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                INSERT INTO client_history (
                    client_id, operation_date, designation,
                    montant_achat, montant_verse, solde_cumule,
                    ordre_import, source, payment_id, created_at
                ) VALUES (
                    NEW.client_id,
                    NEW.payment_date,
                    CASE
                        WHEN NEW.sale_kind = 'raw' THEN 'Versement lié à la vente matière'
                        WHEN NEW.sale_kind = 'finished' THEN 'Versement lié à la vente produit'
                        ELSE COALESCE(NULLIF(NEW.notes, ''), CASE WHEN NEW.payment_type = 'avance' THEN 'Avance client' ELSE 'Versement client' END)
                    END,
                    0,
                    NEW.amount,
                    0,
                    (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                    'app',
                    NEW.id,
                    NEW.created_at
                );
                PERFORM recalc_client_history_balances(NEW.client_id);
                RETURN NEW;
            ELSIF TG_OP = 'UPDATE' THEN
                IF OLD.client_id IS DISTINCT FROM NEW.client_id THEN
                    DELETE FROM client_history WHERE payment_id = OLD.id;
                    PERFORM recalc_client_history_balances(OLD.client_id);
                    IF NEW.client_id IS NOT NULL THEN
                        PERFORM id FROM clients WHERE id = NEW.client_id FOR UPDATE;
                        INSERT INTO client_history (
                            client_id, operation_date, designation,
                            montant_achat, montant_verse, solde_cumule,
                            ordre_import, source, payment_id, created_at
                        ) VALUES (
                            NEW.client_id, NEW.payment_date,
                            CASE
                                WHEN NEW.sale_kind = 'raw' THEN 'Versement lié à la vente matière'
                                WHEN NEW.sale_kind = 'finished' THEN 'Versement lié à la vente produit'
                                ELSE COALESCE(NULLIF(NEW.notes, ''), CASE WHEN NEW.payment_type = 'avance' THEN 'Avance client' ELSE 'Versement client' END)
                            END,
                            0, NEW.amount, 0,
                            (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                            'app', NEW.id, NEW.created_at
                        );
                        PERFORM recalc_client_history_balances(NEW.client_id);
                    END IF;
                ELSIF NEW.client_id IS NOT NULL THEN
                    UPDATE client_history
                    SET operation_date = NEW.payment_date,
                        designation = CASE
                            WHEN NEW.sale_kind = 'raw' THEN 'Versement lié à la vente matière'
                            WHEN NEW.sale_kind = 'finished' THEN 'Versement lié à la vente produit'
                            ELSE COALESCE(NULLIF(NEW.notes, ''), CASE WHEN NEW.payment_type = 'avance' THEN 'Avance client' ELSE 'Versement client' END)
                        END,
                        montant_achat = 0,
                        montant_verse = NEW.amount
                    WHERE payment_id = NEW.id;
                    PERFORM recalc_client_history_balances(NEW.client_id);
                END IF;
                RETURN NEW;
            ELSIF TG_OP = 'DELETE' THEN
                DELETE FROM client_history WHERE payment_id = OLD.id;
                PERFORM recalc_client_history_balances(OLD.client_id);
                RETURN OLD;
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql;
    """)

    # 5. Recalculate client_history running balances whenever clients.opening_credit changes
    op.execute("""
        CREATE OR REPLACE FUNCTION trg_recalc_history_on_opening_credit()
        RETURNS TRIGGER AS $$
        BEGIN
            IF OLD.opening_credit IS DISTINCT FROM NEW.opening_credit THEN
                PERFORM recalc_client_history_balances(NEW.id);
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_clients_opening_credit_history ON clients")
    op.execute("""
        CREATE TRIGGER trg_clients_opening_credit_history
        AFTER UPDATE OF opening_credit ON clients
        FOR EACH ROW
        EXECUTE FUNCTION trg_recalc_history_on_opening_credit();
    """)

    # 6. Backfill cash sales in client_history so historical cash sales are neutral
    op.execute("""
        UPDATE client_history ch
        SET montant_verse = s.total
        FROM sales s
        WHERE ch.sale_id = s.id AND s.sale_type = 'cash' AND ch.montant_verse = 0;
    """)
    op.execute("""
        UPDATE client_history ch
        SET montant_verse = rs.total
        FROM raw_sales rs
        WHERE ch.raw_sale_id = rs.id AND rs.sale_type = 'cash' AND ch.montant_verse = 0;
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

    op.execute("DROP TRIGGER IF EXISTS trg_clients_opening_credit_history ON clients")
    op.execute("DROP FUNCTION IF EXISTS trg_recalc_history_on_opening_credit()")
