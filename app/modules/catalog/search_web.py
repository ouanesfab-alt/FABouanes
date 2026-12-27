"""Endpoint de recherche globale - authentifié par session web (cookie)."""

from __future__ import annotations

import logging
import math
import re
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlmodel import col
from sqlalchemy import String, cast, func, label, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.async_db import get_async_session
from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    ProductionBatch,
    Purchase,
    RawMaterial,
    RawSale,
    Sale,
    Supplier,
)
from app.web.deps import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

# ── Helpers ──────────────────────────────────────────────────────────────────


def _parse_date_query(q: str) -> str | None:
    """
    Détecte si la requête ressemble à une date et la convertit en YYYY-MM-DD.
    Formats acceptés :
      - YYYY-MM-DD  →  2026-05-17
      - DD/MM/YYYY  →  17/05/2026
      - DD/MM/YY    →  17/05/26
      - DD/MM       →  17/05  (année courante)
    Retourne None si la chaîne n'est pas une date.
    """
    q = q.strip()
    today = date.today()

    # YYYY-MM-DD
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", q)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass

    # DD/MM/YYYY
    m = re.fullmatch(r"(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{4})", q)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            pass

    # DD/MM/YY
    m = re.fullmatch(r"(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{2})", q)
    if m:
        try:
            year = 2000 + int(m.group(3))
            return date(year, int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            pass

    # DD/MM  (année courante)
    m = re.fullmatch(r"(\d{1,2})[/\-\.](\d{1,2})", q)
    if m:
        try:
            return date(today.year, int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            pass

    return None


def _partial_date_like(q: str) -> str | None:
    """
    Détecte une date partielle (mois/année) et retourne un LIKE pattern pour SQL.
    Ex: '05/2026' → '2026-05-%'
    """
    m = re.fullmatch(r"(\d{1,2})[/\-\.](\d{4})", q.strip())
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}-%"
    # Année seule ex: '2026'
    m = re.fullmatch(r"(\d{4})", q.strip())
    if m:
        return f"{m.group(1)}-%"
    return None


# ── Recherche par Catégorie ──────────────────────────────────────────────────


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _search_numeric_matches(db: AsyncSession, q: str, results: list) -> None:
    try:
        cleaned = q.replace(" ", "").replace(",", ".")
        amount_val = float(cleaned)
    except ValueError:
        return

    if not math.isfinite(amount_val):
        return

    lo, hi = sorted((amount_val * 0.95, amount_val * 1.05))

    # 1. Ventes (finies et matières brutes)
    subq_sales = (
        select(
            func.coalesce(Client.name, "Comptoir").label("client_name"),
            label("item_name", col(FinishedProduct.name)),
            col(Sale.total),
            col(Sale.sale_date),
        )
        .select_from(Sale)
        .outerjoin(Client, col(Client.id) == col(Sale.client_id))
        .join(FinishedProduct, col(FinishedProduct.id) == col(Sale.finished_product_id))
        .where(col(Sale.total).between(lo, hi))
    )

    subq_raw_sales = (
        select(
            func.coalesce(Client.name, "Comptoir").label("client_name"),
            label("item_name", col(RawMaterial.name)),
            col(RawSale.total),
            col(RawSale.sale_date),
        )
        .select_from(RawSale)
        .outerjoin(Client, col(Client.id) == col(RawSale.client_id))
        .join(RawMaterial, col(RawMaterial.id) == col(RawSale.raw_material_id))
        .where(col(RawSale.total).between(lo, hi))
    )

    u = union_all(subq_sales, subq_raw_sales).subquery()
    stmt_sales = (
        select(u.c.client_name, u.c.item_name, u.c.total, u.c.sale_date).order_by(u.c.sale_date.desc()).limit(5)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_sales)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Vente — {row['client_name']}",
                    "sub": f"{row['item_name']} · {fmt} · {row['sale_date']}",
                    "icon": "bi-receipt",
                    "type": "Vente",
                    "href": "/sales",
                }
            )
    except Exception as exc:
        logger.warning("Numeric sales search failed: %s", exc)

    # 2. Achats
    stmt_purchases = (
        select(
            func.coalesce(Supplier.name, "Inconnu").label("supplier_name"),
            func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name).label("material_name"),
            col(Purchase.total),
            col(Purchase.purchase_date),
        )
        .select_from(Purchase)
        .outerjoin(Supplier, col(Supplier.id) == col(Purchase.supplier_id))
        .outerjoin(RawMaterial, col(RawMaterial.id) == col(Purchase.raw_material_id))
        .where(col(Purchase.total).between(lo, hi))
        .order_by(col(Purchase.purchase_date).desc())
        .limit(4)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_purchases)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Achat — {row['supplier_name']}",
                    "sub": f"{row['material_name']} · {fmt} · {row['purchase_date']}",
                    "icon": "bi-cart",
                    "type": "Achat",
                    "href": "/purchases",
                }
            )
    except Exception as exc:
        logger.warning("Numeric purchases search failed: %s", exc)

    # 3. Versements
    stmt_payments = (
        select(label("client_name", col(Client.name)), col(Payment.amount), col(Payment.payment_type), col(Payment.payment_date))
        .select_from(Payment)
        .join(Client, col(Client.id) == col(Payment.client_id))
        .where(col(Payment.amount).between(lo, hi))
        .order_by(col(Payment.payment_date).desc())
        .limit(4)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_payments)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['amount'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Versement — {row['client_name']}",
                    "sub": f"{fmt} · {row['payment_type']} · {row['payment_date']}",
                    "icon": "bi-cash-stack",
                    "type": "Paiement",
                    "href": "/payments",
                }
            )
    except Exception as exc:
        logger.warning("Numeric payments search failed: %s", exc)

    # 4. Production
    stmt_prod = (
        select(
            label("product_name", col(FinishedProduct.name)), col(ProductionBatch.output_quantity), col(ProductionBatch.production_date)
        )
        .select_from(ProductionBatch)
        .join(FinishedProduct, col(FinishedProduct.id) == col(ProductionBatch.finished_product_id))
        .where(col(ProductionBatch.output_quantity).between(lo, hi))
        .order_by(col(ProductionBatch.production_date).desc())
        .limit(4)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_prod)
            rows = res.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": f"Production — {row['product_name']}",
                    "sub": f"{int(row['output_quantity'] or 0)} unités · {row['production_date']}",
                    "icon": "bi-gear",
                    "type": "Production",
                    "href": "/production",
                }
            )
    except Exception as exc:
        logger.warning("Numeric production search failed: %s", exc)


async def _search_date_matches(db: AsyncSession, q: str, results: list) -> None:
    exact_date = _parse_date_query(q)
    partial_date_like = _partial_date_like(q) if not exact_date else None

    if not (exact_date or partial_date_like):
        return

    # Ventes
    if exact_date:
        cond_sale = cast(Sale.sale_date, String) == exact_date
        cond_raw = cast(RawSale.sale_date, String) == exact_date
        cond_pur = cast(Purchase.purchase_date, String) == exact_date
        cond_pay = cast(Payment.payment_date, String) == exact_date
    else:
        cond_sale = cast(Sale.sale_date, String).like(partial_date_like)
        cond_raw = cast(RawSale.sale_date, String).like(partial_date_like)
        cond_pur = cast(Purchase.purchase_date, String).like(partial_date_like)
        cond_pay = cast(Payment.payment_date, String).like(partial_date_like)

    s1 = (
        select(
            func.coalesce(Client.name, "Comptoir").label("client_name"),
            label("item_name", col(FinishedProduct.name)),
            col(Sale.total),
            col(Sale.sale_date),
        )
        .select_from(Sale)
        .outerjoin(Client, col(Client.id) == col(Sale.client_id))
        .join(FinishedProduct, col(FinishedProduct.id) == col(Sale.finished_product_id))
        .where(cond_sale)
    )

    s2 = (
        select(
            func.coalesce(Client.name, "Comptoir").label("client_name"),
            label("item_name", col(RawMaterial.name)),
            col(RawSale.total),
            col(RawSale.sale_date),
        )
        .select_from(RawSale)
        .outerjoin(Client, col(Client.id) == col(RawSale.client_id))
        .join(RawMaterial, col(RawMaterial.id) == col(RawSale.raw_material_id))
        .where(cond_raw)
    )

    u = union_all(s1, s2).subquery()
    stmt_sales = (
        select(u.c.client_name, u.c.item_name, u.c.total, u.c.sale_date).order_by(u.c.sale_date.desc()).limit(5)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_sales)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Vente — {row['client_name']}",
                    "sub": f"{row['item_name']} · {fmt} · {row['sale_date']}",
                    "icon": "bi-receipt",
                    "type": "Vente",
                    "href": "/sales",
                }
            )
    except Exception as exc:
        logger.warning("Date sales search failed: %s", exc)

    stmt_pur = (
        select(
            func.coalesce(Supplier.name, "Inconnu").label("supplier_name"),
            func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name).label("material_name"),
            col(Purchase.total),
            col(Purchase.purchase_date),
        )
        .select_from(Purchase)
        .outerjoin(Supplier, col(Supplier.id) == col(Purchase.supplier_id))
        .outerjoin(RawMaterial, col(RawMaterial.id) == col(Purchase.raw_material_id))
        .where(cond_pur)
        .order_by(col(Purchase.purchase_date).desc())
        .limit(4)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_pur)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Achat — {row['supplier_name']}",
                    "sub": f"{row['material_name']} · {fmt} · {row['purchase_date']}",
                    "icon": "bi-cart",
                    "type": "Achat",
                    "href": "/purchases",
                }
            )
    except Exception as exc:
        logger.warning("Date purchases search failed: %s", exc)

    stmt_pay = (
        select(label("client_name", col(Client.name)), col(Payment.amount), col(Payment.payment_type), col(Payment.payment_date))
        .select_from(Payment)
        .join(Client, col(Client.id) == col(Payment.client_id))
        .where(cond_pay)
        .order_by(col(Payment.payment_date).desc())
        .limit(4)
    )
    try:
        async with db.begin_nested():
            res = await db.execute(stmt_pay)
            rows = res.mappings().all()
        for row in rows:
            fmt = f"{float(row['amount'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Versement — {row['client_name']}",
                    "sub": f"{fmt} · {row['payment_type']} · {row['payment_date']}",
                    "icon": "bi-cash-stack",
                    "type": "Paiement",
                    "href": "/payments",
                }
            )
    except Exception as exc:
        logger.warning("Date payments search failed: %s", exc)


async def _search_text_matches(db: AsyncSession, needle: str, results: list) -> None:
    try:
        async with db.begin_nested():
            res_clients = await db.execute(
                select(col(Client.id), col(Client.name), col(Client.phone), col(Client.address))
                .where(
                    func.lower(Client.name).like(needle, escape="\\")
                    | func.lower(func.coalesce(Client.phone, "")).like(needle, escape="\\")
                )
                .order_by(col(Client.name))
                .limit(5)
            )
            rows = res_clients.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": row["name"],
                    "sub": row["phone"] or row["address"] or "",
                    "icon": "bi-person",
                    "type": "Client",
                    "href": f"/contacts/clients/{row['id']}",
                }
            )
    except Exception as exc:
        logger.warning("Text clients search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_suppliers = await db.execute(
                select(col(Supplier.id), col(Supplier.name), col(Supplier.phone))
                .where(
                    func.lower(Supplier.name).like(needle, escape="\\")
                    | func.lower(func.coalesce(Supplier.phone, "")).like(needle, escape="\\")
                )
                .order_by(col(Supplier.name))
                .limit(3)
            )
            rows = res_suppliers.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": row["name"],
                    "sub": row["phone"] or "",
                    "icon": "bi-truck",
                    "type": "Fournisseur",
                    "href": f"/contacts/suppliers/{row['id']}",
                }
            )
    except Exception as exc:
        logger.warning("Text suppliers search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_raw = await db.execute(
                select(col(RawMaterial.id), col(RawMaterial.name), col(RawMaterial.unit))
                .where(func.lower(RawMaterial.name).like(needle, escape="\\"))
                .order_by(col(RawMaterial.name))
                .limit(4)
            )
            rows = res_raw.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": row["name"],
                    "sub": row["unit"] or "",
                    "icon": "bi-box",
                    "type": "Matière",
                    "href": "/catalog",
                }
            )
    except Exception as exc:
        logger.warning("Text raw materials search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_finished = await db.execute(
                select(col(FinishedProduct.id), col(FinishedProduct.name), label("unit", col(FinishedProduct.default_unit)))
                .where(func.lower(FinishedProduct.name).like(needle, escape="\\"))
                .order_by(col(FinishedProduct.name))
                .limit(4)
            )
            rows = res_finished.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": row["name"],
                    "sub": row["unit"] or "",
                    "icon": "bi-box-seam",
                    "type": "Produit",
                    "href": "/catalog",
                }
            )
    except Exception as exc:
        logger.warning("Text finished products search failed: %s", exc)

    try:
        s1 = (
            select(
                func.coalesce(Client.name, "Comptoir").label("client_name"),
                label("item_name", col(FinishedProduct.name)),
                col(Sale.total),
                col(Sale.sale_date),
            )
            .select_from(Sale)
            .outerjoin(Client, col(Client.id) == col(Sale.client_id))
            .join(FinishedProduct, col(FinishedProduct.id) == col(Sale.finished_product_id))
            .where(
                func.lower(func.coalesce(Client.name, "")).like(needle, escape="\\")
                | func.lower(FinishedProduct.name).like(needle, escape="\\")
            )
        )
        s2 = (
            select(
                func.coalesce(Client.name, "Comptoir").label("client_name"),
                func.coalesce(func.nullif(RawSale.custom_item_name, ""), RawMaterial.name).label("item_name"),
                col(RawSale.total),
                col(RawSale.sale_date),
            )
            .select_from(RawSale)
            .outerjoin(Client, col(Client.id) == col(RawSale.client_id))
            .join(RawMaterial, col(RawMaterial.id) == col(RawSale.raw_material_id))
            .where(
                func.lower(func.coalesce(Client.name, "")).like(needle, escape="\\")
                | func.lower(RawMaterial.name).like(needle, escape="\\")
                | func.lower(func.coalesce(RawSale.custom_item_name, "")).like(needle, escape="\\")
            )
        )
        u = union_all(s1, s2).subquery()
        async with db.begin_nested():
            res_sales = await db.execute(
                select(u.c.client_name, u.c.item_name, u.c.total, u.c.sale_date).order_by(u.c.sale_date.desc()).limit(5)
            )
            rows = res_sales.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Vente — {row['client_name']}",
                    "sub": f"{row['item_name']} · {fmt} · {row['sale_date']}",
                    "icon": "bi-receipt",
                    "type": "Vente",
                    "href": "/sales",
                }
            )
    except Exception as exc:
        logger.warning("Text sales search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_purchases = await db.execute(
                select(
                    func.coalesce(Supplier.name, "Inconnu").label("supplier_name"),
                    func.coalesce(func.nullif(Purchase.custom_item_name, ""), RawMaterial.name).label("material_name"),
                    col(Purchase.total),
                    col(Purchase.purchase_date),
                )
                .select_from(Purchase)
                .outerjoin(Supplier, col(Supplier.id) == col(Purchase.supplier_id))
                .outerjoin(RawMaterial, col(RawMaterial.id) == col(Purchase.raw_material_id))
                .where(
                    func.lower(func.coalesce(Supplier.name, "")).like(needle, escape="\\")
                    | func.lower(func.coalesce(RawMaterial.name, "")).like(needle, escape="\\")
                    | func.lower(func.coalesce(Purchase.custom_item_name, "")).like(needle, escape="\\")
                )
                .order_by(col(Purchase.purchase_date).desc())
                .limit(4)
            )
            rows = res_purchases.mappings().all()
        for row in rows:
            fmt = f"{float(row['total'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Achat — {row['supplier_name']}",
                    "sub": f"{row['material_name']} · {fmt} · {row['purchase_date']}",
                    "icon": "bi-cart",
                    "type": "Achat",
                    "href": "/purchases",
                }
            )
    except Exception as exc:
        logger.warning("Text purchases search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_prod = await db.execute(
                select(
                    label("product_name", col(FinishedProduct.name)),
                    col(ProductionBatch.output_quantity),
                    col(ProductionBatch.production_date),
                )
                .select_from(ProductionBatch)
                .join(FinishedProduct, col(FinishedProduct.id) == col(ProductionBatch.finished_product_id))
                .where(func.lower(FinishedProduct.name).like(needle, escape="\\"))
                .order_by(col(ProductionBatch.production_date).desc())
                .limit(4)
            )
            rows = res_prod.mappings().all()
        for row in rows:
            results.append(
                {
                    "title": f"Production — {row['product_name']}",
                    "sub": f"{int(row['output_quantity'] or 0)} unités · {row['production_date']}",
                    "icon": "bi-gear",
                    "type": "Production",
                    "href": "/production",
                }
            )
    except Exception as exc:
        logger.warning("Text production search failed: %s", exc)

    try:
        async with db.begin_nested():
            res_payments = await db.execute(
                select(label("client_name", col(Client.name)), col(Payment.amount), col(Payment.payment_type), col(Payment.payment_date))
                .select_from(Payment)
                .join(Client, col(Client.id) == col(Payment.client_id))
                .where(func.lower(Client.name).like(needle, escape="\\"))
                .order_by(col(Payment.payment_date).desc())
                .limit(4)
            )
            rows = res_payments.mappings().all()
        for row in rows:
            fmt = f"{float(row['amount'] or 0):,.0f} DA".replace(",", " ")
            results.append(
                {
                    "title": f"Versement — {row['client_name']}",
                    "sub": f"{fmt} · {row['payment_type']} · {row['payment_date']}",
                    "icon": "bi-cash-stack",
                    "type": "Paiement",
                    "href": "/payments",
                }
            )
    except Exception as exc:
        logger.warning("Text payments search failed: %s", exc)


# ── Endpoint ──────────────────────────────────────────────────────────────────


@router.get("/api/search", name="global_search")
async def global_search(
    request: Request,
    db: AsyncSession = Depends(get_async_session),
):
    """Recherche globale par session web (pas de token Bearer requis)."""
    user = get_current_user(request)
    if not user:
        return JSONResponse({"data": []}, status_code=401)

    q = request.query_params.get("q", "").strip()
    if len(q) < 2:
        return JSONResponse({"data": []})

    results: list[dict[str, str]] = []
    needle = f"%{_escape_like(q.lower())}%"

    await _search_numeric_matches(db, q, results)
    await _search_date_matches(db, q, results)
    await _search_text_matches(db, needle, results)

    return JSONResponse({"data": results})
