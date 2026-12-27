"""Deep unit and PostgreSQL integration tests for assistant sql_tools, history, and parsing."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from sqlalchemy import text

from app.core.uow import unit_of_work
from app.modules.assistant import history, parsing, sql_tools


def test_sql_tools_serialize_and_explain_all_statements():
    payload = {
        "int_dec": Decimal("12.00"),
        "flt_dec": Decimal("12.35"),
        "day": date(2026, 12, 27),
        "ts": datetime(2026, 12, 27, 11, 30, 0),
        "nested": [Decimal("5"), "ok"],
    }
    assert sql_tools.serialize_for_json(payload) == {
        "int_dec": 12,
        "flt_dec": 12.35,
        "day": "2026-12-27",
        "ts": "2026-12-27T11:30:00",
        "nested": [5, "ok"],
    }

    assert sql_tools.explain_sql_query("") == ""
    assert "Lecture SQL" in sql_tools.explain_sql_query("SELECT id FROM clients")
    assert "Ajout SQL" in sql_tools.explain_sql_query("INSERT INTO clients(name) VALUES ('A')")
    assert "Mise à jour SQL" in sql_tools.explain_sql_query("UPDATE clients SET name='B' WHERE id=1")
    assert "Suppression SQL" in sql_tools.explain_sql_query("DELETE FROM clients WHERE id=1")
    assert "```sql" in sql_tools.explain_sql_query("CREATE TABLE tmp_x (id INT)")
    assert "```sql" in sql_tools.explain_sql_query("   ")
    assert "```sql" in sql_tools.explain_sql_query("SELECT FROM ((")


def test_sql_tools_error_hints_and_readonly_execution():
    assert sql_tools._build_sql_error_hint("random failure", "SELECT 1") is None
    missing_table_hint = sql_tools._build_sql_error_hint(
        'relation "nonexistent" does not exist', "SELECT * FROM nonexistent"
    )
    assert missing_table_hint and "Tables autorisées disponibles" in missing_table_hint

    missing_col_hint = sql_tools._build_sql_error_hint(
        'column "bad_col" does not exist', "SELECT bad_col FROM clients"
    )
    assert missing_col_hint and "clients(" in missing_col_hint

    assert sql_tools._build_sql_error_hint("no such column: x", "SELECT x FROM unknown_table") is None
    assert sql_tools._build_sql_error_hint("undefinedcolumn: x", "SELECT FROM ((") is None

    # Rejected mutation by sql_guard
    rejected = sql_tools.execute_readonly_sql("DELETE FROM clients WHERE id = 1")
    assert "error" in rejected

    # Mocked SQLite readonly execution
    fake_conn = MagicMock()
    fake_conn.execute.return_value.fetchall.return_value = [{"id": 1, "name": "Test"}]
    fake_tx = MagicMock()
    fake_tx.__enter__.return_value = fake_conn
    fake_tx.__exit__.return_value = False
    with (
        patch("app.core.database.is_sqlite", return_value=True),
        patch.object(sql_tools.db_manager, "db_transaction", return_value=fake_tx),
    ):
        res = sql_tools.execute_readonly_sql("SELECT id, name FROM clients LIMIT 1")
        assert res == {"rows": [{"id": 1, "name": "Test"}]}
        executed = [c.args[0] for c in fake_conn.execute.call_args_list]
        assert "PRAGMA busy_timeout = 3000" in executed
        assert "PRAGMA query_only = ON" in executed

    # SQLite pragma warning tolerated
    fake_conn_pragma_err = MagicMock()

    def pragma_side_effect(sql):
        if sql.startswith("PRAGMA"):
            raise RuntimeError("pragma unsupported")
        res = MagicMock()
        res.fetchall.return_value = [{"id": 2}]
        return res

    fake_conn_pragma_err.execute.side_effect = pragma_side_effect
    fake_tx2 = MagicMock()
    fake_tx2.__enter__.return_value = fake_conn_pragma_err
    fake_tx2.__exit__.return_value = False
    with (
        patch("app.core.database.is_sqlite", return_value=True),
        patch.object(sql_tools.db_manager, "db_transaction", return_value=fake_tx2),
    ):
        assert sql_tools.execute_readonly_sql("SELECT id FROM clients LIMIT 1") == {"rows": [{"id": 2}]}

    # PostgreSQL readonly execution, timeout error, and schema hint error
    pg_conn = MagicMock()
    pg_conn.execute.return_value.fetchall.return_value = [{"ok": 1}]
    pg_tx = MagicMock()
    pg_tx.__enter__.return_value = pg_conn
    pg_tx.__exit__.return_value = False
    with (
        patch("app.core.database.is_sqlite", return_value=False),
        patch.object(sql_tools.db_manager, "db_transaction", return_value=pg_tx),
    ):
        res = sql_tools.execute_readonly_sql("SELECT 1 AS ok")
        assert res == {"rows": [{"ok": 1}]}
        executed_pg = [c.args[0] for c in pg_conn.execute.call_args_list]
        assert "SET LOCAL statement_timeout = '3000'" in executed_pg
        assert "SET TRANSACTION READ ONLY" in executed_pg

    err_tx = MagicMock()
    err_tx.__enter__.side_effect = RuntimeError("canceling statement due to statement timeout (57014)")
    err_tx.__exit__.return_value = False
    with (
        patch("app.core.database.is_sqlite", return_value=False),
        patch.object(sql_tools.db_manager, "db_transaction", return_value=err_tx),
    ):
        timeout_res = sql_tools.execute_readonly_sql("SELECT 1")
        assert "trop de temps" in timeout_res["error"]

    col_err_tx = MagicMock()
    col_err_tx.__enter__.side_effect = RuntimeError('column "nope" does not exist')
    col_err_tx.__exit__.return_value = False
    with (
        patch("app.core.database.is_sqlite", return_value=False),
        patch.object(sql_tools.db_manager, "db_transaction", return_value=col_err_tx),
    ):
        hinted = sql_tools.execute_readonly_sql("SELECT nope FROM clients LIMIT 1")
        assert "hint" in hinted and "clients(" in hinted["hint"]


def test_history_cleaning_and_postgres_persistence(erp_client):
    assert history.get_last_user_query([]) == ""
    assert history.get_last_user_query([{"role": "user", "content": "Salut"}]) == "Salut"
    assert history.get_last_user_query([{"role": "user", "parts": [{"text": "A"}, {"text": "B"}]}]) == "A B"

    msgs = [
        {"role": "model", "parts": [{"text": "Je cherche"}, {"functionCall": {"name": "foo"}}]},
        {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": "bar"}}]},
        {"role": "model", "parts": [{"functionCall": {"name": "confirmed"}}]},
        {"role": "function", "parts": [{"functionResponse": {"name": "confirmed", "response": {}}}]},
    ]
    cleaned = history.clean_unconfirmed_tool_calls(msgs)
    assert cleaned[0] == {"role": "model", "parts": [{"text": "Je cherche"}]}
    assert len(cleaned) == 3
    assert cleaned[1]["role"] == "model" and cleaned[2]["role"] == "function"

    thread_id = f"test-thread-{uuid4().hex[:10]}"

    async def roundtrip():
        assert await history.async_persist_thread(
            thread_id, "Fil test", [{"role": "user", "content": "Bonjour"}]
        )
        assert await history.async_persist_thread(
            thread_id, "Fil test mis à jour", [{"role": "user", "content": "Bonsoir"}]
        )
        listed = await history.async_list_persisted_threads(limit=50)
        matched = [t for t in listed if t["id"] == thread_id]
        assert len(matched) == 1
        assert matched[0]["title"] == "Fil test mis à jour"
        assert matched[0]["history"] == [{"role": "user", "content": "Bonsoir"}]
        async with unit_of_work(auto_commit=True) as session:
            await session.execute(text("DELETE FROM sabrina_threads WHERE id = :id"), {"id": thread_id})

    erp_client.portal.call(roundtrip)

    # Error handling fallback on DB failure
    with patch("app.core.uow.unit_of_work", side_effect=RuntimeError("db down")):
        assert asyncio.run(history.async_list_persisted_threads()) == []
        assert asyncio.run(history.async_persist_thread("bad", "bad", [])) is False

    # Sync wrappers when no loop is running
    with patch.object(history, "async_list_persisted_threads", return_value=[]):
        assert history.list_persisted_threads(limit=5) == []
    with patch.object(history, "async_persist_thread", return_value=True):
        assert history.persist_thread("t1", "title", []) is True

    # Sync wrappers inside a running loop
    async def inside_loop():
        with (
            patch.object(history, "async_list_persisted_threads", return_value=[{"id": "x"}]),
            patch.object(history, "async_persist_thread", return_value=True),
        ):
            assert history.list_persisted_threads(limit=5) == [{"id": "x"}]
            assert history.persist_thread("t2", "title", []) is True
            await asyncio.sleep(0)

    asyncio.run(inside_loop())


def test_parsing_dates_ranges_amounts_and_enums():
    ref = date(2026, 12, 27)  # Sunday
    assert parsing.parse_french_date("", ref) is None
    assert parsing.parse_french_date("aujourd'hui", ref) == ref
    assert parsing.parse_french_date("hier", ref) == date(2026, 12, 26)
    assert parsing.parse_french_date("avant-hier", ref) == date(2026, 12, 25)
    assert parsing.parse_french_date("demain", ref) == date(2026, 12, 28)
    assert parsing.parse_french_date("2026-07-05", ref) == date(2026, 7, 5)
    assert parsing.parse_french_date("2026-02-30", ref) is None
    assert parsing.parse_french_date("05/07/2024", ref) == date(2024, 7, 5)
    assert parsing.parse_french_date("31/02/2024", ref) is None
    assert parsing.parse_french_date("le 5 juillet 2025", ref) == date(2025, 7, 5)
    assert parsing.parse_french_date("31 février 2025", ref) is None
    assert parsing.parse_french_date("lundi", ref) == date(2026, 12, 21)
    assert parsing.parse_french_date("dimanche dernier", ref) == date(2026, 12, 20)
    assert parsing.parse_french_date("lundi prochain", ref) == date(2026, 12, 28)
    assert parsing.parse_french_date("ce mois", ref) == date(2026, 12, 1)
    assert parsing.parse_french_date("le mois dernier", ref) == date(2026, 11, 1)
    assert parsing.parse_french_date("rien du tout", ref) is None

    assert parsing.date_range_for_expression("cette semaine", ref) == (date(2026, 12, 21), date(2026, 12, 27))
    assert parsing.date_range_for_expression("la semaine dernière", ref) == (
        date(2026, 12, 14),
        date(2026, 12, 20),
    )
    assert parsing.date_range_for_expression("ce mois", ref) == (date(2026, 12, 1), date(2026, 12, 31))
    assert parsing.date_range_for_expression("ce mois", date(2026, 11, 10)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )
    assert parsing.date_range_for_expression("le mois dernier", ref) == (date(2026, 11, 1), date(2026, 11, 30))
    assert parsing.date_range_for_expression("hier", ref) == (date(2026, 12, 26), date(2026, 12, 26))
    assert parsing.date_range_for_expression("inconnu", ref) == (None, None)

    assert parsing.parse_amount(None) == 0.0
    assert parsing.parse_amount(125) == 125.0
    assert parsing.parse_amount("45 000 DA") == 45000.0
    assert parsing.parse_amount("1.500,50 DA") == 1500.5
    assert parsing.parse_amount("1,500.50 USD") == 1500.5
    assert parsing.parse_amount("1,5 kg") == 1.5
    assert parsing.parse_amount("1,500") == 1500.0
    assert parsing.parse_amount("1.000.50") == 1000.5
    assert parsing.parse_amount("45k") == 45000.0
    assert parsing.parse_amount("2.5m") == 2500000.0
    assert parsing.parse_amount("not-a-number") == 0.0

    assert "error" in parsing.get_enum_values("unknown_tbl", "col")
    assert "error" in parsing.get_enum_values("expenses", "unknown_col")
    enum_ok = parsing.get_enum_values("expenses", "category")
    assert "transport" in enum_ok["values"]
