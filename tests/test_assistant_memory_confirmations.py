# -*- coding: utf-8 -*-
from __future__ import annotations

from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.core.async_db import get_async_sessionmaker

from app.modules.assistant.confirmations import (
    tool_requires_confirmation,
    get_tool_confirmation_message,
    READ_ONLY_TOOL_NAMES
)
from app.modules.assistant import memory


# =============================================================================
# 1. Tests confirmations.py
# =============================================================================

def test_tool_requires_confirmation():
    # Read-only tools should not require confirmation
    for tool in READ_ONLY_TOOL_NAMES:
        assert tool_requires_confirmation(tool) is False

    # Write operations must require confirmation
    assert tool_requires_confirmation("execute_write_sql") is True
    assert tool_requires_confirmation("add_client") is True
    assert tool_requires_confirmation("delete_operation") is True


@patch("app.modules.assistant.confirmations.dry_run_sql")
def test_get_tool_confirmation_messages(mock_dry_run):
    mock_dry_run.return_value = "Simulation dry-run OK"

    # execute_write_sql
    msg = get_tool_confirmation_message("execute_write_sql", {"query": "UPDATE clients SET name = 'X'"})
    assert "UPDATE clients" in msg
    assert "Simulation dry-run OK" in msg

    # modify_app_file
    msg = get_tool_confirmation_message("modify_app_file", {
        "filepath": "app/main.py", "old_content": "A", "new_content": "B"
    })
    assert "app/main.py" in msg
    assert "Avant :" in msg
    assert "Après :" in msg

    # restore_app_backup
    msg = get_tool_confirmation_message("restore_app_backup", {"backup_name": "backup.sql"})
    assert "backup.sql" in msg

    # create_app_user
    msg = get_tool_confirmation_message("create_app_user", {"username": "jean", "role": "admin"})
    assert "jean" in msg
    assert "admin" in msg

    # change_app_user_password
    msg = get_tool_confirmation_message("change_app_user_password", {"username": "jean"})
    assert "jean" in msg

    # delete_app_user
    msg = get_tool_confirmation_message("delete_app_user", {"username": "jean"})
    assert "jean" in msg

    # update_setting
    msg = get_tool_confirmation_message("update_setting", {"key": "k", "value": "v"})
    assert "k" in msg
    assert "v" in msg

    # add_client
    msg = get_tool_confirmation_message("add_client", {"name": "Lamine", "phone": "0555", "opening_credit": 1500})
    assert "Lamine" in msg
    assert "0555" in msg
    assert "1500" in msg

    # modify_client
    msg = get_tool_confirmation_message("modify_client", {"client_id": 42})
    assert "42" in msg

    # delete_client
    msg = get_tool_confirmation_message("delete_client", {"client_id": 42})
    assert "42" in msg

    # add_supplier
    msg = get_tool_confirmation_message("add_supplier", {"name": "Somacob"})
    assert "Somacob" in msg

    # modify_supplier
    msg = get_tool_confirmation_message("modify_supplier", {"supplier_id": 12})
    assert "12" in msg

    # delete_supplier
    msg = get_tool_confirmation_message("delete_supplier", {"supplier_id": 12})
    assert "12" in msg

    # add_sale
    msg = get_tool_confirmation_message("add_sale", {"quantity": 10, "unit": "sac", "unit_price": 2500, "amount_paid": 5000})
    assert "10" in msg
    assert "sac" in msg
    assert "2500" in msg
    assert "5000" in msg

    # add_purchase
    msg = get_tool_confirmation_message("add_purchase", {"quantity": 5, "unit": "Tonne", "unit_price": 85000})
    assert "5" in msg
    assert "85000" in msg

    # add_payment
    msg = get_tool_confirmation_message("add_payment", {"amount": 35000, "client_id": 19})
    assert "35000" in msg
    assert "19" in msg

    # add_supplier_payment
    msg = get_tool_confirmation_message("add_supplier_payment", {"amount": 12000, "supplier_id": 4, "payment_type": "avance"})
    assert "12000" in msg
    assert "4" in msg
    assert "avance" in msg

    # delete_operation
    msg = get_tool_confirmation_message("delete_operation", {"tx_kind": "vente", "tx_id": 101})
    assert "vente" in msg
    assert "101" in msg

    # add_expense
    msg = get_tool_confirmation_message("add_expense", {"amount": 450, "category": "transport"})
    assert "450" in msg
    assert "transport" in msg

    # modify_expense
    msg = get_tool_confirmation_message("modify_expense", {"expense_id": 3})
    assert "3" in msg

    # delete_expense
    msg = get_tool_confirmation_message("delete_expense", {"expense_id": 3})
    assert "3" in msg

    # add_production_batch
    msg = get_tool_confirmation_message("add_production_batch", {"finished_product_id": 8, "quantity": 120})
    assert "8" in msg
    assert "120" in msg

    # delete_production
    msg = get_tool_confirmation_message("delete_production", {"batch_id": 77})
    assert "77" in msg

    # create_user_note
    msg = get_tool_confirmation_message("create_user_note", {"title": "Note Test"})
    assert "Note Test" in msg

    # save_user_note
    msg = get_tool_confirmation_message("save_user_note", {"title": "Note Modifiée", "note_id": 4})
    assert "Note Modifiée" in msg

    # delete_user_note
    msg = get_tool_confirmation_message("delete_user_note", {"note_id": 4})
    assert "4" in msg

    # add_product
    msg = get_tool_confirmation_message("add_product", {"name": "Produit X", "category": "produit", "price": 1200, "stock_qty": 50})
    assert "Produit X" in msg
    assert "1200" in msg
    assert "50" in msg

    # modify_product
    msg = get_tool_confirmation_message("modify_product", {"product_id": 9, "category": "matiere_premiere"})
    assert "9" in msg

    # delete_product
    msg = get_tool_confirmation_message("delete_product", {"product_id": 9, "category": "matiere_premiere"})
    assert "9" in msg

    # create_recipe
    msg = get_tool_confirmation_message("create_recipe", {"name": "Recette X", "finished_product_id": 1, "items": [{"id": 1}]})
    assert "Recette X" in msg
    assert "1" in msg

    # delete_recipe
    msg = get_tool_confirmation_message("delete_recipe", {"recipe_id": 15})
    assert "15" in msg

    # import_bulk_clients_excel
    msg = get_tool_confirmation_message("import_bulk_clients_excel", {"filepath": "clients.xlsx"})
    assert "clients.xlsx" in msg

    # import_bulk_products_excel
    msg = get_tool_confirmation_message("import_bulk_products_excel", {"filepath": "produits.xlsx", "is_raw_material": True})
    assert "produits.xlsx" in msg
    assert "matières premières" in msg

    # import_client_excel
    msg = get_tool_confirmation_message("import_client_excel", {"filepath": "client_mono.xlsx"})
    assert "client_mono.xlsx" in msg

    # import_client_history_excel
    msg = get_tool_confirmation_message("import_client_history_excel", {"client_id": 10, "filepath": "history.xlsx"})
    assert "10" in msg
    assert "history.xlsx" in msg

    # save_backup_settings
    msg = get_tool_confirmation_message("save_backup_settings", {"gdrive_backup_dir": "c:/backups"})
    assert "c:/backups" in msg

    # update_app_user
    msg = get_tool_confirmation_message("update_app_user", {"user_id": 3, "role": "manager"})
    assert "3" in msg
    assert "manager" in msg

    # forget
    msg = get_tool_confirmation_message("forget", {"memory_id": 204})
    assert "204" in msg

    # Fallback default message
    msg = get_tool_confirmation_message("unknown_action_xyz", {"param": "val"})
    assert "unknown_action_xyz" in msg
    assert "val" in msg


# =============================================================================
# 2. Tests memory.py
# =============================================================================

@pytest_asyncio.fixture
async def notes_db():
    async with get_async_sessionmaker()() as session:
        await session.execute(text("""
            CREATE TEMP TABLE sabrina_memory
            (LIKE public.sabrina_memory INCLUDING DEFAULTS INCLUDING GENERATED) ON COMMIT DROP
        """))
        await session.execute(text("ALTER TABLE pg_temp.sabrina_memory ALTER COLUMN id DROP DEFAULT"))
        await session.execute(text("ALTER TABLE pg_temp.sabrina_memory ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY"))
        yield session


@pytest.mark.integration
@pytest.mark.asyncio
async def test_remember_recall_and_forget_real_rows(notes_db):
    assert "error" in await memory.async_remember("   ", db=notes_db)
    assert await memory.async_get_context_memories(db=notes_db) == ""
    saved = await memory.async_remember("  Farine spéciale  ", category="preference", db=notes_db)
    assert saved["success"]
    duplicate = await memory.async_remember("Farine spéciale", db=notes_db)
    assert duplicate["status"] == "already_known"
    for query in ("", "FARINE", "spéciale"):
        result = await memory.async_recall(query, db=notes_db)
        assert result["count"] == 1
        entry, = result["memories"]
        assert entry["id"] == saved["memory_id"]
        assert entry["category"] == "preference"
        assert entry["source"] == "user_explicit"
        assert entry["content"] == "Farine spéciale"
    assert (await memory.async_forget(saved["memory_id"], db=notes_db))["success"]
    assert "error" in await memory.async_forget(saved["memory_id"], db=notes_db)
    assert (await memory.async_recall("", db=notes_db))["count"] == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_expired_entry_does_not_prevent_explicit_recreation(notes_db):
    await notes_db.execute(text("""
        INSERT INTO sabrina_memory(content, expires_at) VALUES ('Commande farine', now() - interval '1 day')
    """))
    assert (await memory.async_recall("farine", db=notes_db))["count"] == 0
    result = await memory.async_remember("Commande farine", db=notes_db)
    assert result.get("success"), result
    assert (await memory.async_recall("farine", db=notes_db))["count"] == 1


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("category,icon", [
    ("preference", "⭐"), ("rule", "📌"), ("context", "📋"), ("learned", "🧠"), ("correction", "⚠️"), ("general", "💡")
])
async def test_context_prioritizes_relevant_active_entries(notes_db, category, icon):
    await notes_db.execute(text("""
        INSERT INTO sabrina_memory(category,content,relevance_score,expires_at) VALUES
        ('general','Expiré',10,now() - interval '1 day'), (:category,'À retenir',5,NULL), ('general','Second',1,NULL)
    """), {"category": category})
    context = await memory.async_get_context_memories(limit=1, db=notes_db)
    assert f"{icon} [{category}] À retenir" in context
    assert "Expiré" not in context and "Second" not in context
    result = await memory.async_recall("", limit=1, db=notes_db)
    assert [entry["content"] for entry in result["memories"]] == ["À retenir"]


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["remember", "recall", "forget", "context"])
async def test_failed_storage_does_not_claim_success(notes_db, operation):
    await notes_db.execute(text("ALTER TABLE pg_temp.sabrina_memory DROP COLUMN id"))
    await notes_db.execute(text("ALTER TABLE pg_temp.sabrina_memory DROP COLUMN category"))
    if operation == "context":
        assert await memory.async_get_context_memories(db=notes_db) == ""
    elif operation == "remember":
        assert "error" in await memory.async_remember("Facture", db=notes_db)
    elif operation == "recall":
        assert "error" in await memory.async_recall("", db=notes_db)
    else:
        assert "error" in await memory.async_forget(42, db=notes_db)


def test_find_past_tool_execution():
    from app.modules.assistant.service import find_past_tool_execution

    # Test case 1: Gemini format, matching call and response
    messages_gemini = [
        {"role": "user", "parts": [{"text": "ajoute client Jean"}]},
        {
            "role": "model",
            "parts": [
                {"text": "Je vais ajouter le client Jean."},
                {"functionCall": {"name": "add_client", "args": {"name": "Jean", "phone": "0555"}}}
            ]
        },
        {
            "role": "function",
            "parts": [
                {
                    "functionResponse": {
                        "name": "add_client",
                        "response": {"output": {"id": 123, "status": "success"}}
                    }
                }
            ]
        }
    ]

    # Matching call (exact same args)
    res = find_past_tool_execution(messages_gemini, "add_client", {"name": "Jean", "phone": "0555"})
    assert res == {"id": 123, "status": "success"}

    # Matching call (minor arg differences like type or None)
    res = find_past_tool_execution(messages_gemini, "add_client", {"name": "Jean", "phone": "0555", "notes": None})
    assert res == {"id": 123, "status": "success"}

    # Mismatched call (different args)
    res = find_past_tool_execution(messages_gemini, "add_client", {"name": "Jean", "phone": "0666"})
    assert res is None

    # Test case 2: OpenAI / Ollama format
    messages_openai = [
        {"role": "user", "content": "Ajoute un versement"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "add_payment",
                        "arguments": {"amount": 100.0, "client_id": 42}
                    }
                }
            ]
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": '{"output": {"status": "success", "payment_id": 5}}'
        }
    ]

    # Matching call
    res = find_past_tool_execution(messages_openai, "add_payment", {"amount": 100, "client_id": 42})
    assert res == {"status": "success", "payment_id": 5}


def test_clean_unconfirmed_tool_calls():
    from app.modules.assistant.service import clean_unconfirmed_tool_calls

    # 1. Test case where a tool call is followed by user message (unconfirmed)
    messages = [
        {"role": "user", "parts": [{"text": "Ajoute Alice"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "add_client", "args": {"name": "Alice"}}}]},
        {"role": "user", "parts": [{"text": "Non, en fait Bob"}]}
    ]
    cleaned = clean_unconfirmed_tool_calls(messages)
    assert len(cleaned) == 2
    assert cleaned[0]["parts"][0]["text"] == "Ajoute Alice"
    assert cleaned[1]["parts"][0]["text"] == "Non, en fait Bob"

    # 2. Test case where a tool call has a response (confirmed)
    messages_confirmed = [
        {"role": "user", "parts": [{"text": "Ajoute Alice"}]},
        {"role": "model", "parts": [{"functionCall": {"name": "add_client", "args": {"name": "Alice"}}}]},
        {"role": "function", "parts": [{"functionResponse": {"name": "add_client", "response": {"output": "ok"}}}]},
        {"role": "user", "parts": [{"text": "Super merci"}]}
    ]
    cleaned_confirmed = clean_unconfirmed_tool_calls(messages_confirmed)
    assert len(cleaned_confirmed) == 4


def test_normalize_args_dict_improvements():
    from app.modules.assistant.service import normalize_args_dict

    # Empty strings, spaces, and Nones should be ignored/excluded after normalization
    args1 = {"name": "  ", "notes": None, "amount": 100}
    args2 = {"amount": "100.0"}

    assert normalize_args_dict(args1) == {"amount": 100.0}
    assert normalize_args_dict(args2) == {"amount": 100.0}
    assert normalize_args_dict(args1) == normalize_args_dict(args2)


def test_find_past_tool_execution_non_dict_tool_output():
    from app.modules.assistant.service import find_past_tool_execution

    # Ollama format with a plain string output
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "some_action", "arguments": {}}
                }
            ]
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": '"Action completed successfully"'
        }
    ]
    res = find_past_tool_execution(messages, "some_action", {})
    assert res == "Action completed successfully"

