"""
Service métier de comptabilité et de transactions / opérations unifiées.
"""

from __future__ import annotations

from datetime import datetime as dt_class
import logging
from typing import Any

from sqlmodel import col
from sqlalchemy import (
    Integer,
    Numeric,
    String,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from decimal import Decimal

from app.core.exceptions import ValidationError
from app.core.model_utils import to_gmt1
from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    Purchase,
    RawMaterial,
    RawSale,
    Sale,
    StockMovement,
    Supplier,
    SupplierPayment,
)
from app.core.uow import unit_of_work
from app.modules.accounting.scf_service import SCFService
from app.modules.production.service import update_production_notes  # noqa: F401
from app.utils.pagination import (
    MAX_PAGE_SIZE,
    pagination_context,
    parse_pagination,
)

logger = logging.getLogger(__name__)


class AccountingService:
    """Service centralisant les opérations comptables et le SCF."""

    scf = SCFService

    @staticmethod
    async def get_transactions(
        filter_type: str = "all",
        filter_name: str = "",
        filter_date: str = "",
        filter_operation: str = "",
        args=None,
        path: str = "/operations",
        db: AsyncSession | None = None,
        export_all: bool = False,
    ) -> dict:
        return await transactions_context(
            filter_type=filter_type,
            filter_name=filter_name,
            filter_date=filter_date,
            filter_operation=filter_operation,
            args=args,
            path=path,
            db=db,
            export_all=export_all,
        )

    @staticmethod
    async def reconcile_client_balances(db: AsyncSession | None = None) -> dict:
        from app.modules.admin.system_service import reconcile_client_balances as rcb
        if db is not None:
            return await rcb(db)
        async with unit_of_work(db) as session:
            return await rcb(session)

    @staticmethod
    async def reconcile_supplier_balances(db: AsyncSession | None = None) -> dict:
        return await reconcile_supplier_balances(db)

    @staticmethod
    async def reconcile_stock_balance(db: AsyncSession | None = None) -> dict:
        return await reconcile_stock_balance(db)

    @staticmethod
    async def reconcile_scf_balance(db: AsyncSession | None = None) -> dict:
        return await reconcile_scf_balance(db)

    @staticmethod
    async def reconcile_financial_system(
        db: AsyncSession | None = None,
        *,
        clients_report: dict | None = None,
    ) -> dict:
        return await reconcile_financial_system(db, clients_report=clients_report)


async def transactions_context(
    filter_type: str = "all",
    filter_name: str = "",
    filter_date: str = "",
    filter_operation: str = "",
    args=None,
    path: str = "/operations",
    db: AsyncSession | None = None,
    export_all: bool = False,
) -> dict:
    async with unit_of_work(db) as session:
        return await _transactions_context_impl(
            filter_type, filter_name, filter_date, filter_operation, args, path, session, export_all=export_all
        )


async def _transactions_context_impl(
    filter_type: str,
    filter_name: str,
    filter_date: str,
    filter_operation: str,
    args: Any,
    path: str,
    db: AsyncSession,
    export_all: bool = False,
) -> dict:
    name_filter = (filter_name or "").strip().lower()
    date_filter = (filter_date or "").strip()
    operation_filter = (filter_operation or "").strip().lower()

    db_date_filter = None
    if date_filter:
        try:
            db_date_filter = dt_class.strptime(date_filter, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValidationError("Date d'opération invalide. Format attendu : AAAA-MM-JJ.", field="date") from exc

    queries = []

    # 1. Purchases query
    if filter_type in ("all", "purchase"):
        p_unit_raw = func.coalesce(Purchase.unit, FinishedProduct.default_unit, RawMaterial.unit, "kg")
        p_unit_lower = func.lower(p_unit_raw)
        sac_weight = func.coalesce(
            func.nullif(func.substring(p_unit_raw, r"([0-9]+(?:\.[0-9]+)?)"), ""),
            "50",
        )
        sac_weight_num = func.nullif(cast(sac_weight, Numeric), 0)

        p_qty = case(
            (p_unit_lower.like("sac%"), Purchase.quantity * func.coalesce(sac_weight_num, 50)),
            (p_unit_lower.in_(["qt", "quintal"]), Purchase.quantity * 100),
            (p_unit_lower.in_(["tonne", "tonnes", "t"]), Purchase.quantity * 1000),
            else_=Purchase.quantity,
        )
        p_price = case(
            (p_unit_lower.like("sac%"), Purchase.unit_price / func.coalesce(sac_weight_num, 50)),
            (p_unit_lower.in_(["qt", "quintal"]), Purchase.unit_price / 100),
            (p_unit_lower.in_(["tonne", "tonnes", "t"]), Purchase.unit_price / 1000),
            else_=Purchase.unit_price,
        )
        p_unit = case(
            (p_unit_lower.like("sac%"), literal("kg")),
            (p_unit_lower.in_(["qt", "quintal", "tonne", "tonnes", "t"]), literal("kg")),
            else_=p_unit_raw,
        )
        p_designation = case(
            (col(Purchase.finished_product_id).isnot(None), FinishedProduct.name),
            else_=func.coalesce(func.nullif(func.trim(Purchase.custom_item_name), ""), RawMaterial.name),
        )

        p_stmt = (
            select(
                literal("Achat").label("tx_type"),
                literal("purchase").label("tx_kind"),
                col(Purchase.id).label("id"),
                col(Purchase.purchase_date).label("tx_date"),
                func.coalesce(Supplier.name, "-").label("partner_name"),
                p_designation.label("designation"),
                p_qty.label("quantity"),
                p_unit.label("unit"),
                p_price.label("unit_price"),
                col(Purchase.total).label("total"),
                cast(None, Numeric).label("paid"),
                cast(None, Numeric).label("due"),
                col(Purchase.document_id).label("document_id"),
                col(Purchase.created_at).label("tx_created_at"),
            )
            .select_from(Purchase)
            .outerjoin(Supplier, Supplier.id == Purchase.supplier_id)
            .outerjoin(RawMaterial, RawMaterial.id == Purchase.raw_material_id)
            .outerjoin(FinishedProduct, FinishedProduct.id == Purchase.finished_product_id)
        )

        if db_date_filter:
            p_stmt = p_stmt.where(Purchase.purchase_date == db_date_filter)
        if name_filter:
            like_pat = f"%{name_filter}%"
            p_stmt = p_stmt.where(
                or_(
                    func.lower(func.coalesce(Supplier.name, "")).like(like_pat),
                    func.lower(Purchase.custom_item_name).like(like_pat),
                    func.lower(func.coalesce(RawMaterial.name, "")).like(like_pat),
                    func.lower(func.coalesce(FinishedProduct.name, "")).like(like_pat),
                )
            )
        if operation_filter:
            p_stmt = p_stmt.where(func.lower(literal("Achat")).like(f"%{operation_filter}%"))

        queries.append(p_stmt)

    # 2. Sales query (finished + raw)
    if filter_type in ("all", "sale"):
        sales_finished = (
            select(
                col(Sale.id).label("id"),
                col(Sale.document_id).label("document_id"),
                literal("finished").label("row_kind"),
                col(Sale.sale_date).label("sale_date"),
                col(Client.name).label("client_name"),
                col(FinishedProduct.name).label("item_name"),
                col(Sale.quantity).label("quantity"),
                col(Sale.unit).label("unit"),
                col(Sale.unit_price).label("unit_price"),
                col(Sale.total).label("total"),
                col(Sale.amount_paid).label("amount_paid"),
                col(Sale.balance_due).label("balance_due"),
                col(Sale.created_at).label("created_at"),
            )
            .select_from(Sale)
            .outerjoin(Client, Client.id == Sale.client_id)
            .join(FinishedProduct, FinishedProduct.id == Sale.finished_product_id)
        )

        sales_raw = (
            select(
                col(RawSale.id).label("id"),
                col(RawSale.document_id).label("document_id"),
                literal("raw").label("row_kind"),
                col(RawSale.sale_date).label("sale_date"),
                col(Client.name).label("client_name"),
                func.coalesce(func.nullif(func.trim(RawSale.custom_item_name), ""), RawMaterial.name).label("item_name"),
                col(RawSale.quantity).label("quantity"),
                col(RawSale.unit).label("unit"),
                col(RawSale.unit_price).label("unit_price"),
                col(RawSale.total).label("total"),
                col(RawSale.amount_paid).label("amount_paid"),
                col(RawSale.balance_due).label("balance_due"),
                col(RawSale.created_at).label("created_at"),
            )
            .select_from(RawSale)
            .outerjoin(Client, Client.id == RawSale.client_id)
            .join(RawMaterial, RawMaterial.id == RawSale.raw_material_id)
        )

        sales_union = union_all(sales_finished, sales_raw).subquery("x")

        s_stmt = select(
            literal("Vente").label("tx_type"),
            case(
                (sales_union.c.row_kind == "finished", literal("sale_finished")),
                else_=literal("sale_raw"),
            ).label("tx_kind"),
            sales_union.c.id.label("id"),
            sales_union.c.sale_date.label("tx_date"),
            func.coalesce(sales_union.c.client_name, "-").label("partner_name"),
            sales_union.c.item_name.label("designation"),
            sales_union.c.quantity.label("quantity"),
            sales_union.c.unit.label("unit"),
            sales_union.c.unit_price.label("unit_price"),
            sales_union.c.total.label("total"),
            sales_union.c.amount_paid.label("paid"),
            sales_union.c.balance_due.label("due"),
            sales_union.c.document_id.label("document_id"),
            sales_union.c.created_at.label("tx_created_at"),
        ).select_from(sales_union)

        if db_date_filter:
            s_stmt = s_stmt.where(sales_union.c.sale_date == db_date_filter)
        if name_filter:
            like_pat = f"%{name_filter}%"
            s_stmt = s_stmt.where(
                or_(
                    func.lower(func.coalesce(sales_union.c.client_name, "")).like(like_pat),
                    func.lower(sales_union.c.item_name).like(like_pat),
                )
            )
        if operation_filter:
            s_stmt = s_stmt.where(func.lower(literal("Vente")).like(f"%{operation_filter}%"))

        queries.append(s_stmt)

    # 3. Payments query
    if filter_type in ("all", "payment"):
        pay_designation = case(
            (
                and_(Payment.sale_kind == "finished", col(Payment.sale_id).isnot(None)),
                literal("Versement vente #") + cast(Payment.sale_id, String),
            ),
            (
                and_(Payment.sale_kind == "raw", col(Payment.raw_sale_id).isnot(None)),
                literal("Versement vente matiere #") + cast(Payment.raw_sale_id, String),
            ),
            (
                Payment.payment_type == "avance",
                literal("Avance client"),
            ),
            else_=literal("Versement client"),
        )

        pay_type_label = case(
            (Payment.payment_type == "avance", literal("Avance")),
            else_=literal("Versement"),
        )

        pay_stmt = (
            select(
                pay_type_label.label("tx_type"),
                literal("payment").label("tx_kind"),
                col(Payment.id).label("id"),
                col(Payment.payment_date).label("tx_date"),
                col(Client.name).label("partner_name"),
                pay_designation.label("designation"),
                cast(None, Numeric).label("quantity"),
                cast(None, String).label("unit"),
                cast(None, Numeric).label("unit_price"),
                col(Payment.amount).label("total"),
                col(Payment.amount).label("paid"),
                cast(None, Numeric).label("due"),
                cast(None, Integer).label("document_id"),
                col(Payment.created_at).label("tx_created_at"),
            )
            .select_from(Payment)
            .join(Client, Client.id == Payment.client_id)
        )

        if db_date_filter:
            pay_stmt = pay_stmt.where(Payment.payment_date == db_date_filter)
        if name_filter:
            like_pat = f"%{name_filter}%"
            pay_stmt = pay_stmt.where(
                or_(
                    func.lower(func.coalesce(Client.name, "")).like(like_pat),
                    func.lower(
                        case(
                            (Payment.payment_type == "avance", literal("Avance client")),
                            else_=literal("Versement client"),
                        )
                    ).like(like_pat),
                )
            )
        if operation_filter:
            pay_stmt = pay_stmt.where(
                func.lower(
                    case(
                        (Payment.payment_type == "avance", literal("Avance")),
                        else_=literal("Versement"),
                    )
                ).like(f"%{operation_filter}%")
            )

        queries.append(pay_stmt)

    if not queries:
        page, page_size, _ = parse_pagination(args)
        return {
            "transactions": [],
            "filter_type": filter_type,
            "filter_name": filter_name,
            "filter_date": filter_date,
            "filter_operation": filter_operation,
            "pagination": pagination_context(path, args, total=0, page=page, page_size=page_size),
        }

    combined = union_all(*queries).subquery("t")

    ordered_stmt = select(combined).order_by(
        combined.c.tx_date.desc(),
        combined.c.tx_created_at.desc(),
        combined.c.id.desc(),
        combined.c.tx_kind.asc(),
    )

    count_stmt = select(func.count()).select_from(combined)
    count_res = await db.execute(count_stmt)
    total = int(count_res.scalar() or 0)

    if export_all:
        page = 1
        offset = 0
        page_size = total or 1
        paged_stmt = ordered_stmt.offset(0)
    else:
        try:
            requested_size = int((args or {}).get("page_size", 0) or 0)
        except (ValueError, TypeError):
            requested_size = 0
        page, page_size, offset = parse_pagination(args)
        if requested_size > MAX_PAGE_SIZE:
            page_size = MAX_PAGE_SIZE
        paged_stmt = ordered_stmt.offset(offset).limit(page_size)

    rows_res = await db.execute(paged_stmt)
    rows = rows_res.all()

    formatted_rows = []
    for row in rows:
        row_dict = dict(row._mapping)
        tx_created = to_gmt1(row_dict.get("tx_created_at"))
        if hasattr(tx_created, "strftime"):
            row_dict["tx_time"] = tx_created.strftime("%H:%M")
        elif isinstance(tx_created, str):
            row_dict["tx_time"] = tx_created.split()[1][:5] if " " in tx_created else ""
        else:
            row_dict["tx_time"] = ""
        formatted_rows.append(row_dict)

    pagination = pagination_context(path, args, total=total, page=page, page_size=page_size)

    return {
        "transactions": formatted_rows,
        "filter_type": filter_type,
        "filter_name": filter_name,
        "filter_date": filter_date,
        "filter_operation": filter_operation,
        "pagination": pagination,
    }


__all__ = [
    "AccountingService",
    "SCFService",
    "transactions_context",
    "_transactions_context_impl",
    "update_production_notes",
    "reconcile_supplier_balances",
    "reconcile_stock_balance",
    "reconcile_scf_balance",
    "reconcile_financial_system",
]


async def reconcile_supplier_balances(db: AsyncSession | None = None) -> dict:
    """
    Vérifie l'exactitude des soldes et engagements fournisseurs :
    Total des achats effectués vs total des versements émis au fournisseur.
    """
    try:
        async with unit_of_work(db) as session:
            async with session.begin_nested():
                purchases = (
                    select(Purchase.supplier_id, func.sum(Purchase.total).label("total"))
                    .group_by(Purchase.supplier_id).subquery()
                )
                payments = (
                    select(SupplierPayment.supplier_id, func.sum(SupplierPayment.amount).label("total"))
                    .group_by(SupplierPayment.supplier_id).subquery()
                )
                purchased = func.coalesce(purchases.c.total, 0)
                paid = func.coalesce(payments.c.total, 0)
                stmt = (
                    select(Supplier.id, Supplier.name, purchased, paid)
                    .select_from(Supplier)
                    .join(payments, payments.c.supplier_id == Supplier.id)
                    .outerjoin(purchases, purchases.c.supplier_id == Supplier.id)
                    .where(paid > purchased)
                    .order_by(Supplier.id)
                )
                rows = (await session.execute(stmt)).all()

            discrepancies = [
                {
                    "supplier_id": supplier_id,
                    "name": name,
                    "total_purchased": float(total),
                    "total_paid": float(amount),
                    "balance_due": float(total - amount),
                    "anomaly": "Surplus de paiement fournisseur supérieur aux achats enregistrés",
                }
                for supplier_id, name, total, amount in rows
            ]

            return {
                "ok": len(discrepancies) == 0,
                "status": "Conforme" if not discrepancies else "Anomalie fournisseur détectée",
                "count": len(discrepancies),
                "discrepancies": discrepancies,
            }
    except Exception:
        logger.exception("Error auditing supplier balances")
        return {
            "ok": False,
            "status": "Erreur audit fournisseurs",
            "error": "Erreur lors de l'audit des fournisseurs",
            "count": 0,
            "discrepancies": [],
        }


def _stock_discrepancies(model, kind):
    latest = (
        select(StockMovement.item_id, func.max(StockMovement.id).label("movement_id"))
        .where(StockMovement.item_kind == kind)
        .group_by(StockMovement.item_id)
        .subquery()
    )
    return select(model, StockMovement.stock_after).outerjoin(
        latest, latest.c.item_id == model.id
    ).outerjoin(StockMovement, StockMovement.id == latest.c.movement_id).where(
        or_(
            model.stock_qty < 0,
            and_(model.stock_qty > 0, model.avg_cost <= 0),
            model.stock_qty.is_(None),
            and_(model.stock_qty > 0, model.avg_cost.is_(None)),
            StockMovement.stock_after != model.stock_qty,
        )
    ).execution_options(populate_existing=True)


async def reconcile_stock_balance(db: AsyncSession | None = None) -> dict:
    """
    Audit de cohérence physique et valorisation des stocks :
    Contrôle l'absence de stocks négatifs et la présence d'un Coût Moyen Pondéré (PMP) valide.
    """
    try:
        async with unit_of_work(db) as session:
            discrepancies = []

            async with session.begin_nested():
                # 1. Produits finis
                fp_res = await session.execute(_stock_discrepancies(FinishedProduct, "finished"))
                finished_products = fp_res.all()
                # 2. Matières premières
                rm_res = await session.execute(_stock_discrepancies(RawMaterial, "raw"))
                raw_materials = rm_res.all()

            for kind, products in (("finished", finished_products), ("raw", raw_materials)):
                for product, last_stock in products:
                    quantity = product.stock_qty
                    cost = product.avg_cost
                    if quantity is None:
                        anomaly = "Quantité de stock manquante"
                    elif quantity < 0:
                        anomaly = "Stock négatif interdit"
                    elif quantity > 0 and (cost is None or cost <= 0):
                        anomaly = "Coût Moyen Pondéré (PMP) manquant sur du stock physique"
                    elif last_stock is not None and last_stock != quantity:
                        anomaly = "Stock différent du dernier mouvement enregistré"
                    else:
                        continue
                    discrepancies.append({
                        "item_kind": kind,
                        "last_stock_after": float(last_stock) if last_stock is not None else None,
                        "item_id": product.id,
                        "name": product.name,
                        "stock_qty": float(quantity) if quantity is not None else None,
                        "avg_cost": float(cost) if cost is not None else None,
                        "anomaly": anomaly,
                    })

            return {
                "ok": len(discrepancies) == 0,
                "status": "Conforme" if not discrepancies else "Anomalie de stock détectée",
                "count": len(discrepancies),
                "discrepancies": discrepancies,
            }
    except Exception:
        logger.exception("Error auditing stock balances")
        return {
            "ok": False,
            "status": "Erreur audit stock",
            "error": "Erreur lors de l'audit des stocks",
            "count": 0,
            "discrepancies": [],
        }


async def reconcile_scf_balance(db: AsyncSession | None = None) -> dict:
    """
    Vérifie l'équilibre strict de la Balance Générale du SCF (partie double).
    """
    try:
        async with unit_of_work(db) as session:
            async with session.begin_nested():
                balance = await SCFService.get_balance_generale(db=session, include_counterpart=False)
            total_debiteur_dec = sum(
                (Decimal(str(acc.get("solde_debiteur") or 0)) for acc in balance), Decimal("0.00")
            )
            total_crediteur_dec = sum(
                (Decimal(str(acc.get("solde_crediteur") or 0)) for acc in balance), Decimal("0.00")
            )
            diff_dec = abs(total_debiteur_dec - total_crediteur_dec).quantize(Decimal("0.01"))
            is_ok = diff_dec == 0
            total_debiteur = float(total_debiteur_dec)
            total_crediteur = float(total_crediteur_dec)
            diff = float(diff_dec)
            return {
                "ok": is_ok,
                "status": "Conforme" if is_ok else "Déséquilibre balance SCF",
                "total_debiteur": total_debiteur,
                "total_crediteur": total_crediteur,
                "imbalance": diff,
                "count": 0 if is_ok else 1,
                "discrepancies": [] if is_ok else [{"imbalance": diff, "total_debiteur": total_debiteur, "total_crediteur": total_crediteur}],
            }
    except Exception:
        logger.exception("Error auditing SCF balance")
        return {
            "ok": False,
            "status": "Erreur audit SCF",
            "error": "Erreur lors de l'audit SCF",
            "total_debiteur": 0.0,
            "total_crediteur": 0.0,
            "imbalance": 0.0,
            "count": 0,
            "discrepancies": [],
        }



async def reconcile_financial_system(
    db: AsyncSession | None = None,
    *,
    clients_report: dict | None = None,
) -> dict:
    """
    Exécute un audit financier global à 360° :
    1. Soldes et créances clients
    2. Soldes et dettes fournisseurs
    3. Cohérence physique et valorisation des stocks
    4. Partie double et équilibre du SCF
    """
    from datetime import datetime
    from app.modules.admin.system_service import reconcile_client_balances as rcb

    async with unit_of_work(db) as session:
        if clients_report is None:
            clients_report = await rcb(session)
        suppliers_report = await reconcile_supplier_balances(session)
        stock_report = await reconcile_stock_balance(session)
        scf_report = await reconcile_scf_balance(session)

        total_anomalies = (
            clients_report.get("count", 0)
            + suppliers_report.get("count", 0)
            + stock_report.get("count", 0)
            + scf_report.get("count", 0)
        )
        reports = {
            "clients": clients_report,
            "suppliers": suppliers_report,
            "stock": stock_report,
            "scf": scf_report,
        }
        failed_checks = [
            name for name, report in reports.items()
            if report.get("error") or (report.get("ok") is not True and not report.get("count"))
        ]
        all_ok = not failed_checks and total_anomalies == 0
        if failed_checks:
            status = "Audit incomplet"
            logger.warning("Contrôles financiers incomplets %s", failed_checks)
            summary_msg = f"Audit incomplet. {len(failed_checks)} contrôle(s) en erreur, {total_anomalies} anomalie(s)."
        elif all_ok:
            status = "Conforme"
            summary_msg = "✅ Audit financier 360° conforme."
        else:
            status = f"{total_anomalies} anomalie(s) détectée(s)"
            summary_msg = f"⚠️ {status}"

        return {
            "ok": all_ok,
            "status": status,
            "failed_checks": failed_checks,
            "error_count": len(failed_checks),
            "summary": summary_msg,
            "timestamp": datetime.now().isoformat(),
            "clients": clients_report,
            "suppliers": suppliers_report,
            "stock": stock_report,
            "scf": scf_report,
            "total_anomalies": total_anomalies,
        }

