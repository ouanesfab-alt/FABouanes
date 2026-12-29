"""Routes web du module Rapports & Statistiques."""

from __future__ import annotations

import asyncio
import csv
from contextlib import aclosing
from dataclasses import replace
import io
import logging
import os
import re
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.audit import _csv_safe
from app.core.models import Client, FinishedProduct
from app.core.permissions import ROLE_ADMIN, normalize_role
from sqlalchemy import select
from app.infra.perf_cache import async_cached_result
from app.core.rate_limit import limiter
from app.core.runtime_paths import paths
from app.modules.reports.bon_space_service import find_bon_space_document, list_bon_space_documents
from app.modules.reports.service import ReportsService
from app.modules.workbooks.folders import active_folder, folders, link_key, scoped_books
from app.modules.workbooks.preview import form_rows, preview_form, product_aliases
from app.modules.workbooks.reader import PAGE_SIZE, MissingPage, UnreadableWorkbook, read_page
from app.modules.workbooks.reconciliation import reconcile
from app.modules.workbooks.sync import active_events, inspect_history, link_for, pending
from app.modules.workbooks.web import editable_rows, grid_revision
from app.modules.workbooks.web import router as register_router
from app.modules.workbooks.writer import Conflict
from app.utils.tool_pages import (
    compute_agenda_summary,
    create_user_note,
    delete_pdf_reader_file,
    delete_user_note,
    get_pdf_reader_file_path,
    list_pdf_reader_files,
    list_user_notes,
    save_pdf_reader_upload,
    save_user_note,
)
from app.web.deps import csrf_protect, flash, get_current_user, require_permission, template_context, templates

logger = logging.getLogger("fabouanes.web.report_pages")

router = APIRouter()
router.include_router(register_router)


def get_reports_service(db: AsyncSession = Depends(get_async_session)) -> ReportsService:
    return ReportsService(db)


async def _report_context(request: Request, service: ReportsService) -> dict:
    start = request.query_params.get("date_from", "").strip()
    end = request.query_params.get("date_to", "").strip()
    try:
        for value in (start, end):
            if value and date.fromisoformat(value).isoformat() != value:
                raise ValueError
    except ValueError as exc:
        raise HTTPException(422, "Date de rapport invalide. Format attendu : AAAA-MM-JJ.") from exc
    if start and end and start > end:
        raise HTTPException(422, "La date de début doit précéder ou égaler la date de fin.")

    async def load():
        dto = await service.build_reports_context(start or None, end or None)
        return dto.model_dump()

    return await async_cached_result(("dashboard", "reports", start, end), load, ttl_seconds=300.0)


def _report_rows(context: dict):
    summary = context["summary"]
    yield ["=== RÉSUMÉ GLOBAL ==="]
    yield ["Indicateur", "Valeur"]
    yield ["Total Ventes", summary["total_sales"]]
    yield ["Profit Brut", summary["total_profit"]]
    yield ["Total Dépenses", context["expenses_total"]]
    yield ["Bénéfice Net", context["net_profit"]]
    yield ["Total Achats", summary["total_purchases"]]
    yield ["Total Versements", summary["total_payments"]]
    yield []
    yield ["=== BALANCES CLIENTS / RETARDS ==="]
    yield ["Client", "Total Dû", "Plafond Dépassé", "< 30j", "30-90j", "> 90j", "Délai moy. (j)"]
    for debt in context.get("client_debts", []):
        yield [
            _csv_safe(debt["name"]), debt["debt"], "Oui" if debt.get("limit_exceeded") else "Non",
            debt.get("under_30", 0), debt.get("days_30_to_90", 0), debt.get("over_90", 0),
            debt["avg_delay"] if debt.get("avg_delay") is not None else "-",
        ]
    yield []
    yield ["=== TOP PRODUITS ==="]
    yield ["Produit", "CA", "Profit", "Quantité"]
    for product in context["top_products"]:
        yield [_csv_safe(product["name"]), product["revenue"], product["profit"], product["qty"]]
    yield []
    yield ["=== TOP CLIENTS ==="]
    yield ["Client", "CA", "Profit", "Nombre"]
    for client in context["top_clients"]:
        yield [_csv_safe(client["name"]), client["revenue"], client["profit"], client["count"]]


def _csv_report(context: dict, filename: str) -> Response:
    output = io.StringIO()
    csv.writer(output, delimiter=";").writerows(_report_rows(context))
    return Response(
        output.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports", name="reports_dashboard")
@limiter.limit("20/minute")
async def reports_page(request: Request, reports_service: ReportsService = Depends(get_reports_service)):
    denied = require_permission(request, "reports.read")
    if denied:
        return denied
    ctx = await _report_context(request, reports_service)
    fmt = request.query_params.get("format", "").lower()
    if fmt == "csv":
        return _csv_report(ctx, f"report_{date.today().isoformat()}.csv")
    if fmt == "xlsx":
        import openpyxl
        from openpyxl.styles import Font

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Rapport"
        ws.freeze_panes = "A4"
        bold_font = Font(bold=True)
        ws.append(["RAPPORT DÉCISIONNEL FABOUANES"])
        ws["A1"].font = bold_font
        ws.append([])
        for values in _report_rows(ctx):
            ws.append(values)
            if len(values) == 1:
                heading = ws.cell(row=ws.max_row, column=1)
                heading.data_type = "s"
                heading.font = bold_font

        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = openpyxl.utils.get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 10)

        filename = f"report_{date.today().isoformat()}.xlsx"
        out_buf = io.BytesIO()
        wb.save(out_buf)
        out_buf.seek(0)
        return StreamingResponse(
            out_buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return templates.TemplateResponse(
        "reports_dashboard.html",
        template_context(
            request,
            title="Rapports & Statistiques",
            **ctx,
        ),
    )


@router.get("/reports/export-csv", name="reports_export_csv")
@limiter.limit("10/minute")
async def export_csv(request: Request, reports_service: ReportsService = Depends(get_reports_service)):
    denied = require_permission(request, "reports.read")
    if denied:
        return denied
    context = await _report_context(request, reports_service)
    return _csv_report(context, "rapport_fabouanes.csv")


@router.get("/reports/livre-journal/export", name="reports_export_livre_journal")
@limiter.limit("10/minute")
async def export_livre_journal(
    request: Request,
    service: ReportsService = Depends(get_reports_service),
):
    """Export standard Livre Journal (accounting ledger) in CSV/Excel format."""
    denied = require_permission(request, "reports.read")
    if denied:
        return denied

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["Date", "Type / Ref", "Libellé / Partenaire", "Débit (DA)", "Crédit (DA)"])

    async def csv_chunks():
        yield output.getvalue().encode("utf-8-sig")
        async with aclosing(service.stream_livre_journal()) as batches:
            async for rows in batches:
                output.seek(0)
                output.truncate()
                for row in rows:
                    debit = Decimal(str(row["debit"] or 0))
                    credit = Decimal(str(row["credit"] or 0))
                    writer.writerow([row["tx_date"], row["tx_ref"], row["label"], f"{debit:.2f}", f"{credit:.2f}"])
                yield output.getvalue().encode("utf-8")

    return StreamingResponse(
        csv_chunks(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=livre_journal_{date.today().isoformat()}.csv"},
    )


@router.get("/reports/marge-brute/export", name="reports_export_marge_brute")
@limiter.limit("10/minute")
async def export_marge_brute(
    request: Request,
    service: ReportsService = Depends(get_reports_service),
):
    """Export product margin analysis (Gross Margin & % Margin) in CSV/Excel format."""
    denied = require_permission(request, "reports.read")
    if denied:
        return denied

    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(
        [
            "Produit Fini",
            "Quantité Vendue",
            "Chiffre d'Affaires (DA)",
            "Coût Moyen (CMP DA)",
            "Coût Total (DA)",
            "Marge Brute (DA)",
            "Taux de Marge (%)",
        ]
    )

    rows = await service.get_marge_brute_data()

    for r in rows:
        qty = Decimal(str(r["total_qty"] or 0))
        rev = Decimal(str(r["total_revenue"] or 0))
        margin = Decimal(str(r.get("total_profit") or 0))
        cogs = rev - margin
        unit_cost = (cogs / qty) if qty > Decimal("0") else Decimal(str(r["avg_cost"] or 0))
        margin_pct = (margin / rev * Decimal("100")) if rev > Decimal("0") else Decimal("0")

        writer.writerow(
            [
                r["name"],
                f"{qty:.2f}",
                f"{rev:.2f}",
                f"{unit_cost:.2f}",
                f"{cogs:.2f}",
                f"{margin:.2f}",
                f"{margin_pct:.1f}%",
            ]
        )

    output.seek(0)
    bom = "\ufeff"
    return StreamingResponse(
        iter([(bom + output.getvalue()).encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=marge_brute_{date.today().isoformat()}.csv"},
    )


# ── AGENDA & BONS / DOCUMENTS ─────────────────────────────────────────────────


def _parse_optional_bool(form: Any, key: str) -> bool | None:
    if key not in form:
        return None
    return str(form.get(key) or "").strip().lower() in ("true", "1", "on", "yes")


@router.get("/agenda", name="notes_page")
async def notes_page(request: Request):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)

    events = list_user_notes()
    today_iso = date.today().isoformat()
    agenda_summary = compute_agenda_summary(events, today_iso=today_iso)
    return templates.TemplateResponse(
        "agenda.html",
        template_context(
            request,
            events=events,
            today_iso=today_iso,
            agenda_summary=agenda_summary,
        ),
    )


@router.get("/agenda/api/summary", name="agenda_api_summary")
async def agenda_api_summary(request: Request):
    if not get_current_user(request):
        return JSONResponse({"success": False, "error": "Non authentifié"}, status_code=401)
    events = list_user_notes()
    today_iso = date.today().isoformat()
    summary = compute_agenda_summary(events, today_iso=today_iso)
    summary["today_iso"] = today_iso
    return JSONResponse({"success": True, "summary": summary})


@router.post("/agenda/api/create", name="agenda_api_create")
async def agenda_api_create(request: Request):
    if not get_current_user(request):
        return JSONResponse({"success": False, "error": "Non authentifié"}, status_code=401)
    await csrf_protect(request)

    try:
        form = await request.form()
        title = str(form.get("title", "") or "Sans titre").strip()
        content = str(form.get("content", "") or "")
        kind = str(form.get("kind", "event") or "event").strip()
        task_list = str(form.get("task_list", "Mes tâches") or "Mes tâches").strip()
        starred = _parse_optional_bool(form, "starred") or False
        subtasks = form.get("subtasks") if "subtasks" in form else None
        location = str(form.get("location", "") or "").strip()
        color = str(form.get("color", "blue") or "blue").strip()
        event_date = str(form.get("date", "") or "").strip()
        event_time = str(form.get("time", "") or "").strip()
        duration = form.get("duration")
        all_day = _parse_optional_bool(form, "all_day")
        category = str(form.get("category", "general") or "general").strip()
        priority = str(form.get("priority", "normal") or "normal").strip()
        recurrence = str(form.get("recurrence", "none") or "none").strip()
        pinned = _parse_optional_bool(form, "pinned") or False
        done = _parse_optional_bool(form, "done") or False

        event = create_user_note(
            title,
            content,
            color,
            kind=kind,
            task_list=task_list,
            starred=starred,
            subtasks=subtasks,
            date=event_date,
            time_str=event_time,
            duration=duration if duration is not None and str(duration).strip() != "" else 60,
            all_day=all_day,
            location=location,
            category=category,
            priority=priority,
            recurrence=recurrence,
            pinned=pinned,
            done=done,
        )
        return JSONResponse({"success": True, "event": event, "note": event})
    except ValueError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Failed creating agenda event")
        return JSONResponse({"success": False, "error": "Erreur interne lors de la création de l'événement."}, status_code=500)


@router.post("/agenda/api/save", name="agenda_api_save")
async def agenda_api_save(request: Request):
    if not get_current_user(request):
        return JSONResponse({"success": False, "error": "Non authentifié"}, status_code=401)
    await csrf_protect(request)

    try:
        form = await request.form()
        event_id = str(form.get("id", "") or "").strip()
        if not event_id:
            return JSONResponse({"success": False, "error": "ID d'événement manquant"}, status_code=400)

        title = str(form.get("title", "") or "").strip() if "title" in form else None
        content = str(form.get("content", "") or "") if "content" in form else None
        kind = str(form.get("kind", "") or "").strip() if "kind" in form else None
        task_list = str(form.get("task_list", "") or "").strip() if "task_list" in form else None
        starred = _parse_optional_bool(form, "starred")
        subtasks = form.get("subtasks") if "subtasks" in form else None
        location = str(form.get("location", "") or "").strip() if "location" in form else None
        color = str(form.get("color", "blue") or "blue").strip() if "color" in form else None
        pinned = _parse_optional_bool(form, "pinned")
        event_date = str(form.get("date", "") or "").strip() if "date" in form else None
        event_time = str(form.get("time", "") or "").strip() if "time" in form else None
        duration = form.get("duration") if "duration" in form else None
        all_day = _parse_optional_bool(form, "all_day")
        category = str(form.get("category", "") or "").strip() if "category" in form else None
        priority = str(form.get("priority", "") or "").strip() if "priority" in form else None
        recurrence = str(form.get("recurrence", "") or "").strip() if "recurrence" in form else None
        done = _parse_optional_bool(form, "done")

        event = save_user_note(
            event_id,
            title,
            content,
            color,
            pinned,
            kind=kind,
            task_list=task_list,
            starred=starred,
            subtasks=subtasks,
            date=event_date,
            time_str=event_time,
            duration=duration,
            all_day=all_day,
            location=location,
            category=category,
            priority=priority,
            recurrence=recurrence,
            done=done,
        )
        return JSONResponse({"success": True, "event": event, "note": event})
    except ValueError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Failed saving agenda event")
        return JSONResponse({"success": False, "error": "Erreur interne lors de l'enregistrement de l'événement."}, status_code=500)


@router.post("/agenda/api/delete", name="agenda_api_delete")
async def agenda_api_delete(request: Request):
    if not get_current_user(request):
        return JSONResponse({"success": False, "error": "Non authentifié"}, status_code=401)
    await csrf_protect(request)

    try:
        form = await request.form()
        event_id = str(form.get("id", "") or "").strip()
        if not event_id:
            return JSONResponse({"success": False, "error": "ID d'événement manquant"}, status_code=400)

        success = delete_user_note(event_id)
        return JSONResponse({"success": success})
    except Exception:
        logger.exception("Failed deleting agenda event")
        return JSONResponse({"success": False, "error": "Erreur interne lors de la suppression de l'événement."}, status_code=500)


@router.get("/sw.js", name="service_worker")
async def service_worker():
    from app.version import APP_VERSION

    sw_path = paths.static_dir / "sw.js"
    headers = {"Cache-Control": "no-cache, no-store, must-revalidate"}
    if sw_path.exists():
        try:

            def _read_sw():
                with open(sw_path, "r", encoding="utf-8") as f:
                    return f.read()

            content = await asyncio.to_thread(_read_sw)
            # Injecte la version dynamique tout en préservant le bump du CACHE_NAME statique
            content = re.sub(
                r"const CACHE_NAME = '([^']+)';",
                lambda m: f"const CACHE_NAME = 'fabouanes-v{APP_VERSION}-{m.group(1).removeprefix('fabouanes-')}';",
                content,
                count=1,
            )
            return Response(content, media_type="application/javascript", headers=headers)
        except Exception as e:
            logger.warning("Erreur lors de l'injection de version dans sw.js: %s", e)
    return FileResponse(sw_path, media_type="application/javascript", headers=headers)


@router.get("/bons/registre", name="register_browser")
@router.post("/bons/registre", name="register_draft")
async def register_browser(
    request: Request, book: str = "", sheet: int = 0, page: int = 1, compose: bool = False,
    db: AsyncSession = Depends(get_async_session),
):
    user = get_current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    if normalize_role(user.get("role")) != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="Accès réservé aux administrateurs")
    if request.method == "POST" and not (book and compose):
        raise HTTPException(status_code=400, detail="Sélectionnez un classeur")
    folder = active_folder(request)
    files = []
    selected = None
    content = None
    message = None
    status = 200
    try:
        if folder is None:
            message = "Choisissez le dossier contenant les classeurs Excel de vos clients."
        else:
            files = await asyncio.to_thread(scoped_books, folder)
            if book:
                selected = next((item for item in files if item.key == book), None)
                if selected is None:
                    raise MissingPage
                content = await asyncio.to_thread(read_page, folder / selected.name, sheet, page)
    except MissingPage:
        message, status = "Classeur ou feuille introuvable. Actualisez la liste.", 404
    except UnreadableWorkbook:
        message, status = "Classeur illisible, protégé ou trop volumineux pour l’aperçu.", 422
    except OSError:
        message, status = "Dossier ou classeur inaccessible. Vérifiez le chemin et les droits de lecture.", 503
    write_enabled = os.getenv("FAB_REGISTER_WRITE") == "1"
    inline_sale = False
    account_name = None
    editable = []
    protected = 0
    imported = {}
    balances = {}
    last_page = None
    history = None
    plan = revision = balance = None
    if write_enabled and content and not compose:
        key = link_key(folder, book)
        link = await link_for(db, key)
        if link and link["sheet"] == content.sheets[sheet]:
            account_name = await db.scalar(select(Client.name).where(Client.id == link["client_id"]))
            try:
                path = folder / selected.name
                history = await asyncio.to_thread(inspect_history, path, link["sheet"], link["history"])
                if await pending(db, key):
                    message = "Synchronisation Excel en attente. Fermez le fichier pour reprendre automatiquement."
                elif link["digest"] != history.digest:
                    balance = link["balance"]
                    try:
                        plan, revision = await grid_revision(db, key, link, history)
                    except Conflict as exc:
                        message = str(exc)
                    except (ValueError, KeyError):
                        message = "Vérifiez les produits et les montants dans Excel."
                else:
                    last_page = (history.last_row - 1) // PAGE_SIZE + 1
                    if "page" not in request.query_params and page != last_page:
                        content = await asyncio.to_thread(read_page, path, sheet, last_page)
                        page = last_page
                    protected = (await reconcile(db, key))["protected"]
                    imported = {number: (index, history.rows[index]) for index, number in
                                enumerate(history.positions[:protected]) if (page - 1) * PAGE_SIZE < number <= page * PAGE_SIZE}
                    balances = {number: history.rows[index][4] for index, number in enumerate(history.positions)
                                if (page - 1) * PAGE_SIZE < number <= page * PAGE_SIZE}
                    if page == last_page:
                        count = history.last_row - (page - 1) * PAGE_SIZE
                        content = replace(content, rows=content.rows[:count], has_next=False)
                        inline_sale = True
                    else:
                        content = replace(content, has_next=page < last_page)
                        inline_sale = bool(imported)
                    if page <= last_page and history.positions[protected - 1] < page * PAGE_SIZE:
                        editable = await active_events(db, key)
            except Conflict as exc:
                message = str(exc)
            except (OSError, MissingPage, UnreadableWorkbook):
                message = "Impossible de relire la feuille. Actualisez le classeur."
    form_context = await _preview_context(request, db) if content and (compose or inline_sale or editable) else {}
    if editable:
        catalog = {item.id: item.name for item in form_context["products"]}
        first = (page - 1) * PAGE_SIZE + 1
        form_context["grid_edits"] = editable_rows(editable, history, protected, catalog, first, page * PAGE_SIZE)
        inline_sale = inline_sale or bool(form_context["grid_edits"])
    return templates.TemplateResponse(
        "register_browser.html",
        template_context(
            request, files=files, selected=selected, content=content, message=message,
            sheet=sheet, page=page, first_row=(page - 1) * PAGE_SIZE + 1,
            compose=compose, **form_context,
            write_enabled=write_enabled, inline_sale=inline_sale, sale_day=date.today(), sale_token=str(uuid4()),
            history=history, last_page=last_page, account_name=account_name, imported=imported, balances=balances,
            plan=plan, revision=revision, balance=balance,
            register_folders=folders(), active_folder=folder,
        ),
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/bons/saisie", name="register_preview")
@router.post("/bons/saisie", name="register_preview_submit")
async def register_preview(request: Request, db: AsyncSession = Depends(get_async_session)):
    for permission in ("operations.write", "catalog.read"):
        denied = require_permission(request, permission)
        if denied:
            return denied
    if request.method == "GET":
        return RedirectResponse("/bons/registre" if normalize_role(get_current_user(request).get("role")) == ROLE_ADMIN
                                else "/bons", status_code=303)
    return templates.TemplateResponse(
        "register_preview.html",
        template_context(request, **await _preview_context(request, db)),
        headers={"Cache-Control": "no-store"},
    )


async def _preview_context(request: Request, db: AsyncSession) -> dict:
    draft = None
    error = None
    form = {}
    if request.method == "POST":
        await csrf_protect(request)
        form = await request.form()
    rows = form_rows(form)
    products = []
    if rows or request.method == "GET":
        products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price)
                                     .order_by(FinishedProduct.name))).all()
    if request.method == "POST":
        try:
            draft = preview_form(form, products)
        except ValueError as exc:
            error = str(exc)
    return {"line_rows": rows[:50], "product_aliases": product_aliases, "products": products,
            "draft": draft, "error": error}


@router.get("/pdf-reader", name="pdf_reader")
@router.get("/bons", name="bons_space")
async def pdf_reader(request: Request, db: AsyncSession = Depends(get_async_session)):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    q = str(request.query_params.get("q", "") or "").strip()
    kind = str(request.query_params.get("kind", "") or "").strip()
    selected_key = str(request.query_params.get("doc", "") or "").strip()
    legacy_file = str(request.query_params.get("file", "") or "").strip()
    if legacy_file and not selected_key:
        selected_key = f"pdf:{legacy_file}"
    documents = await list_bon_space_documents(q=q, kind=kind, db=db)
    selected = find_bon_space_document(documents, selected_key)
    missing_doc_key = selected_key if selected_key and selected is None else ""
    return templates.TemplateResponse(
        "pdf_reader.html",
        template_context(
            request,
            files=list_pdf_reader_files(),
            can_browse=normalize_role(get_current_user(request).get("role")) == ROLE_ADMIN,
            documents=documents,
            selected_doc=selected,
            missing_doc_key=missing_doc_key,
            filters={"q": q, "kind": kind},
        ),
    )


@router.post("/pdf-reader", name="pdf_reader")
@router.post("/bons", name="bons_space")
async def pdf_reader_submit(request: Request):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    await csrf_protect(request)
    form = await request.form()
    action = str(form.get("action", "upload") or "upload").strip()
    if action == "delete":
        filename = str(form.get("filename", "") or "").strip()
        if filename and delete_pdf_reader_file(filename):
            flash(request, f"PDF supprimé : {filename}", "success")
        else:
            flash(request, "Fichier introuvable.", "warning")
        return RedirectResponse("/bons", status_code=303)
    uploaded = form.get("pdf_file")
    if not uploaded or not getattr(uploaded, "filename", ""):
        flash(request, "Choisissez un fichier PDF.", "warning")
        return RedirectResponse("/bons", status_code=303)
    try:
        filename = save_pdf_reader_upload(uploaded)
    except ValueError as exc:
        flash(request, str(exc), "danger" if "acceptes" in str(exc) else "warning")
        return RedirectResponse("/bons", status_code=303)
    flash(request, f"PDF ajouté : {filename}", "success")
    return RedirectResponse(f"/bons?doc=pdf:{quote(filename)}", status_code=303)


@router.get("/pdf-reader/file/{filename:path}", name="pdf_reader_file")
@router.get("/bons/file/{filename:path}", name="bons_pdf_file")
async def pdf_reader_file(request: Request, filename: str):
    if not get_current_user(request):
        return RedirectResponse("/login", status_code=303)
    path = get_pdf_reader_file_path(filename)
    if not path:
        return JSONResponse({"error": "Not found"}, status_code=404)
    return FileResponse(path, media_type="application/pdf")


# ── MISES À JOUR GITHUB OFFICIELLES (ADMIN UNIQUEMENT) ────────────────────────


def _require_admin_user(request: Request):
    user = get_current_user(request)
    if not user:
        return None, JSONResponse({"success": False, "error": "Non authentifié"}, status_code=401)
    if str(user.get("role") or "").strip().lower() != "admin":
        return None, JSONResponse({"success": False, "error": "Accès réservé à l'administrateur."}, status_code=403)
    return user, None


@router.get("/updates/api/check", name="updates_api_check")
async def updates_api_check(request: Request):
    _, err = _require_admin_user(request)
    if err is not None:
        return err
    from app.modules.admin.update_service import check_for_updates

    force = str(request.query_params.get("force", "")).strip().lower() in ("1", "true", "yes")
    status_data = await asyncio.to_thread(check_for_updates, force=force)
    return JSONResponse({"success": True, **status_data})


@router.post("/updates/api/apply", name="updates_api_apply")
async def updates_api_apply(request: Request):
    _, err = _require_admin_user(request)
    if err is not None:
        return err
    await csrf_protect(request)
    from app.modules.admin.update_service import UpdateConflictError, UpdateError, apply_github_update

    try:
        result = await asyncio.to_thread(apply_github_update)
        return JSONResponse(result)
    except UpdateConflictError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=409)
    except UpdateError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)
    except Exception:
        logger.exception("Failed applying GitHub update")
        return JSONResponse(
            {"success": False, "error": "Erreur interne lors de la mise à jour."},
            status_code=500,
        )

