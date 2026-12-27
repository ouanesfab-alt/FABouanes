import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core import async_db, request_state, security, uow
from app.modules.assistant import history, web
from app.web import deps


pytestmark = pytest.mark.asyncio


def request(data):
    async def receive():
        return {"type": "http.request", "body": json.dumps(data).encode(), "more_body": False}

    return Request({"type": "http", "path": "/assistant", "method": "POST",
                    "headers": [(b"content-type", b"application/json")]}, receive)


@pytest.fixture
def authorized(monkeypatch):
    monkeypatch.setattr(web, "require_permission", lambda *args: None)
    monkeypatch.setattr(deps, "get_current_user", lambda request: {"role": "operator"})
    monkeypatch.setattr(web, "get_gemini_api_key", lambda: "")


async def test_chat_audio_stream_and_resource_failure(authorized, monkeypatch):
    monkeypatch.setattr(web.db_manager, "get_setting", lambda key, default: "remote")
    missing = await web.assistant_chat(request({"message": "Stock"}))
    assert "Gemini" in json.loads(missing.body)["error"]
    monkeypatch.setattr(web.db_manager, "get_setting", lambda key, default: "local")
    empty = await web.assistant_chat(request({"message": "  "}))
    assert json.loads(empty.body)["error"] == "Message vide."
    received = []

    async def stream(messages, api_key, confirmed, user_role):
        received.append((messages, api_key, user_role))
        yield {"type": "final_response", "text": "12"}

    monkeypatch.setattr(web, "run_assistant_agent_generator", stream)
    connections = [Mock(), Mock()]
    for connection in connections:
        connection.close.side_effect = OSError("disconnected")
    state = SimpleNamespace(db=connections[0], read_db=connections[1])
    monkeypatch.setattr(request_state, "get_request_state", lambda: state)
    response = await web.assistant_chat(request({"message": "[AUDIO:data:audio/wav;base64,YQ==|Quantité]",
                                                 "gemini_api_key": "ignored"}))
    events = [json.loads(chunk.removeprefix("data: ")) async for chunk in response.body_iterator]
    assert events == [{"type": "final_response", "text": "12"}]
    assert received == [([{"role": "user", "parts": [
        {"text": "Quantité"}, {"inlineData": {"mimeType": "audio/wav", "data": "YQ=="}},
    ]}], "", "operator")]
    for connection in connections:
        connection.close.assert_called_once()


async def test_assistant_settings_save_and_masked_update(authorized, monkeypatch):
    writes = {}
    monkeypatch.setattr(web.db_manager, "set_setting", writes.__setitem__)
    monkeypatch.setattr(web, "start_ollama", Mock(side_effect=OSError("offline")))
    result = await web.save_settings(request({"gemini_api_key": "fixture-only", "gemini_model": "local"}))
    assert json.loads(result.body) == {"success": True}
    stored = writes["gemini_api_key"]
    assert stored != "fixture-only"
    assert security.decrypt_val(stored, web.get_encryption_key()) == "fixture-only"
    await web.save_settings(request({"gemini_api_key": "••••", "gemini_model": "auto"}))
    assert writes == {"gemini_api_key": stored, "gemini_model": "auto"}
    denied = JSONResponse({}, status_code=403)
    monkeypatch.setattr(web, "require_permission", lambda *args: denied)
    assert await web.save_settings(request({"gemini_model": "local"})) is denied
    assert writes["gemini_model"] == "auto"


async def test_business_snapshot_counts_low_stock_and_supports_invalidation(monkeypatch):
    from app.core.database import db_transaction
    from app.infra import perf_cache
    from app.modules.assistant import schema_context

    cache = perf_cache.InMemoryCache()
    monkeypatch.setattr(perf_cache, "_BACKEND", cache)
    with db_transaction() as connection:
        for table in ("clients", "suppliers", "raw_materials", "finished_products"):
            connection.execute(
                f"CREATE TEMP TABLE {table} (stock_qty numeric, alert_threshold numeric) ON COMMIT DROP"
            ).close()
        connection.execute("INSERT INTO clients VALUES (NULL, NULL)").close()
        connection.execute("INSERT INTO raw_materials VALUES (2, 2), (0, 0), (3, 1)").close()
        connection.execute("INSERT INTO finished_products VALUES (1, 2), (2, 3)").close()
        summary = schema_context._get_compact_business_snapshot()
        assert "1 clients, 0 fournisseurs" in summary
        assert "3 matières premières (1 en alerte)" in summary
        assert "2 produits finis (2 en alerte)" in summary
        connection.execute("UPDATE finished_products SET stock_qty = 10").close()
        cache.invalidate_domains("stock")
        assert "2 produits finis (0 en alerte)" in schema_context._get_compact_business_snapshot()


async def test_invalid_thread_payload_never_persists(authorized, monkeypatch):
    save = AsyncMock(return_value=True)
    monkeypatch.setattr(history, "async_persist_thread", save)
    for payload in ({}, [], {"thread_id": None}, {"thread_id": "test", "history": "broken"}):
        result = await web.save_assistant_thread(request(payload))
        assert result.status_code == 400
    save.assert_not_awaited()


async def test_thread_save_replaces_existing_messages(authorized, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    async with async_db.get_async_engine().connect() as connection:
        await connection.begin()
        await connection.execute(text("""
            CREATE TEMP TABLE sabrina_threads(id text PRIMARY KEY, title text, history jsonb, updated_at timestamp)
            ON COMMIT DROP
        """))
        factory = async_sessionmaker(connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(uow, "get_async_sessionmaker", lambda: factory)
        for label in ("first", "second"):
            result = await web.save_assistant_thread(request({
                "thread_id": "local", "title": label, "history": [{"role": "user", "content": label}],
            }))
            assert json.loads(result.body) == {"success": True}
        row = (await connection.execute(text("SELECT * FROM pg_temp.sabrina_threads"))).one()
        assert row.title == "second" and row.history == [{"role": "user", "content": "second"}]
    monkeypatch.setattr(history, "async_persist_thread", AsyncMock(side_effect=RuntimeError("offline")))
    result = await web.save_assistant_thread(request({"thread_id": "local"}))
    assert result.status_code == 500 and "offline" not in result.body.decode()
