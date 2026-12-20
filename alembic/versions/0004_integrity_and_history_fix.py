"""0004_integrity_and_history_fix - Fix client_history double subtraction, add indexes, token_version, and is_initial_payment.

Revision ID: 0004_integrity_and_history_fix
Revises: 0003_credit_limit_and_yield
Create Date: 2026-12-20 14:30:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0004_integrity_and_history_fix"
down_revision = "0003_credit_limit_and_yield"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    is_pg = bind.dialect.name == "postgresql"

    # 1. Add is_initial_payment to payments (replaces fragile LIKE '%Paiement initial%')
    payment_cols = [c["name"] for c in inspector.get_columns("payments")]
    if "is_initial_payment" not in payment_cols:
        with op.batch_alter_table("payments") as batch_op:
            batch_op.add_column(
                sa.Column("is_initial_payment", sa.Boolean(), nullable=False, server_default=sa.text("false"))
            )

    # 2. Add token_version to users for instant server-side session/JWT revocation
    user_cols = [c["name"] for c in inspector.get_columns("users")]
    if "token_version" not in user_cols:
        with op.batch_alter_table("users") as batch_op:
            batch_op.add_column(
                sa.Column("token_version", sa.Integer(), nullable=False, server_default="1")
            )

    # 3. Missing performance indexes (idempotent on PostgreSQL)
    if is_pg:
        index_ddls = [
            "CREATE INDEX IF NOT EXISTS idx_raw_sales_client_date_type ON raw_sales (client_id, sale_date, sale_type)",
            "CREATE INDEX IF NOT EXISTS idx_raw_sales_material_date ON raw_sales (raw_material_id, sale_date)",
            "CREATE INDEX IF NOT EXISTS idx_raw_sales_sale_date ON raw_sales (sale_date)",
            "CREATE INDEX IF NOT EXISTS idx_stock_movements_ref ON stock_movements (reference_type, reference_id)",
            "CREATE INDEX IF NOT EXISTS idx_stock_movements_created_at ON stock_movements (created_at)",
            "CREATE INDEX IF NOT EXISTS idx_purchases_raw_material_id ON purchases (raw_material_id)",
            "CREATE INDEX IF NOT EXISTS idx_payments_sale_id ON payments (sale_id)",
            "CREATE INDEX IF NOT EXISTS idx_payments_raw_sale_id ON payments (raw_sale_id)",
            "CREATE INDEX IF NOT EXISTS idx_production_batch_items_batch_id ON production_batch_items (batch_id)",
        ]
        for ddl in index_ddls:
            op.execute(ddl)

        # 4. Widen stock_qty and avg_cost precision to Numeric(15, 4) for exact PMP/gram accounting
        for tbl in ("raw_materials", "finished_products"):
            op.execute(f"ALTER TABLE {tbl} ALTER COLUMN stock_qty TYPE NUMERIC(15, 4)")
            op.execute(f"ALTER TABLE {tbl} ALTER COLUMN avg_cost TYPE NUMERIC(15, 4)")

        # 5. Atomic client_history recalculation helper + lock-safe triggers (fixes double subtraction of amount_paid)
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

        # Sale trigger: record ONLY NEW.total (initial payments are deducted via sync_payment_to_client_history)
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
                        0,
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
                                NEW.total, 0, 0,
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
                            montant_verse = 0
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

        # Raw sale trigger: same single-source-of-truth logic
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
                        COALESCE((SELECT rm.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), 'Vente matière'),
                        NEW.total,
                        0,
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
                                COALESCE((SELECT rm.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), 'Vente matière'),
                                NEW.total, 0, 0,
                                (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                                'app', NEW.id, NEW.created_at
                            );
                            PERFORM recalc_client_history_balances(NEW.client_id);
                        END IF;
                    ELSIF NEW.client_id IS NOT NULL THEN
                        UPDATE client_history
                        SET operation_date = NEW.sale_date,
                            designation = COALESCE((SELECT rm.name || ' - ' || NEW.quantity || ' ' || COALESCE(NEW.unit, '') FROM raw_materials rm WHERE rm.id = NEW.raw_material_id), 'Vente matière'),
                            montant_achat = NEW.total,
                            montant_verse = 0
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

        # Payment trigger: lock client and always recalculate running balances on INSERT/UPDATE/DELETE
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
                                COALESCE(NULLIF(NEW.notes, ''), 'Versement client'),
                                0, NEW.amount, 0,
                                (SELECT COALESCE(MAX(ordre_import), -1) + 1 FROM client_history WHERE client_id = NEW.client_id),
                                'app', NEW.id, NEW.created_at
                            );
                            PERFORM recalc_client_history_balances(NEW.client_id);
                        END IF;
                    ELSIF NEW.client_id IS NOT NULL THEN
                        UPDATE client_history
                        SET operation_date = NEW.payment_date,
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


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        for idx in (
            "idx_production_batch_items_batch_id",
            "idx_payments_raw_sale_id",
            "idx_payments_sale_id",
            "idx_purchases_raw_material_id",
            "idx_stock_movements_created_at",
            "idx_stock_movements_ref",
            "idx_raw_sales_sale_date",
            "idx_raw_sales_material_date",
            "idx_raw_sales_client_date_type",
        ):
            op.execute(f"DROP INDEX IF EXISTS {idx}")

        op.execute("DROP FUNCTION IF EXISTS recalc_client_history_balances(INT)")

    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("token_version")

    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_column("is_initial_payment")
