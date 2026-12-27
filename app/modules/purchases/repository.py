from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Tuple

from sqlalchemy import ColumnElement, case, func, inspect, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.core.base_repository import AsyncRepository
from app.core.models import FinishedProduct, Purchase, PurchaseDocument, RawMaterial, Supplier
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


class PurchaseRepository(AsyncRepository[Purchase]):
    """Asynchronous repository for the Purchase model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, Purchase)

    async def get_by_id(self, purchase_id: int) -> Dict[str, Any] | None:
        material_name_expr = case(
            (col(Purchase.finished_product_id).is_not(None), FinishedProduct.name),
            else_=func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name),
        )

        display_unit_expr = case(
            (
                col(Purchase.finished_product_id).is_not(None),
                func.coalesce(Purchase.unit, FinishedProduct.default_unit, "kg"),
            ),
            else_=func.coalesce(Purchase.unit, RawMaterial.unit, "kg"),
        )

        # Purchase.quantity and Purchase.unit_price are already stored in the purchase unit.
        display_quantity_expr = col(Purchase.quantity)
        display_unit_price_expr = col(Purchase.unit_price)

        stmt = (
            select(
                *inspect(Purchase).columns,
                col(Supplier.name).label("supplier_name"),
                material_name_expr.label("material_name"),
                display_unit_expr.label("display_unit"),
                display_quantity_expr.label("display_quantity"),
                display_unit_price_expr.label("display_unit_price"),
            )
            .select_from(Purchase)
            .join(Supplier, col(Supplier.id) == Purchase.supplier_id, isouter=True)
            .join(RawMaterial, col(RawMaterial.id) == Purchase.raw_material_id, isouter=True)
            .join(FinishedProduct, col(FinishedProduct.id) == Purchase.finished_product_id, isouter=True)
            .where(col(Purchase.id) == purchase_id)
        )
        result = await self.session.execute(stmt)
        row = result.first()
        return dict(row._mapping) if row else None

    async def list_purchases_paginated(
        self,
        search: str | None = None,
        date_from: str | date | None = None,
        date_to: str | date | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> Tuple[List[Dict[str, Any]], int]:
        page = max(1, int(page))
        page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)

        material_name_expr = case(
            (col(Purchase.finished_product_id).is_not(None), FinishedProduct.name),
            else_=func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name),
        )

        material_unit_expr = case(
            (
                col(Purchase.finished_product_id).is_not(None),
                func.coalesce(Purchase.unit, FinishedProduct.default_unit, "kg"),
            ),
            else_=func.coalesce(Purchase.unit, RawMaterial.unit, "kg"),
        )

        # Purchase.quantity and Purchase.unit_price are already stored in the purchase unit.
        display_quantity_expr = col(Purchase.quantity)
        display_unit_price_expr = col(Purchase.unit_price)

        subquery_cols = [
            col(Purchase.id),
            col(Purchase.purchase_date),
            col(Purchase.supplier_id),
            col(Purchase.document_id),
            col(Purchase.raw_material_id),
            col(Purchase.finished_product_id),
            col(Purchase.quantity),
            col(Purchase.unit),
            col(Purchase.unit_price),
            col(Purchase.total),
            col(Purchase.notes),
            col(Purchase.custom_item_name),
            col(Purchase.created_at),
            col(Purchase.updated_at),
            col(Supplier.name).label("supplier_name"),
            material_name_expr.label("material_name"),
            material_unit_expr.label("material_unit"),
            display_quantity_expr.label("display_quantity"),
            display_unit_price_expr.label("display_unit_price"),
        ]

        subq = (
            select(*subquery_cols)
            .select_from(Purchase)
            .join(Supplier, col(Supplier.id) == Purchase.supplier_id, isouter=True)
            .join(RawMaterial, col(RawMaterial.id) == Purchase.raw_material_id, isouter=True)
            .join(FinishedProduct, col(FinishedProduct.id) == Purchase.finished_product_id, isouter=True)
        ).subquery("x")

        stmt = select(subq)

        if search:
            search_pattern = f"%{search}%"
            stmt = stmt.where(
                or_(
                    func.coalesce(subq.c.supplier_name, "").ilike(search_pattern),
                    func.coalesce(subq.c.material_name, "").ilike(search_pattern),
                    func.coalesce(subq.c.notes, "").ilike(search_pattern),
                )
            )

        parsed_from = _parse_iso_date(date_from)
        parsed_to = _parse_iso_date(date_to)
        if parsed_from:
            stmt = stmt.where(subq.c.purchase_date >= parsed_from)
        if parsed_to:
            stmt = stmt.where(subq.c.purchase_date <= parsed_to)

        base_stmt = stmt

        # Add total count column using window function
        stmt = base_stmt.add_columns(func.count().over().label("_total_count"))

        # Order and paginate
        stmt = (
            stmt.order_by(subq.c.purchase_date.desc(), subq.c.id.desc()).offset((page - 1) * page_size).limit(page_size)
        )

        result = await self.session.execute(stmt)
        rows = [dict(row._mapping) for row in result.fetchall()]
        if rows:
            total = int(rows[0]["_total_count"])
        elif page > 1:
            count_res = await self.session.execute(select(func.count()).select_from(base_stmt.subquery()))
            total = int(count_res.scalar() or 0)
        else:
            total = 0
        return rows, total

    async def list_raw_material_choices(self) -> List[Dict[str, Any]]:
        # Fetch raw materials
        res_raw = await self.session.execute(
            select(
                col(RawMaterial.id),
                col(RawMaterial.name),
                col(RawMaterial.unit),
                col(RawMaterial.stock_qty),
                col(RawMaterial.avg_cost),
                col(RawMaterial.sale_price),
            )
        )
        raws = res_raw.fetchall()

        # Fetch finished products
        finished_unit: ColumnElement[str] = col(FinishedProduct.default_unit).label("unit")
        res_finished = await self.session.execute(
            select(
                col(FinishedProduct.id),
                col(FinishedProduct.name),
                finished_unit,
                col(FinishedProduct.stock_qty),
                col(FinishedProduct.avg_cost),
                col(FinishedProduct.sale_price),
            )
        )
        finished = res_finished.fetchall()

        choices = []
        for r in raws:
            is_autre = str(r.name or "").strip().casefold() == "autre"
            choices.append(
                {
                    "id": f"raw:{r.id}",
                    "name": str(r.name),
                    "unit": str(r.unit),
                    "stock_qty": float(r.stock_qty),
                    "avg_cost": float(r.avg_cost),
                    "sale_price": float(r.sale_price),
                    "option_label": f"{r.name} - autre produit" if is_autre else str(r.name),
                    "force_unit": "unite" if is_autre else "",
                    "custom_name_required": "1" if is_autre else "",
                }
            )
        for f in finished:
            choices.append(
                {
                    "id": f"finished:{f.id}",
                    "name": str(f.name),
                    "unit": str(f.unit),
                    "stock_qty": float(f.stock_qty),
                    "avg_cost": float(f.avg_cost),
                    "sale_price": float(f.sale_price),
                    "option_label": f"{f.name} (Produit fini)",
                    "force_unit": "",
                    "custom_name_required": "",
                }
            )

        def sort_key(x):
            is_autre = x["name"].upper().strip() == "AUTRE"
            return (1 if is_autre else 0, x["option_label"].lower())

        choices.sort(key=sort_key)
        return choices


class PurchaseDocumentRepository(AsyncRepository[PurchaseDocument]):
    """Asynchronous repository for the PurchaseDocument model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, PurchaseDocument)

    async def get_by_id(self, doc_id: int) -> Dict[str, Any] | None:
        stmt = (
            select(
                *inspect(PurchaseDocument).columns,
                func.coalesce(Supplier.name, "Sans fournisseur").label("supplier_name"),
            )
            .select_from(PurchaseDocument)
            .join(Supplier, col(Supplier.id) == PurchaseDocument.supplier_id, isouter=True)
            .where(col(PurchaseDocument.id) == doc_id)
        )
        result = await self.session.execute(stmt)
        row = result.first()
        return dict(row._mapping) if row else None

    async def list_lines(self, doc_id: int) -> List[Dict[str, Any]]:
        material_name_expr = case(
            (col(Purchase.finished_product_id).is_not(None), FinishedProduct.name),
            else_=func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name),
        )

        display_unit_expr = case(
            (
                col(Purchase.finished_product_id).is_not(None),
                func.coalesce(Purchase.unit, FinishedProduct.default_unit, "kg"),
            ),
            else_=func.coalesce(Purchase.unit, RawMaterial.unit, "kg"),
        )

        # Purchase.quantity and Purchase.unit_price are already stored in the purchase unit.
        display_quantity_expr = col(Purchase.quantity)
        display_unit_price_expr = col(Purchase.unit_price)

        stmt = (
            select(
                col(Purchase.id).label("row_id"),
                col(Purchase.document_id),
                col(Purchase.supplier_id),
                col(Purchase.purchase_date),
                col(Purchase.notes),
                col(Purchase.raw_material_id),
                col(Purchase.finished_product_id),
                col(Purchase.quantity),
                col(Purchase.unit),
                col(Purchase.unit_price),
                material_name_expr.label("material_name"),
                col(Purchase.custom_item_name),
                display_unit_expr.label("display_unit"),
                display_quantity_expr.label("display_quantity"),
                display_unit_price_expr.label("display_unit_price"),
                col(Purchase.total),
            )
            .select_from(Purchase)
            .join(RawMaterial, col(RawMaterial.id) == Purchase.raw_material_id, isouter=True)
            .join(FinishedProduct, col(FinishedProduct.id) == Purchase.finished_product_id, isouter=True)
            .where(col(Purchase.document_id) == doc_id)
            .order_by(col(Purchase.id).asc())
        )
        result = await self.session.execute(stmt)
        return [dict(row._mapping) for row in result.fetchall()]
