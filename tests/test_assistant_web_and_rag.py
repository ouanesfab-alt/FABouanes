"""Deterministic coverage tests for assistant web routes and RAG helpers (G-COV-1).

Only external HTTP/LLM boundaries are mocked; FastAPI routing, CSRF, permissions,
and PostgreSQL fixtures remain real.
"""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.modules.assistant import rag, web as assistant_web


def _csrf_token(client) -> str:
    res = client.get("/")
    if res.status_code != 200:
        res = client.get("/login")
    assert res.status_code == 200
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', res.text) or re.search(
        r'name="csrf_token"\s+value="([^"]+)"', res.text
    )
    assert m, "Missing CSRF token"
    return m.group(1)


def _login_admin(client, credentials) -> str:
    return _csrf_token(client)


# ── Assistant web routes ──────────────────────────────────────────────────────


def test_assistant_page_redirects_to_dashboard(erp_client, erp_credentials):
    _login_admin(erp_client, erp_credentials)
    res = erp_client.get("/assistant", follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/dashboard"


def test_assistant_briefing_permission_success_and_error(erp_client, erp_credentials):
    _login_admin(erp_client, erp_credentials)
    with patch("app.modules.assistant.web.require_permission", return_value=MagicMock()):
        denied = erp_client.get("/assistant/briefing")
        assert denied.status_code == 403
        assert denied.json()["has_briefing"] is False

    with patch(
        "app.modules.assistant.briefing.generate_briefing_async",
        new=AsyncMock(return_value={"has_briefing": True, "items": ["ok"]}),
    ):
        ok = erp_client.get("/assistant/briefing")
        assert ok.status_code == 200
        assert ok.json() == {"has_briefing": True, "items": ["ok"]}

    with patch(
        "app.modules.assistant.briefing.generate_briefing_async",
        new=AsyncMock(side_effect=RuntimeError("boom")),
    ):
        err = erp_client.get("/assistant/briefing")
        assert err.status_code == 200
        assert err.json()["has_briefing"] is False
        assert "error" in err.json()


def test_assistant_chat_guards_and_sse_streaming(erp_client, erp_credentials):
    csrf = _login_admin(erp_client, erp_credentials)
    headers = {"X-CSRF-Token": csrf}

    # Permission denied
    with patch("app.modules.assistant.web.require_permission", return_value=MagicMock()):
        denied = erp_client.post("/assistant/chat", json={"message": "bonjour"}, headers=headers)
        assert denied.status_code == 403

    # Missing API key (non-local model)
    with patch("app.modules.assistant.web.db_manager.get_setting", return_value="gemini-3.1-flash-lite"), patch(
        "app.modules.assistant.web.get_gemini_api_key", return_value=""
    ):
        missing_key = erp_client.post("/assistant/chat", json={"message": "bonjour"}, headers=headers)
        assert missing_key.status_code == 200
        assert missing_key.json()["success"] is False

    # Empty message
    with patch("app.modules.assistant.web.db_manager.get_setting", return_value="ollama"):
        empty_msg = erp_client.post("/assistant/chat", json={"message": "   "}, headers=headers)
        assert empty_msg.json() == {"success": False, "error": "Message vide."}

    # Normal SSE stream + audio + confirmed_query + db cleanup
    async def _fake_gen(messages, api_key, confirmed_query, user_role="operator"):
        yield {"type": "token", "text": "Salut"}
        yield {"type": "done", "role": user_role}

    fake_state = MagicMock()
    fake_state.db.close.side_effect = RuntimeError("db close err")
    fake_state.read_db.close.side_effect = RuntimeError("read close err")

    with patch("app.modules.assistant.web.db_manager.get_setting", return_value="ollama"), patch(
        "app.modules.assistant.web.run_assistant_agent_generator", side_effect=_fake_gen
    ), patch("app.core.request_state.get_request_state", return_value=fake_state):
        res = erp_client.post(
            "/assistant/chat",
            json={
                "message": "[AUDIO:data:audio/webm;base64,QUJD|Test audio]",
                "history": [{"role": "user", "parts": [{"text": "prev"}]}],
            },
            headers=headers,
        )
        assert res.status_code == 200
        assert "Salut" in res.text

        res_conf = erp_client.post(
            "/assistant/chat",
            json={
                "message": "confirm",
                "confirmed_query": "SELECT 1",
                "history": [{"role": "user", "parts": [{"text": "q"}]}],
            },
            headers=headers,
        )
        assert res_conf.status_code == 200
        assert '"type": "done"' in res_conf.text

    # SSE generator exception emits clean error event
    async def _boom_gen(*args, **kwargs):
        raise RuntimeError("stream crash")
        yield  # pragma: no cover

    with patch("app.modules.assistant.web.db_manager.get_setting", return_value="ollama"), patch(
        "app.modules.assistant.web.run_assistant_agent_generator", side_effect=_boom_gen
    ):
        err_stream = erp_client.post("/assistant/chat", json={"message": "salut"}, headers=headers)
        assert err_stream.status_code == 200
        assert "error" in err_stream.text

    # Malformed JSON body handled cleanly
    bad = erp_client.post(
        "/assistant/chat",
        content=b"{bad",
        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
    )
    assert bad.status_code == 200
    assert bad.json()["success"] is False


def test_assistant_handle_excel_attachment_ok_and_error(tmp_path):
    msg = {"parts": [{"text": "Import"}]}
    good_b64 = base64.b64encode(b"excel-bytes").decode("ascii")
    with patch("app.core.config.BASE_DIR", tmp_path):
        assistant_web._handle_file_attachment(
            {"name": "clients.xlsx", "mime_type": "application/vnd.ms-excel", "data": good_b64},
            msg,
        )
        assert "enregistré temporairement" in msg["parts"][0]["text"]
        assert (tmp_path / "app" / "runtime" / "imports" / "clients.xlsx").exists()

        # Non-alnum filename falls back to temp_upload.xlsx & bad base64 logs failure
        msg2 = {"parts": [{"text": "Import"}]}
        assistant_web._handle_file_attachment(
            {
                "name": "!!!",
                "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "data": "%%%invalid%%%",
            },
            msg2,
        )
        assert "Échec de l'enregistrement" in msg2["parts"][0]["text"]


def test_assistant_resolve_api_key_persist_error():
    with patch("app.modules.assistant.web.db_manager.get_setting", side_effect=RuntimeError("db down")), patch(
        "app.modules.assistant.web.get_gemini_api_key", return_value="FALLBACK"
    ):
        assert assistant_web._resolve_api_key("NEW_KEY", allow_persist=True) == "NEW_KEY"


def test_assistant_settings_json_form_and_ollama_start(erp_client, erp_credentials):
    csrf = _login_admin(erp_client, erp_credentials)
    headers = {"X-CSRF-Token": csrf}

    with patch("app.modules.assistant.web.db_manager.set_setting") as mock_set, patch(
        "app.modules.assistant.web.get_encryption_key", return_value=b"0" * 32
    ), patch("app.modules.assistant.web.encrypt_val", return_value="ENC"), patch(
        "app.modules.assistant.web.start_ollama", side_effect=RuntimeError("no ollama")
    ) as mock_ollama:
        res_json = erp_client.post(
            "/assistant/settings",
            json={"gemini_api_key": "REAL_KEY", "gemini_model": "ollama"},
            headers=headers,
        )
        assert res_json.status_code == 200
        assert res_json.json() == {"success": True}
        mock_ollama.assert_called_once()
        assert mock_set.call_count == 2

    # Form POST without AJAX redirects to /dashboard and skips masked key
    with patch("app.modules.assistant.web.db_manager.set_setting") as mock_set2:
        res_form = erp_client.post(
            "/assistant/settings",
            data={"csrf_token": csrf, "gemini_api_key": "••••1234", "gemini_model": "gemini-3.1-flash-lite"},
            follow_redirects=False,
        )
        assert res_form.status_code == 303
        assert res_form.headers["location"] == "/dashboard"
        mock_set2.assert_called_once_with("gemini_model", "gemini-3.1-flash-lite")


def test_assistant_test_key_all_responses(erp_client, erp_credentials):
    csrf = _login_admin(erp_client, erp_credentials)
    headers = {"X-CSRF-Token": csrf}

    with patch("app.modules.assistant.web.require_permission", return_value=MagicMock()):
        assert erp_client.post("/assistant/test-key", headers=headers).status_code == 403

    with patch("app.modules.assistant.schema_context.get_gemini_api_key", return_value=""):
        res = erp_client.post("/assistant/test-key", headers=headers)
        assert res.json()["success"] is False

    def _mock_client(response=None, exc=None):
        inst = AsyncMock()
        if exc:
            inst.post.side_effect = exc
        else:
            inst.post.return_value = response
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=inst)
        cm.__aexit__ = AsyncMock(return_value=False)
        return cm

    ok_resp = MagicMock(status_code=200)
    blocked_resp = MagicMock(
        status_code=403,
        text="blocked",
        json=lambda: {"error": {"message": "svc blocked", "details": [{"reason": "API_KEY_SERVICE_BLOCKED"}]}},
    )
    leaked_resp = MagicMock(
        status_code=403,
        text="leaked",
        json=lambda: {"error": {"message": "Your API key was reported as leaked"}},
    )
    generic_resp = MagicMock(status_code=500, text="raw boom")
    generic_resp.json.side_effect = ValueError("not json")

    with patch("app.modules.assistant.schema_context.get_gemini_api_key", return_value="AIzaSyTEST"):
        with patch("httpx.AsyncClient", return_value=_mock_client(ok_resp)):
            assert erp_client.post("/assistant/test-key", headers=headers).json()["success"] is True
        with patch("httpx.AsyncClient", return_value=_mock_client(blocked_resp)):
            assert "bloquée" in erp_client.post("/assistant/test-key", headers=headers).json()["error"]
        with patch("httpx.AsyncClient", return_value=_mock_client(leaked_resp)):
            assert "révoquée" in erp_client.post("/assistant/test-key", headers=headers).json()["error"]
        with patch("httpx.AsyncClient", return_value=_mock_client(generic_resp)):
            assert "500" in erp_client.post("/assistant/test-key", headers=headers).json()["error"]
        with patch("httpx.AsyncClient", return_value=_mock_client(exc=RuntimeError("timeout"))):
            assert "communication" in erp_client.post("/assistant/test-key", headers=headers).json()["error"]


def test_assistant_threads_endpoints(erp_client, erp_credentials):
    csrf = _login_admin(erp_client, erp_credentials)
    headers = {"X-CSRF-Token": csrf}

    with patch("app.modules.assistant.web.require_permission", return_value=MagicMock()):
        assert erp_client.get("/api/assistant/threads").status_code == 403
        assert erp_client.post("/api/assistant/threads/save", json={"thread_id": "t1"}, headers=headers).status_code == 403

    with patch("app.modules.assistant.history.async_list_persisted_threads", new=AsyncMock(return_value=[{"id": "t1"}])):
        r = erp_client.get("/api/assistant/threads")
        assert r.status_code == 200
        assert r.json() == {"threads": [{"id": "t1"}]}

    bad = erp_client.post("/api/assistant/threads/save", json={"thread_id": "  "}, headers=headers)
    assert bad.status_code == 400

    with patch("app.modules.assistant.history.async_persist_thread", new=AsyncMock(return_value=True)):
        ok = erp_client.post(
            "/api/assistant/threads/save",
            json={"thread_id": "t1", "title": "Test", "history": []},
            headers=headers,
        )
        assert ok.status_code == 200
        assert ok.json() == {"success": True}

    with patch("app.modules.assistant.history.async_persist_thread", new=AsyncMock(side_effect=RuntimeError("db err"))):
        err = erp_client.post(
            "/api/assistant/threads/save",
            json={"thread_id": "t1", "title": "Test", "history": []},
            headers=headers,
        )
        assert err.status_code == 500


# ── Assistant RAG helpers ─────────────────────────────────────────────────────


def test_rag_pdf_index_and_search(tmp_path):
    pdf_dir = tmp_path / "pdf_reader"
    pdf_dir.mkdir()
    pdf_file = pdf_dir / "guide.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake")
    idx_file = tmp_path / "index_rag.json"
    idx_file.write_text("{corrupt json", encoding="utf-8")

    fake_page = MagicMock()
    fake_page.extract_text.return_value = "short\n\nFacturation client credit et gestion stock farine algérie"
    empty_page = MagicMock()
    empty_page.extract_text.return_value = ""
    fake_reader = MagicMock(pages=[empty_page, fake_page])

    with patch.object(rag.paths, "pdf_reader_dir", pdf_dir), patch.object(rag, "INDEX_FILE", idx_file), patch.object(
        rag, "PdfReader", return_value=fake_reader
    ):
        assert rag.search_user_documents("a") == []
        matches = rag.search_user_documents("facturation farine")
        assert len(matches) == 1
        assert matches[0]["doc_name"] == "guide.pdf"
        assert matches[0]["page"] == 2

        # Delete PDF -> index cleans stale key
        pdf_file.unlink()
        updated = rag.update_pdf_index()
        assert updated == {}

    # Corrupt PDF reader exception returns empty list
    with patch.object(rag, "PdfReader", side_effect=RuntimeError("bad pdf")):
        assert rag.get_pdf_text_chunks(Path("missing.pdf")) == []


@pytest.mark.asyncio
async def test_rag_embedding_and_vector_catalog():
    rag._embedding_cache.clear()
    rag._embedding_cache["old"] = (time.time() - rag.CACHE_EXPIRY - 10, [0.1])

    assert await rag.get_embedding("x", "") is None

    # 404 on first model, success on second model, then cache hit
    resp_404 = MagicMock(status_code=404)
    resp_ok = MagicMock(status_code=200, json=lambda: {"embedding": {"values": [1.0, 0.0]}})
    resp_ok.raise_for_status = MagicMock()

    client_inst = AsyncMock()
    client_inst.post.side_effect = [resp_404, resp_ok]
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client_inst)
    cm.__aexit__ = AsyncMock(return_value=False)

    with patch("httpx.AsyncClient", return_value=cm):
        emb = await rag.get_embedding("maïs", "AIzaSyKEY")
        assert emb == [1.0, 0.0]
        assert "old" not in rag._embedding_cache
        # Cached hit (no HTTP call)
        assert await rag.get_embedding("maïs", "AIzaSyKEY") == [1.0, 0.0]

    # HTTPStatusError 404 & 500 + generic error with Bearer token
    req = httpx.Request("POST", "https://example.test")
    err_404 = httpx.HTTPStatusError("404", request=req, response=httpx.Response(404))
    err_500 = httpx.HTTPStatusError("500", request=req, response=httpx.Response(500))
    client_err = AsyncMock()
    client_err.post.side_effect = [err_404, err_500]
    cm_err = MagicMock()
    cm_err.__aenter__ = AsyncMock(return_value=client_err)
    cm_err.__aexit__ = AsyncMock(return_value=False)
    with patch("httpx.AsyncClient", return_value=cm_err):
        assert await rag.get_embedding("uncached", "bearer-token") is None

    # search_vector_catalog: no key, bad dim, pgvector path, cosine fallback path
    assert await rag.search_vector_catalog("q", "") == []
    with patch.object(rag, "get_embedding", new=AsyncMock(return_value=[1.0, 2.0])), patch(
        "app.core.async_db.query_sql_async", new=AsyncMock(side_effect=RuntimeError("no ext"))
    ):
        assert await rag.search_vector_catalog("q", "k") == []

    vec768 = [1.0] + [0.0] * 767
    # pgvector path
    with patch.object(rag, "get_embedding", new=AsyncMock(return_value=vec768)), patch(
        "app.core.async_db.query_sql_async",
        new=AsyncMock(
            side_effect=[
                [{"1": 1}],
                [{"item_kind": "finished", "item_id": 7, "text_content": "Aliment", "distance": 0.2}],
            ]
        ),
    ):
        res_pg = await rag.search_vector_catalog("aliment", "k")
        assert len(res_pg) == 1
        assert res_pg[0]["id"] == 7

    # Cosine fallback path with valid and corrupt embedding rows
    with patch.object(rag, "get_embedding", new=AsyncMock(return_value=vec768)), patch(
        "app.core.async_db.query_sql_async",
        new=AsyncMock(
            side_effect=[
                [],
                [
                    {"item_kind": "raw", "item_id": 3, "text_content": "Mais", "embedding": json.dumps(vec768)},
                    {"item_kind": "raw", "item_id": 4, "text_content": "Bad", "embedding": "{bad"},
                ],
            ]
        ),
    ):
        res_cos = await rag.search_vector_catalog("mais", "k")
        assert len(res_cos) == 1
        assert res_cos[0]["id"] == 3


def test_rag_notes_recipes_and_context():
    assert rag.get_rag_context("") == ""
    assert rag.get_rag_context("bonjour") == ""
    assert rag.search_user_notes("a") == []
    assert rag.search_saved_recipes("a") == []

    with patch(
        "app.utils.tool_pages.list_user_notes",
        return_value=[{"id": "1", "title": "Farine stock", "content": "verifier silo"}],
    ):
        notes = rag.search_user_notes("farine silo")
        assert len(notes) == 1

    with patch("app.utils.tool_pages.list_user_notes", side_effect=RuntimeError("boom")):
        assert rag.search_user_notes("farine") == []

    # Use a unique nonexistent term so this stays valid with BE-RAG-01 fixed.
    assert rag.search_saved_recipes("zzz_recette_inexistante_999") == []

    with patch.object(rag, "search_user_documents", return_value=[{"doc_name": "g.pdf", "page": 1, "text": "Guide"}]), patch.object(
        rag, "search_user_notes", return_value=[{"id": "1", "title": "Note", "content": "stock mais"}]
    ), patch.object(
        rag, "search_saved_recipes", return_value=[{"id": 2, "name": "Recette", "notes": "ok"}]
    ), patch("app.modules.assistant.schema_context.get_gemini_api_key", return_value="k"), patch.object(
        rag,
        "search_vector_manual",
        new=AsyncMock(
            return_value=[
                {
                    "chapter_id": "1-1",
                    "fr_title": "Ventes",
                    "ar_title": "مبيعات",
                    "fr_usage": ["Etape 1"],
                    "ar_usage": ["خطوة 1"],
                    "fr_example": "Ex FR",
                    "ar_example": "Ex AR",
                }
            ]
        ),
    ), patch.object(
        rag,
        "search_vector_catalog",
        new=AsyncMock(return_value=[{"kind": "finished", "id": 1, "text": "Aliment", "score": 0.9}]),
    ):
        ctx = rag.get_rag_context("recette stock mais production")
        assert "CONTEXTE CATALOGUE PRODUITS" in ctx
        assert "AGENDA UTILISATEUR" in ctx
        assert "RECETTES DE PRODUCTION" in ctx
        assert "CONTEXTE MANUEL UTILISATEUR" in ctx
        assert "CONTEXTE DOCUMENTS UTILISATEURS" in ctx
