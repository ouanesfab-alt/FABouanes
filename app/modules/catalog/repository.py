from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List

from sqlmodel import col
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import Numeric, case, cast, delete, func, literal, or_, select, union_all

from app.core.base_repository import AsyncRepository
from app.core.uow import unit_of_work
from app.core.models import (
    FinishedProduct,
    ProductionBatch,
    ProductionBatchItem,
    Purchase,
    RawMaterial,
    RawSale,
    Sale,
    SavedRecipe,
    SavedRecipeItem,
    StockMovement,
    Supplier,
)
from app.utils.pagination import MAX_PAGE_SIZE


def _parse_iso_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _qty_in_kg_expr(unit_col, qty_col):
    unit_lower = func.lower(func.trim(func.coalesce(unit_col, "kg")))
    extracted = func.nullif(func.substring(func.coalesce(unit_col, ""), r"([0-9]+(?:\.[0-9]+)?)"), "")
    sac_capacity_num = func.coalesce(func.nullif(cast(extracted, Numeric), 0), 50)
    return case(
        (unit_lower.like("sac%"), qty_col * sac_capacity_num),
        (unit_lower.in_(["qt", "quintal"]), qty_col * 100),
        (unit_lower.in_(["t", "ton", "tonne", "tonnes"]), qty_col * 1000),
        else_=qty_col,
    )


class RawMaterialRepository(AsyncRepository[RawMaterial]):
    """Asynchronous repository for RawMaterial model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, RawMaterial)

    async def get_by_id(self, material_id: int) -> RawMaterial | None:
        return await self.get(material_id)

    async def get_all_ordered(self) -> List[RawMaterial]:
        statement = select(RawMaterial).order_by(RawMaterial.name)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def is_linked(self, material_id: int) -> bool:
        """Check if raw material is linked to purchases, raw sales, production batch items, or saved recipes."""
        stmt1 = select(literal(1)).where(Purchase.raw_material_id == material_id)
        stmt2 = select(literal(1)).where(RawSale.raw_material_id == material_id)
        stmt3 = select(literal(1)).where(ProductionBatchItem.raw_material_id == material_id)
        stmt4 = select(literal(1)).where(SavedRecipeItem.raw_material_id == material_id)
        union_stmt = union_all(stmt1, stmt2, stmt3, stmt4).limit(1)
        result = await self.session.execute(union_stmt)
        return result.first() is not None

    async def get_30d_velocities(self, cutoff_date_str: str) -> Dict[int, float]:
        """Calculate 30-day consumption velocity for raw materials."""
        cutoff_date = date.fromisoformat(cutoff_date_str) if isinstance(cutoff_date_str, str) else cutoff_date_str
        qty_expr = _qty_in_kg_expr(RawSale.unit, RawSale.quantity)

        stmt_sales = select(RawSale.raw_material_id, qty_expr.label("qty")).where(RawSale.sale_date >= cutoff_date)

        stmt_prod = (
            select(ProductionBatchItem.raw_material_id, col(ProductionBatchItem.quantity).label("qty"))
            .select_from(ProductionBatchItem)
            .join(ProductionBatch, ProductionBatch.id == ProductionBatchItem.batch_id)
            .where(ProductionBatch.production_date >= cutoff_date)
        )

        source_q = union_all(stmt_sales, stmt_prod).subquery("source")

        consumed_q = (
            select(source_q.c.raw_material_id, func.sum(source_q.c.qty).label("consumed_30d")).group_by(
                source_q.c.raw_material_id
            )
        ).subquery("c")

        stmt = (
            select(RawMaterial.id, func.coalesce(consumed_q.c.consumed_30d, 0).label("consumed_30d"))
            .select_from(RawMaterial)
            .join(consumed_q, consumed_q.c.raw_material_id == RawMaterial.id, isouter=True)
        )

        result = await self.session.execute(stmt)
        return {row.id: float(row.consumed_30d) / 30.0 for row in result.all()}


class FinishedProductRepository(AsyncRepository[FinishedProduct]):
    """Asynchronous repository for FinishedProduct model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, FinishedProduct)

    async def get_by_id(self, product_id: int) -> FinishedProduct | None:
        return await self.get(product_id)

    async def get_all_ordered(self) -> List[FinishedProduct]:
        statement = select(FinishedProduct).order_by(FinishedProduct.name)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def is_linked(self, product_id: int) -> bool:
        """Check if finished product is linked to sales, production batches, purchases, or saved recipes."""
        stmt1 = select(literal(1)).where(Sale.finished_product_id == product_id)
        stmt2 = select(literal(1)).where(ProductionBatch.finished_product_id == product_id)
        stmt3 = select(literal(1)).where(Purchase.finished_product_id == product_id)
        stmt4 = select(literal(1)).where(SavedRecipe.finished_product_id == product_id)
        union_stmt = union_all(stmt1, stmt2, stmt3, stmt4).limit(1)
        result = await self.session.execute(union_stmt)
        return result.first() is not None

    async def get_30d_velocities(self, cutoff_date_str: str) -> Dict[int, float]:
        """Calculate 30-day sales velocity (in kg/day) for finished products."""
        cutoff_date = date.fromisoformat(cutoff_date_str) if isinstance(cutoff_date_str, str) else cutoff_date_str
        qty_expr = _qty_in_kg_expr(Sale.unit, Sale.quantity)
        sold_q = (
            select(Sale.finished_product_id, func.sum(qty_expr).label("sold_30d"))
            .where(Sale.sale_date >= cutoff_date)
            .group_by(Sale.finished_product_id)
        ).subquery("s")

        stmt = (
            select(FinishedProduct.id, func.coalesce(sold_q.c.sold_30d, 0).label("sold_30d"))
            .select_from(FinishedProduct)
            .join(sold_q, sold_q.c.finished_product_id == FinishedProduct.id, isouter=True)
        )
        result = await self.session.execute(stmt)
        return {row.id: float(row.sold_30d) / 30.0 for row in result.all()}


class SavedRecipeRepository(AsyncRepository[SavedRecipe]):
    """Asynchronous repository for SavedRecipe model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, SavedRecipe)

    async def get_all_with_products(self) -> List[Dict[str, Any]]:
        """Fetch all recipes joined with product names."""
        stmt = (
            select(
                SavedRecipe.id,
                SavedRecipe.finished_product_id,
                SavedRecipe.name,
                func.coalesce(SavedRecipe.notes, "").label("notes"),
                SavedRecipe.created_at,
                col(FinishedProduct.name).label("finished_name"),
            )
            .select_from(SavedRecipe)
            .join(FinishedProduct, FinishedProduct.id == SavedRecipe.finished_product_id)
            .order_by(FinishedProduct.name, SavedRecipe.name)
        )
        result = await self.session.execute(stmt)
        return [dict(row._mapping) for row in result.fetchall()]

    async def get_recipe_items(self) -> List[Dict[str, Any]]:
        """Fetch all recipe items joined with raw material names/stock/units."""
        stmt = (
            select(
                SavedRecipeItem.recipe_id,
                SavedRecipeItem.raw_material_id,
                SavedRecipeItem.quantity,
                SavedRecipeItem.position,
                col(RawMaterial.name).label("material_name"),
                RawMaterial.stock_qty,
                RawMaterial.unit,
            )
            .select_from(SavedRecipeItem)
            .join(RawMaterial, RawMaterial.id == SavedRecipeItem.raw_material_id)
            .order_by(SavedRecipeItem.recipe_id, SavedRecipeItem.position, SavedRecipeItem.id)
        )
        result = await self.session.execute(stmt)
        return [dict(row._mapping) for row in result.fetchall()]

    async def find_by_product_and_name(self, product_id: int, name: str) -> SavedRecipe | None:
        statement = select(SavedRecipe).where(
            SavedRecipe.finished_product_id == product_id, func.lower(SavedRecipe.name) == name.strip().lower()
        )
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def delete_recipe_items(self, recipe_id: int) -> None:
        stmt = delete(SavedRecipeItem).where(SavedRecipeItem.recipe_id == recipe_id)
        await self.session.execute(stmt)

    async def add_recipe_item(self, recipe_item: SavedRecipeItem) -> SavedRecipeItem:
        self.session.add(recipe_item)
        return recipe_item


async def load_saved_recipes(db: AsyncSession | None = None) -> list[dict[str, Any]]:
    async with unit_of_work(db) as session:
        return await _load_saved_recipes_impl(session)


async def _load_saved_recipes_impl(db: AsyncSession) -> list[dict[str, Any]]:
    repo = SavedRecipeRepository(db)
    recipes = await repo.get_all_with_products()
    if not recipes:
        return []

    item_rows = await repo.get_recipe_items()
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in item_rows:
        grouped[int(row["recipe_id"])].append(
            {
                "raw_material_id": int(row["raw_material_id"]),
                "quantity": float(row["quantity"]),
                "material_name": row["material_name"],
                "stock_qty": float(row["stock_qty"]),
                "unit": row["unit"],
            }
        )
    for recipe in recipes:
        recipe["items"] = grouped.get(int(recipe["id"]), [])
    return recipes


# --- Stock Movement and List Queries (migrated from stock_repository) ---


async def insert_stock_movement(
    item_kind: str,
    item_id: int,
    direction: str,
    quantity: Decimal | float,
    unit: str,
    stock_before: Decimal | float,
    stock_after: Decimal | float,
    reason: str,
    reference_type: str,
    reference_id: int | None,
    username: str,
    db: AsyncSession | None = None,
) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _insert_stock_movement_impl(
            item_kind,
            item_id,
            direction,
            quantity,
            unit,
            stock_before,
            stock_after,
            reason,
            reference_type,
            reference_id,
            username,
            session,
        )


async def _insert_stock_movement_impl(
    item_kind: str,
    item_id: int,
    direction: str,
    quantity: Decimal | float,
    unit: str,
    stock_before: Decimal | float,
    stock_after: Decimal | float,
    reason: str,
    reference_type: str,
    reference_id: int | None,
    username: str,
    db: AsyncSession,
) -> None:
    movement = StockMovement(
        item_kind=item_kind,
        item_id=int(item_id),
        direction=direction,
        quantity=Decimal(str(quantity)),
        unit=unit,
        stock_before=Decimal(str(stock_before)),
        stock_after=Decimal(str(stock_after)),
        reason=reason,
        reference_type=reference_type,
        reference_id=reference_id,
        created_by_username=username,
    )
    db.add(movement)


async def list_raw_materials(
    search: str | None = None,
    status: str | None = None,
    page: int = 1,
    page_size: int = 25,
    db: AsyncSession | None = None,
) -> tuple[list[dict], int]:
    async with unit_of_work(db) as session:
        return await _list_raw_materials_impl(search, status, page, page_size, session)


async def _list_raw_materials_impl(
    search: str | None,
    status: str | None,
    page: int,
    page_size: int,
    db: AsyncSession,
) -> tuple[list[dict], int]:
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    stmt = select(
        *RawMaterial.__table__.columns,
        case(
            (
                RawMaterial.stock_qty
                <= func.coalesce(func.nullif(RawMaterial.threshold_qty, 0), RawMaterial.alert_threshold),
                1,
            ),
            else_=0,
        ).label("is_low_stock"),
        literal("raw").label("item_type"),
    )
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(or_(col(RawMaterial.name).ilike(search_filter), col(RawMaterial.unit).ilike(search_filter)))
    if status == "low":
        stmt = stmt.where(
            RawMaterial.stock_qty
            <= func.coalesce(func.nullif(RawMaterial.threshold_qty, 0), RawMaterial.alert_threshold)
        )

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_res = await db.execute(count_stmt)
    total = total_res.scalar() or 0

    stmt = stmt.order_by(RawMaterial.name).offset((page - 1) * page_size).limit(page_size)
    res = await db.execute(stmt)
    rows = [dict(r._mapping) for r in res.fetchall()]
    return rows, total


async def list_finished_products(
    search: str | None = None,
    page: int = 1,
    page_size: int = 25,
    db: AsyncSession | None = None,
) -> tuple[list[dict], int]:
    async with unit_of_work(db) as session:
        return await _list_finished_products_impl(search, page, page_size, session)


async def _list_finished_products_impl(
    search: str | None,
    page: int,
    page_size: int,
    db: AsyncSession,
) -> tuple[list[dict], int]:
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    stmt = select(*FinishedProduct.__table__.columns, literal("finished").label("item_type"))
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(
            or_(col(FinishedProduct.name).ilike(search_filter), col(FinishedProduct.default_unit).ilike(search_filter))
        )

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_res = await db.execute(count_stmt)
    total = total_res.scalar() or 0

    stmt = stmt.order_by(FinishedProduct.name).offset((page - 1) * page_size).limit(page_size)
    res = await db.execute(stmt)
    rows = [dict(r._mapping) for r in res.fetchall()]
    return rows, total


async def list_production_batches(
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = 25,
    db: AsyncSession | None = None,
) -> tuple[list[dict], int]:
    async with unit_of_work(db) as session:
        return await _list_production_batches_impl(search, date_from, date_to, page, page_size, session)


async def _list_production_batches_impl(
    search: str | None,
    date_from: str | None,
    date_to: str | None,
    page: int,
    page_size: int,
    db: AsyncSession,
) -> tuple[list[dict], int]:
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    date_from_obj = _parse_iso_date(date_from)
    date_to_obj = _parse_iso_date(date_to)
    stmt = select(
        ProductionBatch, col(FinishedProduct.name).label("product_name"), col(FinishedProduct.default_unit).label("product_unit")
    ).join(FinishedProduct, FinishedProduct.id == ProductionBatch.finished_product_id)

    if search:
        search_pattern = f"%{search}%"
        stmt = stmt.where(
            or_(
                col(FinishedProduct.name).ilike(search_pattern),
                func.coalesce(ProductionBatch.notes, "").ilike(search_pattern),
            )
        )
    if date_from_obj:
        stmt = stmt.where(ProductionBatch.production_date >= date_from_obj)
    if date_to_obj:
        stmt = stmt.where(ProductionBatch.production_date <= date_to_obj)

    base_stmt = stmt
    stmt = base_stmt.add_columns(func.count().over().label("_total_count"))
    stmt = (
        stmt.order_by(col(ProductionBatch.production_date).desc(), col(ProductionBatch.id).desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )

    res = await db.execute(stmt)
    rows = []
    for row in res.all():
        dct = row[0].model_dump()
        dct["product_name"] = row.product_name
        dct["product_unit"] = row.product_unit
        dct["_total_count"] = row._total_count
        rows.append(dct)

    if rows:
        total = int(rows[0]["_total_count"])
    elif page > 1:
        count_res = await db.execute(select(func.count()).select_from(base_stmt.subquery()))
        total = int(count_res.scalar() or 0)
    else:
        total = 0
    return rows, total


async def list_recipes(
    page: int = 1,
    page_size: int = 25,
    db: AsyncSession | None = None,
) -> tuple[list[dict], int]:
    async with unit_of_work(db) as session:
        return await _list_recipes_impl(page, page_size, session)


async def _list_recipes_impl(
    page: int,
    page_size: int,
    db: AsyncSession,
) -> tuple[list[dict], int]:
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    base_stmt = select(SavedRecipe, col(FinishedProduct.name).label("finished_product_name")).join(
        FinishedProduct, FinishedProduct.id == SavedRecipe.finished_product_id
    )

    stmt = base_stmt.add_columns(func.count().over().label("_total_count"))
    stmt = stmt.order_by(col(SavedRecipe.id).desc()).offset((page - 1) * page_size).limit(page_size)

    res = await db.execute(stmt)
    rows = []
    for row in res.all():
        dct = row[0].model_dump()
        dct["finished_product_name"] = row.finished_product_name
        dct["_total_count"] = row._total_count
        rows.append(dct)

    if rows:
        total = int(rows[0]["_total_count"])
    elif page > 1:
        count_res = await db.execute(select(func.count()).select_from(base_stmt.subquery()))
        total = int(count_res.scalar() or 0)
    else:
        total = 0
    return rows, total


# --- Supplier Queries (migrated from supplier_repository) ---


async def list_suppliers(
    search: str | None = None,
    page: int = 1,
    page_size: int = 25,
    db: AsyncSession | None = None,
) -> tuple[list[dict], int]:
    async with unit_of_work(db) as session:
        return await _list_suppliers_impl(search, page, page_size, session)


async def _list_suppliers_impl(
    search: str | None,
    page: int,
    page_size: int,
    db: AsyncSession,
) -> tuple[list[dict], int]:
    page = max(1, int(page))
    page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
    stmt = select(Supplier)
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(
            or_(
                col(Supplier.name).ilike(search_filter),
                col(Supplier.phone).ilike(search_filter),
                col(Supplier.address).ilike(search_filter),
            )
        )
    # Count query
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_result = await db.execute(count_stmt)
    total = total_result.scalar() or 0

    # Paginated query ordered by name
    stmt = stmt.order_by(Supplier.name).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(stmt)
    suppliers = [s.model_dump() for s in result.scalars().all()]
    return suppliers, total
