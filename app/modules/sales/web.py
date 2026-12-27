from __future__ import annotations

from itertools import zip_longest

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select
from starlette.datastructures import FormData

from app.core.async_db import get_async_session
from app.core.uow import rollback_request
from app.core.exceptions import get_friendly_error_message
from app.core.exceptions import ValidationError as SaleValidationError
from app.core.models import Client
from app.core.permissions import PERMISSION_OPERATIONS_DELETE, PERMISSION_OPERATIONS_READ, PERMISSION_OPERATIONS_WRITE
from app.core.request_state import set_state_value
from app.modules.payments.repository import attach_client_balances
from app.modules.sales.schemas import SaleFormSchema
from app.modules.sales.service import SalesService
from app.web.deps import csrf_protect, flash, require_permission, template_context, templates, wants_print_after_submit

router = APIRouter(tags=["sales"])

SALES_FILTER_URL = "/operations?type=sale"
NEW_SALE_URL = "/operations/sales/new"


@router.get("/sales", name="sales")
async def sales_page(request: Request) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_READ)
    if denied:
        return denied
    return RedirectResponse(SALES_FILTER_URL, status_code=303)


@router.post("/sales", name="sales")
async def sales_submit(request: Request, db: AsyncSession = Depends(get_async_session)) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)

    service = SalesService(db)
    try:
        schema = SaleFormSchema.model_validate(form)
        created = await service.create_sale_from_form(schema)
        flash(request, "Vente enregistrée avec bénéfice estimé.", "success")
        if wants_print_after_submit():
            return RedirectResponse(f"/print/{created['print_doc_type']}/{created['print_item_id']}", status_code=303)
    except Exception as exc:
        await rollback_request(db)
        errors = (
            [err["msg"] for err in exc.errors()]
            if isinstance(exc, ValidationError)
            else [get_friendly_error_message(exc)]
        )
        flash(request, f"Erreur : {', '.join(errors)}", "danger")
    return RedirectResponse(SALES_FILTER_URL, status_code=303)


@router.get("/sales/new", name="compat_new_sale")
async def compat_new_sale_page(request: Request) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    return RedirectResponse(NEW_SALE_URL, status_code=303)


@router.get("/operations/sales/new", name="new_sale")
async def new_sale_page(request: Request) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    return RedirectResponse("/operations/new?mode=vente", status_code=303)


def _submitted_sale(form: FormData) -> dict:
    fields = ("client_id", "sale_type", "sale_date", "notes", "print_after", "allow_overlimit")
    submitted = {field: str(form.get(field, "")) for field in fields}
    columns = ("item_key", "quantity", "unit", "unit_price", "custom_item_name")
    values = [form.getlist(field + "[]") or form.getlist(field) for field in columns]
    lines = [dict(zip(columns, map(str, row))) for row in zip_longest(*values, fillvalue="")]
    return {**submitted, "mode": "vente", "lines": lines}


@router.post("/operations/sales/new", name="new_sale")
@router.post("/sales/new", name="compat_new_sale_submit")
async def new_sale_submit(request: Request, db: AsyncSession = Depends(get_async_session)) -> Response:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)

    service = SalesService(db)
    try:
        schema = SaleFormSchema.model_validate(form)
        created = await service.create_sale_from_form(schema)
        flash(request, "Vente enregistrée avec bénéfice estimé.", "success")
        if wants_print_after_submit():
            return RedirectResponse(f"/print/{created['print_doc_type']}/{created['print_item_id']}", status_code=303)
        return RedirectResponse(SALES_FILTER_URL, status_code=303)
    except (ValidationError, SaleValidationError) as exc:
        from app.modules.accounting.web import new_operation_context

        await rollback_request(db)
        context = await new_operation_context(db, "vente")
        context["submitted"] = _submitted_sale(form)
        context["errors"] = {"form": get_friendly_error_message(exc)}
        return templates.TemplateResponse("operation_new.html", template_context(request, **context), status_code=422)
    except Exception as exc:
        await rollback_request(db)
        flash(request, f"Erreur : {get_friendly_error_message(exc)}", "danger")
        return RedirectResponse(NEW_SALE_URL, status_code=303)


@router.get("/sales/document/{document_id}/edit", name="compat_edit_sale_document")
async def compat_edit_sale_document_page(request: Request, document_id: int) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    return RedirectResponse(f"/operations/sales/document/{document_id}/edit", status_code=303)


@router.get("/operations/sales/document/{document_id}/edit", name="edit_sale_document")
async def edit_sale_document_page(request: Request, document_id: int, db: AsyncSession = Depends(get_async_session)) -> Response:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied

    service = SalesService(db)
    context = await service.get_sale_document_context(document_id)
    if not context:
        flash(request, "Facture introuvable.", "danger")
        return RedirectResponse(SALES_FILTER_URL, status_code=303)

    form_context = await service.sale_form_context()
    form_context.update(context)

    # Fetch clients list for dropdown
    stmt = select(Client).order_by(Client.name)
    res = await db.execute(stmt)
    form_context["clients"] = [c.model_dump() for c in res.scalars().all()]
    await attach_client_balances(db, form_context["clients"])

    return templates.TemplateResponse("sale_edit.html", template_context(request, **form_context))


@router.post("/operations/sales/document/{document_id}/edit", name="edit_sale_document")
@router.post("/sales/document/{document_id}/edit", name="compat_edit_sale_document_submit")
async def edit_sale_document_submit(request: Request, document_id: int, db: AsyncSession = Depends(get_async_session)) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)

    service = SalesService(db)
    try:
        schema = SaleFormSchema.model_validate(form)
        await service.edit_sale_document_from_form(document_id, schema)
        flash(request, "Facture modifiée.", "success")
    except Exception as exc:
        await rollback_request(db)
        errors = (
            [err["msg"] for err in exc.errors()]
            if isinstance(exc, ValidationError)
            else [get_friendly_error_message(exc)]
        )
        flash(request, f"Erreur : {', '.join(errors)}", "danger")
        return RedirectResponse(str(request.url), status_code=303)
    return RedirectResponse(SALES_FILTER_URL, status_code=303)


@router.get("/sales/{kind}/{row_id}/edit", name="compat_edit_sale")
async def compat_edit_sale_page(request: Request, kind: str, row_id: int) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    return RedirectResponse(f"/operations/sales/{kind}/{row_id}/edit", status_code=303)


@router.get("/operations/sales/{kind}/{row_id}/edit", name="edit_sale")
async def edit_sale_page(request: Request, kind: str, row_id: int, db: AsyncSession = Depends(get_async_session)) -> Response:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied

    service = SalesService(db)
    context = await service.get_sale_edit_context(kind, row_id)
    if not context:
        flash(request, "Vente introuvable.", "danger")
        return RedirectResponse(SALES_FILTER_URL, status_code=303)
    if context.get("redirect_document_id"):
        return RedirectResponse(f"/operations/sales/document/{context['redirect_document_id']}/edit", status_code=303)

    form_context = await service.sale_form_context()
    form_context.update(context)

    # Fetch clients
    stmt = select(Client).order_by(Client.name)
    res = await db.execute(stmt)
    form_context["clients"] = [c.model_dump() for c in res.scalars().all()]
    await attach_client_balances(db, form_context["clients"])

    return templates.TemplateResponse("sale_edit.html", template_context(request, **form_context))


@router.post("/operations/sales/{kind}/{row_id}/edit", name="edit_sale")
@router.post("/sales/{kind}/{row_id}/edit", name="compat_edit_sale_submit")
async def edit_sale_submit(request: Request, kind: str, row_id: int, db: AsyncSession = Depends(get_async_session)) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)

    service = SalesService(db)
    try:
        schema = SaleFormSchema.model_validate(form)
        await service.edit_single_sale_from_form(kind, row_id, schema)
        flash(request, "Vente modifiée.", "success")
    except Exception as exc:
        await rollback_request(db)
        errors = (
            [err["msg"] for err in exc.errors()]
            if isinstance(exc, ValidationError)
            else [get_friendly_error_message(exc)]
        )
        flash(request, f"Erreur : {', '.join(errors)}", "danger")
        return RedirectResponse(str(request.url), status_code=303)
    return RedirectResponse(SALES_FILTER_URL, status_code=303)


@router.post("/operations/sales/{kind}/{row_id}/delete", name="delete_sale")
@router.post("/sales/{kind}/{row_id}/delete", name="compat_delete_sale")
async def delete_sale(request: Request, kind: str, row_id: int, db: AsyncSession = Depends(get_async_session)) -> RedirectResponse:
    denied = require_permission(request, PERMISSION_OPERATIONS_DELETE)
    if denied:
        return denied
    await csrf_protect(request)

    service = SalesService(db)
    if await service.delete_sale_by_id(kind, row_id):
        flash(request, "Vente supprimée et stock corrigé.", "success")
    else:
        flash(request, "Vente introuvable.", "danger")
    return RedirectResponse(SALES_FILTER_URL, status_code=303)
