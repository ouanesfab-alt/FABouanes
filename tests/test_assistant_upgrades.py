"""Tests d'évaluation et de non-régression des améliorations de l'agent IA."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.modules.assistant.intent import classify_intent, detect_query_domains
from app.modules.assistant.service import call_gemini_api, get_fallback_models
from app.modules.assistant.sql_tools import _build_sql_error_hint
from app.modules.assistant.tool_specs import (
    CORE_TOOLS,
    DOMAIN_TOOL_NAMES,
    LITE_TOOLS,
    get_gemini_tools,
    get_ollama_tools,
)


def _tool_names(tools_payload) -> set[str]:
    return {d["name"] for d in tools_payload[0]["functionDeclarations"]}


def test_all_tool_specs_are_mapped_to_domains():
    all_names = _tool_names(get_gemini_tools())
    mapped = set(CORE_TOOLS) | set(LITE_TOOLS)
    for names in DOMAIN_TOOL_NAMES.values():
        mapped.update(names)
    orphaned = all_names - mapped
    assert not orphaned, f"Outils non mappés dans DOMAIN_TOOL_NAMES : {sorted(orphaned)}"
    assert len(all_names) == len(get_ollama_tools())


def test_lite_queries_receive_minimal_tools():
    for q in ("bonjour", "merci beaucoup", "quelle est la capitale de la France ?"):
        names = _tool_names(get_gemini_tools(query=q))
        assert names == set(LITE_TOOLS)
        assert len(names) <= 10


@pytest.mark.parametrize(
    ("query", "expected_tool", "expected_domain"),
    [
        ("ajoute une vente de 10 chkara pour Ali", "add_sale", "sales"),
        ("alerte sel3a faible", "get_stock_status", "stock"),
        ("ajoute une dépense loyer 40000 DA", "add_expense", "expenses"),
        ("crée une note rappel commande soja", "create_user_note", "notes"),
        ("importe le registre excel des clients", "import_client_excel", "excel"),
        ("analyse la baisse de bénéfice et anomalies", "detect_anomalies", "insights"),
        ("crée une sauvegarde backup de la base", "create_app_backup", "admin"),
        ("affiche les recettes de production", "list_recipes", "production"),
    ],
)
def test_domain_filtering_selects_relevant_tools_and_reduces_payload(query, expected_tool, expected_domain):
    all_count = len(_tool_names(get_gemini_tools()))
    domains = detect_query_domains(query)
    assert expected_domain in domains
    assert classify_intent(query) == "full"

    filtered = _tool_names(get_gemini_tools(query=query))
    assert expected_tool in filtered
    assert "execute_readonly_sql" in filtered
    assert len(filtered) < all_count * 0.65

    ollama_filtered = {t["function"]["name"] for t in get_ollama_tools(query=query)}
    assert ollama_filtered == filtered


def test_fallback_models_chain_is_ordered_and_deduplicated():
    chain = get_fallback_models("gemini-2.5-pro")
    assert chain[0] == "gemini-2.5-pro"
    assert len(chain) == len(set(chain))
    assert "gemini-2.5-flash" in chain
    assert "gemini-3.1-flash-lite" in chain

    chain_flash = get_fallback_models("gemini-2.5-flash")
    assert chain_flash[0] == "gemini-2.5-flash"
    assert chain_flash.count("gemini-2.5-flash") == 1


def test_sql_error_hint_suggests_real_columns_and_tables():
    hint_col = _build_sql_error_hint(
        'column "prix_vente" does not exist',
        "SELECT id, prix_vente FROM finished_products LIMIT 10",
    )
    assert hint_col is not None
    assert "finished_products(" in hint_col
    assert "sale_price" in hint_col

    hint_tbl = _build_sql_error_hint(
        'relation "factures_inconnues" does not exist',
        "SELECT * FROM factures_inconnues LIMIT 5",
    )
    assert hint_tbl is not None
    assert "sales" in hint_tbl

    assert _build_sql_error_hint("division by zero", "SELECT 1/0") is None


@pytest.mark.asyncio
async def test_call_gemini_api_falls_back_on_503():
    req = httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/models/x:generateContent")
    resp_503 = httpx.Response(503, request=req)
    resp_ok = MagicMock()
    resp_ok.raise_for_status = MagicMock()
    resp_ok.json.return_value = {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}

    mock_client = MagicMock()
    mock_client.post = AsyncMock(
        side_effect=[
            httpx.HTTPStatusError("503", request=req, response=resp_503),
            httpx.HTTPStatusError("503", request=req, response=resp_503),
            resp_ok,
        ]
    )

    with (
        patch("app.modules.assistant.service.get_gemini_client", return_value=mock_client),
        patch("app.modules.assistant.service.asyncio.sleep", new_callable=AsyncMock),
        patch("app.modules.assistant.service.get_rag_context", return_value=""),
        patch("app.modules.assistant.service.get_sabrina_system_prompt", return_value="SYS"),
    ):
        result = await call_gemini_api(
            [{"role": "user", "parts": [{"text": "bonjour"}]}],
            api_key="test-key",
            model_name="gemini-2.5-pro",
        )

    assert result["candidates"][0]["content"]["parts"][0]["text"] == "OK"
    assert mock_client.post.call_count == 3
    fallback_url = mock_client.post.call_args_list[2].args[0]
    assert "gemini-2.5-flash" in fallback_url


def test_lite_query_skips_full_schema_and_rag_network():
    from app.modules.assistant.rag import get_rag_context, search_user_notes
    from app.modules.assistant.schema_context import (
        get_relevant_tables_for_query,
        get_sabrina_system_prompt,
    )

    # Backward compatibility: explicit fallback keeps full table list
    assert "sales" in get_relevant_tables_for_query("bonjour")
    assert "sales" in get_relevant_tables_for_query("analyse mes ventes du mois")

    # System prompt stays compact for pure greetings (no full DB schema dump)
    prompt_lite = get_sabrina_system_prompt("gemini-3.1-flash-lite", query="bonjour")
    prompt_full = get_sabrina_system_prompt("gemini-3.1-flash-lite", query="ajoute une vente et vérifie le stock")
    assert len(prompt_lite) < len(prompt_full)
    assert "Requête générale" in prompt_lite

    # Zero RAG context / zero HTTP embedding call for pure greetings
    assert get_rag_context("bonjour") == ""

    fake_notes = [
        {"id": "n1", "title": "Commande soja urgent", "content": "Appeler fournisseur lundi matin"},
        {"id": "n2", "title": "Courses", "content": "Acheter café"},
    ]
    with patch("app.utils.tool_pages.list_user_notes", return_value=fake_notes):
        hits = search_user_notes("soja fournisseur", limit=2)
    assert len(hits) == 1
    assert hits[0]["id"] == "n1"
