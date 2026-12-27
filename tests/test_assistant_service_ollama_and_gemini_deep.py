"""Deep async orchestration tests for assistant service (Ollama + Gemini loops, confirmations, fallbacks)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from app.modules.assistant import service as svc


class _FakeStreamResp:
    def __init__(self, lines: list[str], error: Exception | None = None):
        self._lines = lines
        self._error = error

    def raise_for_status(self):
        if self._error:
            raise self._error

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False


class _FakeOllamaClient:
    def __init__(self, responses: list[_FakeStreamResp]):
        self._responses = list(responses)

    def stream(self, *_args, **_kwargs):
        return self._responses.pop(0)


def _collect(async_gen):
    async def run():
        return [ev async for ev in async_gen]

    return asyncio.run(run())


def test_ollama_translation_confirmation_and_tool_loop():
    common = (
        patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)),
        patch.object(svc, "get_rag_context", return_value=""),
        patch.object(svc, "get_sabrina_system_prompt", return_value="sys"),
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
    )
    with common[0], common[1], common[2], common[3], common[4]:
        # Invalid confirmation token
        events = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}], "bad-tok"))
        assert events[-1]["type"] == "error" and "invalide" in events[-1]["error"].lower()

        # Valid confirmation token for write action + streaming final answer + rich history translation
        history_in = [
            {"role": "user", "parts": [{"functionResponse": {"name": "ghost", "response": {"ok": 1}}}]},
            {"role": "user", "parts": [{"text": "Résume"}]},
            {
                "role": "assistant",
                "content": "appel",
                "tool_calls": [{"id": "tc1", "function": {"name": "lookup", "arguments": "{bad-json"}}],
            },
            {"role": "tool", "tool_call_id": "tc1", "content": '{"ok": true}'},
            {
                "role": "model",
                "parts": [
                    {"text": "étape"},
                    {"functionCall": {"name": "step_fn", "args": "{bad-json"}},
                ],
            },
            {"role": "function", "parts": [{"functionResponse": {"name": "step_fn", "response": {"v": 2}}}]},
            {"role": "tool", "content": ""},
        ]
        client = _FakeOllamaClient(
            [
                _FakeStreamResp(
                    [
                        json.dumps({"message": {"tool_calls": [{"id": "c1", "function": {"name": "execute_readonly_sql", "arguments": '{"query":"SELECT 1"}'}}]}}),
                        "{not-json-chunk}",
                    ]
                ),
                _FakeStreamResp(
                    [
                        json.dumps({"message": {"content": "Voilà "}}),
                        json.dumps({"message": {"content": "la réponse."}}),
                    ]
                ),
            ]
        )
        with (
            patch.object(svc, "consume_pending_action", return_value={"name": "add_expense", "args": {"amount": 5}}),
            patch.object(svc, "check_recent_write_execution", return_value=None),
            patch.object(svc, "execute_tool_action", new=AsyncMock(return_value={"success": True})),
            patch.object(svc, "save_recent_write_execution"),
            patch.object(svc, "get_ollama_client", return_value=client),
            patch.object(svc, "execute_readonly_sql", return_value={"rows": [{"a": 1}]}),
            patch.object(svc, "find_past_tool_execution", return_value=None),
        ):
            events = _collect(svc.run_ollama_agent_generator(history_in, "tok-ok"))
        assert events[-1]["type"] == "final_response"
        assert events[-1]["text"] == "Voilà la réponse."

        # Confirmation required for execute_write_sql & unconfirmed write tool
        write_sql_client = _FakeOllamaClient(
            [
                _FakeStreamResp(
                    [json.dumps({"message": {"tool_calls": [{"id": "w1", "function": {"name": "execute_write_sql", "arguments": {"query": "UPDATE x SET y=1"}}}]}})]
                )
            ]
        )
        with (
            patch.object(svc, "get_ollama_client", return_value=write_sql_client),
            patch.object(svc, "create_pending_action", return_value="tok-w1"),
            patch.object(svc, "find_past_tool_execution", return_value=None),
        ):
            ev = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "modifie"}]}], None))
        assert ev[-1]["type"] == "confirmation_required" and ev[-1]["confirmation_token"] == "tok-w1"

        # Write tool confirmation required branch
        write_tool_client = _FakeOllamaClient(
            [
                _FakeStreamResp(
                    [json.dumps({"message": {"tool_calls": [{"id": "w2", "function": {"name": "add_client", "arguments": {"name": "Ali"}}}]}})]
                )
            ]
        )
        with (
            patch.object(svc, "get_ollama_client", return_value=write_tool_client),
            patch.object(svc, "tool_requires_confirmation", return_value=True),
            patch.object(svc, "create_pending_action", return_value="tok-w2"),
            patch.object(svc, "get_tool_confirmation_message", return_value="Confirmer ?"),
            patch.object(svc, "find_past_tool_execution", return_value=None),
        ):
            ev2 = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "ajoute"}]}], None))
        assert ev2[-1]["type"] == "confirmation_required" and ev2[-1]["message"] == "Confirmer ?"

        # 3 consecutive SQL errors abort cleanly
        sql_err_client = _FakeOllamaClient(
            [
                _FakeStreamResp([json.dumps({"message": {"tool_calls": [{"id": f"e{i}", "function": {"name": "execute_readonly_sql", "arguments": {"query": "SELECT bad"}}}]}})])
                for i in range(3)
            ]
        )
        with (
            patch.object(svc, "get_ollama_client", return_value=sql_err_client),
            patch.object(svc, "execute_readonly_sql", return_value={"error": "syntax error"}),
            patch.object(svc, "find_past_tool_execution", return_value=None),
        ):
            ev3 = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "err"}]}], None))
        assert ev3[-1]["type"] == "error" and "3 tentatives" in ev3[-1]["error"]

        # Non-SQL tool error aborts immediately
        op_err_client = _FakeOllamaClient(
            [_FakeStreamResp([json.dumps({"message": {"tool_calls": [{"id": "op1", "function": {"name": "get_stock_status", "arguments": {}}}]}})])]
        )
        with (
            patch.object(svc, "get_ollama_client", return_value=op_err_client),
            patch.object(svc, "tool_requires_confirmation", return_value=False),
            patch.object(svc, "check_recent_write_execution", return_value=None),
            patch.object(svc, "execute_tool_action", new=AsyncMock(return_value={"error": "boom"})),
            patch.object(svc, "save_recent_write_execution"),
            patch.object(svc, "find_past_tool_execution", return_value=None),
        ):
            ev4 = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "stock"}]}], None))
        assert ev4[-1]["type"] == "error" and "boom" in ev4[-1]["error"]

        # Ollama HTTP error handled cleanly
        fail_client = _FakeOllamaClient([_FakeStreamResp([], error=RuntimeError("ollama down"))])
        with patch.object(svc, "get_ollama_client", return_value=fail_client):
            ev5 = _collect(svc.run_ollama_agent_generator([{"role": "user", "parts": [{"text": "hi"}]}], None))
        assert ev5[-1]["type"] == "error" and "ollama down" in ev5[-1]["error"]


def test_gemini_agent_confirmation_fallbacks_and_security():
    # Invalid confirmation token
    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc, "consume_pending_action", return_value=None),
    ):
        ev = _collect(svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "x"}]}], "k", "bad"))
    assert ev[-1]["type"] == "error" and "invalide" in ev[-1]["error"].lower()

    # Valid confirmation on Gemini path followed by execute_write_sql blocked + final text
    gen_calls = [0]

    async def fake_gemini(*_args, **_kwargs):
        gen_calls[0] += 1
        if gen_calls[0] == 1:
            yield {"type": "function_call", "functionCall": {"name": "execute_write_sql", "args": {"query": "DELETE FROM clients"}}}
        else:
            yield {"type": "text_chunk", "text": "Refusé et expliqué."}

    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc, "consume_pending_action", return_value={"name": "add_expense", "args": {"amount": 10}}),
        patch.object(svc, "check_recent_write_execution", return_value=None),
        patch.object(svc, "execute_tool_action", new=AsyncMock(return_value={"success": True})),
        patch.object(svc, "save_recent_write_execution"),
        patch.object(svc, "find_past_tool_execution", return_value=None),
        patch.object(svc, "call_gemini_api_generator", side_effect=fake_gemini),
    ):
        ev2 = _collect(svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "go"}]}], "k1", "tok1"))
    assert ev2[-1]["type"] == "final_response" and "Refusé" in ev2[-1]["text"]

    # Mid-stream interruption after partial text returns error immediately
    async def broken_stream(*_args, **_kwargs):
        yield {"type": "text_chunk", "text": "début..."}
        raise RuntimeError("socket dropped")

    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc, "call_gemini_api_generator", side_effect=broken_stream),
    ):
        ev3 = _collect(svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "go"}]}], "k1"))
    assert ev3[-1]["type"] == "error" and "interrompue" in ev3[-1]["error"].lower()

    # Leaked/revoked API key clears DB setting and falls back to Ollama
    async def leaked_gen(*_args, **_kwargs):
        raise RuntimeError("API key leaked")
        yield  # pragma: no cover

    async def fake_ollama_gen(*_args, **_kwargs):
        yield {"type": "final_response", "text": "réponse locale"}

    mock_set = MagicMock()
    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc.db_manager, "set_setting", mock_set),
        patch.object(svc, "call_gemini_api_generator", side_effect=leaked_gen),
        patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=True)),
        patch.object(svc, "run_ollama_agent_generator", side_effect=fake_ollama_gen),
    ):
        ev4 = _collect(svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "go"}]}], "k1"))
    assert mock_set.called and mock_set.call_args[0] == ("gemini_api_key", "")
    assert any("révoquée" in str(e.get("message", "")) for e in ev4)
    assert ev4[-1]["text"] == "réponse locale"

    # When Gemini fails and Ollama is unavailable -> clear error
    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="gemini-2.5-flash"),
        patch.object(svc, "call_gemini_api_generator", side_effect=leaked_gen),
        patch.object(svc, "is_ollama_available", new=AsyncMock(return_value=False)),
    ):
        ev5 = _collect(svc.run_assistant_agent_generator([{"role": "user", "parts": [{"text": "go"}]}], "k1"))
    assert ev5[-1]["type"] == "error" and "Ollama" in ev5[-1]["error"]

    # Local model setting delegates straight to Ollama (with valid confirmation token)
    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="ollama"),
        patch.object(svc, "consume_pending_action", return_value={"name": "add_expense", "args": {"amount": 5}}),
        patch.object(svc, "check_recent_write_execution", return_value=None),
        patch.object(svc, "execute_tool_action", new=AsyncMock(return_value={"success": True})),
        patch.object(svc, "save_recent_write_execution"),
        patch.object(svc, "run_ollama_agent_generator", side_effect=fake_ollama_gen),
    ):
        out = _collect(
            svc.run_assistant_agent_generator(
                [{"role": "user", "parts": [{"text": "go"}]}], "", confirmed_query="tok-local"
            )
        )
    assert out[-1]["text"] == "réponse locale"

    # Local model wrapper
    with (
        patch.object(svc, "clean_unconfirmed_tool_calls", side_effect=lambda m: m),
        patch.object(svc, "compress_history_if_needed", new=AsyncMock(side_effect=lambda m, *_a, **_k: m)),
        patch.object(svc.db_manager, "get_setting", return_value="ollama"),
        patch.object(svc, "run_ollama_agent_generator", side_effect=fake_ollama_gen),
    ):
        out2 = asyncio.run(svc.run_assistant_agent([{"role": "user", "parts": [{"text": "go"}]}], ""))
    assert out2 == "réponse locale"
