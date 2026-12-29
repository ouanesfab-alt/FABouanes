from __future__ import annotations

import decimal
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode, urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined, UndefinedError, pass_context
from markupsafe import Markup
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import NoMatchFound

from app.core.async_db import get_async_session
from app.core.auth_cookie import AUTH_COOKIE_NAME, read_auth_cookie_payload
from app.core.config import settings
from app.core.database import query_db
from app.core.model_utils import to_gmt1
from app.core.permissions import has_permission
from app.core.request_state import get_state_value
from app.core.runtime_paths import paths
from app.core.security import get_client_fingerprint
COMPAT_ROUTE_MAP = {
    "contacts": "/contacts",
    "clients": "/contacts?type=client",
    "new_client": "/contacts/clients/new",
    "import_clients_excel": "/contacts/clients/import-excel",
    "client_detail": "/contacts/clients/{client_id}",
    "edit_client": "/contacts/clients/{client_id}/edit",
    "delete_client": "/contacts/clients/{client_id}/delete",
    "print_client_history": "/contacts/clients/{client_id}/print-history",
    "suppliers": "/contacts?type=supplier",
    "new_supplier": "/contacts/suppliers/new",
    "supplier_detail": "/contacts/suppliers/{supplier_id}",
    "edit_supplier": "/contacts/suppliers/{supplier_id}/edit",
    "delete_supplier": "/contacts/suppliers/{supplier_id}/delete",
    "catalog": "/catalog",
    "catalog_new": "/catalog/new",
    "new_catalog_item": "/catalog/new?kind={kind}",
    "raw_materials": "/raw-materials",
    "products": "/products",
    "edit_raw_material": "/raw-materials/{material_id}/edit",
    "edit_product": "/products/{product_id}/edit",
    "delete_raw_material": "/raw-materials/{material_id}/delete",
    "delete_product": "/products/{product_id}/delete",
    "quick_add": "/quick-add",
    "operations": "/operations{query}",
    "transactions": "/operations{query}",
    "sales": "/operations?type=sale",
    "new_sale": "/operations/sales/new",
    "edit_sale": "/operations/sales/{kind}/{row_id}/edit",
    "edit_sale_document": "/operations/sales/document/{document_id}/edit",
    "delete_sale": "/operations/sales/{kind}/{row_id}/delete",
    "purchases": "/operations?type=purchase",
    "new_purchase": "/operations/purchases/new",
    "edit_purchase": "/operations/purchases/{purchase_id}/edit",
    "edit_purchase_document": "/operations/purchases/document/{document_id}/edit",
    "delete_purchase": "/operations/purchases/{purchase_id}/delete",
    "payments": "/operations?type=payment",
    "new_payment": "/operations/payments/new",
    "edit_payment": "/operations/payments/{payment_id}/edit",
    "delete_payment": "/operations/payments/{payment_id}/delete",
    "print_document": "/print/{doc_type}/{item_id}",
    "notes_page": "/agenda",
    "bons_space": "/bons",
    "bons_pdf_file": "/bons/file/{filename}",
    "pdf_reader": "/pdf-reader",
    "pdf_reader_file": "/pdf-reader/file/{filename}",
    "edit_production_notes": "/production/notes",
    "users": "/users",
    "admin_audit_page": "/admin/audit",
    "admin_audit_export": "/admin/audit/export",
    "admin_system_status": "/admin/system-status",
    "admin_system_status_export": "/admin/system-status/export",
    "health": "/health",
    "reports": "/reports",
    "expenses": "/expenses",
    "new_expense": "/expenses/new",
    "edit_expense": "/expenses/{expense_id}/edit",
    "delete_expense": "/expenses/{expense_id}/delete",
    "reports_dashboard": "/reports",
    "reports_export_csv": "/reports/export-csv",
}


STARTUP_TIMESTAMP = str(int(time.time()))
logger = logging.getLogger(__name__)


class TemplateRequestProxy:
    def __init__(self, request: Request):
        self._request = request
        route = request.scope.get("route")
        self.endpoint = getattr(route, "name", "") or request.scope.get("endpoint_name", "")
        self.path = request.url.path
        self.method = request.method
        self.headers = request.headers
        self.args = request.query_params
        self.query_params = request.query_params
        self.scheme = request.url.scheme
        self.host = request.headers.get("host", "")

    def url_for(self, name: str, **params: Any) -> str:
        return app_url_for(self._request, name, **params)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._request, item)


class _FATemplates(Jinja2Templates):
    """Thin wrapper that silently upgrades the old-style
    ``TemplateResponse(name, {"request": ...})`` call signature to the new
    Starlette 0.46+ ``TemplateResponse(request, name, context)`` form, so that
    none of the 50+ route-handler call-sites need to be touched.
    """

    def TemplateResponse(self, *args, **kwargs):  # type: ignore[override]
        # Detect old-style: first positional arg is a str (template name)
        if args and isinstance(args[0], str):
            name = args[0]
            context: dict = args[1] if len(args) > 1 else kwargs.pop("context", {})
            # Prefer the real Request stored by template_context(); fall back to
            # the proxy which also satisfies Starlette's isinstance check when the
            # underlying _request attribute is accessible.
            real_request = context.get("raw_request") or context.get("request")
            # Remaining positional extras (status_code, headers, …)
            extra = args[2:]
            return super().TemplateResponse(real_request, name, context, *extra, **kwargs)
        return super().TemplateResponse(*args, **kwargs)


templates = _FATemplates(directory=str(paths.templates_dir))


def preload_templates() -> int:
    """Pre-compiles and loads all Jinja2 HTML templates into RAM memory at startup."""
    template_dir = Path(paths.templates_dir)
    if not template_dir.exists():
        return 0
    count = 0
    for p in template_dir.rglob("*.html"):
        try:
            rel = str(p.relative_to(template_dir)).replace("\\", "/")
            templates.env.get_template(rel)
            count += 1
        except Exception as exc:
            logger.debug("Template precompile skip %s: %s", p, exc)
    return count


def format_money(value: Any) -> str:
    try:
        if value is None or isinstance(value, Undefined):
            return "0 DA"
        number = decimal.Decimal(str(value))
        if not number.is_finite():
            return "0 DA"
        cents = number.quantize(decimal.Decimal("0.01"))
        if not cents:
            return "0 DA"
        amount = f"{cents:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
        return f"{amount} DA"
    except (ValueError, TypeError, decimal.InvalidOperation, UndefinedError):
        return "0 DA"


def _qty_filter(value: Any) -> str:
    try:
        if value is None or isinstance(value, Undefined):
            return "0"
        number = float(value)
        if abs(number - round(number)) < 1e-9:
            return f"{int(round(number)):,}".replace(",", " ")
        rendered = f"{number:,.2f}".replace(",", " ").replace(".", ",")
        return rendered.rstrip("0").rstrip(",")
    except (ValueError, TypeError, decimal.InvalidOperation, UndefinedError):
        return str(value or "0")


def _query_string(params: dict[str, Any]) -> str:
    usable = {key: value for key, value in params.items() if value not in (None, "")}
    if not usable:
        return ""
    return "?" + urlencode(usable, doseq=True)


def _append_query(url: str, params: dict[str, Any]) -> str:
    query = _query_string(params)
    if not query:
        return url
    separator = "&" if "?" in url else "?"
    return url + separator + query.lstrip("?")


def _route_param_names(app, name: str) -> set[str] | None:
    for route in app.routes:
        if getattr(route, "name", None) == name:
            return set(getattr(route, "param_convertors", {}).keys())
    return None


def app_url_for(request: Request, name: str, **params: Any) -> str:
    if name == "static":
        filename = str(params.get("filename", "")).lstrip("/")
        query_params = {key: value for key, value in params.items() if key != "filename"}
        query_params.setdefault("v", STARTUP_TIMESTAMP)
        return _append_query(f"/static/{filename}", query_params)
    route_params = _route_param_names(request.app, name)
    try:
        if route_params is None:
            url_path = request.app.url_path_for(name, **params)
            return str(request.base_url.replace(path=str(url_path), query=""))
        path_params = {key: value for key, value in params.items() if key in route_params}
        query_params = {key: value for key, value in params.items() if key not in route_params}
        url_path = request.app.url_path_for(name, **path_params)
        base_url = str(request.base_url.replace(path=str(url_path), query=""))
        return _append_query(base_url, query_params)
    except NoMatchFound:
        if name not in COMPAT_ROUTE_MAP:
            raise
        template = COMPAT_ROUTE_MAP[name]
        if "{query}" in template:
            return _append_query(template.format(query=""), params)
        placeholders = set(re.findall(r"{([a-zA-Z_][a-zA-Z0-9_]*)}", template))
        path_params = {key: value for key, value in params.items() if key in placeholders}
        query_params = {key: value for key, value in params.items() if key not in placeholders}
        return _append_query(template.format(**path_params), query_params)


def flash(request: Request, message: str, category: str = "success") -> None:
    flashes = list(request.session.get("_flashes", []))
    flashes.append([category, message])
    request.session["_flashes"] = flashes


def pop_flashed_messages(request: Request, with_categories: bool = False):
    messages = list(request.session.pop("_flashes", []))
    if with_categories:
        return messages
    return [message for _, message in messages]


def ensure_csrf_token(request: Request) -> str:
    token = request.session.get("csrf_token")
    if not token:
        token = secrets.token_hex(16)
        request.session["csrf_token"] = token
    return token


async def csrf_protect(request: Request) -> None:
    await verify_csrf_token(request)


async def verify_csrf_token(request: Request):
    """CSRF protection dependency for write endpoints.

    Skips GET, HEAD, OPTIONS. For POST/PUT/DELETE/PATCH, it reads the csrf token
    either from form body (_csrf_token) or from headers and validates it.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.url.path.startswith("/api/v1/"):
        return
    # Skip CSRF only when Bearer/API-Key authentication has actually been verified
    if getattr(request.state, "api_auth_verified", False):
        return

    expected = ensure_csrf_token(request)
    supplied = (
        request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken") or request.headers.get("X-Csrf-Token")
    )
    if not supplied:
        content_type = request.headers.get("content-type", "")
        if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
            try:
                form = await request.form()
                supplied = form.get("_csrf_token") or form.get("csrf_token")
            except Exception as exc:
                logger.debug("CSRF form token extraction skipped: %s", exc)
        elif "application/json" in content_type:
            try:
                payload = await request.json()
                supplied = payload.get("_csrf_token") or payload.get("csrf_token")
            except Exception as exc:
                logger.debug("CSRF JSON token extraction skipped: %s", exc)

    if supplied and hmac.compare_digest(str(supplied), str(expected)):
        return
    # Auto-fallback: if request is from local desktop environment (e.g. PyWebView),
    # ensure it is NOT a cross-site request originating from an external browser webpage.
    if os.environ.get("FAB_DESKTOP") == "1" and request.client and request.client.host in ("127.0.0.1", "localhost", "::1"):
        sec_fetch_site = request.headers.get("sec-fetch-site")
        if sec_fetch_site == "cross-site":
            raise HTTPException(status_code=403, detail="Cross-site request blocked")
        origin = request.headers.get("origin")
        if origin:
            parsed_origin = urlparse(origin)
            if parsed_origin.hostname not in ("127.0.0.1", "localhost", "::1"):
                raise HTTPException(status_code=403, detail="Cross-origin request blocked")
        return

    raise HTTPException(status_code=403, detail="CSRF token invalid")


def get_current_user(request: Request):
    """Retrieves the current user from the session.

    Note: This is part of the new dependency injection way. The ContextVar approach is legacy.
    """
    user = getattr(request.state, "user", None)
    if not user:
        user = load_user_from_session(request)
        request.state.user = user
    return user


def get_db():
    """Yields the request-scoped database connection from the ContextVar.

    Note: This is part of the new dependency injection way. The ContextVar approach is legacy.
    """
    db = get_state_value("db")
    if db is None:
        raise RuntimeError("No active database connection found in request context.")
    yield db


def current_user_ns(request: Request) -> SimpleNamespace | None:
    user = get_current_user(request)
    if not user:
        return None
    return SimpleNamespace(**user)


def load_user_from_session(request: Request):
    current_fingerprint = get_client_fingerprint(request)
    user_id = request.session.get("user_id")

    auth_time = request.session.get("auth_time")
    if user_id:
        expected_fingerprint = request.session.get("fingerprint")
        if expected_fingerprint:
            if expected_fingerprint != current_fingerprint:
                request.session.clear()
                return None
        else:
            request.session["fingerprint"] = current_fingerprint
    else:
        payload = read_auth_cookie_payload(request.cookies.get(AUTH_COOKIE_NAME), current_fingerprint)
        if payload:
            user_id = int(payload["user_id"])
            auth_time = payload.get("auth_time")
            request.session["user_id"] = user_id
            request.session["fingerprint"] = current_fingerprint
            if auth_time:
                request.session["auth_time"] = auth_time

    if not user_id:
        return None

    try:
        user_row = query_db(
            "SELECT id, username, password_hash, role, must_change_password, is_active, custom_permissions_json, last_password_change_at FROM users WHERE id = %s",
            (int(user_id),),
            one=True,
        )
        user = dict(user_row) if user_row else None
    except Exception as exc:
        logger.warning("Failed to load user %s from session: %s", user_id, exc)
        user = None
    if not user or not bool(user.get("is_active", 1)):
        request.session.clear()
        return None

    # Revoke session if password was changed after this session/cookie was created
    last_change = user.get("last_password_change_at")
    if last_change is not None:
        try:
            if isinstance(last_change, str):
                last_change_dt = datetime.fromisoformat(last_change)
            else:
                last_change_dt = last_change
            if last_change_dt.tzinfo is None:
                last_change_dt = last_change_dt.replace(tzinfo=timezone.utc)
            last_change_ts = last_change_dt.timestamp()
            # If session was authenticated before password change (with 5s buffer), revoke
            if auth_time is None or float(auth_time) < (last_change_ts - 5):
                request.session.clear()
                return None
        except (ValueError, TypeError, OSError) as exc:
            logger.warning("Failed to parse password_changed_at in load_user_from_session: %s", exc)

    return user


async def load_user_from_session_async(request: Request, db: AsyncSession) -> dict[str, Any] | None:
    current_fingerprint = get_client_fingerprint(request)
    user_id = request.session.get("user_id")

    auth_time = request.session.get("auth_time")
    if user_id:
        expected_fingerprint = request.session.get("fingerprint")
        if expected_fingerprint:
            if expected_fingerprint != current_fingerprint:
                request.session.clear()
                return None
        else:
            request.session["fingerprint"] = current_fingerprint
    else:
        payload = read_auth_cookie_payload(request.cookies.get(AUTH_COOKIE_NAME), current_fingerprint)
        if payload:
            user_id = int(payload["user_id"])
            auth_time = payload.get("auth_time")
            request.session["user_id"] = user_id
            request.session["fingerprint"] = current_fingerprint
            if auth_time:
                request.session["auth_time"] = auth_time

    if not user_id:
        return None

    try:
        from sqlmodel import select
        from app.core.models import User

        res = await db.execute(select(User).where(User.id == int(user_id)))
        user_obj = res.scalar_one_or_none()
        user = user_obj.model_dump() if user_obj else None
    except Exception as exc:
        logger.warning("Failed to load user %s from async session: %s", user_id, exc)
        user = None

    if not user or not bool(user.get("is_active", True)):
        request.session.clear()
        return None

    last_change = user.get("last_password_change_at")
    if last_change is not None:
        try:
            if isinstance(last_change, str):
                last_change_dt = datetime.fromisoformat(last_change)
            else:
                last_change_dt = last_change
            if last_change_dt.tzinfo is None:
                last_change_dt = last_change_dt.replace(tzinfo=timezone.utc)
            last_change_ts = last_change_dt.timestamp()
            if auth_time is None or float(auth_time) < (last_change_ts - 5):
                request.session.clear()
                return None
        except (ValueError, TypeError, OSError) as exc:
            logger.warning("Failed to parse password_changed_at in load_user_from_session_async: %s", exc)

    return user


async def get_current_user_async(
    request: Request, db: AsyncSession = Depends(get_async_session)
) -> dict[str, Any] | None:
    """Asynchronous FastAPI dependency to retrieve the current authenticated user."""
    user = getattr(request.state, "user", None)
    if not user:
        user = await load_user_from_session_async(request, db)
        request.state.user = user
    return user


def login_redirect() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


def require_user(request: Request):
    user = get_current_user(request)
    if not user:
        return login_redirect()
    return None


async def require_user_async(
    request: Request, user: dict[str, Any] | None = Depends(get_current_user_async)
) -> dict[str, Any]:
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def require_permission(request: Request, permission: str):
    user = get_current_user(request)
    if not user:
        return login_redirect()
    if not has_permission(user, permission):
        flash(request, "Acces refuse pour cette action.", "danger")
        return RedirectResponse("/", status_code=303)
    return None


def require_permission_async(permission: str):
    async def _dependency(
        request: Request, user: dict[str, Any] | None = Depends(get_current_user_async)
    ) -> dict[str, Any]:
        if not user:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        if not has_permission(user, permission):
            flash(request, "Acces refuse pour cette action.", "danger")
            raise HTTPException(status_code=303, headers={"Location": "/"})
        return user

    return _dependency


def template_context(request: Request, **context: Any) -> dict[str, Any]:
    csrf_token = ensure_csrf_token(request)
    proxy = TemplateRequestProxy(request)
    user = current_user_ns(request)
    csp_nonce = get_state_value("csp_nonce") or ""
    if user and getattr(user, "role", None) == "admin" and "session" in request.scope:
        from app.modules.workbooks.folders import restore_folder
        restore_folder(request, getattr(user, "id", None), getattr(user, "username", ""))
    return {
        "request": proxy,
        "raw_request": request,
        "csrf_token": csrf_token,
        "is_desktop_app": settings.desktop_mode,
        "g": SimpleNamespace(user=user),
        "csp_nonce": csp_nonce,
        **context,
    }


def _dt_filter(value: Any, length: int = 16) -> str:
    if value is None:
        return ""
    value = to_gmt1(value)
    if hasattr(value, "strftime"):
        if length <= 10:
            return value.strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d %H:%M")
    elif hasattr(value, "isoformat"):
        return value.isoformat()[:length]
    return str(value)[:length]


class _SafeEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, decimal.Decimal):
            return float(obj)
        if hasattr(obj, "isoformat"):
            return obj.isoformat()
        try:
            return super().default(obj)
        except TypeError:
            return str(obj)


def _custom_tojson_filter(value: Any, *args: Any, **kwargs: Any) -> Any:
    rendered = json.dumps(value, cls=_SafeEncoder, ensure_ascii=False)
    safe_rendered = (
        rendered.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").replace("'", "\\u0027")
    )
    return Markup(safe_rendered)


@pass_context
def _url_for(context, name: str, **params: Any) -> str:
    request = context["request"]
    return request.url_for(name, **params)


@pass_context
def _get_flashed_messages(context, with_categories: bool = False):
    request = context["request"]
    return pop_flashed_messages(request._request, with_categories=with_categories)


templates.env.globals["url_for"] = _url_for
templates.env.globals["get_flashed_messages"] = _get_flashed_messages
templates.env.filters["money"] = format_money
templates.env.filters["qty"] = _qty_filter
templates.env.filters["dt"] = _dt_filter
templates.env.filters["tojson"] = _custom_tojson_filter


def wants_print_after_submit() -> bool:
    form = get_state_value("submitted_form")
    return str((form or {}).get("print_after") or "").strip().lower() in {"1", "true", "on", "yes"}

