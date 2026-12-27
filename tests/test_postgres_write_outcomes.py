from contextlib import closing

import pytest

from app.core.config import DATABASE_URL
from app.core.database import DatabaseManager


@pytest.fixture
def ledger(monkeypatch):
    manager = DatabaseManager()
    with closing(manager.connect_database(DATABASE_URL)) as conn:
        conn.execute("CREATE TEMP TABLE posting_probe(id SERIAL PRIMARY KEY, ref TEXT UNIQUE)").close()
        conn.commit()
        monkeypatch.setattr(manager, "get_write_db", lambda: conn)
        try:
            yield manager, conn
        finally:
            conn.rollback()
            conn.execute("DROP TABLE pg_temp.posting_probe").close()
            conn.commit()


def test_no_repeat_when_commit_succeeds_but_acknowledgement_is_lost(ledger, monkeypatch):
    manager, conn = ledger
    commit = conn.commit

    def lost_ack():
        commit()
        raise ConnectionError("connection lost after COMMIT")

    with monkeypatch.context() as fault:
        fault.setattr(conn, "commit", lost_ack)
        with pytest.raises(ConnectionError):
            manager.execute_db("INSERT INTO posting_probe(ref) VALUES (NULL) RETURNING id")
    with closing(conn.execute("SELECT COUNT(*) AS entries FROM posting_probe")) as cursor:
        assert cursor.fetchone()["entries"] == 1


def test_conflicting_returning_does_not_report_nonexistent_id(ledger):
    manager, conn = ledger
    insert = "INSERT INTO posting_probe(ref) VALUES (%s) ON CONFLICT DO NOTHING RETURNING id"
    assert manager.execute_db(insert, ("invoice-1",)) == 1
    assert manager.execute_db(insert, ("invoice-1",)) == 0
    with closing(conn.execute("SELECT id FROM posting_probe")) as cursor:
        assert [row["id"] for row in cursor.fetchall()] == [1]
