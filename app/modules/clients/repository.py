from __future__ import annotations

from typing import Any, Dict, List, Tuple

from sqlmodel import col
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import case, func, literal, literal_column, or_, select, text, union_all

from app.core.base_repository import AsyncRepository
from app.core.models import Client, ClientHistory, FinishedProduct, Payment, RawMaterial, RawSale, Sale
from app.utils.pagination import MAX_PAGE_SIZE


def client_history_order():
    """Keep Excel rows in file order, then follow recalc_client_history_balances."""
    imported = ClientHistory.source == literal_column("'import_excel'")
    return (
        case((imported, literal_column("0")), else_=literal_column("1")),
        case((imported, None), else_=ClientHistory.operation_date),
        ClientHistory.ordre_import,
        ClientHistory.id,
    )


class ClientRepository(AsyncRepository[Client]):
    """Asynchronous repository for the Client model."""

    def __init__(self, session: AsyncSession):
        super().__init__(session, Client)

    async def get_by_id(self, client_id: int) -> Client | None:
        """Fetch client by ID."""
        return await self.get(client_id)

    async def list_clients(
        self, search: str | None = None, page: int = 1, page_size: int = 25
    ) -> Tuple[List[Client], int]:
        """Fetch paginated clients with optional search filter."""
        page = max(1, int(page))
        page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
        offset = (page - 1) * page_size
        statement = select(Client)

        if search:
            search_filter = f"%{search}%"
            statement = statement.where(
                or_(
                    col(Client.name).ilike(search_filter),
                    col(Client.phone).ilike(search_filter),
                    col(Client.address).ilike(search_filter),
                )
            )

        # Count total
        count_stmt = select(func.count()).select_from(statement.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        # Paginate results
        statement = statement.order_by(Client.name).offset(offset).limit(page_size)
        results = await self.session.execute(statement)
        clients = list(results.scalars().all())

        return clients, total

    async def find_by_name(self, name: str) -> Client | None:
        """Fetch client by case-insensitive name."""
        statement = select(Client).where(func.lower(Client.name) == name.strip().lower())
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def has_operations(self, client_id: int) -> bool:
        """Check if client has any opening balance, sales, documents, history, or payments (prevents deletion)."""
        from app.core.models import ClientHistory, ImportedClientHistory, SaleDocument

        stmt_oc = select(literal(1)).where(Client.id == client_id, Client.opening_credit > 0)
        stmt1 = select(literal(1)).where(Sale.client_id == client_id)
        stmt2 = select(literal(1)).where(RawSale.client_id == client_id)
        stmt3 = select(literal(1)).where(Payment.client_id == client_id)
        stmt4 = select(literal(1)).where(SaleDocument.client_id == client_id)
        stmt5 = select(literal(1)).where(ClientHistory.client_id == client_id)
        stmt6 = select(literal(1)).where(ImportedClientHistory.client_id == client_id)
        union_stmt = union_all(stmt_oc, stmt1, stmt2, stmt3, stmt4, stmt5, stmt6).limit(1)
        result = await self.session.execute(union_stmt)
        return result.first() is not None

    async def get_timeline(self, client_id: int) -> List[Dict[str, Any]]:
        """Build full client timeline: sales + raw_sales + payments."""
        stmt_finished = (
            select(
                col(Sale.id).label("row_id"),
                col(Sale.document_id).label("document_id"),
                func.coalesce(Sale.document_id, Sale.id).label("sort_sequence"),
                col(Sale.sale_date).label("event_date"),
                literal(None).label("designation"),
                col(FinishedProduct.name).label("item_name"),
                col(Sale.quantity).label("quantity"),
                col(Sale.unit).label("unit"),
                col(Sale.total).label("purchase_amount"),
                case((Sale.sale_type == "cash", Sale.total), else_=0.0).label("payment_amount"),
                literal("sale_finished").label("event_type"),
                col(Sale.sale_type).label("sale_type"),
            )
            .select_from(Sale)
            .join(FinishedProduct, FinishedProduct.id == Sale.finished_product_id)
            .where(Sale.client_id == client_id)
        )

        stmt_raw = (
            select(
                col(RawSale.id).label("row_id"),
                col(RawSale.document_id).label("document_id"),
                func.coalesce(RawSale.document_id, RawSale.id).label("sort_sequence"),
                col(RawSale.sale_date).label("event_date"),
                literal(None).label("designation"),
                func.coalesce(func.nullif(RawSale.custom_item_name, ""), RawMaterial.name).label("item_name"),
                col(RawSale.quantity).label("quantity"),
                col(RawSale.unit).label("unit"),
                col(RawSale.total).label("purchase_amount"),
                case((RawSale.sale_type == "cash", RawSale.total), else_=0.0).label("payment_amount"),
                literal("sale_raw").label("event_type"),
                col(RawSale.sale_type).label("sale_type"),
            )
            .select_from(RawSale)
            .join(RawMaterial, RawMaterial.id == RawSale.raw_material_id)
            .where(RawSale.client_id == client_id)
        )

        p_designation_expr = case(
            (Payment.sale_kind == "raw", "Versement lié à la vente matière"),
            (Payment.sale_kind == "finished", "Versement lié à la vente produit"),
            else_=func.coalesce(
                func.nullif(Payment.notes, ""),
                case((Payment.payment_type == "avance", "Avance client"), else_="Versement client"),
            ),
        )

        stmt_payments = (
            select(
                col(Payment.id).label("row_id"),
                literal(None).label("document_id"),
                col(Payment.id).label("sort_sequence"),
                col(Payment.payment_date).label("event_date"),
                p_designation_expr.label("designation"),
                literal(None).label("item_name"),
                literal(None).label("quantity"),
                literal(None).label("unit"),
                literal(0.0).label("purchase_amount"),
                col(Payment.amount).label("payment_amount"),
                case((Payment.payment_type == "avance", "advance"), else_="payment").label("event_type"),
                literal(None).label("sale_type"),
            )
            .select_from(Payment)
            .where(Payment.client_id == client_id)
        )

        union_stmt = union_all(stmt_finished, stmt_raw, stmt_payments).subquery("events")

        history_kind = case(
            (col(ClientHistory.sale_id).is_not(None), "sale_finished"),
            (col(ClientHistory.raw_sale_id).is_not(None), "sale_raw"),
            else_="payment",
        )
        history_ref = func.coalesce(ClientHistory.sale_id, ClientHistory.raw_sale_id, ClientHistory.payment_id)
        positions = (
            select(
                history_kind.label("kind"),
                history_ref.label("ref"),
                ClientHistory.ordre_import,
                ClientHistory.id,
            )
            .where(ClientHistory.client_id == client_id, ClientHistory.source != "import_excel")
            .distinct(history_kind, history_ref)
            .order_by(history_kind, history_ref, ClientHistory.ordre_import, ClientHistory.id)
            .subquery("positions")
        )
        event_kind = case((union_stmt.c.event_type == "advance", "payment"), else_=union_stmt.c.event_type)
        event_order = (
            union_stmt.c.event_date,
            positions.c.ordre_import.asc().nulls_last(),
            positions.c.id.asc().nulls_last(),
            case((event_kind == "payment", 1), else_=0),
            union_stmt.c.sort_sequence,
            union_stmt.c.row_id,
            union_stmt.c.event_type,
        )
        stmt = select(
            union_stmt.c.row_id,
            union_stmt.c.document_id,
            func.row_number().over(order_by=event_order).label("sort_sequence"),
            union_stmt.c.event_date,
            union_stmt.c.designation,
            union_stmt.c.item_name,
            union_stmt.c.quantity,
            union_stmt.c.unit,
            union_stmt.c.purchase_amount,
            union_stmt.c.payment_amount,
            union_stmt.c.event_type,
            union_stmt.c.sale_type,
        ).outerjoin(
            positions,
            (positions.c.kind == event_kind) & (positions.c.ref == union_stmt.c.row_id),
        ).order_by(*event_order)
        result = await self.session.execute(stmt)
        return [dict(row._mapping) for row in result.fetchall()]

    async def get_balance(self, client_id: int) -> float | None:
        """Read the same live balance as the payments service."""
        stmt = (
            select(literal_column("current_debt").label("balance"))
            .select_from(text("clients_with_stats"))
            .where(literal_column("id") == client_id)
        )
        result = await self.session.execute(stmt)
        row = result.first()
        return float(row._mapping["balance"]) if row else None

    async def get_history_paginated(
        self, client_id: int, page: int = 1, page_size: int = 15
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Get paginated client history entries."""
        page = max(1, int(page))
        page_size = min(max(1, int(page_size)), MAX_PAGE_SIZE)
        offset = (page - 1) * page_size

        # Count total
        count_stmt = select(func.count(ClientHistory.id)).where(ClientHistory.client_id == client_id)
        count_result = await self.session.execute(count_stmt)
        total = int(count_result.scalar() or 0)

        # Fetch page
        stmt = (
            select(*ClientHistory.__table__.columns)
            .where(ClientHistory.client_id == client_id)
            .order_by(*client_history_order())
            .offset(offset)
            .limit(page_size)
        )
        result = await self.session.execute(stmt)
        rows = [dict(row._mapping) for row in result.fetchall()]
        return rows, total

    async def get_history_stats(self, client_id: int) -> Dict[str, Any]:
        """Get aggregated stats from client_history."""
        stmt = select(
            func.count(case((ClientHistory.source == "import_excel", 1))).label("nb_excel"),
            func.count(case((ClientHistory.source == "app", 1))).label("nb_app"),
            func.coalesce(func.sum(ClientHistory.montant_achat), 0.0).label("total_achats"),
            func.coalesce(func.sum(ClientHistory.montant_verse), 0.0).label("total_versements"),
        ).where(ClientHistory.client_id == client_id)
        result = await self.session.execute(stmt)
        row = result.first()
        if row:
            m = row._mapping
            return {
                "nb_excel": int(m["nb_excel"] or 0),
                "nb_app": int(m["nb_app"] or 0),
                "total_achats": float(m["total_achats"] or 0),
                "total_versements": float(m["total_versements"] or 0),
            }
        return {"nb_excel": 0, "nb_app": 0, "total_achats": 0, "total_versements": 0}
