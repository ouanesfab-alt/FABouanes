from __future__ import annotations

import asyncio
import json
import os
from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.exceptions import BusinessError
from app.core.models import Client, FinishedProduct
from app.core.permissions import ROLE_ADMIN, normalize_role
from app.core.uow import register_post_commit_hook, rollback_request
from app.modules.workbooks.control import open_client
from app.modules.workbooks.designation import PRODUCTS, normalize
from app.modules.workbooks.desktop import issue_ticket
from app.modules.workbooks.folders import active_folder, folders, link_key, scoped_books, select_for_user
from app.modules.workbooks.preview import form_rows, preview_form, product_aliases
from app.modules.workbooks.reader import MissingPage, UnreadableWorkbook, read_page
from app.modules.workbooks.reconciliation import reconcile
from app.modules.workbooks.revisions import compare_rows, plan_revision
from app.modules.workbooks.sync import (
    apply_revision, approve_refresh, attach, debt, drain, edit_history, inspect_history, last_active, link_for, money,
    pending, prior_rates, record,
)
from app.modules.workbooks.watch import changes_in_folder, import_additions, row_identity
from app.modules.workbooks.writer import Conflict
from app.web.deps import csrf_protect, flash, get_current_user, template_context, templates

router = APIRouter()


def _confirmation(key, form, review, balance):
    fields = {name: value for name, value in form.items() if name not in {"action", "csrf_token"}}
    if form.get("kind") != "cancel":
        fields.pop("event", None)
    payload = json.dumps([key, fields, review, balance], sort_keys=True, default=str)
    return sha256(payload.encode()).hexdigest()


async def revision_preview(db, key, link, history, products, changes):
    plan = await plan_revision(db, key, link, history, products, changes)
    fields = {"before": plan.before, "after": history.digest,
              "steps": [step.confirmation() for step in plan.steps]}
    return plan, _confirmation(key, fields, plan.stocks, money(link["balance"]))


async def grid_revision(db, key, link, history):
    changes, aligned = compare_rows(link["history"], history.rows)
    if not any(old for _, old, _ in changes):
        return None, None
    if not aligned:
        raise Conflict("L’ordre des opérations a changé. Vérifiez la feuille dans Excel.")
    await reconcile(db, key)
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price,
                                        FinishedProduct.stock_qty))).all()
    return await revision_preview(db, key, link, history, products, changes)


def proposed_balance(kind, current, review):
    if kind == "cash":
        return current
    change = sum(row[2] for row in review)
    return current - change if kind in {"versement", "avance"} else current + change


def grid_operation(form):
    debit = form.get("line_0_amount", "").strip()
    credit = form.get("payment", "").strip()
    if bool(debit) == bool(credit):
        raise Conflict("Saisissez soit une vente, soit un versement sur cette ligne.")
    if credit:
        if (len(form_rows(form)) > 1 or normalize(form.get("line_0_name", "")) not in {"", "versement", "verse"}
                or form.get("entries")):
            raise Conflict("Enregistrez le versement séparément des articles.")
        return {key: form[key] for key in ("day", "token", "grid", "replace", "event") if key in form} | {
            "kind": "versement", "amount": credit,
        }
    return {key: value for key, value in form.items() if key != "payment"}


def correction_form(event, catalog):
    operation = event["operation"]
    reference = operation["reference"]
    rows = operation["rows"]
    values = {"day": rows[0][0], "token": str(uuid4()), "grid": "1", "replace": str(event["id"])}
    if reference["type"] in {"versement", "avance"}:
        return {**values, "kind": reference["type"], "amount": rows[0][3]}
    values["kind"] = "cash" if money(rows[0][3]) else "credit"
    units = {"kg": "1", "qt": "100", **{f"sac ({size}kg)": str(size) for size in (25, 40, 50)}}
    for index, (line, row) in enumerate(zip(reference["lines"], rows, strict=True)):
        if not line[0].startswith("finished:"):
            raise KeyError("Produit hors du catalogue de la grille")
        stock = line[0].split(":")[1]
        prefix = f"line_{index}_"
        values[prefix + "name"] = catalog[int(stock)]
        values[prefix + "stock"] = stock
        values[prefix + "qty"] = line[1]
        values[prefix + "unit"] = units[line[2]]
        values[prefix + "amount"] = row[2]
    return values


def editable_rows(events, history, protected, catalog, start, end):
    positions = {}
    for index, row in enumerate(history.rows[protected:], protected):
        identity = tuple(row[:4])
        positions[identity] = None if identity in positions else index
    result = {}
    for event in events:
        operation = event["operation"]
        rows = operation.get("excel_rows", operation["rows"])
        index = positions.get(tuple(rows[0][:4]))
        if index is None or operation["reference"]["type"] == "avance":
            continue
        if any(positions.get(tuple(row[:4])) != index + offset for offset, row in enumerate(rows)):
            continue
        numbers = history.positions[index:index + len(rows)]
        if not numbers or not start <= numbers[0] <= end:
            continue
        try:
            values = correction_form(event, catalog)
        except KeyError:
            continue
        opening = history.balance - sum(money(row[2]) - money(row[3]) for row in rows)
        result[numbers[0]] = {"event": event["id"], "numbers": numbers, "balance": str(opening),
                              "day": values["day"], "kind": values["kind"], "amount": values.get("amount"),
                              "lines": form_rows(values)}
    return result


def _review(form, catalog, latest, products):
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
    remaining = {item.id: item.stock_qty for item in products}
    if form.get("replace") and latest:
        original = correction_form(latest, catalog)
        for row in form_rows(original):
            remaining[int(row["stock"])] += Decimal(row["qty"]) * int(row["unit"])
    for line in preview_form(form, products).lines:
        if line.reason:
            raise Conflict(f"Vérifiez la désignation, le tarif et le conditionnement : {line.label}")
        code = next((code for code, name in PRODUCTS.items() if name == line.product), "custom")
        if not line.stock_id and not form.get("entries"):
            raise Conflict(f"Choisissez le produit du stock pour « {line.label} ».")
        product_id = line.stock_id or int(form.get("item_" + code) or 0)
        product = catalog.get(product_id)
        if not product:
            raise Conflict("Sélectionnez le produit du stock correspondant à " + line.product)
        if line.kg > remaining[product_id]:
            raise Conflict(f"Stock insuffisant pour {product} : il reste {remaining[product_id]:f} kg "
                           f"avant la ligne {len(rows) + 1}, qui nécessite {line.kg:f} kg.")
        remaining[product_id] -= line.kg
        left = format(remaining[product_id].normalize(), "f")
        rows.append((product, f"{line.quantity} × {line.unit} · {line.kg} kg · reste {left} kg", line.total))
    return rows


@router.post("/bons/registre/excel")
async def open_original(request: Request, db: AsyncSession = Depends(get_async_session)):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN or os.getenv("FAB_REGISTER_WRITE") != "1":
        raise HTTPException(403)
    await csrf_protect(request)
    form = await request.form()
    folder = active_folder(request)
    book = str(form.get("book", ""))
    if folder is None or form.get("folder") != request.session.get("register_folder", "default"):
        raise HTTPException(409, "Dossier modifié.")
    try:
        key = link_key(folder, book)
        selected = next((item for item in await asyncio.to_thread(scoped_books, folder) if item.key == book), None)
        if not selected:
            raise HTTPException(404, "Classeur introuvable.")
        if (folder / ("~$" + selected.name)).exists():
            raise HTTPException(409, "Classeur déjà ouvert dans Excel.")
        link = await link_for(db, key)
        if link and await pending(db, key):
            raise HTTPException(409, "Synchronisation ERP en attente. Ouvrez la fiche avant de modifier Excel.")
        token = issue_ticket(folder, book)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "Classeur indisponible.") from exc
    select_for_user(request, user, request.session.get("register_folder", "default"))
    client_name = await db.scalar(select(Client.name).where(Client.id == link["client_id"])) if link else None
    return JSONResponse({"ticket": token, "linked": bool(link), "client": client_name},
                        headers={"Cache-Control": "no-store"})


@router.post("/bons/registre/ouverture")
async def prepare_opening(request: Request, db: AsyncSession = Depends(get_async_session, scope="function")):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN or os.getenv("FAB_REGISTER_WRITE") != "1":
        raise HTTPException(403)
    await csrf_protect(request)
    form = await request.form()
    folder = active_folder(request)
    token = request.session.get("register_folder", "default")
    if not folder or form.get("folder") != token:
        raise HTTPException(409, "Dossier modifié. Actualisez la liste.")
    try:
        books = await asyncio.to_thread(scoped_books, folder)
        result = await open_client(db, folder, books, str(form["book"]), user["id"], str(form.get("confirmation", "")),
                                   automatic=form.get("automatic") == "1", sheet=str(form.get("sheet", "")))
        if result["linked"]:
            select_for_user(request, user, token)
    except (OSError, ValueError, KeyError, BusinessError, IntegrityError, MissingPage, UnreadableWorkbook, BadZipFile) as exc:
        await rollback_request(db)
        detail = str(exc) if isinstance(exc, (BusinessError, Conflict)) else "Vérifiez le classeur et le client."
        raise HTTPException(409, detail) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/bons/registre/historique")
async def correct_history(request: Request, db: AsyncSession = Depends(get_async_session, scope="function")):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN or os.getenv("FAB_REGISTER_WRITE") != "1":
        raise HTTPException(403)
    await csrf_protect(request)
    form = dict(await request.form())
    folder = active_folder(request)
    if not folder or request.session.get("register_folder", "default") != form.get("folder"):
        raise HTTPException(409, "Dossier modifié. Actualisez la liste.")
    try:
        key = link_key(folder, form["book"])
        books = await asyncio.to_thread(scoped_books, folder)
        selected = next((item for item in books if item.key == form["book"]), None)
        if not selected:
            raise Conflict("Fichier indisponible.")
        path = folder / selected.name
        form["token"] = str(uuid4())
        digest = await edit_history(db, key, path, user["id"], form)
        register_post_commit_hook(lambda: drain(key, path))
    except (OSError, ValueError, KeyError, BusinessError, IntegrityError, BadZipFile) as exc:
        await rollback_request(db)
        detail = str(exc) if isinstance(exc, (BusinessError, Conflict)) else "Vérifiez les données de la ligne."
        raise HTTPException(409, detail) from exc
    return JSONResponse({"saved": True, "digest": digest}, headers={"Cache-Control": "no-store"})


@router.get("/bons/registre/modifications")
async def register_changes(request: Request, db: AsyncSession = Depends(get_async_session)):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN:
        raise HTTPException(403)
    folder = active_folder(request)
    try:
        recover = os.getenv("FAB_REGISTER_WRITE") == "1" and bool(request.session.get("register_folder"))
        items, states = await changes_in_folder(db, folder, recover=recover) if folder else ([], {})
    except OSError as exc:
        raise HTTPException(503, "Dossier Excel indisponible.") from exc
    return JSONResponse({"changes": items, "states": states, "writable": os.getenv("FAB_REGISTER_WRITE") == "1",
                         "folder": request.session.get("register_folder")},
                        headers={"Cache-Control": "no-store"})


@router.post("/bons/registre/synchroniser")
async def sync_external(request: Request, db: AsyncSession = Depends(get_async_session, scope="function")):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN or os.getenv("FAB_REGISTER_WRITE") != "1":
        raise HTTPException(403)
    await csrf_protect(request)
    form = await request.form()
    folder = active_folder(request)
    if not folder or not form.get("folder") or form["folder"] != request.session.get("register_folder"):
        raise HTTPException(409, "Resélectionnez le dossier.")
    try:
        if form.get("retry") == "1":
            key = link_key(folder, str(form["book"]))
            files = await asyncio.to_thread(scoped_books, folder)
            selected = next((item for item in files if item.key == form["book"]), None)
            if not selected or (folder / ("~$" + selected.name)).exists():
                raise Conflict("Fermez le classeur pour reprendre la synchronisation.")
            await drain(key, folder / selected.name)
            return {"exported": True}
        book, digest = str(form["book"]), str(form["digest"])
        if not await link_for(db, link_key(folder, book)):
            files = await asyncio.to_thread(scoped_books, folder)
            result = await open_client(db, folder, files, book, user["id"], automatic=True, recovery_digest=digest)
            if not result["linked"]:
                raise Conflict("Choisissez la feuille du registre.")
            return {"imported": result.get("imported", 0)}
        count = await import_additions(db, folder, book, digest, user["id"])
        return {"imported": count}
    except (ValueError, KeyError, BusinessError, IntegrityError, OSError, BadZipFile, MissingPage, UnreadableWorkbook) as exc:
        await rollback_request(db)
        return {"review": str(exc) if isinstance(exc, Conflict) else "Rapprochement manuel nécessaire."}


@router.post("/bons/registre/dossier")
async def select_folder(request: Request):
    user = get_current_user(request)
    if not user or normalize_role(user.get("role")) != ROLE_ADMIN:
        raise HTTPException(403)
    await csrf_protect(request)
    token = str((await request.form()).get("folder", ""))
    folder = folders().get(token)
    if folder is None or not await asyncio.to_thread(folder.is_dir):
        raise HTTPException(400, "Dossier non disponible sur ce poste.")
    request.session.pop("register_review", None)
    select_for_user(request, user, token)
    return RedirectResponse("/bons/registre", status_code=303)


@router.get("/bons/registre/operations", name="register_operations")
@router.post("/bons/registre/operations", name="register_operations_post")
async def operations(
    request: Request, book: str, sheet: int = 0, db: AsyncSession = Depends(get_async_session, scope="function")
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if normalize_role(user.get("role")) != ROLE_ADMIN:
        raise HTTPException(403)
    folder = active_folder(request)
    if os.getenv("FAB_REGISTER_WRITE") != "1" or folder is None:
        raise HTTPException(403, "Écriture désactivée")
    if request.method == "POST":
        await csrf_protect(request)
    form = dict(await request.form()) if request.method == "POST" else {}
    action = form.get("action", "")
    grid_revision_request = action == "revise" and form.get("grid") == "1"
    grid_cancel = form.get("grid") == "1" and request.headers.get("accept") == "application/json" and (
        (action == "remove" and bool(form.get("replace"))) or (action == "confirm" and form.get("kind") == "cancel")
    )
    try:
        key = link_key(folder, book)
    except ValueError as exc:
        raise HTTPException(409, "Dossier modifié. Rouvrez le classeur.") from exc
    direct = action == "save"
    link = await link_for(db, key, lock=action == "revise" or direct or grid_cancel)
    queue = await pending(db, key) if link else []
    if action == "remove" and form.get("grid") and form.get("replace"):
        source_digest = form.get("digest")
        form = {"kind": "cancel", "day": date.today().isoformat(), "event": form["replace"],
                "grid": "1", "token": str(uuid4())}
        if grid_cancel:
            form["digest"] = source_digest
        action = "review"
    target = form.get("replace") or (form.get("event") if form.get("kind") == "cancel" else None)
    if target and (not target.isdecimal() or len(target) > 18):
        raise HTTPException(400, "Opération invalide.")
    latest = await last_active(db, key, int(target) if target else None) if link and not queue else None
    selected = None
    history = None
    path = None
    title = link["sheet"] if link else ""
    issue = None
    content = None
    blocked = False
    try:
        selected = next((item for item in await asyncio.to_thread(scoped_books, folder) if item.key == book), None)
        if selected is None:
            raise FileNotFoundError
        path = folder / selected.name
        page = await asyncio.to_thread(read_page, path, sheet, 1)
        if link and page.sheets[sheet] != title:
            raise Conflict("Cette fiche utilise une autre feuille.")
        title = page.sheets[sheet]
        history = await asyncio.to_thread(inspect_history, path, title, link["history"] if link else ())
        content = await asyncio.to_thread(read_page, path, sheet, 1, last_row=history.last_row)
    except OSError:
        if not link:
            raise HTTPException(404, "Classeur indisponible") from None
        issue = "Excel indisponible. Les opérations validées seront mises en attente."
        path = None
    except (Conflict, MissingPage, UnreadableWorkbook, BadZipFile) as exc:
        issue = str(exc) if isinstance(exc, Conflict) else "Vérifiez la feuille du classeur."
        blocked = True
        action = ""

    client_id = link["client_id"] if link else None
    clients = (await db.execute(select(Client.id, Client.name).order_by(Client.name))).all() if not link else []
    client = await db.get(Client, client_id) if link else None
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price,
                                        FinishedProduct.stock_qty)
                                 .order_by(FinishedProduct.name))).all() if link else []
    catalog = {item.id: item.name for item in products}
    changed = bool(link and history and link["digest"] != history.digest)
    changes = []
    aligned = False
    if changed:
        changes, aligned = compare_rows(link["history"], history.rows)
    duplicates = []
    appended = bool(changes and not queue and history.rows[:len(link["history"])] == link["history"])
    if appended:
        previous = {tuple(row[:4]) for row in link["history"]}
        for _, _, row in changes:
            identity = tuple(row[:4])
            if identity in previous:
                appended = False
                issue = "Doublon possible : vérifiez la ligne ajoutée dans Excel."
            previous.add(identity)
    if not link and history:
        positions = defaultdict(list)
        for number, row in zip(history.positions, history.rows, strict=True):
            positions[row_identity(row)].append(number)
        duplicates = [numbers for numbers in positions.values() if len(numbers) > 1]
    review = []
    error = None
    balance = await debt(db, client_id) if link else None
    accounting = None
    if link:
        try:
            accounting = await reconcile(db, key)
        except (BusinessError, Conflict) as exc:
            issue = str(exc)
            blocked = True
            action = ""
    projected = None
    revision = None
    plan = None
    if aligned and changes and not blocked and not appended and latest and balance == link["balance"]:
        try:
            plan, revision = await revision_preview(db, key, link, history, products, changes)
        except (ValueError, KeyError) as exc:
            issue = str(exc) if isinstance(exc, Conflict) else "Rapprochement manuel nécessaire."
    try:
        if grid_cancel and (blocked or not link or queue or changed or form.get("digest") != link["digest"]):
            raise Conflict("La fiche a changé. Rouvrez le registre avant d’annuler.")
        if grid_revision_request and blocked:
            raise Conflict(issue or "La feuille a changé.")
        if action == "revise":
            if not revision or revision != form.get("revision"):
                raise Conflict("La correction a changé. Vérifiez à nouveau les différences.")
            await apply_revision(db, key, user["id"], path, history, plan)
            if grid_revision_request:
                return RedirectResponse(f"/bons/registre?book={book}&sheet={sheet}#classeur", status_code=303)
            flash(request, "Modification Excel synchronisée.", "success")
            return RedirectResponse(f"/bons/registre/operations?book={book}&sheet={sheet}", status_code=303)
        if request.method == "GET" and request.query_params.get("edit"):
            if not latest or changed or not history or str(latest["id"]) != request.query_params["edit"]:
                raise Conflict("Cette opération ne peut plus être modifiée.")
            form = correction_form(latest, catalog)
        if action in {"attach", "refresh"}:
            if not history or form.get("digest") != history.digest or form.get("sheet_name") != title:
                raise Conflict("Le fichier a changé depuis la consultation.")
            if action == "attach":
                if duplicates:
                    raise Conflict("Vérifiez les lignes identiques avant la reprise.")
                await attach(db, key, title, int(form["client_id"]), history, user["id"])
                select_for_user(request, user, request.session.get("register_folder", "default"))
            else:
                await approve_refresh(db, key, history)
        elif action in {"review", "confirm", "save"}:
            if direct:
                if (not link or form.get("grid") != "1" or "payment" not in form or queue or changed
                        or form.get("kind") not in {"cash", "credit"} or form.get("entries")
                        or form.get("source") or form.get("digest") != link["digest"]):
                    raise Conflict("La fiche a changé. Vérifiez le registre avant d’enregistrer.")
            if action in {"review", "save"} and form.get("grid") and "payment" in form:
                form = grid_operation(form)
            if not link or (changed and not appended):
                raise Conflict("Rapprochez le classeur avant toute nouvelle opération.")
            if (form.get("external") or "") != (history.digest if appended else ""):
                raise Conflict("Le fichier a changé depuis la consultation.")
            opening = balance
            if form.get("replace"):
                if (not latest or changed or not history or form["kind"] == "cancel"
                        or form["replace"] != str(latest["id"]) or form.get("event") != form["replace"]):
                    raise Conflict("La dernière opération a changé. Rouvrez le classeur.")
                original = latest["operation"]["rows"]
                if not direct and form["day"] < original[0][0]:
                    raise Conflict("La correction ne peut pas précéder l’opération.")
                opening -= sum(money(row[2]) - money(row[3]) for row in original)
            review = _review(form, catalog, latest, products)
            projected = proposed_balance(form["kind"], opening, review)
            if form["kind"] == "versement" and projected < 0:
                raise Conflict("Le versement dépasse la dette. Enregistrez l’excédent comme avance.")
            digest = _confirmation(key, form, review, balance)
            if action == "review":
                request.session["register_review"] = digest
                if grid_cancel:
                    lines = [f"{label} · {day} · {total} DA" for label, day, total in review]
                    return JSONResponse({"fields": form, "projected": str(projected), "lines": lines},
                                        headers={"Cache-Control": "no-store"})
            else:
                if not direct and request.session.pop("register_review", None) != digest:
                    raise Conflict("Recalculez l’aperçu avant de confirmer.")
                if form.get("replace"):
                    reversal = {"token": str(uuid4()), "kind": "cancel", "day": max(form["day"], original[0][0]),
                                "event": form["replace"]}
                    await record(db, key, reversal, user["id"], path=path, reviewed_event=latest["id"])
                await record(db, key, form, user["id"], external=history if appended else None, path=path,
                             reviewed_event=latest["id"] if latest and form["kind"] == "cancel" else None)
        elif action and action != "retry":
            raise Conflict("Action inconnue.")
        if direct or grid_cancel:
            if action not in {"save", "confirm"}:
                raise Conflict(issue or "Écriture bloquée.")
            if path:
                register_post_commit_hook(lambda: drain(key, path))
            return JSONResponse({"saved": True}, headers={"Cache-Control": "no-store"})
        if action in {"attach", "confirm", "retry", "refresh"}:
            if path and action != "attach":
                register_post_commit_hook(lambda: drain(key, path))
            flash(request, {"attach": "Historique rapproché.", "confirm": "Opération enregistrée dans l’ERP.",
                            "retry": "Reprise demandée.", "refresh": "Version du classeur acceptée."}[action], "success")
            if (action == "confirm" and form.get("grid")) or (
                action == "attach" and request.query_params.get("return_grid") == "1"
            ):
                return RedirectResponse(f"/bons/registre?book={book}&sheet={sheet}#classeur", status_code=303)
            return RedirectResponse(str(request.url.path) + f"?book={book}&sheet={sheet}", status_code=303)
    except (ValueError, KeyError, BusinessError, IntegrityError) as exc:
        await rollback_request(db)
        error = str(exc) if isinstance(exc, (Conflict, BusinessError)) else "Vérifiez les données du client."
        if direct or grid_cancel:
            return JSONResponse({"detail": error}, status_code=409, headers={"Cache-Control": "no-store"})
        if grid_revision_request:
            flash(request, error, "danger")
            return RedirectResponse(f"/bons/registre?book={book}&sheet={sheet}&stale=1#classeur", status_code=303)
        review = []
        if client_id:
            client = await db.get(Client, client_id)
    values = form or {"day": date.today().isoformat(), "token": str(uuid4())}
    try:
        reference_day = date.fromisoformat(values.get("day", ""))
    except ValueError:
        reference_day = date.today()
    hints = await prior_rates(db, key, reference_day) if link else {}
    return templates.TemplateResponse(
        "register_operations.html",
        template_context(request, book=book, sheet=sheet, selected=selected, title=title, history=history, link=link,
                         content=content, first_row=max(1, history.last_row - 11) if history else 1, blocked=blocked,
                         clients=clients, client=client, products=products, codes=PRODUCTS, values=values,
                         changed=changed, changes=changes, duplicates=duplicates, queue=queue, issue=issue,
                         latest=latest, appended=appended, hints=hints, catalog=catalog,
                         revision=revision, plan=plan, accounting=accounting,
                         line_rows=form_rows(form)[:50], product_aliases=product_aliases,
                         error=error, review=review, balance=balance, projected=projected),
        status_code=409 if blocked else 200,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
