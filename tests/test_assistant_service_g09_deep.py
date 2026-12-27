"""Offline deep tests for G-09: assistant/service.py security, compression, retries, and edge paths."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.modules.assistant import service as svc


def _collect(async_gen):
    async def run():
        return [ev async for ev in async_gen]

    return asyncio.run(run())


def test_execute_write_sql_is_permanently_disabled_and_be_ast_04_clarified():
    res = svc.execute_write_sql("DELETE FROM clients")
    assert "error" in res and "définitivement désactivée" in res["error"]

    # Even if Ollama receives a confirmed execute_write_sql token, the stub still blocks any DB write
    class _Stream:
        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            yield json.dumps({"message": {"content": "Écriture directe refusée."}})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_client = MagicMock()
    fake_client.stream.return_value = _Stream()
    with (
        patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)),
        patch.object(svc, "get_rag_context", return_value=""),
        patch.object(svc, "get_sabrina_system_prompt", return_value="sys"),
        patch.object(svc, "consume_pending_action", return_value={"name": "execute_write_sql", "args": {"query": "DROP TABLE clients"}}),
        patch.object(svc, "check_recent_write_execution", return_value=None),
        patch.object(svc, "save_recent_write_execution") as save_mock,
        patch.object(svc, "get_ollama_client", return_value=fake_client),
    ):
        events = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "go"}]}], "tok-sql"))
    assert events[-1]["type"] == "final_response"
    assert save_mock.called
    saved_output = save_mock.call_args[0][2]
    assert "error" in saved_output and "définitivement désactivée" in saved_output["error"]


def test_compress_history_if_needed_ollama_and_gemini_paths():
    short = [{"role": "user", "parts": [{"text": "hi"}]}] * 5
    assert asyncio.run(svc.compress_history_if_needed(short, "k", is_local=True)) is short

    long_msgs = [
        {"role": "user" if i % 2 == 0 else "model", "parts": [{"text": f"msg {i}"}]}
        for i in range(20)
    ]
    long_msgs[1] = {"role": "model", "content": "plain text"}

    # Ollama summarization success & failure
    ok_resp = MagicMock()
    ok_resp.raise_for_status.return_value = None
    ok_resp.json.return_value = {"message": {"content": "  Résumé Ollama  "}}
    fake_ollama = MagicMock()
    fake_ollama.post = AsyncMock(return_value=ok_resp)
    with patch.object(svc, "get_ollama_client", return_value=fake_ollama):
        out = asyncio.run(svc.compress_history_if_needed(long_msgs, "", is_local=True))
    assert len(out) == 9 and "Résumé Ollama" in out[0]["content"]

    fake_ollama.post = AsyncMock(side_effect=RuntimeError("ollama err"))
    with patch.object(svc, "get_ollama_client", return_value=fake_ollama):
        assert asyncio.run(svc.compress_history_if_needed(long_msgs, "", is_local=True)) is long_msgs

    # Gemini summarization success & failure (including when setting says "ollama")
    g_resp = MagicMock()
    g_resp.raise_for_status.return_value = None
    g_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "  Résumé Gemini  "}]}}]}
    fake_gem = MagicMock()
    fake_gem.post = AsyncMock(return_value=g_resp)
    with (
        patch.object(svc.db_manager, "get_setting", return_value="ollama"),
        patch.object(svc, "get_gemini_client", return_value=fake_gem),
    ):
        out_g = asyncio.run(svc.compress_history_if_needed(long_msgs, "api-k", is_local=False))
    assert len(out_g) == 9 and "Résumé Gemini" in out_g[0]["parts"][0]["text"]

    fake_gem.post = AsyncMock(side_effect=RuntimeError("gem err"))
    with (
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc, "get_gemini_client", return_value=fake_gem),
    ):
        assert asyncio.run(svc.compress_history_if_needed(long_msgs, "api-k", is_local=False)) is long_msgs


def test_call_gemini_api_retries_and_model_fallback():
    def _http_err(code: int) -> httpx.HTTPStatusError:
        req = httpx.Request("POST", "https://example.test")
        resp = httpx.Response(code, request=req)
        return httpx.HTTPStatusError(f"HTTP {code}", request=req, response=resp)

    ok_resp = MagicMock()
    ok_resp.raise_for_status.return_value = None
    ok_resp.json.return_value = {"candidates": []}

    fake_client = MagicMock()
    fake_client.post = AsyncMock(side_effect=[_http_err(429), _http_err(404), ok_resp])
    with (
        patch.object(svc, "get_gemini_client", return_value=fake_client),
        patch.object(svc, "get_gemini_tools", return_value=[]),
        patch.object(svc, "get_rag_context", return_value=""),
        patch.object(svc, "get_sabrina_system_prompt", return_value="sys"),
        patch.object(svc.asyncio, "sleep", new=AsyncMock()),
    ):
        result = asyncio.run(svc.call_gemini_api([{"role": "user", "parts": [{"text": "hi"}]}], "k", "gemini-2.5-pro"))
    assert result == {"candidates": []}
    assert fake_client.post.call_count == 3

    # Timeout retry then fallback then raise when all fail
    fake_client.post = AsyncMock(side_effect=httpx.ConnectError("offline"))
    with (
        patch.object(svc, "get_gemini_client", return_value=fake_client),
        patch.object(svc, "get_gemini_tools", return_value=[]),
        patch.object(svc, "get_rag_context", return_value=""),
        patch.object(svc, "get_sabrina_system_prompt", return_value="sys"),
        patch.object(svc.asyncio, "sleep", new=AsyncMock()),
    ):
        with pytest.raises(httpx.ConnectError):
            asyncio.run(svc.call_gemini_api([{"role": "user", "parts": [{"text": "hi"}]}], "k", "gemini-2.5-flash"))


def test_start_ollama_cache_and_normalize_args():
    with (
        patch("shutil.which", return_value=None),
        patch("os.path.exists", return_value=False),
    ):
        assert svc.start_ollama() is False

    with (
        patch("shutil.which", return_value="C:/Ollama/ollama.exe"),
        patch("subprocess.Popen") as popen,
    ):
        assert svc.start_ollama() is True
        assert popen.called

    with (
        patch("shutil.which", return_value="C:/Ollama/ollama.exe"),
        patch("subprocess.Popen", side_effect=OSError("spawn failed")),
    ):
        assert svc.start_ollama() is False

    # Reset cache timer and exercise live check + cached hit
    svc._last_ollama_check_time = 0.0
    fake_get = MagicMock()
    fake_get.get = AsyncMock(return_value=MagicMock(status_code=200))
    with patch.object(svc, "get_ollama_client", return_value=fake_get):
        assert asyncio.run(svc.is_ollama_available()) is True
        assert asyncio.run(svc.is_ollama_available()) is True
        assert fake_get.get.call_count == 1

    # Auto-start fails cleanly when Ollama is down
    with (
        patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=False)),
        patch.object(svc, "start_ollama", return_value=False),
        patch.object(svc.asyncio, "sleep", new=AsyncMock()),
    ):
        evs = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}], None))
    assert evs[-1]["type"] == "error" and "Ollama" in evs[-1]["error"]

    # normalize_args_dict handles mixed types
    assert svc.normalize_args_dict(None) == {}
    norm = svc.normalize_args_dict(
        {
            "f": 1.23456,
            "i": 5,
            "num_str": " 42 ",
            "flt_str": "3.5",
            "txt": "  abc ",
            "empty": "",
            "nested": {"a": "1"},
            "arr": [1, "2", "x"],
        }
    )
    assert norm == {
        "f": 1.2346,
        "i": 5.0,
        "num_str": 42.0,
        "flt_str": 3.5,
        "txt": "abc",
        "nested": {"a": 1.0},
        "arr": [1.0, 2.0, "x"],
    }
