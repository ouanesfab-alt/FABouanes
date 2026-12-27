from __future__ import annotations

import base64
from decimal import Decimal

from sqlmodel import col
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admin.activity_service import log_activity
from app.core.audit import audit_event
from app.core.exceptions import ValidationError
from app.core.models import ClientKey, Purchase, PurchaseDocument, Supplier
from app.core.security import decrypt_val
from app.infra.perf_cache import async_cached_result, invalidate_cache_domains
from app.infra.storage import backup_database
from app.core.uow import unit_of_work
from app.utils.pagination import paginate_sequence


async def contacts_context(
    filter_type: str = "all",
    filter_name: str = "",
    args=None,
    path: str = "/contacts",
    db: AsyncSession | None = None,
) -> dict:
    normalized_type = (filter_type or "all").strip().lower() or "all"
    normalized_name = (filter_name or "").strip().lower()

    async def load():
        async with unit_of_work(db) as session:
            return await _build_contacts_context(normalized_type, normalized_name, filter_name or "", session)

    base = await async_cached_result(
        ("contacts_context", normalized_type, normalized_name),
        load,
        ttl_seconds=6.0,
    )
    contacts, pagination = paginate_sequence(list(base["contacts"]), args or {}, path)
    return {
        **base,
        "contacts": contacts,
        "pagination": pagination,
    }


async def _build_contacts_context(filter_type: str, filter_name: str, raw_filter_name: str, db: AsyncSession) -> dict:
    res = await db.execute(
        text("""
        SELECT * FROM (
            SELECT 'Client' AS contact_type, c.id, c.name, c.phone, c.address, c.notes,
                   c.opening_credit
                   + COALESCE((SELECT SUM(total) FROM sales s WHERE s.client_id = c.id AND s.sale_type = 'credit'), 0)
                   + COALESCE((SELECT SUM(total) FROM raw_sales rs WHERE rs.client_id = c.id AND rs.sale_type = 'credit'), 0)
                   - COALESCE((SELECT SUM(amount) FROM payments p WHERE p.client_id = c.id AND p.payment_type = 'versement'), 0)
                   - COALESCE((SELECT SUM(amount) FROM payments p WHERE p.client_id = c.id AND p.payment_type = 'avance'), 0) AS current_balance,
                   COALESCE((SELECT SUM(total) FROM sales s WHERE s.client_id = c.id), 0)
                   + COALESCE((SELECT SUM(total) FROM raw_sales rs WHERE rs.client_id = c.id), 0) AS total_amount,
                   COALESCE((SELECT SUM(amount) FROM payments p WHERE p.client_id = c.id AND p.payment_type = 'versement'), 0) AS total_paid,
                   COALESCE((SELECT SUM(amount) FROM payments p WHERE p.client_id = c.id AND p.payment_type = 'avance'), 0) AS total_advance
            FROM clients c
            UNION ALL
            SELECT 'Fournisseur' AS contact_type, s.id, s.name, s.phone, s.address, s.notes,
                   COALESCE((SELECT SUM(total) FROM purchases p WHERE p.supplier_id = s.id), 0)
                   - COALESCE((SELECT SUM(amount) FROM supplier_payments sp WHERE sp.supplier_id = s.id), 0) AS current_balance,
                   COALESCE((SELECT SUM(total) FROM purchases p WHERE p.supplier_id = s.id), 0) AS total_amount,
                   COALESCE((SELECT SUM(amount) FROM supplier_payments sp WHERE sp.supplier_id = s.id), 0) AS total_paid,
                   0 AS total_advance
            FROM suppliers s
        ) x ORDER BY contact_type, name
        """)
    )
    rows = res.all()
    row_dicts = []
    for row in rows:
        row_dict = dict(row._mapping)
        if filter_type == "client" and row_dict["contact_type"] != "Client":
            continue
        if filter_type == "supplier" and row_dict["contact_type"] != "Fournisseur":
            continue
        row_dicts.append(row_dict)

    client_ids = [r["id"] for r in row_dicts if r["contact_type"] == "Client" and r.get("id") is not None]
    keys_map: dict[int, bytes] = {}
    if client_ids:
        stmt_keys = select(ClientKey.client_id, ClientKey.encryption_key).where(col(ClientKey.client_id).in_(client_ids))
        res_keys = await db.execute(stmt_keys)
        for key_row in res_keys.all():
            mapping = getattr(key_row, "_mapping", None)
            if mapping is not None and "client_id" in mapping and "encryption_key" in mapping:
                cid, enc_k = mapping["client_id"], mapping["encryption_key"]
            else:
                try:
                    cid, enc_k = key_row[0], key_row[1]
                except (IndexError, TypeError, KeyError):
                    continue
            if isinstance(cid, int) and isinstance(enc_k, (str, bytes)) and enc_k:
                keys_map[cid] = base64.b64decode(enc_k)

    filtered_rows = []
    for row_dict in row_dicts:
        if row_dict["contact_type"] == "Client":
            key = keys_map.get(row_dict["id"])
            row_dict["phone"] = decrypt_val(row_dict["phone"], key)
            row_dict["address"] = decrypt_val(row_dict["address"], key)
        haystack = f"{row_dict['name']} {row_dict['phone'] or ''} {row_dict['address'] or ''}".lower()
        if filter_name and filter_name not in haystack:
            continue
        filtered_rows.append(row_dict)
    return {
        "contacts": filtered_rows,
        "filter_type": filter_type,
        "filter_name": raw_filter_name,
    }


async def create_supplier_from_form(form, db: AsyncSession | None = None) -> int:
    name = str(form["name"]).strip()
    async with unit_of_work(db, auto_commit=True) as session:
        supplier_id, created = await _create_supplier_from_form_impl(form, session)
    log_activity("create_supplier", "supplier", supplier_id, name)
    audit_event("create_supplier", "supplier", supplier_id, after=created)
    backup_database("create_supplier")
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")
    return supplier_id


async def _create_supplier_from_form_impl(form, db: AsyncSession) -> tuple[int, dict | None]:
    name = str(form["name"]).strip()
    new_supplier = Supplier(
        name=name,
        phone=str(form.get("phone", "")).strip(),
        address=str(form.get("address", "")).strip(),
        notes=str(form.get("notes", "")).strip(),
    )
    db.add(new_supplier)
    await db.flush()

    supplier_id = new_supplier.id
    assert supplier_id is not None
    created = await _get_supplier_impl(supplier_id, db)
    return supplier_id, created


async def get_supplier(supplier_id: int, db: AsyncSession | None = None):
    async with unit_of_work(db) as session:
        return await _get_supplier_impl(supplier_id, session)


async def _get_supplier_impl(supplier_id: int, db: AsyncSession):
    stmt = select(Supplier).where(Supplier.id == supplier_id)
    res = await db.execute(stmt)
    supplier = res.scalars().first()
    return supplier.model_dump() if supplier else None


async def update_supplier_from_form(supplier_id: int, form, db: AsyncSession | None = None) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        before, updated = await _update_supplier_from_form_impl(supplier_id, form, session)
    if before is not None:
        log_activity("update_supplier", "supplier", supplier_id, str(form["name"]).strip())
        audit_event("update_supplier", "supplier", supplier_id, before=before, after=updated)
        backup_database("update_supplier")
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")


async def _update_supplier_from_form_impl(supplier_id: int, form, db: AsyncSession) -> tuple[dict | None, dict | None]:
    before = await _get_supplier_impl(supplier_id, db)

    stmt = select(Supplier).where(Supplier.id == supplier_id)
    res = await db.execute(stmt)
    supplier = res.scalars().first()
    if supplier:
        supplier.name = str(form["name"]).strip()
        supplier.phone = str(form.get("phone", "")).strip()
        supplier.address = str(form.get("address", "")).strip()
        supplier.notes = str(form.get("notes", "")).strip()
        db.add(supplier)

    updated = await _get_supplier_impl(supplier_id, db)
    return before, updated


async def has_supplier_operations(supplier_id: int, db: AsyncSession | None = None) -> bool:
    async with unit_of_work(db) as session:
        return await _has_supplier_operations_impl(supplier_id, session)


async def _has_supplier_operations_impl(supplier_id: int, db: AsyncSession) -> bool:
    from app.core.models import SupplierPayment

    stmt1 = select(func.count()).select_from(Purchase).where(Purchase.supplier_id == supplier_id)
    stmt2 = select(func.count()).select_from(PurchaseDocument).where(PurchaseDocument.supplier_id == supplier_id)
    stmt3 = select(func.count()).select_from(SupplierPayment).where(SupplierPayment.supplier_id == supplier_id)
    p_count = (await db.execute(stmt1)).scalar() or 0
    d_count = (await db.execute(stmt2)).scalar() or 0
    sp_count = (await db.execute(stmt3)).scalar() or 0
    return bool(p_count or d_count or sp_count)


async def delete_supplier_by_id(supplier_id: int, db: AsyncSession | None = None) -> None:
    async with unit_of_work(db, auto_commit=True) as session:
        before = await _delete_supplier_by_id_impl(supplier_id, session)
    if before is not None:
        log_activity("delete_supplier", "supplier", supplier_id, "Suppression fournisseur")
        audit_event("delete_supplier", "supplier", supplier_id, before=before, after=None)
        backup_database("delete_supplier")
    invalidate_cache_domains("contacts_context", "supplier_detail_context", "supplier", "clients")


async def _delete_supplier_by_id_impl(supplier_id: int, db: AsyncSession) -> dict | None:
    if await _has_supplier_operations_impl(supplier_id, db):
        raise ValidationError("Impossible de supprimer ce fournisseur car il possède des achats associés.")

    before = await _get_supplier_impl(supplier_id, db)

    stmt = select(Supplier).where(Supplier.id == supplier_id)
    res = await db.execute(stmt)
    supplier = res.scalars().first()
    if supplier:
        await db.delete(supplier)

    return before


async def get_supplier_detail_context(
    supplier_id: int, args=None, path: str | None = None, db: AsyncSession | None = None
) -> dict | None:
    async def load():
        async with unit_of_work(db) as session:
            return await _build_supplier_detail_context(supplier_id, session)

    base = await async_cached_result(("supplier_detail_context", int(supplier_id)), load, ttl_seconds=6.0)
    if not base:
        return None
    purchases, pagination = paginate_sequence(
        list(base["purchases"]), args or {}, path or f"/contacts/suppliers/{supplier_id}"
    )
    return {
        **base,
        "purchases": purchases,
        "pagination": pagination,
    }


async def _build_supplier_detail_context(supplier_id: int, db: AsyncSession) -> dict | None:
    supplier = await _get_supplier_impl(supplier_id, db)
    if not supplier:
        return None
    res = await db.execute(
        text("""
        SELECT p.id, p.document_id, p.purchase_date AS event_date,
               COALESCE(NULLIF(p.custom_item_name, ''), fp.name, r.name, 'Article') AS designation,
               p.quantity, COALESCE(p.unit, fp.default_unit, r.unit, 'kg') AS unit, p.unit_price, p.total, p.notes
        FROM purchases p
        LEFT JOIN raw_materials r ON r.id = p.raw_material_id
        LEFT JOIN finished_products fp ON fp.id = p.finished_product_id
        WHERE p.supplier_id = :supplier_id
        ORDER BY p.purchase_date DESC, p.id DESC
        """),
        {"supplier_id": supplier_id},
    )
    purchases_rows = [dict(row._mapping) for row in res.all()]
    total_amount = float(sum((Decimal(str(item["total"] or 0)) for item in purchases_rows), Decimal("0.00")))
    return {
        "supplier": supplier,
        "purchases": purchases_rows,
        "purchase_count": len(purchases_rows),
        "total_amount": total_amount,
    }
