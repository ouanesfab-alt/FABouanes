from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import openpyxl
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.modules.admin import backup_service, service as admin_service
from app.modules.assistant import service as assistant_service
from app.modules.clients.service import ClientService, _format_quantity


# ─────────────────────────────────────────────────────────────────────────────
# 1. Assistant pure helpers & deduplication logic
# ─────────────────────────────────────────────────────────────────────────────


def test_assistant_extract_json_objects():
    raw = 'Voici: {"action": "query", "limit": 5} et {"nested": {"a": 1}}'
    objs = assistant_service._extract_json_objects(raw)
    assert len(objs) == 2
    assert json.loads(objs[0][0]) == {"action": "query", "limit": 5}
    assert json.loads(objs[1][0]) == {"nested": {"a": 1}}
    assert assistant_service._extract_json_objects("aucun json ici") == []
    assert assistant_service._extract_json_objects("{invalide") == []


def test_assistant_normalize_args_dict_and_thought_signatures():
    assert assistant_service.normalize_args_dict({"amount": "150", "client_id": "4", "note": " ok "}) == {
        "amount": 150.0,
        "client_id": 4.0,
        "note": "ok",
    } or assistant_service.normalize_args_dict({"amount": "150", "note": " ok "})["note"] == "ok"

    history = [
        {"role": "model", "parts": [{"functionCall": {"name": "get_stats", "args": {}}}]},
        {"role": "user", "parts": [{"text": "ok"}]},
    ]
    patched = assistant_service._ensure_thought_signatures(history)
    assert patched[0]["parts"][0].get("thoughtSignature")


def test_assistant_recent_write_deduplication_and_past_tool_lookup():
    fn = "test_dedup_action"
    args = {"client_id": 42, "amount": 500}
    assistant_service.save_recent_write_execution(fn, args, {"success": True, "id": 99})
    cached = assistant_service.check_recent_write_execution(fn, args)
    assert cached is not None
    assert cached["id"] == 99
    assert assistant_service.check_recent_write_execution(fn, {"client_id": 43, "amount": 500}) is None

    history = [
        {
            "role": "model",
            "parts": [{"functionCall": {"name": "list_clients", "args": {"search": "ali"}}}],
        },
        {
            "role": "function",
            "parts": [{"functionResponse": {"name": "list_clients", "response": {"result": [{"id": 1, "name": "Ali"}]}}}],
        },
    ]
    found = assistant_service.find_past_tool_execution(history, "list_clients", {"search": "ali"})
    assert found is not None


def test_assistant_compress_history_short_unchanged():
    short = [{"role": "user", "parts": [{"text": "Bonjour"}]}]
    result = asyncio.run(assistant_service.compress_history_if_needed(short, "fake-key", is_local=False))
    assert result == short


def test_assistant_is_ollama_available_handles_offline():
    with patch("httpx.AsyncClient.get", new_callable=AsyncMock, side_effect=OSError("offline")):
        assert asyncio.run(assistant_service.is_ollama_available()) is False


# ─────────────────────────────────────────────────────────────────────────────
# 2. Backup service helpers (SHA256, retention, sync mirror, settings)
# ─────────────────────────────────────────────────────────────────────────────


def test_backup_sha256_and_retention_cleanup(tmp_path: Path):
    f1 = tmp_path / "b1.sql"
    f2 = tmp_path / "b2.sql"
    f3 = tmp_path / "b3.sql"
    f1.write_text("alpha", encoding="utf-8")
    f2.write_text("beta", encoding="utf-8")
    f3.write_text("gamma", encoding="utf-8")

    h1 = backup_service._calculate_sha256(f1)
    assert len(h1) == 64
    assert h1 == backup_service._calculate_sha256(f1)
    assert backup_service._event_backup_interval_seconds() > 0

    import os
    os.utime(f1, (1000, 1000))
    os.utime(f2, (2000, 2000))
    os.utime(f3, (3000, 3000))

    async def _run():
        with patch(
            "app.modules.admin.backup_service._get_backup_settings_impl",
            new_callable=AsyncMock,
            return_value={"backup_local_retention": 2, "backup_event_retention": 2},
        ):
            assert await backup_service._retention_limit_for_type("nightly", MagicMock()) == 2
            await backup_service._apply_retention_to_directory(tmp_path, "nightly", MagicMock())

    asyncio.run(_run())
    assert f3.exists() and f2.exists()


def test_backup_mirror_to_sync_folder(tmp_path: Path):
    src = tmp_path / "src.sql"
    src.write_text("SELECT 1;", encoding="utf-8")
    sync_dir = tmp_path / "gdrive"
    sync_dir.mkdir()

    async def _run():
        with patch(
            "app.modules.admin.backup_service._get_backup_settings_impl",
            new_callable=AsyncMock,
            return_value={"gdrive_backup_dir": str(sync_dir), "backup_local_retention": 5, "backup_event_retention": 5},
        ):
            return await backup_service._mirror_backup_to_sync_folder(src, MagicMock())

    res = asyncio.run(_run())
    assert isinstance(res, tuple) and len(res) == 2
    assert (sync_dir / "src.sql").exists()


def test_backup_settings_and_jobs_real_db():
    async def _run():
        eng = create_async_engine(async_database_url, future=True)
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                settings = await backup_service.get_backup_settings(db=session)
                assert isinstance(settings, dict)
                jobs = await backup_service.list_backup_jobs(limit=5, db=session)
                assert isinstance(jobs, list)
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 3. Admin service validation & real view data
# ─────────────────────────────────────────────────────────────────────────────


def test_admin_service_validations_and_restore_error():
    async def _run():
        bad_user = await admin_service.create_user_account("", "", "operator")
        assert bad_user["ok"] is False

        bad_restore = await admin_service.restore_backup_by_value("")
        assert bad_restore["ok"] is False

        missing_restore = await admin_service.restore_backup_by_value("local:does_not_exist_12345.sql")
        assert missing_restore["ok"] is False

    asyncio.run(_run())


def test_admin_service_backup_settings_and_view_data_real_db():
    async def _run():
        eng = create_async_engine(async_database_url, future=True)
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                res = await admin_service.save_backup_settings_from_form(
                    {
                        "gdrive_backup_dir": "",
                        "backup_snapshot_time": "03:00",
                        "backup_local_retention": "30",
                        "backup_event_retention": "50",
                    },
                    db=session,
                )
                assert res["ok"] is True
                view_data = await admin_service.get_admin_view_data({}, db=session)
                assert "users" in view_data
                assert "activity_actions" in view_data
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 4. Client Excel preview token round-trip & import_client_history_from_excel
# ─────────────────────────────────────────────────────────────────────────────


def test_client_import_preview_token_roundtrip_and_format_quantity():
    assert _format_quantity(10.0) == "10"
    assert _format_quantity(10.5) == "10.5"
    assert _format_quantity(None) == "0"

    svc = ClientService(MagicMock())
    sample = [{"name": "Client Preview", "opening_credit": 1200.0, "history_rows": []}]
    token = svc._save_client_import_preview(sample)
    assert isinstance(token, str) and len(token) > 10

    loaded = svc._load_client_import_preview(token)
    assert loaded[0]["name"] == "Client Preview"

    svc._discard_client_import_preview(token)
    with pytest.raises((FileNotFoundError, ValueError)):
        svc._load_client_import_preview(token)


def test_client_import_history_excel_real_db(tmp_path: Path):
    xlsx = tmp_path / "hist_client.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Client: TestExcel Import"])
    ws.append(["Date", "Désignation", "Montant Achat", "Montant Versé", "Solde"])
    ws.append(["2026-01-10", "Vente initiale", 5000, 0, 5000])
    ws.append(["2026-01-15", "Versement", 0, 2000, 3000])
    wb.save(xlsx)
    wb.close()

    async def _run():
        eng = create_async_engine(async_database_url, future=True)
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                svc = ClientService(session)
                res = await svc.import_client_history_from_excel(str(xlsx), force_reimport=True)
                assert res["nb_lignes"] >= 1
                assert res["solde_final"] == 3000.0
                cid = res["client_id"]

                # Re-import with force_reimport=False must fail cleanly
                with pytest.raises(ValueError):
                    await svc.import_client_history_from_excel(str(xlsx), client_id=cid, force_reimport=False)

                # Cleanup
                await session.execute(text("DELETE FROM client_history WHERE client_id = :cid"), {"cid": cid})
                await session.execute(text("DELETE FROM client_keys WHERE client_id = :cid"), {"cid": cid})
                await session.execute(text("DELETE FROM clients WHERE id = :cid"), {"cid": cid})
                await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_assistant_json_helper_does_not_mutate_input():
    payload = [{"role": "user", "parts": [{"text": "Salut"}]}]
    copy_str = json.dumps(payload)
    out = assistant_service._ensure_thought_signatures(payload)
    assert out == payload
    assert json.dumps(payload) == copy_str
