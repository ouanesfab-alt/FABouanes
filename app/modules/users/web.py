from __future__ import annotations

import os
import time
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from app.modules.admin.activity_service import log_activity
from app.core.audit import audit_event
from app.core.auth_cookie import AUTH_COOKIE_NAME, build_auth_cookie_value
from app.core.config import settings
from app.core.rate_limit import limiter
from app.core.security import get_client_fingerprint
from app.modules.users.service import attempt_login, change_user_password
from app.web.deps import csrf_protect, flash, get_current_user, login_redirect, template_context, templates

router = APIRouter()


@router.get("/login", name="login")
async def login_page(request: Request):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("login.html", template_context(request))


@router.post("/login", name="login")
@limiter.limit("5/minute")
async def login_submit(request: Request):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    await csrf_protect(request)
    form = await request.form()
    result = await attempt_login(form.get("username", ""), form.get("password", ""), request)
    if result["ok"]:
        user = result["user"]
        request.session["user_id"] = user["id"]
        request.session["remember"] = bool(form.get("remember"))
        flash(request, "Connexion réussie.", "success")
        target = "/change-password" if int(user.get("must_change_password", 0) or 0) else "/"
        if int(user.get("must_change_password", 0) or 0):
            flash(request, "Changez immédiatement le mot de passe administrateur par défaut.", "warning")

        cookie_max_age = int(settings.session_max_age if request.session.get("remember") else 86400)
        auth_now = int(time.time())
        request.session["auth_time"] = auth_now
        response = RedirectResponse(target, status_code=303)

        response.set_cookie(
            AUTH_COOKIE_NAME,
            build_auth_cookie_value(
                int(user["id"]),
                get_client_fingerprint(request),
                max_age=cookie_max_age,
                auth_time=auth_now,
            ),
            max_age=cookie_max_age,
            httponly=True,
            samesite="lax",
            secure=settings.session_cookie_secure,
            path="/",
        )
        return response
    flash(request, result["message"], "danger")
    status_code = result.get("status") if result.get("status") in (423, 429) else 200
    return templates.TemplateResponse("login.html", template_context(request), status_code=status_code)


@router.get("/change-password", name="change_password")
async def change_password_page(request: Request):
    redirect = login_redirect() if not get_current_user(request) else None
    if redirect:
        return redirect
    password_mode = os.environ.get("FAB_PASSWORD_MODE", "pin").strip().lower()
    return templates.TemplateResponse(
        "change_password.html",
        template_context(request, password_mode=password_mode),
    )


@router.post("/change-password", name="change_password")
async def change_password_submit(request: Request):
    user = get_current_user(request)
    if not user:
        return login_redirect()
    await csrf_protect(request)
    form = await request.form()
    result = await change_user_password(
        user["id"],
        form.get("current_password", ""),
        form.get("new_password", ""),
        form.get("confirm_password", ""),
    )
    flash(request, result["message"], "success" if result["ok"] else "danger")
    target = "/" if result["ok"] else "/change-password"
    response = RedirectResponse(target, status_code=303)
    if result["ok"]:
        auth_now = int(time.time())
        request.session["auth_time"] = auth_now
        cookie_max_age = int(settings.session_max_age if request.session.get("remember") else 86400)
        response.set_cookie(
            AUTH_COOKIE_NAME,
            build_auth_cookie_value(
                int(user["id"]),
                get_client_fingerprint(request),
                max_age=cookie_max_age,
                auth_time=auth_now,
            ),
            max_age=cookie_max_age,
            httponly=True,
            samesite="lax",
            secure=settings.session_cookie_secure,
            path="/",
        )
    return response


@router.post("/logout", name="logout")
async def logout(request: Request, _: None = Depends(csrf_protect)):
    user = get_current_user(request)
    if user:
        log_activity("logout", "user", user["id"], f"Déconnexion de {user['username']}")
        audit_event("logout", "user", user["id"], after={"username": user["username"]})
    request.session.clear()
    flash(request, "Vous êtes déconnecté.", "success")
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(AUTH_COOKIE_NAME, path="/")
    return response
