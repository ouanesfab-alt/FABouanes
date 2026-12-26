# -*- coding: utf-8 -*-
"""Web routes module for Production domain."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.permissions import PERMISSION_PRODUCTION_DELETE, PERMISSION_PRODUCTION_READ, PERMISSION_PRODUCTION_WRITE
from app.core.request_state import set_state_value
from app.core.uow import rollback_request
from app.modules.catalog.schemas import parse_decimal
from app.modules.production.repository import recipe_detail
from app.modules.production.schemas import ProductionBatchCreate
from app.modules.production.service import (
    create_production_from_form,
    delete_production_by_id,
    new_production_context,
    productions_context,
    update_production_notes,
)
from app.web.deps import csrf_protect, flash, require_permission, template_context, templates, wants_print_after_submit

router = APIRouter()


def parse_production_form(form) -> dict:
    finished_id_str = form.get("finished_product_id")
    finished_product_id = int(finished_id_str) if finished_id_str else None

    output_qty_str = form.get("output_quantity")
    try:
        output_quantity = parse_decimal(output_qty_str) if output_qty_str else None
    except Exception:
        output_quantity = None

    production_date = form.get("production_date")
    notes = form.get("notes")

    raw_ids = form.getlist("raw_material_id[]")
    quantities = form.getlist("quantity[]")

    items = []
    for r_id, qty in zip(raw_ids, quantities, strict=True):
        if r_id or qty:
            try:
                items.append({
                    "raw_material_id": int(r_id) if r_id else None,
                    "quantity": parse_decimal(qty) if qty else None,
                })
            except Exception:
                items.append({"raw_material_id": r_id, "quantity": qty})

    return {
        "finished_product_id": finished_product_id,
        "output_quantity": output_quantity,
        "production_date": production_date,
        "notes": notes,
        "items": items,
    }


@router.get("/production", name="production")
async def production_page(request: Request, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_READ)
    if denied:
        return denied
    return templates.TemplateResponse(
        "production.html",
        template_context(request, **await productions_context(request.query_params, db=db)),
    )


@router.post("/production", name="production")
async def production_submit(request: Request, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)
    try:
        parsed = parse_production_form(form)
        ProductionBatchCreate.model_validate(parsed)
        await create_production_from_form(form, db=db)
        flash(request, "Production multi-matières enregistrée avec coût de revient.", "success")
    except Exception as exc:
        await rollback_request(db)
        from app.core.exceptions import get_friendly_error_message

        errors = (
            [err["msg"] for err in exc.errors()]
            if isinstance(exc, ValidationError)
            else [get_friendly_error_message(exc)]
        )
        flash(request, f"Erreur : {', '.join(errors)}", "danger")
    return RedirectResponse("/production", status_code=303)


@router.get("/production/recipes/{recipe_id}", name="production_recipe")
async def production_recipe(request: Request, recipe_id: int, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_READ)
    if denied:
        return denied
    recipe = await recipe_detail(recipe_id, db)
    if recipe is None:
        return JSONResponse({"success": False}, status_code=404)
    data = {
        "name": recipe["name"],
        "finished_product_id": recipe["finished_product_id"],
        "items": [
            {"raw_material_id": line["raw_material_id"], "quantity": str(line["quantity"])}
            for line in recipe["items"]
        ],
    }
    return JSONResponse({"success": True, "data": data}, headers={"Cache-Control": "no-store"})


@router.get("/production/new", name="new_production")
async def new_production_page(request: Request, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_WRITE)
    if denied:
        return denied
    return templates.TemplateResponse(
        "production_new.html",
        template_context(request, **await new_production_context(db=db)),
    )


@router.post("/production/new", name="new_production")
async def new_production_submit(request: Request, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    set_state_value("submitted_form", form)
    try:
        parsed = parse_production_form(form)
        ProductionBatchCreate.model_validate(parsed)
        result = await create_production_from_form(form, db=db)
        if result["recipe_id"]:
            flash(
                request,
                f"Production enregistrée. Recette sauvegardée ({result['recipe_label']}). Reste théorique : {result['remainder']:.2f} kg.",
                "success",
            )
        else:
            flash(
                request,
                f"Production enregistrée avec recette et coût de revient. Reste théorique : {result['remainder']:.2f} kg.",
                "success",
            )
        if wants_print_after_submit():
            return RedirectResponse(f"/print/production/{result['batch_id']}", status_code=303)
        return RedirectResponse("/production", status_code=303)
    except Exception as exc:
        await rollback_request(db)
        from app.core.exceptions import get_friendly_error_message

        errors = (
            [err["msg"] for err in exc.errors()]
            if isinstance(exc, ValidationError)
            else [get_friendly_error_message(exc)]
        )
        flash(request, f"Erreur : {', '.join(errors)}", "danger")
        return RedirectResponse("/production/new", status_code=303)


@router.post("/production/{batch_id}/delete", name="delete_production")
async def delete_production(request: Request, batch_id: int, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_DELETE)
    if denied:
        return denied
    await csrf_protect(request)
    if await delete_production_by_id(batch_id, db=db):
        flash(request, "Production supprimée et stock corrigé.", "success")
    else:
        flash(request, "Impossible de supprimer cette production.", "danger")
    return RedirectResponse("/production", status_code=303)


@router.post("/production/edit-notes", name="edit_production_notes")
@router.post("/production/notes")
async def edit_production_notes(request: Request, db: AsyncSession = Depends(get_async_session)):
    denied = require_permission(request, PERMISSION_PRODUCTION_WRITE)
    if denied:
        return denied
    await csrf_protect(request)
    form = await request.form()
    try:
        batch_id = int(str(form.get("batch_id", "") or "0"))
    except ValueError:
        batch_id = 0
    try:
        await update_production_notes(
            batch_id=batch_id,
            production_date=str(form.get("production_date", "") or "").strip(),
            notes=str(form.get("notes", "") or "").strip(),
            db=db,
        )
        flash(request, "Notes de production mises à jour.", "success")
    except Exception as exc:
        await rollback_request(db)
        from app.core.exceptions import get_friendly_error_message

        flash(request, get_friendly_error_message(exc), "danger")
    return RedirectResponse("/production", status_code=303)
