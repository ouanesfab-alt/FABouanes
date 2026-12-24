from __future__ import annotations

from typing import Any, Dict, List, Tuple

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import and_, case, func, or_, select, text

from app.core.async_db import get_async_sessionmaker
from app.core.base_repository import AsyncRepository
from app.core.models import Client, Payment


class PaymentRepository(AsyncRepository[Payment]):
    """Asynchronous repository for the Payment model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, Payment)

    async def get_by_id(self, payment_id: int) -> Dict[str, Any] | None:
        sale_ref_expr = case(
            (
                and_(Payment.sale_kind == "finished", Payment.sale_id.is_not(None)),
                func.concat("Produit #", Payment.sale_id),
            ),
            (
                and_(Payment.sale_kind == "raw", Payment.raw_sale_id.is_not(None)),
                func.concat("Matière #", Payment.raw_sale_id),
            ),
            else_="-",
        )
        stmt = (
            select(*Payment.__table__.columns, Client.name.label("client_name"), sale_ref_expr.label("sale_ref"))
            .select_from(Payment)
            .join(Client, Client.id == Payment.client_id)
            .where(Payment.id == payment_id)
        )
        result = await self.session.execute(stmt)
        row = result.first()
        return dict(row._mapping) if row else None

    async def list_payments_paginated(
        self,
        search: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        kind: str | None = None,
        page: int = 1,
        page_size: int = 25,
    ) -> Tuple[List[Dict[str, Any]], int]:
        sale_ref_expr = case(
            (
                and_(Payment.sale_kind == "finished", Payment.sale_id.is_not(None)),
                func.concat("Produit #", Payment.sale_id),
            ),
            (
                and_(Payment.sale_kind == "raw", Payment.raw_sale_id.is_not(None)),
                func.concat("Matière #", Payment.raw_sale_id),
            ),
            else_="-",
        )

        stmt = (
            select(*Payment.__table__.columns, Client.name.label("client_name"), sale_ref_expr.label("sale_ref"))
            .select_from(Payment)
            .join(Client, Client.id == Payment.client_id)
        )

        if search:
            search_pattern = f"%{search}%"
            stmt = stmt.where(
                or_(Client.name.ilike(search_pattern), func.coalesce(Payment.notes, "").ilike(search_pattern))
            )

        if date_from:
            stmt = stmt.where(Payment.payment_date >= date_from)
        if date_to:
            stmt = stmt.where(Payment.payment_date <= date_to)

        if kind in {"versement", "avance"}:
            stmt = stmt.where(Payment.payment_type == kind)

        # Count using window function
        stmt = stmt.add_columns(func.count().over().label("_total_count"))

        # Order and paginate
        stmt = (
            stmt.order_by(Payment.payment_date.desc(), Payment.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        result = await self.session.execute(stmt)
        rows = [dict(row._mapping) for row in result.fetchall()]
        total = int(rows[0]["_total_count"]) if rows else 0
        return rows, total


# --- Legacy compatibility wrappers ---


async def payment_form_context(db: AsyncSession | None = None) -> dict:
    if db is None:
        async with get_async_sessionmaker()() as sess:
            return await _payment_form_context_impl(sess)
    return await _payment_form_context_impl(db)


async def attach_client_balances(db: AsyncSession, clients: list[dict]) -> list[dict]:
    """Attach real current_balance from clients_with_stats view when available."""
    if not clients:
        return clients
    try:
        bal_res = await db.execute(text("SELECT id, current_balance FROM clients_with_stats"))
        balance_map: dict[int, float] = {}
        for row in bal_res.fetchall():
            mapping = getattr(row, "_mapping", None)
            if mapping is not None and "id" in mapping and "current_balance" in mapping:
                balance_map[int(mapping["id"])] = float(mapping["current_balance"] or 0)
            elif isinstance(row, (tuple, list)) and len(row) >= 2:
                balance_map[int(row[0])] = float(row[1] or 0)
        for client in clients:
            cid = client.get("id")
            if cid is not None:
                client["current_balance"] = balance_map.get(int(cid), 0.0)
    except Exception:
        pass
    return clients


async def _payment_form_context_impl(db: AsyncSession) -> dict:
    from app.modules.payments.service import PaymentsService

    res = await db.execute(select(Client).order_by(Client.name))
    clients = [c.model_dump() for c in res.scalars().all()]
    await attach_client_balances(db, clients)
    open_sales = await PaymentsService(db).get_open_credit_entries()
    return {
        "clients": clients,
        "open_sales": open_sales,
    }


async def get_payment(payment_id: int, db: AsyncSession | None = None):
    if db is None:
        async with get_async_sessionmaker()() as session:
            return await _get_payment_impl(payment_id, session)
    return await _get_payment_impl(payment_id, db)


async def _get_payment_impl(payment_id: int, db: AsyncSession):
    stmt = select(Payment).where(Payment.id == payment_id)
    res = await db.execute(stmt)
    payment = res.scalars().first()
    return payment.model_dump() if payment else None


async def list_payments(
    search: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    kind: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[dict], int]:
    async with get_async_sessionmaker()() as session:
        repo = PaymentRepository(session)
        return await repo.list_payments_paginated(
            search=search, date_from=date_from, date_to=date_to, kind=kind, page=page, page_size=page_size
        )
