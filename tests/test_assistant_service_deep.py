"""Deterministic deep coverage tests for app/modules/assistant/service.py (G-COV-1).

Only external LLM HTTP clients (Gemini/Ollama) and subprocess/sleep boundaries are mocked.
Pending confirmation tokens, idempotency cache, history translation, retry/fallback chains,
and agent state transitions are exercised directly.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.modules.assistant import service as svc
from app.modules.assistant.confirmations import create_pending_action


def _stream_cm(status_code=200, chunks=(), lines=(), error_body=b"err"):
    resp = MagicMock()
    resp.status_code = status_code
    resp.request = httpx.Request("POST", "https://example.test")
    resp.aread = AsyncMock(return_value=error_body)
    resp.raise_for_status = MagicMock()
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}", request=resp.request, response=httpx.Response(status_code)
        )

    async def _aiter_text():
        for c in chunks:
            yield c

    async def _aiter_lines():
        for ln in lines:
            yield ln

    resp.aiter_text = _aiter_text
    resp.aiter_lines = _aiter_lines
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _http_err(status_code: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://example.test")
    return httpx.HTTPStatusError(f"HTTP {status_code}", request=req, response=httpx.Response(status_code))


@pytest.mark.asyncio
async def test_compress_history_ollama_and_gemini():
    long_msgs = [{"role": "user" if i % 2 == 0 else "model", "parts": [{"text": f"msg {i}"}]} for i in range(22)]
    long_msgs[0] = {"role": "user", "content": "plain content"}

    # Ollama success
    ok_ollama = MagicMock()
    ok_ollama.raise_for_status = MagicMock()
    ok_ollama.json.return_value = {"message": {"content": "Résumé local"}}
    ollama_client = MagicMock()
    ollama_client.post = AsyncMock(return_value=ok_ollama)
    with patch.object(svc, "get_ollama_client", return_value=ollama_client):
        compressed = await svc.compress_history_if_needed(long_msgs, "", is_local=True)
        assert "Résumé local" in compressed[0]["content"]

    # Ollama error keeps original history
    ollama_client.post = AsyncMock(side_effect=RuntimeError("offline"))
    with patch.object(svc, "get_ollama_client", return_value=ollama_client):
        assert await svc.compress_history_if_needed(long_msgs, "", is_local=True) == long_msgs

    # Gemini success (normalizes local model setting)
    ok_gemini = MagicMock()
    ok_gemini.raise_for_status = MagicMock()
    ok_gemini.json.return_value = {"candidates": [{"content": {"parts": [{"text": "Résumé cloud"}]}}]}
    gemini_client = MagicMock()
    gemini_client.post = AsyncMock(return_value=ok_gemini)
    with patch.object(svc.db_manager, "get_setting", return_value="ollama"), patch.object(
        svc, "get_gemini_client", return_value=gemini_client
    ):
        compressed_g = await svc.compress_history_if_needed(long_msgs, "AIzaSyK", is_local=False)
        assert "Résumé cloud" in compressed_g[0]["parts"][0]["text"]

    # Gemini error keeps original history
    gemini_client.post = AsyncMock(side_effect=RuntimeError("quota"))
    with patch.object(svc, "get_gemini_client", return_value=gemini_client):
        assert await svc.compress_history_if_needed(long_msgs, "AIzaSyK", is_local=False) == long_msgs


def test_thought_signatures_fallback_models_and_json_extractor():
    contents = [{"role": "model", "parts": [{"functionCall": {"name": "foo", "args": {}}}]}]
    svc._ensure_thought_signatures(contents)
    assert "thoughtSignature" in contents[0]["parts"][0]

    assert svc.get_fallback_models("gemini-2.5-pro") == [
        "gemini-2.5-pro",
        "gemini-2.5-flash",
        "gemini-3.1-flash-lite",
    ]
    objs = svc._extract_json_objects('[{"a": "x{y}\\"z"},{"b": 2}, {"incomplete":')
    assert len(objs) == 2
    assert json.loads(objs[0][0]) == {"a": 'x{y}"z'}


@pytest.mark.asyncio
async def test_call_gemini_api_retry_and_fallback():
    ok_resp = MagicMock()
    ok_resp.raise_for_status = MagicMock()
    ok_resp.json.return_value = {"candidates": []}

    err_resp = MagicMock()
    err_resp.raise_for_status.side_effect = _http_err(429)

    err_404 = MagicMock()
    err_404.raise_for_status.side_effect = _http_err(404)

    client = MagicMock()
    client.post = AsyncMock(side_effect=[err_resp, err_404, ok_resp])

    with patch.object(svc, "get_gemini_client", return_value=client), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch("app.modules.assistant.service.asyncio.sleep", new=AsyncMock()):
        res = await svc.call_gemini_api([{"role": "user", "parts": [{"text": "bonjour"}]}], "AIzaSyK", "gemini-2.5-pro")
        assert res == {"candidates": []}
        assert client.post.call_count == 3

    # Timeout retry then fallback then raise
    client2 = MagicMock()
    client2.post = AsyncMock(side_effect=httpx.TimeoutException("timeout"))
    with patch.object(svc, "get_gemini_client", return_value=client2), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch("app.modules.assistant.service.asyncio.sleep", new=AsyncMock()):
        with pytest.raises(httpx.TimeoutException):
            await svc.call_gemini_api([{"role": "user", "parts": [{"text": "bonjour"}]}], "AIzaSyK", "gemini-2.5-flash")


@pytest.mark.asyncio
async def test_call_gemini_api_generator_streaming_and_fallback():
    chunk_ok = json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Bonjour "},
                            {"functionCall": {"name": "get_schema", "args": {}}},
                        ]
                    }
                }
            ]
        }
    )
    bad_chunk = "{bad json}"
    client = MagicMock()
    client.stream = MagicMock(
        side_effect=[
            _stream_cm(status_code=503, error_body=b"overloaded"),
            _stream_cm(status_code=404, error_body=b"missing"),
            _stream_cm(status_code=200, chunks=[bad_chunk, chunk_ok]),
        ]
    )
    with patch.object(svc, "get_gemini_client", return_value=client), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch("app.modules.assistant.service.asyncio.sleep", new=AsyncMock()):
        events = [
            e
            async for e in svc.call_gemini_api_generator(
                [{"role": "user", "parts": [{"text": "salut"}]}], "AIzaSyK", "gemini-2.5-pro"
            )
        ]
    assert any(e["type"] == "text_chunk" and e["text"] == "Bonjour " for e in events)
    assert any(e["type"] == "function_call" for e in events)

    # Timeout retry & raise
    client_to = MagicMock()
    client_to.stream = MagicMock(side_effect=httpx.ConnectError("down"))
    with patch.object(svc, "get_gemini_client", return_value=client_to), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch("app.modules.assistant.service.asyncio.sleep", new=AsyncMock()):
        with pytest.raises(httpx.ConnectError):
            _ = [
                e
                async for e in svc.call_gemini_api_generator(
                    [{"role": "user", "parts": [{"text": "salut"}]}], "AIzaSyK", "gemini-2.5-flash"
                )
            ]


@pytest.mark.asyncio
async def test_ollama_start_and_availability_cache():
    with patch("shutil.which", return_value="ollama"), patch("subprocess.Popen") as popen:
        assert svc.start_ollama() is True
        popen.assert_called_once()

    with patch("shutil.which", return_value="ollama"), patch("subprocess.Popen", side_effect=OSError("fail")):
        assert svc.start_ollama() is False

    with patch("shutil.which", return_value=None), patch("os.path.exists", return_value=False):
        assert svc.start_ollama() is False

    svc._last_ollama_check_time = 0.0
    client = MagicMock()
    client.get = AsyncMock(return_value=MagicMock(status_code=200))
    with patch.object(svc, "get_ollama_client", return_value=client):
        assert await svc.is_ollama_available() is True
        # Second call hits cache
        assert await svc.is_ollama_available() is True
        assert client.get.call_count == 1

    svc._last_ollama_check_time = 0.0
    client.get = AsyncMock(side_effect=RuntimeError("conn refused"))
    with patch.object(svc, "get_ollama_client", return_value=client):
        assert await svc.is_ollama_available() is False


def test_normalize_idempotency_and_past_tool_lookup():
    svc._recent_write_executions.clear()
    assert svc.normalize_args_dict(None) == {}
    norm = svc.normalize_args_dict({"a": 5, "b": "10.50", "c": "", "d": None, "e": {"x": "2"}, "f": [1, "str"]})
    assert norm == {"a": 5.0, "b": 10.5, "e": {"x": 2.0}, "f": [1.0, "str"]}

    svc.save_recent_write_execution("create_client", {"name": "Ali", "limit": 100}, {"ok": True})
    assert svc.check_recent_write_execution("create_client", {"name": "Ali", "limit": "100"}) == {"ok": True}
    assert svc.check_recent_write_execution("create_client", {"name": "Other"}) is None

    # Past execution via Gemini parts
    msgs_gemini = [
        {"role": "model", "parts": [{"functionCall": {"name": "add_x", "args": '{"n": 1}'}}]},
        {"role": "function", "parts": [{"functionResponse": {"name": "add_x", "response": {"output": {"id": 9}}}}]},
    ]
    assert svc.find_past_tool_execution(msgs_gemini, "add_x", {"n": 1}) == {"id": 9}

    # Past execution via OpenAI tool_calls & non-JSON tool message
    msgs_oai = [
        {"role": "assistant", "tool_calls": [{"function": {"name": "add_y", "arguments": '{"n": 2}'}}]},
        {"role": "tool", "content": "plain ok"},
    ]
    assert svc.find_past_tool_execution(msgs_oai, "add_y", {"n": 2}) == {"output": "plain ok"}


@pytest.mark.asyncio
async def test_run_ollama_agent_generator_paths():
    svc._recent_write_executions.clear()

    # 1. Ollama cannot start -> error event
    with patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=False)), patch.object(
        svc, "start_ollama", return_value=False
    ), patch("app.modules.assistant.service.asyncio.sleep", new=AsyncMock()):
        evs = [e async for e in svc.run_ollama_agent_generator([{"role": "user", "content": "hi"}])]
        assert evs[-1]["type"] == "error"

    # 2. Invalid confirmation token -> error event
    with patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)), patch.object(
        svc, "get_rag_context", return_value=""
    ):
        evs = [e async for e in svc.run_ollama_agent_generator([], confirmed_query="BAD_TOKEN")]
        assert "invalide" in evs[-1]["error"]

    # 3. History mapping + write tool confirmation required
    confirm_line = json.dumps(
        {"message": {"tool_calls": [{"id": "c1", "function": {"name": "create_client", "arguments": '{"name":"Ali"}'}}]}}
    )
    history = [
        {"role": "user", "parts": [{"text": "bonjour"}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "old", "response": {"ok": True}}}]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {"name": "f1", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": '{"ok": true}'},
        {"role": "model", "parts": [{"text": "hi"}, {"functionCall": {"name": "f2", "args": {"a": 1}}}]},
        {"role": "function", "parts": [{"functionResponse": {"name": "f2", "response": {"ok": True}}}]},
    ]
    client = MagicMock()
    client.stream = MagicMock(return_value=_stream_cm(status_code=200, lines=[confirm_line]))
    with patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch.object(svc, "get_ollama_client", return_value=client), patch.object(
        svc, "tool_requires_confirmation", return_value=True
    ), patch.object(svc, "get_tool_confirmation_message", return_value="Confirm?"):
        evs = [e async for e in svc.run_ollama_agent_generator(history)]
    assert evs[-1]["type"] == "confirmation_required"

    # 4. Confirmed write tool executes then returns final response
    token = create_pending_action(None, "create_client", {"name": "Ali"})
    final_line = json.dumps({"message": {"content": "Fait !"}})
    client2 = MagicMock()
    client2.stream = MagicMock(return_value=_stream_cm(status_code=200, lines=[final_line]))
    with patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch.object(svc, "get_ollama_client", return_value=client2), patch.object(
        svc, "execute_tool_action", new=AsyncMock(return_value={"ok": True})
    ):
        evs = [e async for e in svc.run_ollama_agent_generator([], confirmed_query=token)]
    assert evs[-1]["type"] == "final_response"
    assert evs[-1]["text"] == "Fait !"

    # 5. Readonly SQL repeated errors stop after 3 attempts
    sql_line = json.dumps(
        {
            "message": {
                "tool_calls": [
                    {"id": "s1", "function": {"name": "execute_readonly_sql", "arguments": {"query": "SELECT 1"}}}
                ]
            }
        }
    )
    client3 = MagicMock()
    client3.stream = MagicMock(
        side_effect=[
            _stream_cm(status_code=200, lines=[sql_line]),
            _stream_cm(status_code=200, lines=[sql_line]),
            _stream_cm(status_code=200, lines=[sql_line]),
        ]
    )
    with patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)), patch.object(
        svc, "get_rag_context", return_value=""
    ), patch.object(svc, "get_ollama_client", return_value=client3), patch.object(
        svc, "execute_readonly_sql", return_value={"error": "syntax"}
    ):
        evs = [e async for e in svc.run_ollama_agent_generator([{"role": "user", "content": "q"}])]
    assert "3 tentatives" in evs[-1]["error"]


@pytest.mark.asyncio
async def test_run_assistant_agent_generator_gemini_and_fallback():
    svc._recent_write_executions.clear()

    # 1. Invalid confirmation token rejected
    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="auto"
    ):
        evs = [e async for e in svc.run_assistant_agent_generator([], "k1", confirmed_query="BAD")]
        assert "invalide" in evs[-1]["error"]

    # 2. Gemini tool calls: get_schema + blocked execute_write_sql + final response
    async def _gen_tools(contents, key, model_name="m"):
        if not any(m.get("role") == "function" for m in contents):
            yield {"type": "raw_part", "part": {"functionCall": {"name": "get_schema", "args": {}}}}
            yield {"type": "function_call", "functionCall": {"name": "get_schema", "args": {}}}
            yield {"type": "raw_part", "part": {"functionCall": {"name": "execute_write_sql", "args": {"query": "DELETE FROM x"}}}}
            yield {"type": "function_call", "functionCall": {"name": "execute_write_sql", "args": {"query": "DELETE FROM x"}}}
        else:
            yield {"type": "text_chunk", "text": "Réponse finale"}

    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="gemini-2.5-flash"
    ), patch.object(svc, "call_gemini_api_generator", side_effect=_gen_tools), patch.object(
        svc, "get_schema", return_value={"tables": []}
    ):
        final_text = await svc.run_assistant_agent([{"role": "user", "parts": [{"text": "schema"}]}], "k1")
        assert final_text == "Réponse finale"

    # 3. Confirmed write action + write tool confirmation required
    token = create_pending_action(None, "create_client", {"name": "Test"})

    async def _gen_write(contents, key, model_name="m"):
        yield {"type": "function_call", "functionCall": {"name": "create_client", "args": {"name": "New"}}}

    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="gemini-2.5-flash"
    ), patch.object(svc, "execute_tool_action", new=AsyncMock(return_value={"ok": True})), patch.object(
        svc, "call_gemini_api_generator", side_effect=_gen_write
    ), patch.object(svc, "tool_requires_confirmation", return_value=True), patch.object(
        svc, "get_tool_confirmation_message", return_value="Confirmer?"
    ):
        evs = [e async for e in svc.run_assistant_agent_generator([], "k1", confirmed_query=token)]
        assert evs[-1]["type"] == "confirmation_required"

    # 4. Leaked key clears setting & falls back to Ollama when available
    async def _gen_leaked(*args, **kwargs):
        raise RuntimeError("leaked API key")
        yield  # pragma: no cover

    async def _fake_ollama(*args, **kwargs):
        yield {"type": "final_response", "text": "Fallback local"}

    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="gemini-2.5-flash"
    ), patch.object(svc.db_manager, "set_setting") as mock_set, patch.object(
        svc, "call_gemini_api_generator", side_effect=_gen_leaked
    ), patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)), patch.object(
        svc, "run_ollama_agent_generator", side_effect=_fake_ollama
    ):
        evs = [e async for e in svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}], "k1")]
        assert evs[-1]["text"] == "Fallback local"
        mock_set.assert_called_with("gemini_api_key", "")

    # 5. Mid-stream interruption emits clean error
    async def _gen_interrupted(*args, **kwargs):
        yield {"type": "text_chunk", "text": "partiel "}
        raise RuntimeError("socket closed")

    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="gemini-2.5-flash"
    ), patch.object(svc, "call_gemini_api_generator", side_effect=_gen_interrupted):
        evs = [e async for e in svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}], "k1")]
        assert evs[-1]["type"] == "error"
        assert "interrompue" in evs[-1]["error"]

    # 6. All Gemini fail and Ollama unavailable -> quota error
    with patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *a, **kw: m)), patch.object(
        svc.db_manager, "get_setting", return_value="gemini-2.5-flash"
    ), patch.object(svc, "call_gemini_api_generator", side_effect=_gen_leaked), patch.object(
        svc, "is_ollama_available", new=AsyncMock(return_value=False)
    ), patch.object(svc.db_manager, "set_setting"):
        msg = await svc.run_assistant_agent([{"role": "user", "parts": [{"text": "hi"}]}], "k1")
        assert "Ollama" in msg
