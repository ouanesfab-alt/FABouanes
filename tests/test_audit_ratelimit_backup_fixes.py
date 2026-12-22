"""Regression tests for core/audit.py, core/rate_limit_store.py, and admin/backup_service.py fixes."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch


def test_audit_row_to_dict_and_sanitize_payload_handle_date_and_secrets():
    from app.core.audit import _json_dump, row_to_dict, sanitize_payload

    payload = {
        "sale_date": date(2026, 12, 22),
        "created_at": datetime(2026, 12, 22, 10, 30, tzinfo=timezone.utc),
        "amount": Decimal("1234.50"),
        "password_hash": "super-secret",
        "nested": [{"api_key": "xyz", "day": date(2026, 1, 5)}],
    }

    r = row_to_dict(payload)
    assert r["sale_date"] == "2026-12-22"
    assert r["amount"] == "1234.50"

    s = sanitize_payload(payload)
    assert s["sale_date"] == "2026-12-22"
    assert s["password_hash"] == "[redacted]"
    assert s["nested"][0]["api_key"] == "[redacted]"
    assert s["nested"][0]["day"] == "2026-01-05"

    dumped = json.loads(_json_dump(payload))
    assert dumped["sale_date"] == "2026-12-22"
    assert dumped["password_hash"] == "[redacted]"


def test_backup_retention_never_deletes_all_and_handles_missing_dir(tmp_path: Path):
    from app.modules.admin import backup_service as bs

    async def _run():
        # Missing directory must be a safe no-op
        missing = tmp_path / "does_not_exist"
        await bs._apply_retention_to_directory(missing, "nightly", db=None)

        # Limit <= 0 must still keep at least 1 newest backup (no total wipe!)
        bdir = tmp_path / "backups"
        bdir.mkdir()
        f1 = bdir / "backup_1.sql.gz"
        f2 = bdir / "backup_2.sql.gz"
        f1.write_bytes(b"old")
        f2.write_bytes(b"new")
        import os

        os.utime(f1, (1000, 1000))
        os.utime(f2, (2000, 2000))

        with patch.object(bs, "_retention_limit_for_type", new_callable=AsyncMock, return_value=0):
            await bs._apply_retention_to_directory(bdir, "nightly", db=None)

        remaining = list(bdir.glob("*.sql.gz"))
        assert len(remaining) == 1
        assert remaining[0].name == "backup_2.sql.gz"

        # _enqueue_backup_upload_impl must serialize Decimal/date meta cleanly
        fake_res = MagicMock()
        fake_res.first.return_value = MagicMock(id=77)
        fake_db = MagicMock()
        fake_db.execute = AsyncMock(return_value=fake_res)
        job_id = await bs._enqueue_backup_upload_impl(
            "manual", "nightly", tmp_path / "a.sql", 1, {"day": date(2026, 12, 22), "amt": Decimal("10.5")}, fake_db
        )
        assert job_id == 77
        params = fake_db.execute.call_args[0][1]
        assert '"2026-12-22"' in params["context_json"]

    asyncio.run(_run())


def test_db_rate_limit_clear_user_escapes_like_wildcards():
    from app.core.rate_limit_store import _DbRateLimitStore

    executed = []

    def _fake_exec(sql, params=()):
        executed.append((sql, params))

    with patch("app.core.database.execute_db", side_effect=_fake_exec):
        _DbRateLimitStore.clear_user("ali%_admin")

    like_calls = [call for call in executed if "LIKE" in call[0]]
    assert len(like_calls) == 1
    sql, params = like_calls[0]
    assert "ESCAPE '\\'" in sql
    assert r"ali\%\_admin" in params[0]
    assert r"ali\%\_admin" in params[1]
