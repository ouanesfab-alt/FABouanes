from time import perf_counter

import pytest
from sqlalchemy import Connection

from app.core.database import create_database_engine, settings


def explain(connection: Connection, label: str, query: str, expected_rows: int) -> None:
    report = connection.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query).scalar_one()[0]
    plan = report["Plan"]
    assert plan["Actual Rows"] == expected_rows
    print(
        f"{label}: {plan['Node Type']}, rows={plan['Actual Rows']}, "
        f"planning={report['Planning Time']:.3f}ms execution={report['Execution Time']:.3f}ms"
    )


@pytest.mark.integration
@pytest.mark.slow
def test_client_statement_and_payment_reversal():
    engine = create_database_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            started = perf_counter()
            with connection.begin():
                connection.exec_driver_sql("""
                    CREATE TEMP TABLE qa_sales (
                        id integer PRIMARY KEY, client_id integer NOT NULL, sale_date date NOT NULL,
                        total numeric(15,2) NOT NULL, amount_paid numeric(15,2) NOT NULL,
                        balance_due numeric(15,2) NOT NULL CHECK (balance_due >= 0),
                        CHECK (total = amount_paid + balance_due)
                    )
                """)
                connection.exec_driver_sql("""
                    CREATE TEMP TABLE qa_payments (
                        id integer PRIMARY KEY, sale_id integer NOT NULL REFERENCES qa_sales,
                        amount numeric(15,2) NOT NULL CHECK (amount > 0), payment_date date NOT NULL
                    )
                """)
                connection.exec_driver_sql("""
                    INSERT INTO qa_sales
                    SELECT num, mod(num-1, 1000) + 1, DATE '2025-01-01' + (num-1)/1000,
                           100, CASE WHEN num <= 100000 THEN 60 ELSE 0 END,
                           CASE WHEN num <= 100000 THEN 40 ELSE 100 END
                    FROM generate_series(1, 120000) AS num
                """)
                connection.exec_driver_sql("""
                    INSERT INTO qa_payments SELECT id, id, amount_paid, sale_date + 1
                    FROM qa_sales WHERE amount_paid > 0
                """)
                connection.exec_driver_sql("CREATE INDEX qa_statement ON qa_sales(client_id, sale_date DESC)")
                connection.exec_driver_sql("CREATE INDEX qa_receipts ON qa_payments(sale_id) INCLUDE(amount)")
                connection.exec_driver_sql("ANALYZE qa_sales")
                connection.exec_driver_sql("ANALYZE qa_payments")
            print(f"Load, index, analyze and commit: {perf_counter() - started:.3f}s")
            statement = """
                SELECT id, sale_date, balance_due FROM qa_sales
                WHERE client_id=42 ORDER BY sale_date DESC LIMIT 25
            """
            reconcile = """
                SELECT sale.client_id, sum(sale.total), sum(coalesce(receipt.paid, 0)), sum(sale.balance_due)
                FROM qa_sales sale LEFT JOIN (
                    SELECT sale_id, sum(amount) AS paid FROM qa_payments GROUP BY sale_id
                ) receipt ON receipt.sale_id=sale.id
                GROUP BY sale.client_id
            """
            balances = """
                SELECT sale.balance_due, sum(receipt.amount) FROM qa_sales sale
                JOIN qa_payments receipt ON receipt.sale_id=sale.id WHERE sale.id=42 GROUP BY sale.id
            """
            with connection.begin():
                counts = connection.exec_driver_sql(
                    "SELECT (SELECT count(*) FROM qa_sales), (SELECT count(*) FROM qa_payments)"
                ).one()
                assert counts == (120000, 100000)
                print(f"Sales={counts[0]}, payments={counts[1]}")
                explain(connection, "Recent sales", statement, 25)
                recent = connection.exec_driver_sql(statement).all()
                assert recent[0].id == 119042 and sum(row.balance_due for row in recent) == 2200
                explain(connection, "Client reconciliation", reconcile, 1000)
                totals = connection.exec_driver_sql(reconcile).all()
                assert len(totals) == 1000 and all(row[1:] == (12000, 6000, 6000) for row in totals)
                assert connection.exec_driver_sql(balances).one() == (40, 60)
            transaction = connection.begin()
            explain(connection, "Lock sale", "SELECT id FROM qa_sales WHERE id=42 FOR UPDATE", 1)
            connection.exec_driver_sql("INSERT INTO qa_payments VALUES (100001, 42, 40, CURRENT_DATE)")
            connection.exec_driver_sql("UPDATE qa_sales SET amount_paid=100, balance_due=0 WHERE id=42")
            explain(connection, "Payment lookup", "SELECT amount FROM qa_payments WHERE sale_id=42", 2)
            assert connection.exec_driver_sql(balances).one() == (0, 100)
            transaction.rollback()
            assert connection.exec_driver_sql(balances).one() == (40, 60)
            assert connection.exec_driver_sql("SELECT count(*) FROM qa_payments").scalar_one() == 100000
    finally:
        engine.dispose()
