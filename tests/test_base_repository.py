"""Tests unitaires pour app/core/base_repository.py (Phase 3.2)."""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock
from app.core.base_repository import AsyncRepository
from app.core.models import Client


@pytest.mark.asyncio
async def test_async_repository_crud():
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    mock_session.add_all = MagicMock()

    client_sample = Client(id=1, name="Client Test", phone="0550000000")

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [client_sample]
    mock_scalars.first.return_value = client_sample

    mock_res = MagicMock()
    mock_res.scalars.return_value = mock_scalars
    mock_res.scalar.return_value = 1
    mock_res.first.return_value = (1,)

    mock_session.get.return_value = client_sample
    mock_session.execute = AsyncMock(return_value=mock_res)

    repo = AsyncRepository(mock_session, Client)

    # Get
    c = await repo.get(1)
    assert c is not None
    assert c.name == "Client Test"

    # List
    items = await repo.list(offset=0, limit=10)
    assert len(items) == 1

    # Create (BaseRepository flushes only; Unit of Work owns commit)
    created = await repo.create(client_sample)
    assert created.id == 1
    mock_session.flush.assert_called()

    # Update
    updated = await repo.update(client_sample)
    assert updated.id == 1

    with pytest.raises(ValueError):
        await repo.update(None)

    # Count
    cnt = await repo.count()
    assert cnt == 1

    # Find by
    fb = await repo.find_by(name="Client Test")
    assert len(fb) == 1

    # Find one by
    fo = await repo.find_one_by(name="Client Test")
    assert fo is not None

    # Exists
    ex = await repo.exists(name="Client Test")
    assert ex is True

    # Create many
    cm = await repo.create_many([client_sample])
    assert len(cm) == 1

    # Delete
    deleted = await repo.delete(1)
    assert deleted is True

    # Delete non-existent
    mock_session.get.return_value = None
    deleted_false = await repo.delete(999)
    assert deleted_false is False


@pytest.mark.asyncio
async def test_base_repository_rejects_unknown_filter_column():
    mock_session = AsyncMock()
    repo = AsyncRepository(mock_session, Client)
    with pytest.raises(ValueError, match="Colonne inconnue"):
        await repo.find_one_by(nonexistent_col="x")
    with pytest.raises(ValueError, match="Colonne inconnue"):
        await repo.find_by(bad_field=123)


def test_model_utils_utcnow_and_now_are_utc():
    from datetime import datetime, timezone

    from app.core.model_utils import _now, to_gmt1, utcnow

    aware = utcnow()
    assert aware.tzinfo == timezone.utc
    naive = _now()
    assert naive.tzinfo is None
    delta = abs((aware.replace(tzinfo=None) - naive).total_seconds())
    assert delta < 2.0

    # 12:00 UTC converts to 13:00 GMT+1
    converted = to_gmt1(datetime(2026, 6, 1, 12, 0, 0))
    assert converted.hour == 13


def test_exceptions_maps_postgres_sqlstate():
    from app.core.exceptions import get_friendly_error_message

    class FakeOrig(Exception):
        def __init__(self, sqlstate):
            super().__init__("raw db msg")
            self.sqlstate = sqlstate

    class FakeSAError(Exception):
        def __init__(self, sqlstate):
            super().__init__("opaque error")
            self.orig = FakeOrig(sqlstate)

    assert "existe déjà" in get_friendly_error_message(FakeSAError("23505"))
    assert "lié à d'autres" in get_friendly_error_message(FakeSAError("23503"))
    assert "limites numériques" in get_friendly_error_message(FakeSAError("22003"))
