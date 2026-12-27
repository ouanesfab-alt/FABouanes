from __future__ import annotations

import asyncio
import json
import os
from collections import Counter
from datetime import date
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.exceptions import BusinessError
from app.core.models import Client, FinishedProduct
from app.core.permissions import ROLE_ADMIN, normalize_role
from app.core.uow import register_post_commit_hook, rollback_request
from app.modules.workbooks.designation import PRODUCTS, normalize
from app.modules.workbooks.preview import preview
from app.modules.workbooks.reader import MissingPage, UnreadableWorkbook, list_books, read_page
from app.modules.workbooks.sync import (
    approve_refresh, attach, debt, drain, inspect_history, last_active, link_for, money, pending, prior_rates, record,
)
from app.modules.workbooks.writer import Conflict
from app.web.deps import csrf_protect, flash, get_current_user, template_context, templates

router = APIRouter()


def _confirmation(key, form, catalog):
    fields = {name: value for name, value in form.items() if name not in {"action", "csrf_token"}}
    payload = json.dumps([key, fields, catalog], sort_keys=True, default=str)
    return sha256(payload.encode()).hexdigest()


def _review(form, catalog, latest):
    day = date.fromisoformat(form["day"])
    if day > date.today():
        raise Conflict("Une opération future n’est pas autorisée.")
    kind = form["kind"]
    if kind == "cancel":
        if not latest or int(form["event"]) != latest["id"]:
            raise Conflict("Opération non annulable.")
        return [("Annulation · " + label, stamp, -money(debit) + money(credit))
                for stamp, label, debit, credit, _ in latest["operation"]["rows"]]
    if kind in {"avance", "versement"}:
        amount = money(form["amount"])
        if amount <= 0:
            raise Conflict("Indiquez un montant positif.")
        return [(kind.capitalize(), "", amount)]
    if kind not in {"cash", "credit"}:
        raise Conflict("Type d’opération inconnu.")
    rows = []
    for line in preview(form["entries"], form).lines:
        if line.reason:
            raise Conflict(f"Vérifiez la désignation, le tarif et le conditionnement : {line.label}")
        code = next((code for code, name in PRODUCTS.items() if name == line.product), "custom")
        product = catalog.get(int(form.get("item_" + code) or 0))
        if not product:
            raise Conflict("Sélectionnez le produit du stock correspondant à " + line.product)
        rows.append((product, f"{line.quantity} × {line.unit} · {line.kg} kg", line.total))
    return rows


@router.get("/bons/registre/operations", name="register_operations")
@router.post("/bons/registre/operations", name="register_operations_post")
async def operations(request: Request, book: str, sheet: int = 0, db: AsyncSession = Depends(get_async_session)):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if normalize_role(user.get("role")) != ROLE_ADMIN:
        raise HTTPException(403)
    location = os.getenv("FAB_REGISTER_DIR", "")
    if os.getenv("FAB_REGISTER_WRITE") != "1" or not location or not Path(location).is_absolute():
        raise HTTPException(403, "Écriture désactivée")
    if request.method == "POST":
        await csrf_protect(request)
    form = dict(await request.form()) if request.method == "POST" else {}
    action = form.get("action", "")
    folder = Path(location).resolve()
    key = sha256(f"{folder}:{book}".encode()).hexdigest()
    link = await link_for(db, key)
    queue = await pending(db, key) if link else []
    latest = await last_active(db, key) if link and not queue else None
    selected = None
    history = None
    path = None
    title = link["sheet"] if link else ""
    issue = None
    try:
        selected = next((item for item in await asyncio.to_thread(list_books, folder) if item.key == book), None)
        if selected is None:
            raise FileNotFoundError
        path = folder / selected.name
        page = await asyncio.to_thread(read_page, path, sheet, 1)
        if link and page.sheets[sheet] != title:
            raise Conflict("L’association concerne une autre feuille.")
        title = page.sheets[sheet]
        history = await asyncio.to_thread(inspect_history, path, title)
    except OSError:
        if not link:
            raise HTTPException(404, "Classeur indisponible") from None
        issue = "Excel indisponible. Les opérations validées seront mises en attente."
        path = None
    except (Conflict, MissingPage, UnreadableWorkbook, BadZipFile) as exc:
        raise HTTPException(409, str(exc) if isinstance(exc, Conflict) else "Vérifiez la feuille du classeur.") from exc

    client_id = link["client_id"] if link else None
    clients = (await db.execute(select(Client.id, Client.name).order_by(Client.name))).all() if not link else []
    client = await db.get(Client, client_id) if link else None
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price)
                                 .order_by(FinishedProduct.name))).all() if link else []
    catalog = {item.id: item.name for item in products}
    defaults = {}
    for code, name in PRODUCTS.items():
        matches = [item for item in products if normalize(item.name) == normalize(name)]
        if len(matches) == 1:
            defaults["item_" + code] = str(matches[0].id)
            if matches[0].sale_price > 0:
                defaults[code] = str(matches[0].sale_price)
    changed = bool(link and history and link["digest"] != history.digest)
    changes = []
    if changed:
        changes = [(index, old, new) for index, (old, new) in
                   enumerate(zip_longest(link["history"], history.rows), 1) if old != new]
    duplicates = []
    appended = bool(changes and not queue and all(old is None for _, old, new in changes))
    if appended:
        previous = {tuple(row[:4]) for row in link["history"]}
        for _, _, row in changes:
            identity = tuple(row[:4])
            if identity in previous:
                appended = False
                issue = "Doublon possible : vérifiez la ligne ajoutée dans Excel."
            previous.add(identity)
    if not link and history:
        counts = Counter(tuple(row[:4]) for row in history.rows)
        duplicates = [row for row, count in counts.items() if count > 1]
    review = []
    error = None
    try:
        if action in {"attach", "refresh"}:
            if not history or form.get("digest") != history.digest or form.get("sheet_name") != title:
                raise Conflict("Le fichier a changé depuis la consultation.")
            if action == "attach":
                if duplicates:
                    raise Conflict("Vérifiez les lignes identiques avant la reprise.")
                await attach(db, key, title, int(form["client_id"]), history, user["id"])
            else:
                await approve_refresh(db, key, history)
        elif action in {"review", "confirm"}:
            if not link or (changed and not appended):
                raise Conflict("Rapprochez le classeur avant toute nouvelle opération.")
            if (form.get("external") or "") != (history.digest if appended else ""):
                raise Conflict("Le fichier a changé depuis la consultation.")
            review = _review(form, catalog, latest)
            digest = _confirmation(key, form, catalog)
            if action == "review":
                request.session["register_review"] = digest
            else:
                if request.session.pop("register_review", None) != digest:
                    raise Conflict("Recalculez l’aperçu avant de confirmer.")
                await record(db, key, form, user["id"], external=history if appended else None)
        elif action and action != "retry":
            raise Conflict("Action inconnue.")
        if action in {"attach", "confirm", "retry", "refresh"}:
            if path and action != "attach":
                register_post_commit_hook(lambda: drain(key, path))
            flash(request, {"attach": "Historique rapproché.", "confirm": "Opération enregistrée dans l’ERP.",
                            "retry": "Reprise demandée.", "refresh": "Version du classeur acceptée."}[action], "success")
            return RedirectResponse(str(request.url.path) + f"?book={book}&sheet={sheet}", status_code=303)
    except (ValueError, KeyError, BusinessError, IntegrityError) as exc:
        await rollback_request(db)
        error = str(exc) if isinstance(exc, (Conflict, BusinessError)) else "Données invalides ou association déjà utilisée."
        review = []
        if client_id:
            client = await db.get(Client, client_id)
    values = form or {**defaults, "day": date.today().isoformat(), "token": str(uuid4())}
    try:
        reference_day = date.fromisoformat(values.get("day", ""))
    except ValueError:
        reference_day = date.today()
    hints = await prior_rates(db, key, reference_day) if link else {}
    return templates.TemplateResponse(
        "register_operations.html",
        template_context(request, book=book, sheet=sheet, selected=selected, title=title, history=history, link=link,
                         clients=clients, client=client, products=products, codes=PRODUCTS, values=values,
                         changed=changed, changes=changes, duplicates=duplicates, queue=queue, issue=issue,
                         latest=latest, appended=appended, hints=hints, catalog=catalog,
                         error=error, review=review, balance=await debt(db, client_id) if link else None),
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
