# -*- coding: utf-8 -*-
from __future__ import annotations

from decimal import Decimal
import logging
from typing import Any, Dict

from app.core.uow import unit_of_work
from app.modules.assistant.tool_actions import _ALLOWED_EXPENSE_CATEGORIES, EXPENSE_CATEGORY_MAP, sanitize_numeric

logger = logging.getLogger("fabouanes.assistant")


async def handle_operations(
    func_name: str, func_args: dict, session_maker, user_role: str = "operator"
) -> Dict[str, Any] | None:

    if func_name == "add_sale":
        client_id = func_args.get("client_id")
        if client_id:
            client_id = int(client_id)
        item_kind = str(func_args.get("item_kind", "finished")).strip().lower()
        item_id = func_args.get("item_id") or func_args.get("finished_product_id")
        if item_id is None:
            return {"error": "Paramètre finished_product_id ou item_id requis."}
        item_id = int(item_id)
        quantity = sanitize_numeric(func_args.get("quantity"))
        unit = str(func_args.get("unit", "kg")).strip().lower()
        unit_price = sanitize_numeric(func_args.get("unit_price"))
        amount_paid = sanitize_numeric(func_args.get("amount_paid", 0.0))
        notes = str(func_args.get("notes", "")).strip()
        from app.modules.sales.schemas import SaleFormSchema, SaleLineSchema
        from app.modules.sales.service import SalesService

        total_amount = round(Decimal(str(quantity)) * Decimal(str(unit_price)), 2)
        amount_paid_dec = Decimal(str(amount_paid or 0))
        is_fully_paid = total_amount > Decimal("0") and amount_paid_dec >= total_amount
        sale_type = "cash" if (is_fully_paid or not client_id) else "credit"

        line = SaleLineSchema(item_key=f"{item_kind}:{item_id}", quantity=quantity, unit=unit, unit_price=unit_price)
        schema = SaleFormSchema(client_id=client_id, sale_type=sale_type, notes=notes, lines=[line])
        async with unit_of_work(session_factory=lambda: session_maker) as session:
            service = SalesService(session)
            res = await service.create_sale_from_form(schema)
            if not is_fully_paid and amount_paid_dec > Decimal("0") and client_id:
                from app.core.models import RawSale, Sale
                from app.modules.payments.schemas import PaymentFormSchema
                from app.modules.payments.service import PaymentsService

                first_kind = res.get("first_line_kind")
                first_id = res.get("first_line_id") or res.get("print_item_id")
                sale_link = f"{first_kind}:{first_id}" if first_kind and first_id else ""

                pay_service = PaymentsService(session)
                pay_schema = PaymentFormSchema(
                    client_id=client_id,
                    sale_link=sale_link,
                    amount=amount_paid,
                    payment_type="versement",
                    notes=f"Paiement partiel vente {res.get('sale_id') or res.get('document_id') or first_id}",
                )
                await pay_service.create_payment_from_form(pay_schema)

                if first_kind in ("finished", "raw") and first_id:
                    sale_model = Sale if first_kind == "finished" else RawSale
                    sale_obj = await session.get(sale_model, int(first_id))
                    if isinstance(sale_obj, (Sale, RawSale)):
                        paid_clamped = min(amount_paid_dec, Decimal(str(sale_obj.total or 0)))
                        sale_obj.amount_paid = paid_clamped
                        sale_obj.balance_due = max(Decimal("0.00"), Decimal(str(sale_obj.total or 0)) - paid_clamped)
                        session.add(sale_obj)
        return {"success": True, "sale_id": res.get("sale_id") or res.get("document_id") or res.get("print_item_id")}

    elif func_name == "add_purchase":
        supplier_id = func_args.get("supplier_id")
        if supplier_id:
            supplier_id = int(supplier_id)
        item_kind = str(func_args.get("item_kind", "raw")).strip().lower()
        item_id = func_args.get("item_id") or func_args.get("raw_material_id")
        if item_id is None:
            return {"error": "Paramètre raw_material_id ou item_id requis."}
        item_id = int(item_id)
        quantity = sanitize_numeric(func_args.get("quantity"))
        unit = str(func_args.get("unit", "kg")).strip().lower()
        unit_price = sanitize_numeric(func_args.get("unit_price"))
        notes = str(func_args.get("notes", "")).strip()
        from app.modules.purchases.schemas import PurchaseFormSchema, PurchaseLineSchema
        from app.modules.purchases.service import PurchaseService

        line = PurchaseLineSchema(
            raw_material_id=f"{item_kind}:{item_id}", quantity=quantity, unit=unit, unit_price=unit_price
        )
        schema = PurchaseFormSchema(supplier_id=supplier_id, notes=notes, lines=[line])
        async with unit_of_work(session_factory=lambda: session_maker) as session:
            service = PurchaseService(session)
            res = await service.create_purchase_from_form(schema)
        return {"success": True, "purchase_id": res.get("first_purchase_id") or res.get("purchase_id") or res.get("document_id")}

    elif func_name == "add_payment":
        client_id = int(func_args.get("client_id"))
        amount = sanitize_numeric(func_args.get("amount"))
        payment_type = str(func_args.get("payment_type", "versement")).strip().lower()
        # Ensure it is exactly one of the accepted payments enums: versement or avance
        if payment_type not in ("versement", "avance"):
            payment_type = "versement"
        notes = str(func_args.get("notes", "")).strip()
        from app.modules.payments.schemas import PaymentFormSchema
        from app.modules.payments.service import PaymentsService

        schema = PaymentFormSchema(client_id=client_id, amount=amount, payment_type=payment_type, notes=notes)
        async with unit_of_work(session_factory=lambda: session_maker) as session:
            service = PaymentsService(session)
            res = await service.create_payment_from_form(schema)
        return {"success": True, "payment_id": res[0]}

    elif func_name == "delete_operation":
        tx_kind = func_args.get("tx_kind")
        tx_id = int(func_args.get("tx_id"))
        success = False
        async with unit_of_work(session_factory=lambda: session_maker) as session:
            if tx_kind in ("sale_finished", "sale_raw", "sale"):
                from app.modules.sales.service import SalesService

                service = SalesService(session)
                if tx_kind == "sale":
                    kinds = await service.queries.matching_sale_kinds(tx_id)
                    if not kinds:
                        return {"error": f"Vente {tx_id} introuvable."}
                    if len(kinds) > 1:
                        return {"error": "Numéro de vente ambigu. Précisez sale_finished ou sale_raw."}
                    kind = kinds[0]
                else:
                    kind = "raw" if tx_kind == "sale_raw" else "finished"
                success = await service.delete_sale_by_id(kind, tx_id)
            elif tx_kind == "purchase":
                from app.modules.purchases.service import PurchaseService

                service = PurchaseService(session)
                success = await service.delete_purchase_by_id(tx_id)
            elif tx_kind == "payment":
                from app.modules.payments.service import PaymentsService

                service = PaymentsService(session)
                success = await service.delete_payment_by_id(tx_id)
        if not success:
            return {"error": f"Opération {tx_kind} {tx_id} introuvable."}
        return {"success": True, "message": f"Opération {tx_kind} {tx_id} supprimée."}

    elif func_name == "add_expense":
        category = str(func_args.get("category", "")).strip().lower()
        amount = sanitize_numeric(func_args.get("amount"))
        description = str(func_args.get("description", "")).strip()
        payment_method = str(func_args.get("payment_method", "cash")).strip().lower()

        # Normalize category using shared constant
        if category in EXPENSE_CATEGORY_MAP:
            category = EXPENSE_CATEGORY_MAP[category]
        elif category not in _ALLOWED_EXPENSE_CATEGORIES:
            # Leave it as is so ExpenseCreateSchema validation fails naturally
            pass

        # Normalize payment method
        method_map = {
            "espèces": "cash",
            "espèce": "cash",
            "especes": "cash",
            "espece": "cash",
            "cash": "cash",
            "chèque": "cheque",
            "cheque": "cheque",
            "virement": "virement",
            "ccp": "virement",
            "autre": "autre",
        }
        payment_method = method_map.get(payment_method, "cash")

        import datetime

        from app.modules.expenses.schemas import ExpenseCreateSchema

        schema = ExpenseCreateSchema(
            date=datetime.date.today(),
            category=category,
            description=description,
            amount=amount,
            payment_method=payment_method,
        )
        from app.modules.expenses.service import add_expense

        async with unit_of_work(session_factory=lambda: session_maker) as session:
            expense_id = await add_expense(
                db=session,
                date=schema.date.isoformat(),
                category=schema.category,
                description=schema.description,
                amount=schema.amount,
                method=schema.payment_method,
            )
        return {"success": True, "message": "Dépense enregistrée.", "expense_id": expense_id}

    elif func_name == "modify_expense":
        expense_id = int(func_args.get("expense_id"))
        category = func_args.get("category")
        if category:
            category = EXPENSE_CATEGORY_MAP.get(str(category).strip().lower(), str(category).strip().lower())
        amount = func_args.get("amount")
        if amount is not None:
            amount = sanitize_numeric(amount)
        description = func_args.get("description")
        if description:
            description = str(description).strip()
        from app.modules.expenses.service import get_expense, modify_expense

        async with unit_of_work(session_factory=lambda: session_maker) as session:
            db_exp = await get_expense(session, expense_id)
            if not db_exp:
                return {"error": f"Dépense ID {expense_id} introuvable."}
            new_date = db_exp.date
            new_category = category if category is not None else db_exp.category
            new_amount = amount if amount is not None else db_exp.amount
            new_description = description if description is not None else db_exp.description
            new_method = db_exp.payment_method
            await modify_expense(
                db=session,
                expense_id=expense_id,
                date=new_date,
                category=new_category,
                description=new_description,
                amount=new_amount,
                method=new_method,
            )
        return {"success": True, "message": f"Dépense {expense_id} modifiée."}

    elif func_name == "delete_expense":
        expense_id = int(func_args.get("expense_id"))
        from app.modules.expenses.service import remove_expense

        success = False
        async with unit_of_work(session_factory=lambda: session_maker) as session:
            success = await remove_expense(db=session, expense_id=expense_id)
        if not success:
            return {"error": f"Dépense {expense_id} introuvable."}
        return {"success": True, "message": f"Dépense {expense_id} supprimée."}

    elif func_name == "add_supplier_payment":
        from app.modules.purchases.service import create_supplier_payment

        supplier_id = int(func_args.get("supplier_id"))
        amount = sanitize_numeric(func_args.get("amount"))
        payment_type = str(func_args.get("payment_type", "versement")).strip().lower()
        if payment_type not in ("versement", "avance"):
            return {"error": "Type de paiement fournisseur invalide."}
        notes = str(func_args.get("notes", "")).strip()
        purchase_id = int(func_args.get("purchase_id")) if func_args.get("purchase_id") else None

        if amount <= 0:
            return {"error": "Le montant du versement doit être supérieur à 0."}

        try:
            async with unit_of_work(session_factory=lambda: session_maker) as session:
                payment_id = await create_supplier_payment(
                    supplier_id=supplier_id,
                    amount=amount,
                    payment_type=payment_type,
                    notes=notes,
                    purchase_id=purchase_id,
                    db=session,
                )
        except Exception as exc:
            return {"error": str(exc)}

        return {
            "success": True,
            "payment_id": payment_id,
            "message": f"Versement fournisseur de {amount:.2f} DA enregistré (ID: {payment_id}).",
        }

    elif func_name == "get_print_link":
        dt = func_args.get("doc_type", "").lower()
        item_id = int(func_args.get("item_id"))
        allowed = {
            "sale_finished": f"/print/sale_finished/{item_id}",
            "sale_raw": f"/print/sale_raw/{item_id}",
            "purchase": f"/print/purchase/{item_id}",
            "payment": f"/print/payment/{item_id}",
            "production": f"/print/production/{item_id}",
            "client_history": f"/contacts/clients/{item_id}/print-history",
        }
        url = allowed.get(dt)
        if url:
            return {
                "print_url": url,
                "pdf_url": f"{url}?format=pdf",
                "message": f"Voici les liens d'impression :\n- [Imprimer/Voir]({url})\n- [Télécharger en PDF]({url}?format=pdf)",
            }
        return {"error": f"Type de document '{dt}' non supporté pour l'impression."}

    elif func_name == "get_export_link":
        import urllib.parse

        et = func_args.get("export_type", "").lower().strip()
        date_from = func_args.get("date_from", "").strip()
        date_to = func_args.get("date_to", "").strip()

        if et == "clients":
            url = "/api/v1/clients/export"
            return {
                "export_url": url,
                "message": f"Voici le lien pour exporter la liste des clients en CSV :\n- [Télécharger l'export Clients]({url})",
            }
        elif et == "reports":
            params = {}
            if date_from:
                params["date_from"] = date_from
            if date_to:
                params["date_to"] = date_to
            query_str = f"?{urllib.parse.urlencode(params)}" if params else ""
            url = f"/reports/export-csv{query_str}"
            return {
                "export_url": url,
                "message": f"Voici le lien pour exporter le rapport global en CSV :\n- [Télécharger le Rapport]({url})",
            }
        elif et == "audit":
            params = {}
            if date_from:
                params["date_from"] = date_from
            if date_to:
                params["date_to"] = date_to

            af = func_args.get("audit_filters") or {}
            if af.get("actor"):
                params["actor"] = af["actor"].strip()
            if af.get("action"):
                params["action"] = af["action"].strip()
            if af.get("entity_type"):
                params["entity_type"] = af["entity_type"].strip()
            if af.get("status"):
                params["status"] = af["status"].strip()

            query_str = f"?{urllib.parse.urlencode(params)}" if params else ""
            url = f"/admin/audit/export{query_str}"
            return {
                "export_url": url,
                "message": f"Voici le lien pour exporter les journaux d'audit en CSV :\n- [Télécharger l'Audit]({url})",
            }
        elif et == "diagnostic":
            url = "/admin/system-status/export"
            return {
                "export_url": url,
                "message": f"Voici le lien pour exporter le rapport de diagnostic système en JSON :\n- [Télécharger le Rapport Diagnostic]({url})",
            }

        return {"error": f"Type d'export '{et}' non reconnu."}

    elif func_name == "create_invoice_document":
        client_id = func_args.get("client_id")
        if client_id:
            client_id = int(client_id)
        notes = str(func_args.get("notes", "")).strip()
        sale_date_str = func_args.get("sale_date")

        from datetime import date, datetime

        sale_date = date.today()
        if sale_date_str:
            try:
                sale_date = datetime.strptime(sale_date_str, "%Y-%m-%d").date()
            except Exception:
                return {"error": "Format de date invalide (sale_date). Utilisez YYYY-MM-DD."}

        lines_input = func_args.get("lines") or []
        if not lines_input:
            return {"error": "Une facture doit comporter au moins une ligne."}

        from app.modules.sales.schemas import SaleFormSchema, SaleLineSchema

        lines = []
        for line in lines_input:
            item_key = line.get("item_key")
            quantity = sanitize_numeric(line.get("quantity"))
            unit = str(line.get("unit", "kg")).strip().lower()
            unit_price = sanitize_numeric(line.get("unit_price"))
            custom_item_name = str(line.get("custom_item_name", "")).strip()
            lines.append(
                SaleLineSchema(
                    item_key=item_key,
                    quantity=quantity,
                    unit=unit,
                    unit_price=unit_price,
                    custom_item_name=custom_item_name,
                )
            )

        schema = SaleFormSchema(client_id=client_id, notes=notes, lines=lines, sale_date=sale_date)
        from app.modules.sales.service import SalesService

        async with unit_of_work(session_factory=lambda: session_maker) as session:
            service = SalesService(session)
            res = await service.create_sale_from_form(schema)

        doc_id = res.get("document_id") or res.get("first_line_id")
        doc_type = res.get("print_doc_type") or "sale_document"
        print_url = f"/print/{doc_type}/{doc_id}"
        return {
            "success": True,
            "message": f"Facture créée avec succès pour {len(lines)} ligne(s).",
            "document_id": doc_id,
            "print_url": print_url,
            "pdf_url": f"{print_url}?format=pdf",
        }

    elif func_name == "generate_quote":
        client_name = func_args.get("client_name") or "Client Proforma"
        lines_input = func_args.get("lines") or []
        notes = str(func_args.get("notes", "")).strip()

        lines_out = []
        total = 0.0
        for line in lines_input:
            item_name = line.get("item_name") or line.get("item_key") or "Article"
            quantity = sanitize_numeric(line.get("quantity"))
            unit = str(line.get("unit", "kg")).strip().lower()
            unit_price = sanitize_numeric(line.get("unit_price"))
            line_total = round(quantity * unit_price, 2)
            total += line_total
            lines_out.append(
                {
                    "item_name": item_name,
                    "quantity": quantity,
                    "unit": unit,
                    "unit_price": unit_price,
                    "total": line_total,
                }
            )

        return {
            "success": True,
            "client_name": client_name,
            "lines": lines_out,
            "total": total,
            "notes": notes,
            "message": f"Devis proforma généré avec succès pour un montant total de {total:,.2f} DA.",
        }

    elif func_name == "get_stock_status":
        product_type = str(func_args.get("product_type", "all")).strip().lower()
        product_name = str(func_args.get("product_name", "")).strip().lower()

        from sqlmodel import col, select

        from app.core.models import FinishedProduct, RawMaterial

        finished_list = []
        raw_list = []

        async with session_maker() as session:
            if product_type in ("finished", "all"):
                stmt = select(FinishedProduct)
                if product_name:
                    stmt = stmt.where(col(FinishedProduct.name).icontains(product_name, autoescape=True))
                res = await session.execute(stmt)
                for item in res.scalars().all():
                    finished_list.append(
                        {
                            "id": item.id,
                            "name": item.name,
                            "stock_qty": float(item.stock_qty),
                            "unit": getattr(item, "default_unit", getattr(item, "unit", "kg")),
                            "avg_cost": float(item.avg_cost),
                            "price": float(getattr(item, "sale_price", getattr(item, "price", 0))),
                            "alert_threshold": float(item.alert_threshold or 0),
                            "is_low_stock": Decimal(str(item.stock_qty or 0)) <= Decimal(str(item.alert_threshold or 0)),
                        }
                    )
            if product_type in ("raw", "all"):
                stmt = select(RawMaterial)
                if product_name:
                    stmt = stmt.where(col(RawMaterial.name).icontains(product_name, autoescape=True))
                res = await session.execute(stmt)
                for item in res.scalars().all():
                    raw_list.append(
                        {
                            "id": item.id,
                            "name": item.name,
                            "stock_qty": float(item.stock_qty),
                            "unit": item.unit,
                            "avg_cost": float(item.avg_cost),
                            "alert_threshold": float(item.alert_threshold or 0),
                            "is_low_stock": Decimal(str(item.stock_qty or 0)) <= Decimal(str(item.alert_threshold or 0)),
                        }
                    )

        return {
            "success": True,
            "finished_products": finished_list,
            "raw_materials": raw_list,
            "low_stock_alert": any(p["is_low_stock"] for p in finished_list)
            or any(r["is_low_stock"] for r in raw_list),
        }

    elif func_name == "get_payment_status":
        client_id = func_args.get("client_id")
        document_id = func_args.get("document_id")
        if client_id:
            client_id = int(client_id)
        if document_id:
            document_id = int(document_id)

        from sqlalchemy import false, or_, text
        from sqlmodel import select

        from app.core.models import Payment, RawSale, Sale
        from app.core.models_pkg.sales import SaleDocument

        payments_list = []
        client_info = None
        invoice_info = None

        async with session_maker() as session:
            if client_id:
                cl_row = (
                    await session.execute(
                        text("SELECT id, name, current_balance FROM clients_with_stats WHERE id = :id"),
                        {"id": client_id},
                    )
                ).fetchone()
                if cl_row:
                    client_info = {"id": cl_row[0], "name": cl_row[1], "balance": float(cl_row[2] or 0)}
            if document_id:
                doc_obj = await session.get(SaleDocument, document_id)
                if doc_obj:
                    invoice_info = {
                        "id": doc_obj.id,
                        "client_id": doc_obj.client_id,
                        "total": float(doc_obj.total or 0),
                        "amount_paid": float(doc_obj.amount_paid or 0),
                        "balance_due": float(doc_obj.balance_due or 0),
                    }

            # Fetch payments
            stmt = select(Payment)
            if client_id:
                stmt = stmt.where(Payment.client_id == client_id)
            if document_id:
                sale_ids = list(
                    (await session.execute(select(Sale.id).where(Sale.document_id == document_id))).scalars().all()
                )
                raw_sale_ids = list(
                    (await session.execute(select(RawSale.id).where(RawSale.document_id == document_id))).scalars().all()
                )
                doc_filters = []
                if sale_ids:
                    doc_filters.append(Payment.sale_id.in_(sale_ids))
                if raw_sale_ids:
                    doc_filters.append(Payment.raw_sale_id.in_(raw_sale_ids))
                stmt = stmt.where(or_(*doc_filters) if doc_filters else false())

            res = await session.execute(stmt)
            for item in res.scalars().all():
                payments_list.append(
                    {
                        "id": item.id,
                        "client_id": item.client_id,
                        "amount": float(item.amount),
                        "payment_type": item.payment_type,
                        "payment_date": str(item.payment_date),
                        "notes": item.notes,
                    }
                )

        return {"success": True, "client": client_info, "invoice": invoice_info, "payments": payments_list}

    elif func_name == "get_financial_report":
        from datetime import date, datetime

        start_date_str = func_args.get("start_date")
        end_date_str = func_args.get("end_date")

        try:
            start_date = (
                datetime.strptime(start_date_str, "%Y-%m-%d").date()
                if start_date_str
                else date(date.today().year, date.today().month, 1)
            )
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date() if end_date_str else date.today()
        except Exception:
            return {"error": "Format de date invalide. Utilisez YYYY-MM-DD."}

        from sqlmodel import func, select

        from app.core.models import Expense, Purchase, RawSale, Sale

        async with session_maker() as session:
            # Sales total (finished + raw)
            s_total_sub = (
                select(func.coalesce(func.sum(Sale.total), 0))
                .where(Sale.sale_date >= start_date, Sale.sale_date <= end_date)
                .scalar_subquery()
            )
            rs_total_sub = (
                select(func.coalesce(func.sum(RawSale.total), 0))
                .where(RawSale.sale_date >= start_date, RawSale.sale_date <= end_date)
                .scalar_subquery()
            )
            sales_res = await session.execute(select(s_total_sub + rs_total_sub))
            sales_total_dec = Decimal(str(sales_res.scalar() or 0))

            # Gross profit (finished + raw)
            s_profit_sub = (
                select(func.coalesce(func.sum(Sale.profit_amount), 0))
                .where(Sale.sale_date >= start_date, Sale.sale_date <= end_date)
                .scalar_subquery()
            )
            rs_profit_sub = (
                select(func.coalesce(func.sum(RawSale.profit_amount), 0))
                .where(RawSale.sale_date >= start_date, RawSale.sale_date <= end_date)
                .scalar_subquery()
            )
            profit_res = await session.execute(select(s_profit_sub + rs_profit_sub))
            gross_profit_dec = Decimal(str(profit_res.scalar() or 0))

            # Purchases total
            purchases_res = await session.execute(
                select(func.coalesce(func.sum(Purchase.total), 0)).where(
                    Purchase.purchase_date >= start_date, Purchase.purchase_date <= end_date
                )
            )
            purchases_total_dec = Decimal(str(purchases_res.scalar() or 0))

            # Expenses total
            expenses_res = await session.execute(
                select(func.coalesce(func.sum(Expense.amount), 0)).where(Expense.date >= start_date, Expense.date <= end_date)
            )
            expenses_total_dec = Decimal(str(expenses_res.scalar() or 0))

        net_profit_dec = gross_profit_dec - expenses_total_dec

        return {
            "success": True,
            "start_date": str(start_date),
            "end_date": str(end_date),
            "total_sales": float(sales_total_dec),
            "total_purchases": float(purchases_total_dec),
            "total_expenses": float(expenses_total_dec),
            "gross_profit": float(gross_profit_dec),
            "net_profit": float(net_profit_dec),
        }

    return None
