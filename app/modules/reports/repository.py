"""Requêtes ORM d'agrégation et accès aux données pour le module Rapports."""

from __future__ import annotations

import inspect
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlmodel import col
from sqlalchemy import Numeric, String, case, cast, func, literal_column, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import (
    Client,
    Expense,
    FinishedProduct,
    Payment,
    Purchase,
    RawMaterial,
    RawSale,
    Sale,
)
from app.modules.reports.dashboard_repo import (
    _build_dashboard_snapshot,
    _build_debt_by_client,
    _build_kpi_history,
    _build_kpis_for_date,
    _build_kpis_for_period,
    _build_stock_materials,
    _dashboard_cumulative_summary,
    _dashboard_daily_summary,
    _list_recent_operations_impl,
    get_dashboard_snapshot,
    get_kpi_history_last_30_days,
    get_kpis_for_date,
    get_kpis_for_period,
    list_recent_operations,
    refresh_client_balances_view,
)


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


class ReportsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _scalar_value(self, stmt: Any, default: Any = 0) -> Any:
        if hasattr(self.session, "scalar") and callable(getattr(self.session, "scalar", None)):
            res = self.session.scalar(stmt)
            val = await res if inspect.isawaitable(res) else res
            return val if val is not None else default
        res = await self.session.execute(stmt)
        if hasattr(res, "scalar") and callable(getattr(res, "scalar", None)):
            val = res.scalar()
            return val if val is not None else default
        if hasattr(res, "scalar_one") and callable(getattr(res, "scalar_one", None)):
            try:
                return res.scalar_one()
            except Exception:
                return default
        return default

    async def get_sales_by_month(self, months: int = 12) -> list[dict[str, Any]]:
        subq1 = select(
            func.substr(cast(Sale.sale_date, String), 1, 7).label("month"),
            func.sum(Sale.total).label("total_sales"),
            func.sum(Sale.profit_amount).label("total_profit"),
            func.count().label("nb_sales"),
        ).group_by(literal_column("month"))

        subq2 = select(
            func.substr(cast(RawSale.sale_date, String), 1, 7).label("month"),
            func.sum(RawSale.total).label("total_sales"),
            func.sum(RawSale.profit_amount).label("total_profit"),
            func.count().label("nb_sales"),
        ).group_by(literal_column("month"))

        union_stmt = union_all(subq1, subq2).subquery()

        stmt = (
            select(
                union_stmt.c.month,
                func.sum(union_stmt.c.total_sales).label("total"),
                func.sum(union_stmt.c.total_profit).label("profit"),
                func.sum(union_stmt.c.nb_sales).label("count"),
            )
            .group_by(union_stmt.c.month)
            .order_by(union_stmt.c.month.desc())
            .limit(months)
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_purchases_by_month(self, months: int = 12) -> list[dict[str, Any]]:
        stmt = (
            select(
                func.substr(cast(Purchase.purchase_date, String), 1, 7).label("month"),
                func.sum(Purchase.total).label("total"),
                func.count().label("count"),
            )
            .group_by(literal_column("month"))
            .order_by(literal_column("month").desc())
            .limit(months)
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_top_products_by_revenue(
        self, limit: int = 10, date_from: str | None = None, date_to: str | None = None
    ) -> list[dict[str, Any]]:
        date_from_val = _parse_iso_date(date_from)
        date_to_val = _parse_iso_date(date_to)
        # Finished products subquery
        sale_qty_kg = self._qty_in_kg_expr(Sale.unit, Sale.quantity)
        stmt_f = (
            select(
                col(FinishedProduct.name).label("name"),
                func.sum(Sale.total).label("revenue"),
                func.sum(Sale.profit_amount).label("profit"),
                func.sum(sale_qty_kg).label("qty"),
            )
            .select_from(Sale)
            .join(FinishedProduct, FinishedProduct.id == Sale.finished_product_id)
        )

        if date_from_val:
            stmt_f = stmt_f.where(Sale.sale_date >= date_from_val)
        if date_to_val:
            stmt_f = stmt_f.where(Sale.sale_date <= date_to_val)
        stmt_f = stmt_f.group_by(FinishedProduct.name)

        # Raw materials subquery
        raw_qty_kg = self._qty_in_kg_expr(RawSale.unit, RawSale.quantity)
        stmt_r = (
            select(
                func.coalesce(func.nullif(RawSale.custom_item_name, ""), RawMaterial.name).label("name"),
                func.sum(RawSale.total).label("revenue"),
                func.sum(RawSale.profit_amount).label("profit"),
                func.sum(raw_qty_kg).label("qty"),
            )
            .select_from(RawSale)
            .join(RawMaterial, RawMaterial.id == RawSale.raw_material_id)
        )

        if date_from_val:
            stmt_r = stmt_r.where(RawSale.sale_date >= date_from_val)
        if date_to_val:
            stmt_r = stmt_r.where(RawSale.sale_date <= date_to_val)
        stmt_r = stmt_r.group_by(RawSale.custom_item_name, RawMaterial.name)

        union_stmt = union_all(stmt_f, stmt_r).subquery()

        stmt = (
            select(
                union_stmt.c.name,
                func.sum(union_stmt.c.revenue).label("revenue"),
                func.sum(union_stmt.c.profit).label("profit"),
                func.sum(union_stmt.c.qty).label("qty"),
            )
            .group_by(union_stmt.c.name)
            .order_by(literal_column("revenue").desc())
            .limit(limit)
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_top_clients_by_revenue(
        self, limit: int = 10, date_from: str | None = None, date_to: str | None = None
    ) -> list[dict[str, Any]]:
        date_from_val = _parse_iso_date(date_from)
        date_to_val = _parse_iso_date(date_to)
        # Finished sales subquery
        stmt_f = (
            select(
                col(Client.name).label("name"),
                func.sum(Sale.total).label("revenue"),
                func.sum(Sale.profit_amount).label("profit"),
                func.count().label("nb"),
            )
            .select_from(Sale)
            .join(Client, Client.id == Sale.client_id)
            .where(col(Sale.client_id).is_not(None))
        )

        if date_from_val:
            stmt_f = stmt_f.where(Sale.sale_date >= date_from_val)
        if date_to_val:
            stmt_f = stmt_f.where(Sale.sale_date <= date_to_val)
        stmt_f = stmt_f.group_by(Client.name)

        # Raw sales subquery
        stmt_r = (
            select(
                col(Client.name).label("name"),
                func.sum(RawSale.total).label("revenue"),
                func.sum(RawSale.profit_amount).label("profit"),
                func.count().label("nb"),
            )
            .select_from(RawSale)
            .join(Client, Client.id == RawSale.client_id)
            .where(col(RawSale.client_id).is_not(None))
        )

        if date_from_val:
            stmt_r = stmt_r.where(RawSale.sale_date >= date_from_val)
        if date_to_val:
            stmt_r = stmt_r.where(RawSale.sale_date <= date_to_val)
        stmt_r = stmt_r.group_by(Client.name)

        union_stmt = union_all(stmt_f, stmt_r).subquery()

        stmt = (
            select(
                union_stmt.c.name,
                func.sum(union_stmt.c.revenue).label("revenue"),
                func.sum(union_stmt.c.profit).label("profit"),
                func.sum(union_stmt.c.nb).label("count"),
            )
            .group_by(union_stmt.c.name)
            .order_by(literal_column("revenue").desc())
            .limit(limit)
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_period_summary(
        self, date_from: str | None = None, date_to: str | None = None
    ) -> dict[str, Decimal | int]:
        date_from_val = _parse_iso_date(date_from)
        date_to_val = _parse_iso_date(date_to)
        # 1. Sales
        stmt_s_total = select(func.coalesce(func.sum(Sale.total), 0))
        stmt_rs_total = select(func.coalesce(func.sum(RawSale.total), 0))
        stmt_s_profit = select(func.coalesce(func.sum(Sale.profit_amount), 0))
        stmt_rs_profit = select(func.coalesce(func.sum(RawSale.profit_amount), 0))
        stmt_s_count = select(func.count(Sale.id))
        stmt_rs_count = select(func.count(RawSale.id))

        if date_from_val:
            stmt_s_total = stmt_s_total.where(Sale.sale_date >= date_from_val)
            stmt_rs_total = stmt_rs_total.where(RawSale.sale_date >= date_from_val)
            stmt_s_profit = stmt_s_profit.where(Sale.sale_date >= date_from_val)
            stmt_rs_profit = stmt_rs_profit.where(RawSale.sale_date >= date_from_val)
            stmt_s_count = stmt_s_count.where(Sale.sale_date >= date_from_val)
            stmt_rs_count = stmt_rs_count.where(RawSale.sale_date >= date_from_val)

        if date_to_val:
            stmt_s_total = stmt_s_total.where(Sale.sale_date <= date_to_val)
            stmt_rs_total = stmt_rs_total.where(RawSale.sale_date <= date_to_val)
            stmt_s_profit = stmt_s_profit.where(Sale.sale_date <= date_to_val)
            stmt_rs_profit = stmt_rs_profit.where(RawSale.sale_date <= date_to_val)
            stmt_s_count = stmt_s_count.where(Sale.sale_date <= date_to_val)
            stmt_rs_count = stmt_rs_count.where(RawSale.sale_date <= date_to_val)

        # 2. Purchases
        stmt_p_total = select(func.coalesce(func.sum(Purchase.total), 0))
        stmt_p_count = select(func.count(Purchase.id))
        if date_from_val:
            stmt_p_total = stmt_p_total.where(Purchase.purchase_date >= date_from_val)
            stmt_p_count = stmt_p_count.where(Purchase.purchase_date >= date_from_val)
        if date_to_val:
            stmt_p_total = stmt_p_total.where(Purchase.purchase_date <= date_to_val)
            stmt_p_count = stmt_p_count.where(Purchase.purchase_date <= date_to_val)

        # 3. Payments
        stmt_pay_total = select(func.coalesce(func.sum(Payment.amount), 0))
        stmt_pay_count = select(func.count(Payment.id))
        if date_from_val:
            stmt_pay_total = stmt_pay_total.where(Payment.payment_date >= date_from_val)
            stmt_pay_count = stmt_pay_count.where(Payment.payment_date >= date_from_val)
        if date_to_val:
            stmt_pay_total = stmt_pay_total.where(Payment.payment_date <= date_to_val)
            stmt_pay_count = stmt_pay_count.where(Payment.payment_date <= date_to_val)

        total_sales = (await self._scalar_value(stmt_s_total)) + (await self._scalar_value(stmt_rs_total))
        total_profit = (await self._scalar_value(stmt_s_profit)) + (await self._scalar_value(stmt_rs_profit))
        nb_sales = (await self._scalar_value(stmt_s_count)) + (await self._scalar_value(stmt_rs_count))
        total_purchases = await self._scalar_value(stmt_p_total)
        nb_purchases = await self._scalar_value(stmt_p_count)
        total_payments = await self._scalar_value(stmt_pay_total)
        nb_payments = await self._scalar_value(stmt_pay_count)

        return {
            "total_sales": Decimal(str(total_sales)),
            "total_profit": Decimal(str(total_profit)),
            "nb_sales": int(nb_sales),
            "total_purchases": Decimal(str(total_purchases)),
            "nb_purchases": int(nb_purchases),
            "total_payments": Decimal(str(total_payments)),
            "nb_payments": int(nb_payments),
        }

    async def get_daily_sales(self, days: int = 30) -> list[dict[str, Any]]:
        from app.core.model_utils import algiers_today

        cutoff = algiers_today() - timedelta(days=days)
        subq1 = (
            select(
                col(Sale.sale_date).label("day"),
                func.sum(Sale.total).label("total"),
                func.sum(Sale.profit_amount).label("profit"),
                func.count().label("nb"),
            )
            .where(Sale.sale_date >= cutoff)
            .group_by(Sale.sale_date)
        )

        subq2 = (
            select(
                col(RawSale.sale_date).label("day"),
                func.sum(RawSale.total).label("total"),
                func.sum(RawSale.profit_amount).label("profit"),
                func.count().label("nb"),
            )
            .where(RawSale.sale_date >= cutoff)
            .group_by(RawSale.sale_date)
        )

        union_stmt = union_all(subq1, subq2).subquery()

        stmt = (
            select(
                union_stmt.c.day,
                func.sum(union_stmt.c.total).label("total"),
                func.sum(union_stmt.c.profit).label("profit"),
                func.sum(union_stmt.c.nb).label("count"),
            )
            .group_by(union_stmt.c.day)
            .order_by(union_stmt.c.day.asc())
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_expenses_by_month(self, months: int = 12) -> list[dict[str, Any]]:
        try:
            stmt = (
                select(
                    func.substr(cast(Expense.date, String), 1, 7).label("month"),
                    func.coalesce(func.sum(Expense.amount), 0).label("total"),
                    func.count().label("count"),
                )
                .group_by(literal_column("month"))
                .order_by(literal_column("month").desc())
                .limit(months)
            )

            async with self.session.begin_nested():
                res = await self.session.execute(stmt)
                return [dict(row) for row in res.mappings().all()]
        except Exception:
            return []

    async def get_expenses_total(self, date_from: str | None = None, date_to: str | None = None) -> float:
        date_from_val = _parse_iso_date(date_from)
        date_to_val = _parse_iso_date(date_to)
        try:
            stmt = select(func.coalesce(func.sum(Expense.amount), 0))
            if date_from_val:
                stmt = stmt.where(Expense.date >= date_from_val)
            if date_to_val:
                stmt = stmt.where(Expense.date <= date_to_val)

            async with self.session.begin_nested():
                return float(await self._scalar_value(stmt, 0.0))
        except Exception:
            return 0.0

    @staticmethod
    def _qty_in_kg_expr(unit_col, qty_col):
        unit_lower = func.lower(func.trim(func.coalesce(unit_col, "kg")))
        extracted_num = func.nullif(func.substring(func.coalesce(unit_col, ""), r"([0-9]+(?:\.[0-9]+)?)"), "")
        sac_multiplier = func.coalesce(func.nullif(cast(extracted_num, Numeric), 0), 50)
        return case(
            (unit_lower.like("sac%"), qty_col * sac_multiplier),
            (unit_lower.in_(["qt", "quintal"]), qty_col * 100),
            (unit_lower.in_(["t", "ton", "tonne", "tonnes"]), qty_col * 1000),
            else_=qty_col,
        )

    async def get_cost_of_goods(self, date_from: str | None = None, date_to: str | None = None) -> float:
        date_from_val = _parse_iso_date(date_from)
        date_to_val = _parse_iso_date(date_to)

        # 1. Sales cost of goods (convert Sale.unit to kg before multiplying by cost_price_snapshot/kg)
        sale_qty_kg = self._qty_in_kg_expr(Sale.unit, Sale.quantity)
        stmt_s = select(func.coalesce(func.sum(sale_qty_kg * Sale.cost_price_snapshot), 0))
        if date_from_val:
            stmt_s = stmt_s.where(Sale.sale_date >= date_from_val)
        if date_to_val:
            stmt_s = stmt_s.where(Sale.sale_date <= date_to_val)

        # 2. Raw sales cost of goods (sac, qt/quintal, tonne/tonnes/t)
        raw_qty_kg = self._qty_in_kg_expr(RawSale.unit, RawSale.quantity)
        stmt_rs = select(func.coalesce(func.sum(raw_qty_kg * RawSale.cost_price_snapshot), 0))
        if date_from_val:
            stmt_rs = stmt_rs.where(RawSale.sale_date >= date_from_val)
        if date_to_val:
            stmt_rs = stmt_rs.where(RawSale.sale_date <= date_to_val)

        cogs_sales = await self._scalar_value(stmt_s)
        cogs_raw = await self._scalar_value(stmt_rs)

        return float(cogs_sales + cogs_raw)

    async def get_expenses_by_category(
        self, date_from: str | None = None, date_to: str | None = None
    ) -> list[dict[str, Any]]:
        try:
            stmt = select(
                Expense.category,
                func.sum(Expense.amount).label("total"),
                func.count().label("count"),
            )
            date_from_val = _parse_iso_date(date_from)
            date_to_val = _parse_iso_date(date_to)
            if date_from_val:
                stmt = stmt.where(Expense.date >= date_from_val)
            if date_to_val:
                stmt = stmt.where(Expense.date <= date_to_val)
            stmt = stmt.group_by(Expense.category).order_by(literal_column("total").desc())

            async with self.session.begin_nested():
                res = await self.session.execute(stmt)
                return [dict(row) for row in res.mappings().all()]
        except Exception:
            return []

    async def get_clients(self) -> list[dict[str, Any]]:
        stmt = select(Client.id, Client.name, Client.notes, Client.opening_credit, Client.credit_limit)
        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_credit_sales(self) -> list[dict[str, Any]]:
        subq1 = select(Sale.client_id, col(Sale.sale_date).label("date"), Sale.total).where(
            col(Sale.client_id).is_not(None), Sale.sale_type == "credit"
        )

        subq2 = select(RawSale.client_id, col(RawSale.sale_date).label("date"), RawSale.total).where(
            col(RawSale.client_id).is_not(None), RawSale.sale_type == "credit"
        )

        union_stmt = union_all(subq1, subq2).subquery()

        stmt = select(union_stmt).order_by(union_stmt.c.date.desc())
        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def get_payments(self) -> list[dict[str, Any]]:
        stmt = (
            select(Payment.client_id, col(Payment.payment_date).label("date"), Payment.amount, Payment.payment_type)
            .where(col(Payment.client_id).is_not(None))
            .order_by(literal_column("date").asc())
        )

        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    @staticmethod
    def _livre_journal_query():
        stmt_sales = select(
            Sale.sale_date.label("tx_date"),
            Sale.id.label("tx_id"),
            func.concat("Vente #", cast(Sale.id, String)).label("tx_ref"),
            case(
                (Sale.client_id.is_(None), "Vente Comptoir"),
                else_=func.concat("Vente client ID ", cast(Sale.client_id, String)),
            ).label("label"),
            func.coalesce(Sale.total, 0.0).label("debit"),
            literal_column("0.0").label("credit"),
        )
        stmt_raw_sales = select(
            RawSale.sale_date.label("tx_date"),
            RawSale.id.label("tx_id"),
            func.concat("Vente matière #", cast(RawSale.id, String)).label("tx_ref"),
            case(
                (RawSale.client_id.is_(None), "Vente Comptoir"),
                else_=func.concat("Vente matière client ID ", cast(RawSale.client_id, String)),
            ).label("label"),
            func.coalesce(RawSale.total, 0.0).label("debit"),
            literal_column("0.0").label("credit"),
        )
        stmt_purchases = select(
            Purchase.purchase_date.label("tx_date"),
            Purchase.id.label("tx_id"),
            func.concat("Achat #", cast(Purchase.id, String)).label("tx_ref"),
            func.concat("Achat fourn. ID ", cast(func.coalesce(Purchase.supplier_id, 0), String)).label("label"),
            literal_column("0.0").label("debit"),
            func.coalesce(Purchase.total, 0.0).label("credit"),
        )
        stmt_payments = select(
            Payment.payment_date.label("tx_date"),
            Payment.id.label("tx_id"),
            func.concat("Versement #", cast(Payment.id, String)).label("tx_ref"),
            func.concat("Règlement client ID ", cast(Payment.client_id, String)).label("label"),
            literal_column("0.0").label("debit"),
            func.coalesce(Payment.amount, 0.0).label("credit"),
        )
        stmt_expenses = select(
            Expense.date.label("tx_date"),
            Expense.id.label("tx_id"),
            func.concat("Dépense #", cast(Expense.id, String)).label("tx_ref"),
            func.concat(func.coalesce(Expense.category, "Autre"), " : ", func.coalesce(Expense.description, "")).label(
                "label"
            ),
            literal_column("0.0").label("debit"),
            func.coalesce(Expense.amount, 0.0).label("credit"),
        )
        u = union_all(stmt_sales, stmt_raw_sales, stmt_purchases, stmt_payments, stmt_expenses).subquery()
        return (
            select(u.c.tx_date, u.c.tx_ref, u.c.label, u.c.debit, u.c.credit)
            .order_by(u.c.tx_date.desc(), u.c.tx_id.desc(), u.c.tx_ref.desc())
        )

    async def get_livre_journal_entries(self, limit: int = 5000) -> list[dict[str, Any]]:
        res = await self.session.execute(self._livre_journal_query().limit(limit))
        return [dict(row) for row in res.mappings().all()]

    async def stream_livre_journal(self):
        result = await self.session.stream(self._livre_journal_query().execution_options(yield_per=500))
        try:
            async for rows in result.mappings().partitions(500):
                yield rows
        finally:
            await result.close()

    async def get_marge_brute_data(self) -> list[dict[str, Any]]:
        """Agrège les ventes par produit fini en utilisant les unités converties en kg et le coût historique."""
        sale_qty_kg = self._qty_in_kg_expr(Sale.unit, Sale.quantity)
        stmt = (
            select(
                FinishedProduct.name,
                func.coalesce(func.sum(sale_qty_kg), 0.0).label("total_qty"),
                func.coalesce(func.sum(Sale.total), 0.0).label("total_revenue"),
                func.coalesce(func.sum(Sale.profit_amount), 0.0).label("total_profit"),
                cast(FinishedProduct.avg_cost, Numeric).label("avg_cost"),
            )
            .select_from(FinishedProduct)
            .outerjoin(Sale, Sale.finished_product_id == FinishedProduct.id)
            .group_by(FinishedProduct.id, FinishedProduct.name, FinishedProduct.avg_cost)
            .order_by(func.coalesce(func.sum(Sale.total), 0.0).desc())
        )
        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]


__all__ = [
    "ReportsRepository",
    "get_dashboard_snapshot",
    "get_kpis_for_date",
    "get_kpis_for_period",
    "get_kpi_history_last_30_days",
    "list_recent_operations",
    "refresh_client_balances_view",
    "_build_dashboard_snapshot",
    "_build_stock_materials",
    "_build_debt_by_client",
    "_dashboard_daily_summary",
    "_dashboard_cumulative_summary",
    "_build_kpis_for_date",
    "_list_recent_operations_impl",
    "_build_kpis_for_period",
    "_build_kpi_history",
]
