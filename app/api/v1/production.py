from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request
from app.utils.pagination import api_pagination
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import api_error, api_success, require_api_user
from app.api.v1._common import add_cache_headers, json_response, payload_to_form_data, production_payload
from app.core.async_db import get_async_session
from app.core.models import ProductionBatchItem
from app.modules.production.repository import recipe_detail
from app.core.permissions import PERMISSION_PRODUCTION_DELETE, PERMISSION_PRODUCTION_READ, PERMISSION_PRODUCTION_WRITE
from app.modules.production.schemas import ProductionCreateSchema
from app.modules.catalog.repository import list_production_batches, list_recipes
from app.modules.production.service import create_production_from_form, delete_production_by_id

router = APIRouter(prefix="/api/v1", tags=["production"])


@router.get("/production-batches")
async def api_get_production_batches(request: Request, db: AsyncSession = Depends(get_async_session)):
    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_READ)
    page, page_size = api_pagination(request.query_params)
    rows, total = await list_production_batches(
        search=request.query_params.get("q"),
        date_from=request.query_params.get("date_from"),
        date_to=request.query_params.get("date_to"),
        page=page,
        page_size=page_size,
        db=db,
    )
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=30)
    return response


@router.post("/production-batches", status_code=201)
async def api_create_production_batch(
    request: Request, payload: ProductionCreateSchema, db: AsyncSession = Depends(get_async_session)
):
    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_WRITE)

    data_dict = payload.model_dump(by_alias=True, exclude={"items"})
    lines = payload.items or []
    data_dict["raw_material_id[]"] = [line.raw_material_id for line in lines]
    data_dict["quantity[]"] = [line.quantity for line in lines]

    form_data = payload_to_form_data(data_dict)

    try:
        result = await create_production_from_form(form_data, db=db)
    except ValueError as e:
        api_error("invalid_value", str(e), 400)

    batch = await production_payload(result["batch_id"], db=db)
    return json_response(api_success({"batch": batch, "recipe_id": result["recipe_id"]}, status_code=201))


@router.get("/production-batches/{batch_id}")
async def api_get_production_batch_detail(
    request: Request, batch_id: int, db: AsyncSession = Depends(get_async_session)
):
    import asyncio

    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_READ)
    batch = await production_payload(batch_id, db=db)
    if not batch:
        api_error("not_found", "Production introuvable.", 404)
    stmt = select(ProductionBatchItem).where(ProductionBatchItem.batch_id == batch_id).order_by(ProductionBatchItem.id)
    res = await db.execute(stmt)
    items = res.scalars().all()
    payload = dict(batch)
    payload["items"] = [item.model_dump() for item in items]
    res_data = api_success(payload)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=30)
    return response


@router.delete("/production-batches/{batch_id}")
async def api_delete_production_batch(request: Request, batch_id: int, db: AsyncSession = Depends(get_async_session)):
    import asyncio

    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_DELETE)
    batch = await production_payload(batch_id, db=db)
    if not batch:
        api_error("not_found", "Production introuvable.", 404)
    success = await delete_production_by_id(batch_id, db=db)
    if not success:
        api_error("conflict", "Suppression impossible.", 409)
    return json_response(api_success({"deleted": True}))


@router.get("/recipes")
async def api_recipes(request: Request, db: AsyncSession = Depends(get_async_session)):
    import asyncio

    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_READ)
    page, page_size = api_pagination(request.query_params)
    rows, total = await list_recipes(page=page, page_size=page_size, db=db)
    meta = {"page": page, "page_size": page_size, "returned": len(rows), "total": total}
    res_data = api_success(rows, meta)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=30)
    return response


@router.get("/recipes/{recipe_id}")
async def api_recipe_detail(request: Request, recipe_id: int, db: AsyncSession = Depends(get_async_session)):
    import asyncio

    await asyncio.to_thread(require_api_user, request, PERMISSION_PRODUCTION_READ)
    payload = await recipe_detail(recipe_id, db)
    if payload is None:
        api_error("not_found", "Recette introuvable.", 404)
    res_data = api_success(payload)
    response = json_response(res_data)
    add_cache_headers(request, response, res_data, max_age=30)
    return response
