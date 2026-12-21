# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock, AsyncMock
from fastapi import HTTPException

from app.core.jwt_auth import (
    create_refresh_token,
    validate_mobile_refresh_token,
)
from app.api.deps import validate_refresh_token
from app.core.rate_limit_store import _RedisRateLimitStore


@patch("app.core.db_helpers.execute_db")
def test_create_refresh_token_stores_in_db(mock_execute):
    token = create_refresh_token(user_id=123)
    assert isinstance(token, str)
    assert mock_execute.call_count == 1
    args, kwargs = mock_execute.call_args
    assert "INSERT INTO api_refresh_tokens" in args[0]
    assert args[1][0] == 123  # user_id
    assert args[1][2] == token[-8:]  # token_hint


@patch("app.core.db_helpers.execute_db")
@patch("app.core.db_helpers.query_db")
def test_validate_mobile_refresh_token_success(mock_query, mock_execute):
    token = create_refresh_token(user_id=123)
    
    # Mock database responses
    # First query for all_row: unrevoked
    mock_query.return_value = {"id": 1, "user_id": 123, "revoked_at": None}
    
    payload = validate_mobile_refresh_token(token)
    assert payload["sub"] == "123"
    
    # Verify execute_db was called to revoke/mark used the old token
    mock_execute.assert_any_call(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP, last_used_at = CURRENT_TIMESTAMP WHERE id = %s",
        (1,)
    )


@patch("app.core.db_helpers.execute_db")
@patch("app.core.db_helpers.query_db")
def test_validate_mobile_refresh_token_replay_attack(mock_query, mock_execute):
    token = create_refresh_token(user_id=123)
    
    # Mock all_row: already revoked! (replay attack)
    mock_query.return_value = {"id": 1, "user_id": 123, "revoked_at": "2026-07-11 21:00:00"}
    
    with pytest.raises(HTTPException) as exc_info:
        validate_mobile_refresh_token(token)
        
    assert exc_info.value.status_code == 401
    assert "rejeu" in exc_info.value.detail
    
    # Verify it revoked all tokens for user_id 123
    mock_execute.assert_any_call(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL",
        (123,)
    )
    
    # Verify it revoked all tokens for user_id 123
    mock_execute.assert_any_call(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL",
        (123,)
    )


@pytest.mark.asyncio
@patch("app.api.deps.execute_db_async", new_callable=AsyncMock)
@patch("app.api.deps.query_db_async", new_callable=AsyncMock)
@patch("app.api.deps.get_user_by_id")
async def test_validate_refresh_token_web_success(mock_get_user, mock_query, mock_execute):
    mock_get_user.return_value = {"id": 456, "username": "testuser", "role": "admin", "is_active": 1}
    
    # query_db_async mock outputs:
    # 1. Replay check (all_row) -> active (revoked_at is None)
    # 2. Expiry check (row) -> active row details
    mock_query.side_effect = [
        {"id": 2, "user_id": 456, "revoked_at": None},
        {"id": 2, "user_id": 456, "expires_at": "2026-08-11 00:00:00"}
    ]
    
    user = await validate_refresh_token("dummy_token")
    assert user is not None
    assert user["id"] == 456
    
    # Verify execute_db_async was called to revoke old token
    mock_execute.assert_any_call(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP, last_used_at = CURRENT_TIMESTAMP WHERE id = %s",
        (2,)
    )


@pytest.mark.asyncio
@patch("app.api.deps.execute_db_async", new_callable=AsyncMock)
@patch("app.api.deps.query_db_async", new_callable=AsyncMock)
async def test_validate_refresh_token_web_replay(mock_query, mock_execute):
    # query_db_async mock outputs:
    # 1. Replay check (all_row) -> already revoked!
    mock_query.return_value = {"id": 2, "user_id": 456, "revoked_at": "2026-07-11 21:00:00"}
    
    user = await validate_refresh_token("dummy_token")
    assert user is None
    
    # Verify execute_db_async was called to revoke all user tokens
    mock_execute.assert_any_call(
        "UPDATE api_refresh_tokens SET revoked_at = CURRENT_TIMESTAMP WHERE user_id = %s AND revoked_at IS NULL",
        (456,)
    )


def test_redis_rate_limit_store_consume_under_limit():
    mock_redis = MagicMock()
    mock_redis.eval.return_value = 1

    store = _RedisRateLimitStore("redis://localhost:6379")
    store.client = mock_redis

    assert store.consume("test_key", limit=5, window_seconds=60) is True
    mock_redis.eval.assert_called_once()


def test_redis_rate_limit_store_consume_over_limit():
    mock_redis = MagicMock()
    mock_redis.eval.return_value = 0

    store = _RedisRateLimitStore("redis://localhost:6379")
    store.client = mock_redis

    assert store.consume("test_key", limit=5, window_seconds=60) is False


@patch("app.core.rate_limit_store._fallback_in_memory")
def test_redis_rate_limit_store_fallback_on_exception(mock_fallback):
    mock_redis = MagicMock()
    mock_redis.eval.side_effect = Exception("Redis connection lost")
    mock_fallback.consume.return_value = True

    store = _RedisRateLimitStore("redis://localhost:6379")
    store.client = mock_redis

    assert store.consume("test_key", limit=5, window_seconds=60) is True
    mock_fallback.consume.assert_called_once_with("test_key", 5, 60)


def test_in_memory_clear_user_is_exact():
    from app.core.rate_limit_store import _InMemoryRateLimitStore

    store = _InMemoryRateLimitStore()
    store.record_failure("admin")
    store.record_failure("a")
    store.record_failure("192.168.1.10")
    store.record_failure("user:a")

    store.clear_user("a")
    assert len(store._attempts.get("admin", [])) == 1
    assert len(store._attempts.get("192.168.1.10", [])) == 1
    assert "a" not in store._attempts
    assert "user:a" not in store._attempts


def test_rotate_mobile_refresh_token_commits_replay_revocation():
    from contextlib import contextmanager

    from app.core.jwt_auth import rotate_mobile_refresh_token

    events = []

    @contextmanager
    def fake_tx():
        events.append("begin")
        try:
            yield
            events.append("commit")
        except Exception:
            events.append("rollback")
            raise

    with patch("app.core.jwt_auth.execute_db") as mock_exec:
        token = create_refresh_token(user_id=77)
        mock_exec.reset_mock()
        with patch("app.core.jwt_auth.database.db_manager.db_transaction", fake_tx), patch(
            "app.core.jwt_auth.query_db",
            return_value={"id": 9, "user_id": 77, "revoked_at": "2026-07-11 21:00:00"},
        ):
            with pytest.raises(HTTPException) as exc_info:
                rotate_mobile_refresh_token(token)

    assert exc_info.value.status_code == 401
    assert "rejeu" in exc_info.value.detail
    assert events == ["begin", "commit"]
    mock_exec.assert_called_once()


@pytest.mark.asyncio
async def test_idempotency_key_validation_and_scoping():
    from app.core.idempotency import MAX_IDEMPOTENCY_KEY_LENGTH, _normalize_key

    assert _normalize_key("abc-123", user_id=5) == "u5:abc-123"
    assert _normalize_key("  ", user_id=5) is None
    with pytest.raises(ValueError):
        _normalize_key("x" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1))


def test_hkdf_subkeys_are_domain_separated():
    from app.core.security import derive_subkey

    assert derive_subkey("jwt_auth") != derive_subkey("auth_cookie")
    assert derive_subkey("jwt_auth") != derive_subkey("audit_hmac")
    assert derive_subkey("auth_cookie") != derive_subkey("audit_hmac")
    assert len(derive_subkey("jwt_auth")) == 32


def test_aesgcm_encrypt_decrypt_with_aad():
    import os

    from app.core.security import decrypt_val, encrypt_val

    key = os.urandom(32)
    ct = encrypt_val("confidentiel", key, aad=b"clients:phone:1")
    assert ct is not None and ct.startswith("ale:")
    assert decrypt_val(ct, key, aad=b"clients:phone:1") == "confidentiel"
    assert decrypt_val(ct, key, aad=b"clients:phone:2") == "[DONNÉES SUPPRIMÉES]"


def test_client_ip_walks_trusted_proxies_right_to_left():
    from types import SimpleNamespace

    from app.core import security

    req = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.1"),
        headers={"X-Forwarded-For": "spoofed.ip, 203.0.113.5, 10.0.0.2"},
    )
    with patch.object(security, "_TRUSTED_PROXIES", frozenset({"10.0.0.1", "10.0.0.2"})):
        assert security.client_ip(req) == "203.0.113.5"


def test_audit_sanitize_preserves_decimal_as_str_and_redacts_pin():
    from decimal import Decimal

    from app.core.audit import sanitize_payload

    out = sanitize_payload({"amount": Decimal("123.45"), "user_pin": "7508", "api_token": "xyz", "iban": "DZ12"})
    assert out["amount"] == "123.45"
    assert out["user_pin"] == "[redacted]"
    assert out["api_token"] == "[redacted]"
    assert out["iban"] == "[redacted]"
