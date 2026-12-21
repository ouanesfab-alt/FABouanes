from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
from typing import Any

from app.core.rate_limit_store import RateLimitStore
from app.core.request_state import get_state_value

_sec_logger = logging.getLogger("fabouanes.security")


def derive_subkey(purpose: str, length: int = 32) -> bytes:
    """Derive a domain-separated key from settings.secret_key using HKDF-SHA256."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    from app.core.config import settings

    master = (settings.secret_key or "").encode("utf-8")
    if not master:
        raise RuntimeError("SECRET_KEY est requise pour dériver les clés cryptographiques.")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=b"fabouanes-kdf-v1",
        info=f"fabouanes:{purpose}".encode("utf-8"),
    )
    return hkdf.derive(master)


def consume_rate_limit(key: str, limit: int, window: float) -> bool:
    return RateLimitStore.consume(key, limit, window)


# Trusted proxy IPs: only trust X-Forwarded-For when the direct client is a known proxy.
# Set FAB_TRUSTED_PROXIES=127.0.0.1,10.0.0.1 to enable proxy trust.
_TRUSTED_PROXIES: frozenset[str] = frozenset(
    p.strip() for p in os.environ.get("FAB_TRUSTED_PROXIES", "").split(",") if p.strip()
)


def client_ip(request: Any = None) -> str:
    if request is None:
        request = get_state_value("request")
    if request is None:
        return "unknown"
    direct_ip = getattr(getattr(request, "client", None), "host", None) or "unknown"
    # Only trust X-Forwarded-For if the direct connection comes from a known proxy.
    # Walk from right to left so client-spoofed left-most values cannot bypass checks.
    if _TRUSTED_PROXIES and direct_ip in _TRUSTED_PROXIES:
        forwarded = getattr(request, "headers", {}).get("X-Forwarded-For", "")
        if forwarded:
            hops = [h.strip() for h in forwarded.split(",") if h.strip()]
            for hop in reversed(hops):
                if hop not in _TRUSTED_PROXIES:
                    return hop
            if hops:
                return hops[0]
    return direct_ip


# Password strength mode: 'pin' (4 digits) or 'password' (8+ chars with complexity)
_PASSWORD_MODE = os.environ.get("FAB_PASSWORD_MODE", "pin").strip().lower()


def validate_password_strength(password: str, mode: str | None = None) -> tuple[bool, str]:
    """Validate password strength.

    Modes:
        'pin'      -- Exactly 4 digits (default, backward-compatible)
        'password' -- Minimum 8 characters with at least one letter and one digit
    """
    effective_mode = mode or _PASSWORD_MODE
    p = str(password or "").strip()

    if effective_mode == "password":
        if len(p) < 8:
            return False, "Le mot de passe doit contenir au moins 8 caractères."
        if not re.search(r"[a-zA-Z]", p):
            return False, "Le mot de passe doit contenir au moins une lettre."
        if not re.search(r"\d", p):
            return False, "Le mot de passe doit contenir au moins un chiffre."
        return True, ""

    # Default: PIN mode
    _TRIVIAL_PINS = {
        "0000",
        "1111",
        "2222",
        "3333",
        "4444",
        "5555",
        "6666",
        "7777",
        "8888",
        "9999",
        "1234",
        "4321",
        "1230",
        "0123",
        "9876",
    }
    if not p.isdigit() or len(p) != 4:
        return False, "Le code PIN doit être composé d'exactement 4 chiffres."
    if p in _TRIVIAL_PINS:
        return False, "Ce PIN est trop simple. Choisissez un PIN moins prévisible."
    return True, ""


def security_headers(response):
    from app.core.config import settings

    # Only expose version in desktop/dev mode to prevent fingerprinting in production
    if settings.desktop_mode or settings.env == "development":
        from app.version import APP_VERSION

        response.headers.setdefault("X-App-Version", APP_VERSION)
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(self), camera=(), payment=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")

    # En mode desktop (WebView2), désactiver tout cache disque pour éviter
    # que WebView2 serve d'anciennes versions des pages et CSS entre navigations.
    if settings.desktop_mode:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"

    # Enable HSTS only in non-desktop production environments
    if settings.env == "production" and not settings.desktop_mode:
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains; preload")

    nonce = get_state_value("csp_nonce")
    if settings.strict_csp and not settings.desktop_mode and nonce:
        csp = (
            f"default-src 'self'; "
            f"script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'self' 'nonce-{nonce}'; "
            f"font-src 'self'; "
            f"img-src 'self' data: blob:; "
            f"media-src 'self' blob: data:; "
            f"connect-src 'self';"
        )
    else:
        # Never combine 'nonce-...' with 'unsafe-inline' (in CSP2/3 the nonce disables unsafe-inline).
        script_src = f"'nonce-{nonce}'" if nonce else "'unsafe-inline'"
        style_src = f"'nonce-{nonce}'" if nonce else "'unsafe-inline'"
        csp = (
            f"default-src 'self'; "
            f"script-src 'self' {script_src}; "
            f"style-src 'self' {style_src}; "
            f"font-src 'self'; "
            f"img-src 'self' data: blob:; "
            f"media-src 'self' blob: data:; "
            f"connect-src 'self';"
        )
    response.headers["Content-Security-Policy"] = csp
    return response


# Lockout brute-force mechanism with exponential backoff — delegates to RateLimitStore
LOCKOUT_MAX_ATTEMPTS = 5
LOCKOUT_WINDOW_SECONDS = 600
LOCKOUT_DURATION_SECONDS = 900


def is_locked_out(ip: str) -> bool:
    return RateLimitStore.is_locked_out(ip, LOCKOUT_MAX_ATTEMPTS, LOCKOUT_WINDOW_SECONDS, LOCKOUT_DURATION_SECONDS)


def record_login_failure(ip: str) -> None:
    RateLimitStore.record_failure(ip)


def clear_login_failures(ip: str) -> None:
    RateLimitStore.clear(ip)


def get_client_fingerprint(request) -> str:
    ip = client_ip(request)
    user_agent = request.headers.get("User-Agent", "unknown")
    fingerprint_input = f"{ip}|{user_agent}"
    return hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest()


def encrypt_val(val: str | None, key: bytes, *, aad: bytes | None = None) -> str | None:
    if val is None:
        return None

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    val_bytes = val.encode("utf-8")
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)
    ct = aesgcm.encrypt(nonce, val_bytes, aad)
    combined = nonce + ct
    return "ale:" + base64.b64encode(combined).decode("utf-8")


def decrypt_val(enc_val: str | None, key: bytes | None, *, aad: bytes | None = None) -> str | None:
    if enc_val is None:
        return None
    if not enc_val:
        return enc_val
    if enc_val.startswith("ale:"):
        if key is None:
            _sec_logger.warning("decrypt_val called with missing key for encrypted value")
            return "[DONNÉES SUPPRIMÉES]"
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            combined = base64.b64decode(enc_val[4:])
            if len(combined) < 12:
                _sec_logger.warning("decrypt_val encountered truncated ciphertext")
                return "[DONNÉES SUPPRIMÉES]"
            nonce = combined[:12]
            ct = combined[12:]
            aesgcm = AESGCM(key)
            decrypted_bytes = aesgcm.decrypt(nonce, ct, aad)
            return decrypted_bytes.decode("utf-8")
        except Exception as exc:
            _sec_logger.warning("decrypt_val failed: %s", type(exc).__name__)
            return "[DONNÉES SUPPRIMÉES]"
    return enc_val


def get_client_key_sync(client_id: int) -> bytes | None:
    from app.core.database import query_db

    res = query_db("SELECT encryption_key FROM client_keys WHERE client_id = %s", (client_id,), one=True)
    if res and res["encryption_key"]:
        return base64.b64decode(res["encryption_key"])
    return None


def create_client_key_sync(client_id: int) -> bytes:
    from app.core.database import execute_db

    key = os.urandom(32)
    b64_key = base64.b64encode(key).decode("utf-8")
    execute_db(
        "INSERT INTO client_keys (client_id, encryption_key) VALUES (%s, %s) ON CONFLICT (client_id) DO UPDATE SET encryption_key = EXCLUDED.encryption_key",
        (client_id, b64_key),
    )
    return key


def delete_client_key_sync(client_id: int) -> None:
    from app.core.database import execute_db

    execute_db("DELETE FROM client_keys WHERE client_id = %s", (client_id,))


async def get_client_key_async(client_id: int) -> bytes | None:
    from app.core.async_db import query_sql_async

    rows = await query_sql_async("SELECT encryption_key FROM client_keys WHERE client_id = :client_id", {"client_id": client_id})
    if rows and rows[0].get("encryption_key"):
        return base64.b64decode(rows[0]["encryption_key"])
    return None


async def create_client_key_async(client_id: int) -> bytes:
    from app.core.async_db import execute_sql_async

    key = os.urandom(32)
    b64_key = base64.b64encode(key).decode("utf-8")
    await execute_sql_async(
        "INSERT INTO client_keys (client_id, encryption_key) VALUES (:client_id, :key) ON CONFLICT (client_id) DO UPDATE SET encryption_key = EXCLUDED.encryption_key",
        {"client_id": client_id, "key": b64_key},
    )
    return key


async def delete_client_key_async(client_id: int) -> None:
    from app.core.async_db import execute_sql_async

    await execute_sql_async("DELETE FROM client_keys WHERE client_id = :client_id", {"client_id": client_id})
