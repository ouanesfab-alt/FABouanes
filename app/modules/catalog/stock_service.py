from __future__ import annotations

import logging
import re
from datetime import date
from decimal import Decimal

from sqlalchemy import Numeric, case, cast, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col

from app.core.events import DomainEvent, emit
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.uow import load_for_update, register_post_commit_hook, unit_of_work
from app.core.models import (
    FinishedProduct,
    Payment,
    ProductionBatch,
    ProductionBatchItem,
    Purchase,
    PurchaseDocument,
    RawMaterial,
    RawSale,
    Sale,
    SaleDocument,
    SupplierPayment,
)
from app.infra.perf_cache import invalidate_cache_domains, invalidate_client_cache
from app.core.request_state import get_state_value
import app.modules.catalog.repository as catalog_repo

logger = logging.getLogger("fabouanes")


OTHER_OPERATION_NAME = "AUTRE"
OTHER_OPERATION_UNIT = "unite"


def _extract_weight_from_unit(unit: str | None) -> Decimal:
    if not unit or not isinstance(unit, str):
        return Decimal("50.0")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:kg)?", unit.lower())
    if match:
        w = Decimal(match.group(1))
        return w if w > Decimal("0") else Decimal("50.0")
    return Decimal("50.0")


def qty_to_kg(quantity: Decimal | float | int | str, unit: str | None) -> Decimal:
    qty_val = Decimal(str(quantity or 0))
    unit_name = unit.strip().lower() if isinstance(unit, str) else ""
    if unit_name.startswith("sac"):
        qty_val *= _extract_weight_from_unit(unit)
    elif unit_name in {"qt", "quintal"}:
        qty_val *= Decimal("100")
    elif unit_name in {"tonne", "tonnes", "t"}:
        qty_val *= Decimal("1000")
    stock_quantity = round(qty_val, 4)
    if qty_val and not stock_quantity:
        raise ValidationError("La quantité est inférieure à la précision du stock.", field="quantity")
    return stock_quantity


def unit_price_to_kg(unit_price: Decimal | float | int | str, unit: str | None) -> Decimal:
    price_val = Decimal(str(unit_price or 0))
    if not isinstance(unit, str):
        return price_val
    unit_name = unit.strip().lower()
    if unit_name.startswith("sac"):
        w = _extract_weight_from_unit(unit)
        return price_val / w if w > Decimal("0") else price_val
    if unit_name in {"qt", "quintal"}:
        return price_val / Decimal("100")
    if unit_name in {"tonne", "tonnes", "t"}:
        return price_val / Decimal("1000")
    return price_val


def purchase_cost_snapshot(
    item: RawMaterial | FinishedProduct, qty_kg: Decimal, unit_price_kg: Decimal
) -> dict[str, Decimal]:
    quantity = Decimal(str(item.stock_qty or 0))
    cost = Decimal(str(item.avg_cost or 0))
    weighted = unit_price_kg
    if quantity > 0:
        weighted = (quantity * cost + qty_kg * unit_price_kg) / (quantity + qty_kg)
    return {"stock_qty_before": quantity, "avg_cost_before": cost, "avg_cost_after": round(weighted, 4)}


def restore_sale_stock(item: RawMaterial | FinishedProduct, quantity: Decimal, cost_snapshot: Decimal | None) -> None:
    if cost_snapshot is not None and quantity > 0:
        valuation = purchase_cost_snapshot(item, quantity, Decimal(str(cost_snapshot)))
        item.avg_cost = valuation["avg_cost_after"]
    item.stock_qty = Decimal(str(item.stock_qty or 0)) + quantity


def reversed_purchase_cost(row: Purchase, item: RawMaterial | FinishedProduct, remaining: Decimal) -> Decimal:
    cost = Decimal(str(item.avg_cost or 0))
    if row.stock_qty_before == remaining and row.avg_cost_after == cost and row.avg_cost_before is not None:
        return row.avg_cost_before
    value = Decimal(str(item.stock_qty)) * cost - Decimal(str(row.total))
    return round(value / remaining, 4) if remaining > 0 and value > 0 else cost


def unit_choices() -> list[str]:
    return ["kg", "sac (50kg)", "sac (40kg)", "sac (25kg)", "Qt", "tonne", "unite"]


def is_other_operation_name(name: str | None) -> bool:
    return str(name or "").strip().casefold() == OTHER_OPERATION_NAME.casefold()


def _actor_username() -> str:
    try:
        user = get_state_value("user")
        if isinstance(user, dict) and "username" in user:
            return str(user["username"])
        if hasattr(user, "username"):
            return str(user.username)
    except Exception as exc:
        logger.debug("Failed to resolve actor username from state: %s", exc)
    return "system"


def _flash_warning(message: str) -> None:
    state_request = get_state_value("request")
    if state_request is None:
        return
    from app.web.deps import flash

    flash(state_request, message, "warning")


async def record_stock_movement(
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
    db: AsyncSession | None = None,
) -> None:
    try:
        await catalog_repo.insert_stock_movement(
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
            _actor_username(),
            db=db,
        )
    except Exception:
        logging.getLogger("fabouanes").warning(
            "Failed to record stock movement for %s #%s", item_kind, item_id, exc_info=True
        )
        raise


async def recalc_raw_material_avg_cost(material_id: int, db: AsyncSession | None = None) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _recalc_raw_material_avg_cost_impl(material_id, session)


async def _recalc_raw_material_avg_cost_impl(material_id: int, db: AsyncSession) -> None:
    material = (
        await db.execute(select(RawMaterial).where(RawMaterial.id == material_id).with_for_update())
    ).scalar_one_or_none()
    if not material:
        return
    stock_qty = Decimal(str(material.stock_qty or 0))

    unit_lower = func.lower(func.trim(Purchase.unit))
    sac_weight = func.coalesce(
        func.nullif(cast(func.substring(unit_lower, r"([0-9]+(?:\.[0-9]+)?)"), Numeric), 0),
        Decimal("50"),
    )
    factor = case(
        (unit_lower.like("sac%"), sac_weight),
        (unit_lower.in_(["qt", "quintal"]), Decimal("100")),
        (unit_lower.in_(["tonne", "tonnes", "t"]), Decimal("1000")),
        else_=Decimal("1"),
    )
    qty_in_kg = Purchase.quantity * factor

    res = await db.execute(
        select(
            func.coalesce(func.sum(qty_in_kg), 0).label("total_qty_kg"),
            func.coalesce(func.sum(Purchase.total), 0).label("total_value"),
        ).where(Purchase.raw_material_id == material_id)
    )
    row = res.first()
    purchased_qty_kg = Decimal(str(row.total_qty_kg or 0)) if row else Decimal("0.0")
    purchased_value = Decimal(str(row.total_value or 0)) if row else Decimal("0.0")

    base_qty = max(Decimal("0.0"), stock_qty - purchased_qty_kg)
    total_qty = base_qty + purchased_qty_kg
    total_value = base_qty * Decimal(str(material.avg_cost or 0)) + purchased_value
    new_avg = round(total_value / total_qty, 4) if total_qty > Decimal("0") else Decimal("0.0")

    await db.execute(
        update(RawMaterial)
        .where(RawMaterial.id == material_id)
        .values(avg_cost=new_avg)
    )


async def recalc_finished_product_avg_cost(product_id: int, db: AsyncSession | None = None) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _recalc_finished_product_avg_cost_impl(product_id, session)


async def _recalc_finished_product_avg_cost_impl(product_id: int, db: AsyncSession) -> None:
    product = (
        await db.execute(select(FinishedProduct).where(FinishedProduct.id == product_id).with_for_update())
    ).scalar_one_or_none()
    if not product:
        return
    stock_qty = Decimal(str(product.stock_qty or 0))

    res = await db.execute(
        select(
            func.coalesce(func.sum(ProductionBatch.output_quantity), 0).label("total_qty"),
            func.coalesce(func.sum(ProductionBatch.production_cost), 0).label("total_cost"),
        ).where(ProductionBatch.finished_product_id == product_id)
    )
    row = res.first()
    produced_qty = Decimal(str(row.total_qty or 0)) if row else Decimal("0.0")
    produced_cost = Decimal(str(row.total_cost or 0)) if row else Decimal("0.0")

    base_qty = max(Decimal("0.0"), stock_qty - produced_qty)
    total_qty = base_qty + produced_qty
    total_value = base_qty * Decimal(str(product.avg_cost or 0)) + produced_cost
    new_avg = round(total_value / total_qty, 4) if total_qty > Decimal("0") else Decimal("0.0")

    await db.execute(
        update(FinishedProduct)
        .where(FinishedProduct.id == product_id)
        .values(avg_cost=new_avg)
    )


async def recalc_purchase_document_totals(document_id: int | None, db: AsyncSession | None = None) -> None:
    if not document_id:
        return
    async with unit_of_work(db, auto_commit=True) as session:
        await _recalc_purchase_document_totals_impl(document_id, session)


async def _recalc_purchase_document_totals_impl(document_id: int, db: AsyncSession) -> None:
    totals_res = await db.execute(
        select(
            func.count().label("line_count"), func.coalesce(func.sum(Purchase.total), 0).label("total_amount")
        ).where(Purchase.document_id == document_id)
    )
    totals = totals_res.first()

    if not totals or int(totals.line_count or 0) <= 0:
        await db.execute(delete(PurchaseDocument).where(PurchaseDocument.id == document_id))
        return
    await db.execute(
        update(PurchaseDocument).where(PurchaseDocument.id == document_id).values(total=Decimal(str(totals.total_amount or 0)))
    )


async def recalc_sale_document_totals(document_id: int | None, db: AsyncSession | None = None) -> None:
    if not document_id:
        return
    async with unit_of_work(db, auto_commit=True) as session:
        await _recalc_sale_document_totals_impl(document_id, session)


async def _recalc_sale_document_totals_impl(document_id: int, db: AsyncSession) -> None:
    finished_res = await db.execute(
        select(
            func.count().label("line_count"),
            func.coalesce(func.sum(Sale.total), 0).label("total_amount"),
            func.coalesce(func.sum(Sale.amount_paid), 0).label("paid_amount"),
            func.coalesce(func.sum(Sale.balance_due), 0).label("due_amount"),
        ).where(Sale.document_id == document_id)
    )
    finished = finished_res.first()

    raw_res = await db.execute(
        select(
            func.count().label("line_count"),
            func.coalesce(func.sum(RawSale.total), 0).label("total_amount"),
            func.coalesce(func.sum(RawSale.amount_paid), 0).label("paid_amount"),
            func.coalesce(func.sum(RawSale.balance_due), 0).label("due_amount"),
        ).where(RawSale.document_id == document_id)
    )
    raw = raw_res.first()

    line_count = int((finished.line_count if finished else 0) or 0) + int((raw.line_count if raw else 0) or 0)
    if line_count <= 0:
        await db.execute(delete(SaleDocument).where(SaleDocument.id == document_id))
        return

    total = Decimal(str((finished.total_amount if finished else 0) or 0)) + Decimal(str((raw.total_amount if raw else 0) or 0))
    paid = Decimal(str((finished.paid_amount if finished else 0) or 0)) + Decimal(str((raw.paid_amount if raw else 0) or 0))
    due = Decimal(str((finished.due_amount if finished else 0) or 0)) + Decimal(str((raw.due_amount if raw else 0) or 0))

    await db.execute(
        update(SaleDocument)
        .where(SaleDocument.id == document_id)
        .values(total=total, amount_paid=paid, balance_due=due)
    )


def _unit_kg_factor_expr(unit_col):
    """Expression SQL de conversion d'unité vers kg (Decimal, incluant tonne/t)."""
    unit_lower = func.lower(func.trim(unit_col))
    return case(
        (
            unit_lower.like("sac%"),
            case(
                (unit_lower.like("%50%"), Decimal("50")),
                (unit_lower.like("%40%"), Decimal("40")),
                (unit_lower.like("%25%"), Decimal("25")),
                else_=Decimal("50"),
            ),
        ),
        (unit_lower.in_(["qt", "quintal"]), Decimal("100")),
        (unit_lower.in_(["t", "tonne", "tonnes", "ton"]), Decimal("1000")),
        else_=Decimal("1"),
    )


async def refresh_sale_profits_for_item(
    item_kind: str,
    item_id: int,
    avg_cost: float | Decimal,
    sale_price: float | Decimal | None = None,
    db: AsyncSession | None = None,
) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _refresh_sale_profits_for_item_impl(item_kind, item_id, avg_cost, sale_price, session)


async def _refresh_sale_profits_for_item_impl(
    item_kind: str,
    item_id: int,
    avg_cost: float | Decimal,
    sale_price: float | Decimal | None,
    db: AsyncSession,
) -> None:
    avg_cost_dec = Decimal(str(avg_cost or 0))
    if item_kind == "raw":
        factor = _unit_kg_factor_expr(RawSale.unit)
        qty_kg = RawSale.quantity * factor
        total = RawSale.quantity * RawSale.unit_price
        profit = total - qty_kg * avg_cost_dec

        await db.execute(
            update(RawSale)
            .where(RawSale.raw_material_id == item_id)
            .values(cost_price_snapshot=avg_cost_dec, profit_amount=profit)
        )
        return

    factor = _unit_kg_factor_expr(Sale.unit)
    qty_kg = Sale.quantity * factor
    total = Sale.quantity * Sale.unit_price
    profit = total - qty_kg * avg_cost_dec

    await db.execute(
        update(Sale)
        .where(Sale.finished_product_id == item_id)
        .values(cost_price_snapshot=avg_cost_dec, profit_amount=profit)
    )


def trade_values(quantity, unit_price) -> tuple[Decimal, Decimal]:
    try:
        amount = Decimal(str(quantity))
        price = Decimal(str(unit_price))
    except ArithmeticError as exc:
        raise ValidationError("Quantité ou prix invalide.") from exc
    if not amount.is_finite() or not 0 < amount < Decimal("1e13"):
        raise ValidationError("La quantité doit être positive et finie.", field="quantity")
    if not price.is_finite() or not 0 <= price < Decimal("1e13"):
        raise ValidationError("Le prix unitaire doit être positif ou nul et fini.", field="unit_price")
    if amount != round(amount, 6) or price != round(price, 6):
        raise ValidationError("Les lignes commerciales acceptent six décimales maximum.")
    return amount, price


async def create_purchase_record(
    supplier_id,
    item_kind_or_raw_id,
    qty: float,
    unit_price: float,
    purchase_date: str,
    notes: str,
    unit: str = "kg",
    document_id: int | None = None,
    custom_item_name: str = "",
    item_id: int | None = None,
    db: AsyncSession | None = None,
) -> int:
    async with unit_of_work(db, auto_commit=True) as session:
        return await _create_purchase_record_impl(
            supplier_id,
            item_kind_or_raw_id,
            qty,
            unit_price,
            purchase_date,
            notes,
            unit,
            document_id,
            custom_item_name,
            item_id,
            session,
        )


async def _create_purchase_record_impl(
    supplier_id,
    item_kind_or_raw_id,
    qty: float,
    unit_price: float,
    purchase_date: str,
    notes: str,
    unit: str,
    document_id: int | None,
    custom_item_name: str,
    item_id: int | None,
    db: AsyncSession,
) -> int:
    if isinstance(item_kind_or_raw_id, (int, float)) or (
        isinstance(item_kind_or_raw_id, str) and item_kind_or_raw_id.isdigit()
    ):
        item_kind = "raw"
        real_item_id = int(item_kind_or_raw_id)
    else:
        item_kind = str(item_kind_or_raw_id).strip().lower()
        real_item_id = int(item_id) if item_id is not None else 0

    if purchase_date:
        purchase_date_obj = (
            purchase_date if isinstance(purchase_date, date) else date.fromisoformat(str(purchase_date).strip())
        )
    else:
        purchase_date_obj = date.today()
    if purchase_date_obj > date.today():
        raise ValidationError("La date d'achat ne peut pas être dans le futur.", field="purchase_date")

    custom_item_name = str(custom_item_name or "").strip()
    qty_dec, unit_price_dec = trade_values(qty, unit_price)
    total = round(qty_dec * unit_price_dec, 2)

    if item_kind == "raw":
        material = await load_for_update(db, RawMaterial, real_item_id)
        if not material:
            raise NotFoundError("Matière première", real_item_id)
        if is_other_operation_name(material.name):
            unit = OTHER_OPERATION_UNIT
            if not custom_item_name:
                raise ValidationError("Précise le nom du produit pour la ligne AUTRE.", field="custom_item_name")
        else:
            custom_item_name = ""

        qty_kg = qty_to_kg(qty_dec, unit)
        unit_price_kg = unit_price_to_kg(unit_price_dec, unit)
        p = Purchase(
            **purchase_cost_snapshot(material, qty_kg, unit_price_kg),
            supplier_id=supplier_id,
            document_id=document_id,
            raw_material_id=real_item_id,
            finished_product_id=None,
            quantity=Decimal(str(qty)),
            unit=unit,
            unit_price=Decimal(str(unit_price)),
            total=Decimal(str(total)),
            purchase_date=purchase_date_obj,
            notes=notes,
            custom_item_name=custom_item_name,
        )
        db.add(p)
        await db.flush()
        purchase_id = p.id
        if purchase_id is None or p.avg_cost_after is None:
            raise RuntimeError("Achat sans identifiant ou valorisation.")

        stock_before = Decimal(str(material.stock_qty or 0))
        stock_after = round(stock_before + qty_kg, 4)
        avg_cost = p.avg_cost_after
        sale_price = round(Decimal(str(material.sale_price or 0)) or unit_price_kg, 2)

        material.stock_qty = stock_after
        material.avg_cost = avg_cost
        material.sale_price = sale_price
        await db.flush()
        await record_stock_movement(
            "raw",
            real_item_id,
            "in",
            qty_kg,
            OTHER_OPERATION_UNIT if unit == OTHER_OPERATION_UNIT else "kg",
            stock_before,
            stock_after,
            "create_purchase",
            "purchase",
            purchase_id,
            db=db,
        )
    else:
        product = await load_for_update(db, FinishedProduct, real_item_id)
        if not product:
            raise NotFoundError("Produit fini", real_item_id)

        qty_kg = qty_to_kg(qty_dec, unit)
        unit_price_kg = unit_price_to_kg(unit_price_dec, unit)
        p = Purchase(
            **purchase_cost_snapshot(product, qty_kg, unit_price_kg),
            supplier_id=supplier_id,
            document_id=document_id,
            raw_material_id=None,
            finished_product_id=real_item_id,
            quantity=Decimal(str(qty)),
            unit=unit,
            unit_price=Decimal(str(unit_price)),
            total=Decimal(str(total)),
            purchase_date=purchase_date_obj,
            notes=notes,
            custom_item_name=custom_item_name,
        )
        db.add(p)
        await db.flush()
        purchase_id = p.id
        if purchase_id is None or p.avg_cost_after is None:
            raise RuntimeError("Achat sans identifiant ou valorisation.")

        stock_before = Decimal(str(product.stock_qty or 0))
        stock_after = round(stock_before + qty_kg, 4)
        avg_cost = p.avg_cost_after
        sale_price = round(Decimal(str(product.sale_price or 0)) or unit_price_kg, 2)

        product.stock_qty = stock_after
        product.avg_cost = avg_cost
        product.sale_price = sale_price
        await db.flush()
        await record_stock_movement(
            "finished",
            real_item_id,
            "in",
            qty_kg,
            OTHER_OPERATION_UNIT if unit == OTHER_OPERATION_UNIT else "kg",
            stock_before,
            stock_after,
            "create_purchase",
            "purchase",
            purchase_id,
            db=db,
        )

    if document_id is not None:
        await _recalc_purchase_document_totals_impl(document_id, db)
    invalidate_cache_domains("purchases", "catalog", "sales_sellable_items", "productions_context", "dashboard")
    emit(DomainEvent("create", "purchase", purchase_id, f"Achat #{purchase_id}", after=None))
    return purchase_id


async def create_sale_record(
    client_id,
    item_kind: str,
    item_id: int,
    qty: float,
    unit: str,
    unit_price: float,
    sale_type: str,
    sale_date: str,
    notes: str,
    amount_paid_input: float = 0,
    document_id: int | None = None,
    custom_item_name: str = "",
    db: AsyncSession | None = None,
) -> tuple[str, int]:
    async with unit_of_work(db, auto_commit=True) as session:
        return await _create_sale_record_impl(
            client_id,
            item_kind,
            item_id,
            qty,
            unit,
            unit_price,
            sale_type,
            sale_date,
            notes,
            amount_paid_input,
            document_id,
            custom_item_name,
            session,
        )


async def _create_sale_record_impl(
    client_id,
    item_kind: str,
    item_id: int,
    qty: float,
    unit: str,
    unit_price: float,
    sale_type: str,
    sale_date: str,
    notes: str,
    amount_paid_input: float,
    document_id: int | None,
    custom_item_name: str,
    db: AsyncSession,
) -> tuple[str, int]:
    qty_dec, unit_price_dec = trade_values(qty, unit_price)
    total = round(qty_dec * unit_price_dec, 2)
    requested_sale_type = (sale_type or "").strip().lower()
    if requested_sale_type not in {"cash", "credit"}:
        requested_sale_type = "credit" if client_id else "cash"
    if requested_sale_type == "credit" and not client_id:
        raise ValidationError("Une vente à crédit nécessite un client.", field="client_id")
    paid_input_dec = Decimal(str(amount_paid_input or 0))
    amount_paid = round(
        total if requested_sale_type == "cash" else max(Decimal("0.0"), min(paid_input_dec, total)), 2
    )
    balance_due = round(max(Decimal("0.0"), total - amount_paid), 2)
    if qty_dec <= Decimal("0"):
        raise ValidationError("La quantité doit être supérieure à zéro.", field="quantity")
    if sale_date:
        sale_date_obj = sale_date if isinstance(sale_date, date) else date.fromisoformat(str(sale_date).strip())
    else:
        sale_date_obj = date.today()
    if sale_date_obj > date.today():
        raise ValidationError("La date de vente ne peut pas être dans le futur.", field="sale_date")

    if item_kind == "finished":
        qty_kg = qty_to_kg(qty_dec, unit)
        unit_price_kg = unit_price_to_kg(unit_price_dec, unit)
        item = await load_for_update(db, FinishedProduct, item_id)
        if not item:
            raise NotFoundError("Produit fini", item_id)

        stock_before = Decimal(str(item.stock_qty or 0))
        if qty_kg > stock_before:
            raise ValidationError(
                f"Stock produit insuffisant (disponible: {stock_before:.2f} kg, requis: {qty_kg:.2f} kg).",
                field="quantity",
            )

        cost_snapshot = Decimal(str(item.avg_cost or 0))
        profit_amount = round(total - qty_kg * cost_snapshot, 2)

        s = Sale(
            client_id=client_id,
            document_id=document_id,
            finished_product_id=item_id,
            quantity=Decimal(str(qty)),
            unit=unit,
            unit_price=Decimal(str(unit_price)),
            total=Decimal(str(total)),
            sale_type=requested_sale_type,
            amount_paid=Decimal(str(amount_paid)),
            balance_due=Decimal(str(balance_due)),
            cost_price_snapshot=Decimal(str(cost_snapshot)),
            profit_amount=Decimal(str(profit_amount)),
            sale_date=sale_date_obj,
            notes=notes,
        )
        db.add(s)
        await db.flush()
        row_id = s.id
        if row_id is None:
            raise RuntimeError("Vente sans identifiant.")

        stock_after = stock_before - qty_kg
        item.stock_qty = Decimal(str(stock_after))
        await db.flush()
        await record_stock_movement(
            "finished", item_id, "out", qty_kg, "kg", stock_before, stock_after, "create_sale", "sale", row_id, db=db
        )

        if requested_sale_type == "credit" and amount_paid > 0 and client_id:
            p = Payment(
                client_id=client_id,
                sale_id=row_id,
                sale_kind="finished",
                payment_type="versement",
                amount=Decimal(str(amount_paid)),
                payment_date=sale_date_obj,
                notes="Paiement initial vente à crédit",
                is_initial_payment=True,
            )
            db.add(p)
            await db.flush()

        if document_id is not None:
            await _recalc_sale_document_totals_impl(document_id, db)
        invalidate_cache_domains("sales", "sales_sellable_items", "client", "dashboard")
        if client_id:
            invalidate_client_cache(client_id)
        emit(DomainEvent("create", "sale", row_id, f"Vente finished {requested_sale_type}", after=None))
        if unit_price_kg < cost_snapshot * Decimal("0.97") and cost_snapshot > Decimal("0"):
            _flash_warning(f"Vente sous coût : {unit_price_kg:.2f} DA/kg < coût de revient {cost_snapshot:.2f} DA/kg.")
        return "finished", row_id

    item = await load_for_update(db, RawMaterial, item_id)
    if not item:
        raise NotFoundError("Matière première", item_id)

    custom_item_name = str(custom_item_name or "").strip()
    if is_other_operation_name(item.name):
        unit = OTHER_OPERATION_UNIT
        if not custom_item_name:
            raise ValidationError("Précise le nom du produit pour la ligne AUTRE.", field="custom_item_name")
    else:
        custom_item_name = ""

    qty_kg = qty_to_kg(qty_dec, unit)
    unit_price_kg = unit_price_to_kg(unit_price_dec, unit)
    stock_before = Decimal(str(item.stock_qty or 0))
    if qty_kg > stock_before:
        raise ValidationError(
            f"Stock matière insuffisant (disponible: {stock_before:.2f} kg, requis: {qty_kg:.2f} kg).", field="quantity"
        )

    cost_snapshot = Decimal(str(item.avg_cost or 0))
    profit_amount = round(total - qty_kg * cost_snapshot, 2)

    rs = RawSale(
        client_id=client_id,
        document_id=document_id,
        raw_material_id=item_id,
        quantity=Decimal(str(qty)),
        unit=unit,
        unit_price=Decimal(str(unit_price)),
        total=Decimal(str(total)),
        sale_type=requested_sale_type,
        amount_paid=Decimal(str(amount_paid)),
        balance_due=Decimal(str(balance_due)),
        cost_price_snapshot=Decimal(str(cost_snapshot)),
        profit_amount=Decimal(str(profit_amount)),
        sale_date=sale_date_obj,
        notes=notes,
        custom_item_name=custom_item_name,
    )
    db.add(rs)
    await db.flush()
    row_id = rs.id
    if row_id is None:
        raise RuntimeError("Vente sans identifiant.")

    stock_after = stock_before - qty_kg
    item.stock_qty = Decimal(str(stock_after))
    await db.flush()
    await record_stock_movement(
        "raw", item_id, "out", qty_kg, "kg", stock_before, stock_after, "create_sale", "raw_sale", row_id, db=db
    )

    if requested_sale_type == "credit" and amount_paid > 0 and client_id:
        p = Payment(
            client_id=client_id,
            raw_sale_id=row_id,
            sale_kind="raw",
            payment_type="versement",
            amount=Decimal(str(amount_paid)),
            payment_date=sale_date_obj,
            notes="Paiement initial vente à crédit",
            is_initial_payment=True,
        )
        db.add(p)
        await db.flush()

    if document_id is not None:
        await _recalc_sale_document_totals_impl(document_id, db)
    invalidate_cache_domains("sales", "sales_sellable_items", "client", "dashboard")
    if client_id:
        invalidate_client_cache(client_id)
    emit(DomainEvent("create", "sale", row_id, f"Vente raw {requested_sale_type}", after=None))
    if unit_price_kg < cost_snapshot * Decimal("0.97") and cost_snapshot > Decimal("0"):
        _flash_warning(f"Vente sous coût : {unit_price_kg:.2f} DA/kg < coût de revient {cost_snapshot:.2f} DA/kg.")
    return "raw", row_id


async def reverse_purchase(purchase_id: int, db: AsyncSession | None = None) -> bool:
    async with unit_of_work(db, auto_commit=True) as session:
        return await _reverse_purchase_impl(purchase_id, session)


async def load_reversible_purchase(db: AsyncSession, purchase_id: int) -> Purchase | None:
    row = await load_for_update(db, Purchase, purchase_id)
    if row is not None:
        linked_payment = SupplierPayment.purchase_id == purchase_id
        if row.document_id is not None:
            await load_for_update(db, PurchaseDocument, row.document_id)
            linked_payment = linked_payment | (SupplierPayment.purchase_document_id == row.document_id)
        payment = await db.scalar(select(SupplierPayment.id).where(linked_payment).limit(1))
        if payment is not None:
            raise ConflictError("Un paiement fournisseur est lié à cet achat. Annulation impossible.")
    return row


async def lock_purchase_item(
    db: AsyncSession, row: Purchase
) -> tuple[int, RawMaterial | FinishedProduct] | None:
    if row.finished_product_id is not None:
        item_id = row.finished_product_id
        item: RawMaterial | FinishedProduct | None = await load_for_update(db, FinishedProduct, item_id)
    elif row.raw_material_id is not None:
        item_id = row.raw_material_id
        item = await load_for_update(db, RawMaterial, item_id)
    else:
        return None
    return (item_id, item) if item is not None else None


async def _reverse_purchase_impl(purchase_id: int, db: AsyncSession) -> bool:
    row = await load_reversible_purchase(db, purchase_id)
    if not row:
        return False

    finished = row.finished_product_id is not None
    locked = await lock_purchase_item(db, row)
    if locked is None:
        return False
    item_id, item = locked
    qty_kg = qty_to_kg(row.quantity, row.unit)
    if Decimal(str(item.stock_qty)) < qty_kg:
        return False
    stock_before = Decimal(str(item.stock_qty))
    stock_after = stock_before - qty_kg
    item.avg_cost = reversed_purchase_cost(row, item, stock_after)
    item.stock_qty = stock_after
    await db.delete(row)
    await db.flush()
    movement_unit = OTHER_OPERATION_UNIT if row.unit == OTHER_OPERATION_UNIT else "kg"
    await record_stock_movement(
        "finished" if finished else "raw", item_id, "out", qty_kg, movement_unit, stock_before, stock_after,
        "reverse_purchase", "purchase", purchase_id, db=db,
    )

    if row.document_id:
        await _recalc_purchase_document_totals_impl(int(row.document_id), db)
    invalidate_cache_domains("purchases", "catalog", "sales_sellable_items", "productions_context", "dashboard")
    emit(DomainEvent("delete", "purchase", purchase_id, f"Suppression achat #{purchase_id}", after=None))
    return True


async def reverse_sale(kind: str, row_id: int, db: AsyncSession | None = None) -> bool:
    async with unit_of_work(db, auto_commit=True) as session:
        return await _reverse_sale_impl(kind, row_id, session)


async def _reverse_sale_impl(kind: str, row_id: int, db: AsyncSession) -> bool:
    if kind == "finished":
        row = await load_for_update(db, Sale, row_id)
        if not row:
            return False
        product = await load_for_update(db, FinishedProduct, row.finished_product_id)
        stock_before = Decimal(str(product.stock_qty if product else 0))
        restore_qty = qty_to_kg(Decimal(str(row.quantity or 0)), row.unit)
        stock_after = stock_before + restore_qty
        if product:
            restore_sale_stock(product, restore_qty, row.cost_price_snapshot)
        await db.execute(
            text("DELETE FROM payments WHERE sale_kind = 'finished' AND sale_id = :sale_id AND is_initial_payment = TRUE"),
            {"sale_id": row_id},
        )
        await db.delete(row)
        await db.flush()
        await record_stock_movement(
            "finished",
            int(row.finished_product_id),
            "in",
            restore_qty,
            "kg",
            stock_before,
            stock_after,
            "reverse_sale",
            "sale",
            row_id,
            db=db,
        )
        if row.document_id:
            await _recalc_sale_document_totals_impl(int(row.document_id), db)
        invalidate_cache_domains("sales", "sales_sellable_items", "client", "dashboard")
        if row.client_id:
            invalidate_client_cache(row.client_id)
        emit(DomainEvent("delete", "sale", row_id, "Suppression vente finished", after=None))
        return True

    row = await load_for_update(db, RawSale, row_id)
    if not row:
        return False
    material = await load_for_update(db, RawMaterial, row.raw_material_id)
    stock_before = Decimal(str(material.stock_qty if material else 0))
    restore_qty = qty_to_kg(Decimal(str(row.quantity or 0)), row.unit)
    stock_after = stock_before + restore_qty
    if material:
        restore_sale_stock(material, restore_qty, row.cost_price_snapshot)
    await db.execute(
        text("DELETE FROM payments WHERE sale_kind = 'raw' AND raw_sale_id = :raw_sale_id AND is_initial_payment = TRUE"),
        {"raw_sale_id": row_id},
    )
    await db.delete(row)
    await db.flush()
    await record_stock_movement(
        "raw",
        int(row.raw_material_id),
        "in",
        restore_qty,
        "kg",
        stock_before,
        stock_after,
        "reverse_sale",
        "raw_sale",
        row_id,
        db=db,
    )
    if row.document_id:
        await _recalc_sale_document_totals_impl(int(row.document_id), db)
    invalidate_cache_domains("sales", "sales_sellable_items", "client", "dashboard")
    if row.client_id:
        invalidate_client_cache(row.client_id)
    emit(DomainEvent("delete", "sale", row_id, "Suppression vente raw", after=None))
    return True


def _production_quantity(value: Decimal | float) -> Decimal:
    quantity = Decimal(str(value))
    if not quantity.is_finite() or quantity <= 0 or quantity != round(quantity, 4):
        raise ValidationError("La quantité doit être positive avec quatre décimales maximum.")
    return quantity


async def apply_raw_material_consumption(
    material,
    qty: Decimal | float,
    reference_type: str,
    reference_id: int,
    reason: str = "production",
    db: AsyncSession | None = None,
) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _apply_raw_material_consumption_impl(material, qty, reference_type, reference_id, reason, session)


async def _apply_raw_material_consumption_impl(
    material, qty: Decimal | float, reference_type: str, reference_id: int, reason: str, db: AsyncSession
) -> None:
    material_id = int(material["id"] if isinstance(material, dict) else getattr(material, "id", material))
    qty_dec = _production_quantity(qty)
    db_material = await load_for_update(db, RawMaterial, material_id)
    if not db_material:
        raise ValueError(f"Matière première introuvable: {material_id}")
    stock_before = Decimal(str(db_material.stock_qty or 0))
    stock_diff = stock_before - qty_dec
    if stock_diff < -Decimal("1e-9"):
        raise ValueError(f"Stock insuffisant pour {db_material.name}.")
    stock_after = max(Decimal("0.0"), round(stock_diff, 4))
    db_material.stock_qty = stock_after
    await db.flush()
    await record_stock_movement(
        "raw",
        material_id,
        "out",
        qty_dec,
        "kg",
        stock_before,
        stock_after,
        reason,
        reference_type,
        reference_id,
        db=db,
    )


async def apply_finished_production(
    product, output_qty: Decimal | float, total_cost: Decimal | float, reference_id: int,
    db: AsyncSession | None = None, *, batch: ProductionBatch | None = None,
) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        await _apply_finished_production_impl(product, output_qty, total_cost, reference_id, session, batch)


async def _apply_finished_production_impl(
    product, output_qty: Decimal | float, total_cost: Decimal | float, reference_id: int, db: AsyncSession,
    batch: ProductionBatch | None = None,
) -> None:
    product_id = int(product["id"] if isinstance(product, dict) else getattr(product, "id", product))
    out_qty_dec = _production_quantity(output_qty)
    total_cost_dec = Decimal(str(total_cost))
    if not total_cost_dec.is_finite() or total_cost_dec < 0:
        raise ValidationError("Coût de production invalide.")
    if batch is not None:
        if batch.id != reference_id:
            raise ValidationError("Référence de lot incorrecte.")
        batch = await load_for_update(db, ProductionBatch, reference_id)
        if batch is None or batch.finished_product_id != product_id:
            raise ValidationError("Le lot ne correspond pas au produit fabriqué.")
        if batch.stock_qty_before is not None:
            raise ValidationError("Ce lot a déjà été ajouté au stock.")
        if batch.output_quantity != out_qty_dec or batch.production_cost != total_cost_dec:
            raise ValidationError("Quantité ou coût différent du lot enregistré.")
    db_product = await load_for_update(db, FinishedProduct, product_id)
    if not db_product:
        raise ValueError(f"Produit fini introuvable: {product_id}")
    stock_before = Decimal(str(db_product.stock_qty or 0))
    stock_after = round(stock_before + out_qty_dec, 4)
    if stock_before <= Decimal("0"):
        new_avg = round(total_cost_dec / out_qty_dec, 4)
    else:
        current_value = stock_before * Decimal(str(db_product.avg_cost or 0))
        new_value = current_value + total_cost_dec
        new_avg = round(new_value / stock_after, 4)
    current_sale_price = Decimal(str(db_product.sale_price or 0))
    sale_price = round(current_sale_price if current_sale_price > Decimal("0") else new_avg * Decimal("1.15"), 2)

    if batch is not None:
        batch.stock_qty_before = stock_before
        batch.avg_cost_before = Decimal(str(db_product.avg_cost or 0))
        batch.avg_cost_after = new_avg
    db_product.stock_qty = stock_after
    db_product.avg_cost = new_avg
    db_product.sale_price = sale_price
    await db.flush()
    await record_stock_movement(
        "finished",
        product_id,
        "in",
        out_qty_dec,
        "kg",
        stock_before,
        stock_after,
        "create_production",
        "production",
        reference_id,
        db=db,
    )
    invalidate_cache_domains("finished", "raw", "sales_sellable_items", "productions_context", "dashboard", "stock")


async def reverse_production(batch_id: int, db: AsyncSession | None = None) -> bool:
    async with unit_of_work(db, auto_commit=True) as session:
        return await _reverse_production_impl(batch_id, session)


async def _reverse_production_impl(batch_id: int, db: AsyncSession) -> bool:
    batch = await load_for_update(db, ProductionBatch, batch_id)
    if not batch:
        return False
    product = await load_for_update(db, FinishedProduct, batch.finished_product_id)
    prod_stock_before = Decimal(str(product.stock_qty if product else 0))
    prod_output_qty = Decimal(str(batch.output_quantity or 0))
    if not product or prod_stock_before < prod_output_qty:
        return False

    items_res = await db.execute(select(ProductionBatchItem).where(ProductionBatchItem.batch_id == batch_id))
    items = items_res.scalars().all()
    material_ids = {item.raw_material_id for item in items}
    material_res = await db.execute(
        select(RawMaterial).where(col(RawMaterial.id).in_(material_ids)).order_by(RawMaterial.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    materials = {material.id: material for material in material_res.scalars().all()}
    if material_ids != materials.keys():
        raise ValueError("Annulation impossible, une matière du lot est introuvable.")
    for item in items:
        material = materials[item.raw_material_id]
        mat_stock_before = Decimal(str(material.stock_qty if material else 0))
        item_qty_dec = Decimal(str(item.quantity or 0))
        mat_stock_after = mat_stock_before + item_qty_dec
        if material:
            material.stock_qty = mat_stock_after
        await db.flush()
        await record_stock_movement(
            "raw",
            int(item.raw_material_id),
            "in",
            item_qty_dec,
            "kg",
            mat_stock_before,
            mat_stock_after,
            "reverse_production",
            "production",
            batch_id,
            db=db,
        )
        # Restore raw material PMP using the batch item's own unit_cost_snapshot
        # instead of summing all historical purchases (which corrupts PMP).
        snapshot = item.unit_cost_snapshot
        item_cost = Decimal(str(snapshot)) if snapshot is not None else None
        if item_cost is not None and item_cost >= 0 and mat_stock_after > 0:
            mat_before_val = max(Decimal("0"), mat_stock_before) * Decimal(str(material.avg_cost or 0))
            material.avg_cost = round((mat_before_val + item_qty_dec * item_cost) / mat_stock_after, 4)
        await db.delete(item)
    await db.flush()

    prod_stock_after = max(Decimal("0.0"), round(prod_stock_before - prod_output_qty, 4))
    current_value = prod_stock_before * Decimal(str(product.avg_cost or 0))
    removed_value = Decimal(str(batch.production_cost or 0))
    restored_value = current_value - removed_value
    if (batch.stock_qty_before == prod_stock_after and batch.avg_cost_after == product.avg_cost
            and batch.avg_cost_before is not None):
        avg_cost_restored = batch.avg_cost_before
    elif prod_stock_after > Decimal("0") and restored_value > Decimal("0"):
        avg_cost_restored = round(restored_value / prod_stock_after, 4)
    else:
        avg_cost_restored = Decimal(str(product.avg_cost or 0))

    product.stock_qty = prod_stock_after
    product.avg_cost = avg_cost_restored
    await db.flush()
    await record_stock_movement(
        "finished",
        int(batch.finished_product_id),
        "out",
        prod_output_qty,
        "kg",
        prod_stock_before,
        prod_stock_after,
        "reverse_production",
        "production",
        batch_id,
        db=db,
    )
    await db.delete(batch)
    await db.flush()

    invalidate_cache_domains("finished", "raw", "sales_sellable_items", "productions_context", "dashboard", "stock")
    event = DomainEvent(
        "delete", "production", batch_id,
        f"Annulation production #{batch_id} - produit #{batch.finished_product_id} (-{prod_output_qty}kg)",
    )
    register_post_commit_hook(lambda: emit(event))
    return True
