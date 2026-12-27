# -*- coding: utf-8 -*-
"""Repository module for Production domain."""

from __future__ import annotations

from datetime import date

from sqlmodel import col
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_sessionmaker
from app.core.base_repository import AsyncRepository
from app.core.models import (
    FinishedProduct,
    ProductionBatch,
    ProductionBatchItem,
    RawMaterial,
    SavedRecipe,
    SavedRecipeItem,
)
from app.core.uow import unit_of_work
from app.modules.catalog.repository import load_saved_recipes
from app.utils.pagination import pagination_context, parse_pagination


class ProductionBatchRepository(AsyncRepository[ProductionBatch]):
    """Asynchronous repository for ProductionBatch entities."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, ProductionBatch)

    async def list_page_context(self, args: dict | None = None) -> dict:
        return await _list_production_page_context_impl(args, self.session)

    async def get_form_context(self) -> dict:
        return await _production_form_context_impl(self.session)


class ProductionBatchItemRepository(AsyncRepository[ProductionBatchItem]):
    """Asynchronous repository for ProductionBatchItem entities."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, ProductionBatchItem)

    async def get_items_for_batches(self, batch_ids: list[int]):
        if not batch_ids:
            return []
        items_stmt = (
            select(
                ProductionBatchItem.batch_id,
                ProductionBatchItem.quantity,
                RawMaterial.name,
                RawMaterial.unit,
            )
            .join(RawMaterial, RawMaterial.id == ProductionBatchItem.raw_material_id)
            .where(col(ProductionBatchItem.batch_id).in_(batch_ids))
            .order_by(ProductionBatchItem.batch_id, ProductionBatchItem.id)
        )
        items_res = await self.session.execute(items_stmt)
        return items_res.all()


async def list_production_page_context(args=None, db: AsyncSession | None = None):
    async with unit_of_work(db, session_factory=get_async_sessionmaker) as session:
        return await ProductionBatchRepository(session).list_page_context(args)


async def _list_production_page_context_impl(args, db: AsyncSession):
    args = args or {}
    page, page_size, offset = parse_pagination(args)
    q = str(args.get("q", "") or "").strip()
    production_date = str(args.get("date", "") or "").strip()
    production_date_obj = None
    if production_date:
        try:
            production_date_obj = date.fromisoformat(production_date)
        except ValueError:
            production_date_obj = None

    stmt = select(ProductionBatch, col(FinishedProduct.name).label("finished_name")).join(
        FinishedProduct, FinishedProduct.id == ProductionBatch.finished_product_id
    )

    if q:
        stmt = stmt.where(
            func.lower(func.concat(FinishedProduct.name, " ", func.coalesce(ProductionBatch.notes, ""))).like(
                f"%{q.lower()}%"
            )
        )
    if production_date_obj:
        stmt = stmt.where(ProductionBatch.production_date == production_date_obj)

    stmt = stmt.order_by(col(ProductionBatch.id).desc())

    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total_res = await db.execute(count_stmt)
    total = total_res.scalar_one_or_none() or 0

    stmt = stmt.offset(offset).limit(page_size)
    batches_res = await db.execute(stmt)
    batches_rows = batches_res.all()
    batches = []
    batch_ids = []
    for row in batches_rows:
        dct = row[0].model_dump()
        dct["finished_name"] = row.finished_name
        batches.append(dct)
        batch_ids.append(dct["id"])

    recipe_by_batch: dict[int, list[str]] = {batch_id: [] for batch_id in batch_ids}
    if batch_ids:
        items = await ProductionBatchItemRepository(db).get_items_for_batches(batch_ids)
        for item in items:
            recipe_by_batch.setdefault(int(item.batch_id), []).append(f"{item.name} {item.quantity} {item.unit}")

    production_rows = []
    for batch in batches:
        row = dict(batch)
        row["recipe_text"] = " + ".join(recipe_by_batch.get(int(batch["id"]), []))
        production_rows.append(row)

    return {
        "productions": production_rows,
        "filters": {"q": q, "date": production_date},
        "pagination": pagination_context("production", args, total=total, page=page, page_size=page_size),
    }


async def recipe_detail(recipe_id: int, db: AsyncSession) -> dict | None:
    recipe = await db.get(SavedRecipe, recipe_id)
    if recipe is None:
        return None
    statement = (
        select(SavedRecipeItem)
        .where(SavedRecipeItem.recipe_id == recipe_id)
        .order_by(SavedRecipeItem.position, SavedRecipeItem.id)
    )
    items = (await db.execute(statement)).scalars().all()
    return {**recipe.model_dump(), "items": [item.model_dump() for item in items]}


async def production_form_context(db: AsyncSession | None = None):
    async with unit_of_work(db, session_factory=get_async_sessionmaker) as session:
        return await ProductionBatchRepository(session).get_form_context()


async def _production_form_context_impl(db: AsyncSession):

    raw_res = await db.execute(select(RawMaterial).order_by(RawMaterial.name))
    raw_materials = [r.model_dump() for r in raw_res.scalars().all()]

    prod_res = await db.execute(select(FinishedProduct).order_by(FinishedProduct.name))
    products = [p.model_dump() for p in prod_res.scalars().all()]

    recipes = await load_saved_recipes(db=db)
    return {
        "raw_materials": raw_materials,
        "raw_materials_json": raw_materials,
        "products": products,
        "recipes": recipes,
    }
