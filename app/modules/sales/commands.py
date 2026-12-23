from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
import inspect
import logging
from typing import Any, Tuple

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, text

from app.infra.document_numbering import next_doc_number
from app.core.events import DomainEvent, emit
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.models import FinishedProduct, Payment, RawMaterial, RawSale, Sale, SaleDocument, StockMovement
from app.infra.perf_cache import invalidate_cache_domains
from app.core.request_state import get_state_value
from app.modules.sales.repository import RawSaleRepository, SaleDocumentRepository, SaleRepository
from app.modules.sales.schemas import SaleFormSchema
from app.modules.sales.schemas import SalesValidator
from app.modules.catalog.stock_service import qty_to_kg

logger = logging.getLogger(__name__)


def normalize_sale_type(sale_type: str | None, client_id: int | None = None) -> str:
    """Normalize sale_type string across French and English representations."""
    if not sale_type:
        return "credit" if client_id else "cash"
    st = str(sale_type).strip().lower()
    if st in {"cash", "comptant", "espece", "especes"}:
        return "cash"
    if st in {"credit", "crédit", "dette", "dettes", "terme"}:
        return "credit"
    return "credit" if client_id else "cash"


class SalesCommands:
    """Gestion des commandes (Commands / écritures) du module Sales."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.sale_repo = SaleRepository(session)
        self.raw_sale_repo = RawSaleRepository(session)
        self.doc_repo = SaleDocumentRepository(session)

    async def _safe_add(self, entity: Any) -> None:
        res = self.session.add(entity)
        if inspect.isawaitable(res):
            await res

    async def create_sale_record(
        self,
        client_id: int | None,
        item_kind: str,
        item_id: int,
        qty: Decimal | float,
        unit: str,
        unit_price: Decimal | float,
        sale_type: str,
        sale_date: date,
        notes: str,
        amount_paid_input: Decimal | float = Decimal("0.00"),
        document_id: int | None = None,
        custom_item_name: str = "",
        allow_overlimit: bool = False,
        skip_credit_check: bool = False,
    ) -> Tuple[str, int]:
        d_qty = Decimal(str(qty))
        d_unit_price = Decimal(str(unit_price))
        total = round(d_qty * d_unit_price, 2)
        requested_sale_type = normalize_sale_type(sale_type, client_id)

        SalesValidator.validate_sale_type(client_id, requested_sale_type)
        SalesValidator.validate_quantity(float(d_qty))

        d_amount_paid_input = Decimal(str(amount_paid_input or 0.0))
        amount_paid = round(total if requested_sale_type == "cash" else max(Decimal("0.00"), min(d_amount_paid_input, total)), 2)
        balance_due = round(max(Decimal("0.00"), total - amount_paid), 2)

        if not skip_credit_check and requested_sale_type == "credit" and balance_due > Decimal("0.00"):
            await SalesValidator.validate_client_credit_limit(
                client_id, balance_due, self.session, allow_overlimit=allow_overlimit
            )

        if item_kind == "finished":
            item, qty_kg = await SalesValidator.validate_stock_availability(
                "finished", item_id, d_qty, unit, "", self.session
            )
            d_qty_kg = Decimal(str(qty_kg))
            stock_before = Decimal(str(item.stock_qty))
            cost_snapshot = Decimal(str(item.avg_cost))
            profit_amount = round(total - d_qty_kg * cost_snapshot, 2)

            sale_row = Sale(
                client_id=client_id,
                document_id=document_id,
                finished_product_id=item_id,
                quantity=d_qty,
                unit=unit,
                unit_price=d_unit_price,
                total=total,
                sale_type=requested_sale_type,
                amount_paid=amount_paid,
                balance_due=balance_due,
                cost_price_snapshot=cost_snapshot,
                profit_amount=profit_amount,
                sale_date=sale_date,
                notes=notes,
            )
            await self._safe_add(sale_row)
            await self.session.flush()
            row_id = sale_row.id

            stock_after = max(Decimal("0.00"), round(stock_before - d_qty_kg, 4))
            item.stock_qty = stock_after
            await self._safe_add(item)

            await self.record_stock_movement(
                "finished", item_id, "out", d_qty_kg, "kg", stock_before, stock_after, "create_sale", "sale", row_id
            )

            if requested_sale_type == "credit" and amount_paid > 0 and client_id:
                p_row = Payment(
                    client_id=client_id,
                    sale_id=row_id,
                    sale_kind="finished",
                    payment_type="versement",
                    amount=amount_paid,
                    payment_date=sale_date,
                    notes="Paiement initial vente à crédit",
                    is_initial_payment=True,
                )
                await self._safe_add(p_row)

            await self.recalc_sale_document_totals(document_id)
            return "finished", row_id

        # Raw material sale
        stmt = select(RawMaterial).where(RawMaterial.id == item_id)
        res = await self.session.execute(stmt)
        rm_temp = res.scalar_one_or_none()
        if rm_temp and str(rm_temp.name or "").strip().casefold() == "autre":
            unit = "unite"

        item, qty_kg = await SalesValidator.validate_stock_availability(
            "raw", item_id, d_qty, unit, custom_item_name, self.session
        )
        custom_item_name = custom_item_name.strip() if str(item.name or "").strip().casefold() == "autre" else ""
        d_qty_kg = Decimal(str(qty_kg))
        stock_before = Decimal(str(item.stock_qty))
        cost_snapshot = Decimal(str(item.avg_cost))
        profit_amount = round(total - d_qty_kg * cost_snapshot, 2)

        raw_sale_row = RawSale(
            client_id=client_id,
            document_id=document_id,
            raw_material_id=item_id,
            quantity=d_qty,
            unit=unit,
            unit_price=d_unit_price,
            total=total,
            sale_type=requested_sale_type,
            amount_paid=amount_paid,
            balance_due=balance_due,
            cost_price_snapshot=cost_snapshot,
            profit_amount=profit_amount,
            sale_date=sale_date,
            notes=notes,
            custom_item_name=custom_item_name,
        )
        await self._safe_add(raw_sale_row)
        await self.session.flush()
        row_id = raw_sale_row.id

        stock_after = max(Decimal("0.00"), round(stock_before - d_qty_kg, 4))
        item.stock_qty = stock_after
        await self._safe_add(item)

        await self.record_stock_movement(
            "raw", item_id, "out", d_qty_kg, "kg", stock_before, stock_after, "create_sale", "raw_sale", row_id
        )

        if requested_sale_type == "credit" and amount_paid > 0 and client_id:
            p_row = Payment(
                client_id=client_id,
                raw_sale_id=row_id,
                sale_kind="raw",
                payment_type="versement",
                amount=amount_paid,
                payment_date=sale_date,
                notes="Paiement initial vente à crédit",
                is_initial_payment=True,
            )
            await self._safe_add(p_row)

        await self.recalc_sale_document_totals(document_id)
        return "raw", row_id

    async def reverse_sale(self, kind: str, row_id: int, recalc: bool = True) -> bool:
        if kind == "finished":
            stmt_sale = select(Sale).where(Sale.id == row_id).with_for_update()
            res_sale = await self.session.execute(stmt_sale)
            row = res_sale.scalar_one_or_none()
            if not row:
                return False

            stmt_prod = select(FinishedProduct).where(FinishedProduct.id == row.finished_product_id).with_for_update()
            res_prod = await self.session.execute(stmt_prod)
            product = res_prod.scalar_one_or_none()

            stock_before = Decimal(str(product.stock_qty if product else 0))
            restore_qty = Decimal(str(qty_to_kg(Decimal(str(row.quantity or 0)), row.unit)))
            stock_after = stock_before + restore_qty

            if product:
                product.stock_qty = stock_after
                await self._safe_add(product)

            # Delete only initial payment created automatically at credit sale creation
            await self.session.execute(
                text(
                    "DELETE FROM payments WHERE sale_kind = 'finished' AND sale_id = :sale_id "
                    "AND is_initial_payment = TRUE"
                ),
                {"sale_id": row_id},
            )

            # Delete sale row
            await self.session.delete(row)
            await self.session.flush()

            await self.record_stock_movement(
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
            )
            if recalc and row.document_id:
                await self.recalc_sale_document_totals(int(row.document_id))
            return True

        # Raw material sale reversal
        stmt_sale = select(RawSale).where(RawSale.id == row_id).with_for_update()
        res_sale = await self.session.execute(stmt_sale)
        row = res_sale.scalar_one_or_none()
        if not row:
            return False

        stmt_mat = select(RawMaterial).where(RawMaterial.id == row.raw_material_id).with_for_update()
        res_mat = await self.session.execute(stmt_mat)
        material = res_mat.scalar_one_or_none()

        stock_before = Decimal(str(material.stock_qty if material else 0))
        restore_qty = Decimal(str(qty_to_kg(Decimal(str(row.quantity or 0)), row.unit)))
        stock_after = stock_before + restore_qty

        if material:
            material.stock_qty = stock_after
            await self._safe_add(material)

        # Delete only initial payment created automatically at credit sale creation
        await self.session.execute(
            text(
                "DELETE FROM payments WHERE sale_kind = 'raw' AND raw_sale_id = :raw_sale_id "
                "AND is_initial_payment = TRUE"
            ),
            {"raw_sale_id": row_id},
        )

        # Delete raw sale row
        await self.session.delete(row)
        await self.session.flush()

        await self.record_stock_movement(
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
        )
        if recalc and row.document_id:
            await self.recalc_sale_document_totals(int(row.document_id))
        return True

    async def record_stock_movement(
        self,
        item_kind: str,
        item_id: int,
        direction: str,
        quantity: float,
        unit: str,
        stock_before: float,
        stock_after: float,
        reason: str,
        reference_type: str,
        reference_id: int | None,
    ) -> None:
        try:
            actor = get_state_value("user")
            if isinstance(actor, dict) and "username" in actor:
                username = str(actor["username"])
            elif hasattr(actor, "username"):
                username = str(actor.username)
            else:
                username = "system"

            movement = StockMovement(
                item_kind=item_kind,
                item_id=item_id,
                direction=direction,
                quantity=quantity,
                unit=unit,
                stock_before=stock_before,
                stock_after=stock_after,
                reason=reason,
                reference_type=reference_type,
                reference_id=reference_id,
                created_by_username=username,
            )
            await self._safe_add(movement)
        except Exception as exc:
            logger.warning("Échec d'enregistrement du mouvement de stock : %s", exc)

    # SECURITY: Table name whitelist — only these hardcoded identifiers are allowed
    # in dynamic SQL. User input is never used as a table name.
    _DOCUMENT_LINE_TABLES = {"sales": "sales", "raw_sales": "raw_sales"}

    async def _sum_document_lines(self, table_name: str, document_id: int) -> dict:
        # Safe: table name resolved from _DOCUMENT_LINE_TABLES whitelist (not user input)
        safe_table = self._DOCUMENT_LINE_TABLES.get(table_name)
        if not safe_table:
            raise ValueError(f"Table name not allowed: {table_name}")
        res = await self.session.execute(
            text(f"""
                SELECT COUNT(*) AS line_count, COALESCE(SUM(total), 0) AS total_amount,
                       COALESCE(SUM(amount_paid), 0) AS paid_amount, COALESCE(SUM(balance_due), 0) AS due_amount
                FROM {safe_table} WHERE document_id = :doc_id
            """),
            {"doc_id": document_id},
        )
        row = res.first()
        if not row:
            return {"line_count": 0, "total_amount": 0, "paid_amount": 0, "due_amount": 0}
        return dict(row._mapping)

    async def recalc_sale_document_totals(self, document_id: int | None) -> None:
        if not document_id:
            return

        finished = await self._sum_document_lines("sales", document_id)
        raw = await self._sum_document_lines("raw_sales", document_id)

        line_count = int(finished["line_count"] or 0) + int(raw["line_count"] or 0)
        if line_count <= 0:
            doc = await self.doc_repo.get(document_id)
            if doc:
                await self.session.delete(doc)
            return

        total = Decimal(str(finished["total_amount"] or 0)) + Decimal(str(raw["total_amount"] or 0))
        paid = Decimal(str(finished["paid_amount"] or 0)) + Decimal(str(raw["paid_amount"] or 0))
        due = Decimal(str(finished["due_amount"] or 0)) + Decimal(str(raw["due_amount"] or 0))

        doc = await self.doc_repo.get(document_id)
        if doc:
            doc.total = total
            doc.amount_paid = paid
            doc.balance_due = due
            await self._safe_add(doc)

    async def _insert_sale_document(self, client_id: int | None, sale_type: str, sale_date: date, notes: str) -> int:
        year = sale_date.year
        doc_number = await asyncio.to_thread(next_doc_number, "BV", year)

        doc = SaleDocument(
            doc_number=doc_number,
            client_id=client_id,
            sale_type=sale_type,
            total=0.0,
            amount_paid=0.0,
            balance_due=0.0,
            sale_date=sale_date,
            notes=notes,
        )
        await self._safe_add(doc)
        await self.session.flush()
        return doc.id

    async def create_sale_from_form(self, schema: SaleFormSchema) -> dict:
        client_id = schema.client_id
        await SalesValidator.validate_client(client_id, self.session)

        sale_date = schema.sale_date
        notes = schema.notes
        sale_type = normalize_sale_type(schema.sale_type, client_id)
        if sale_type == "credit" and not client_id:
            raise ValidationError("Une vente à crédit nécessite un client.")
        lines = schema.lines
        if not lines:
            raise ValidationError("La vente doit contenir au moins une ligne d'article.")

        total_balance_due = Decimal("0.00")
        if sale_type == "credit":
            for line in lines:
                total_balance_due += round(Decimal(str(line.quantity)) * Decimal(str(line.unit_price)), 2)

        if sale_type == "credit" and total_balance_due > Decimal("0.00"):
            await SalesValidator.validate_client_credit_limit(
                client_id,
                total_balance_due,
                self.session,
                allow_overlimit=schema.allow_overlimit,
            )

        use_document = len(lines) > 1
        newly_unlocked = []

        if not use_document:
            line = lines[0]
            parts = line.item_key.split(":")
            item_kind = parts[0]
            item_id = int(parts[1])

            paid_amount = Decimal(str(line.quantity)) * Decimal(str(line.unit_price)) if sale_type == "cash" else Decimal("0")

            created_kind, created_sale_id = await self.create_sale_record(
                client_id,
                item_kind,
                item_id,
                line.quantity,
                line.unit,
                line.unit_price,
                sale_type,
                sale_date,
                notes,
                paid_amount,
                custom_item_name=line.custom_item_name,
                skip_credit_check=True,
            )

            await self.session.commit()

            created = await self.sale_repo.get_sale_detail(created_kind, created_sale_id)
            invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
            emit(
                DomainEvent(
                    "create",
                    "sale",
                    created_sale_id,
                    f"{item_kind} #{item_id} qty={line.quantity} {line.unit}",
                    after=created,
                )
            )

            request = get_state_value("request")
            if request and hasattr(request, "session") and newly_unlocked:
                request.session["unlocked_badges"] = newly_unlocked

            return {
                "mode": "line",
                "document_id": None,
                "print_doc_type": "sale_finished" if created_kind == "finished" else "sale_raw",
                "print_item_id": created_sale_id,
                "line_count": 1,
                "first_line_kind": created_kind,
                "first_line_id": created_sale_id,
                "unlocked_badges": newly_unlocked,
            }

        # Create multi-line document
        doc_id = await self._insert_sale_document(client_id, sale_type, sale_date, notes)
        created_lines: list[tuple[str, int]] = []
        for line in lines:
            parts = line.item_key.split(":")
            item_kind = parts[0]
            item_id = int(parts[1])

            paid_amount = Decimal(str(line.quantity)) * Decimal(str(line.unit_price)) if sale_type == "cash" else Decimal("0")
            created_lines.append(
                await self.create_sale_record(
                    client_id,
                    item_kind,
                    item_id,
                    line.quantity,
                    line.unit,
                    line.unit_price,
                    sale_type,
                    sale_date,
                    notes,
                    paid_amount,
                    document_id=doc_id,
                    custom_item_name=line.custom_item_name,
                    skip_credit_check=True,
                )
            )

        await self.session.commit()

        created = await self.doc_repo.get_by_id(doc_id)
        invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
        emit(
            DomainEvent(
                "create",
                "sale_document",
                doc_id,
                f"{len(lines)} ligne(s)",
                after=created.model_dump() if created else None,
            )
        )

        request = get_state_value("request")
        if request and hasattr(request, "session") and newly_unlocked:
            request.session["unlocked_badges"] = newly_unlocked

        return {
            "mode": "document",
            "document_id": doc_id,
            "print_doc_type": "sale_document",
            "print_item_id": doc_id,
            "line_count": len(lines),
            "first_line_kind": created_lines[0][0],
            "first_line_id": created_lines[0][1],
            "unlocked_badges": newly_unlocked,
        }

    async def edit_sale_document_from_form(self, document_id: int, schema: SaleFormSchema) -> dict:
        from app.modules.sales.queries import SalesQueries

        queries = SalesQueries(self.session)
        context = await queries.get_sale_document_context(document_id)
        if not context:
            raise NotFoundError("Facture", document_id)
        if context["has_linked_payments"]:
            raise ConflictError("Cette facture est déjà liée à des versements.")

        client_id = schema.client_id
        await SalesValidator.validate_client(client_id, self.session)
        sale_date = schema.sale_date
        notes = schema.notes
        if schema.sale_type:
            sale_type = normalize_sale_type(schema.sale_type, client_id)
            if sale_type == "credit" and not client_id:
                raise ValidationError("Une vente à crédit nécessite un client.")
        else:
            prev_st = context["sale_document"].get("sale_type") if context.get("sale_document") else None
            sale_type = normalize_sale_type(prev_st, client_id)
        lines = schema.lines
        if not lines:
            raise ValidationError("La facture doit contenir au moins une ligne d'article.")

        before = {
            "document": context["sale_document"],
            "lines": context["sale_lines"],
        }
        prev_amount_paid = sum(
            (Decimal(str(prev_line.get("amount_paid") or 0)) for prev_line in context["sale_lines"]),
            Decimal("0.00"),
        )

        # Reverse previous lines
        for line in context["sale_lines"]:
            if not await self.reverse_sale(str(line["row_kind"]), int(line["row_id"]), recalc=False):
                raise ValueError("Impossible de modifier cette facture.")

        total_amount = Decimal("0.00")
        if sale_type == "credit":
            for line in lines:
                total_amount += round(Decimal(str(line.quantity)) * Decimal(str(line.unit_price)), 2)
        total_balance_due = (
            max(Decimal("0.00"), total_amount - min(prev_amount_paid, total_amount))
            if sale_type == "credit"
            else Decimal("0.00")
        )

        if sale_type == "credit" and total_balance_due > Decimal("0.00"):
            await SalesValidator.validate_client_credit_limit(
                client_id,
                total_balance_due,
                self.session,
                allow_overlimit=schema.allow_overlimit,
            )

        # Update parent document header attributes
        doc = await self.doc_repo.get(document_id)
        if doc:
            doc.client_id = client_id
            doc.sale_type = sale_type
            doc.sale_date = sale_date
            doc.notes = notes
            await self._safe_add(doc)

        # Insert new lines
        remaining_paid = prev_amount_paid if sale_type == "credit" else Decimal("0.00")
        created_lines: list[tuple[str, int]] = []
        for line in lines:
            parts = line.item_key.split(":")
            item_kind = parts[0]
            item_id = int(parts[1])

            line_total = round(Decimal(str(line.quantity)) * Decimal(str(line.unit_price)), 2)
            if sale_type == "cash":
                paid_amount = line_total
            else:
                paid_amount = min(remaining_paid, line_total)
                remaining_paid -= paid_amount

            created_lines.append(
                await self.create_sale_record(
                    client_id,
                    item_kind,
                    item_id,
                    line.quantity,
                    line.unit,
                    line.unit_price,
                    sale_type,
                    sale_date,
                    notes,
                    paid_amount,
                    document_id=document_id,
                    custom_item_name=line.custom_item_name,
                    skip_credit_check=True,
                )
            )

        await self.session.commit()

        created = await self.doc_repo.get_by_id(document_id)
        invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
        emit(
            DomainEvent(
                "update",
                "sale_document",
                document_id,
                f"{len(lines)} ligne(s)",
                before=dict(before),
                after=created.model_dump() if created else None,
            )
        )

        return {
            "mode": "document",
            "document_id": document_id,
            "print_doc_type": "sale_document",
            "print_item_id": document_id,
            "line_count": len(lines),
            "first_line_kind": created_lines[0][0],
            "first_line_id": created_lines[0][1],
        }

    async def edit_single_sale_from_form(self, kind: str, row_id: int, schema: SaleFormSchema) -> dict:
        before = await self.sale_repo.get_sale_detail(kind, row_id)
        if not before:
            raise NotFoundError("Vente", row_id)
        if before.get("document_id"):
            raise ConflictError("Cette ligne appartient à une facture multi-lignes. Modifiez la facture entière.")

        if before.get("client_id"):
            refs = {(kind, row_id)}
            if await self.doc_repo.document_has_linked_payments(0, int(before["client_id"]), refs):
                raise ConflictError("Cette vente est déjà liée à des versements. Retirez ou annulez d'abord les versements.")

        client_id = schema.client_id
        await SalesValidator.validate_client(client_id, self.session)
        sale_date = schema.sale_date
        notes = schema.notes
        if schema.sale_type:
            sale_type = normalize_sale_type(schema.sale_type, client_id)
            if sale_type == "credit" and not client_id:
                raise ValidationError("Une vente à crédit nécessite un client.")
        else:
            sale_type = normalize_sale_type(before.get("sale_type"), client_id)
        lines = schema.lines

        if not lines:
            raise ValidationError("Une vente nécessite au moins un article.")

        prev_amount_paid = Decimal(str(before.get("amount_paid") or 0))
        use_document = len(lines) > 1

        if use_document:
            doc_id = await self._insert_sale_document(client_id, sale_type, sale_date, notes)

            if not await self.reverse_sale(kind, row_id, recalc=False):
                raise ValueError("Impossible de modifier cette vente.")

            total_amount = Decimal("0.00")
            if sale_type == "credit":
                for line in lines:
                    total_amount += round(Decimal(str(line.quantity)) * Decimal(str(line.unit_price)), 2)
            total_balance_due = (
                max(Decimal("0.00"), total_amount - min(prev_amount_paid, total_amount))
                if sale_type == "credit"
                else Decimal("0.00")
            )

            if sale_type == "credit" and total_balance_due > Decimal("0.00"):
                await SalesValidator.validate_client_credit_limit(
                    client_id,
                    total_balance_due,
                    self.session,
                    allow_overlimit=schema.allow_overlimit,
                )

            remaining_paid = prev_amount_paid if sale_type == "credit" else Decimal("0.00")
            created_lines: list[tuple[str, int]] = []
            for line in lines:
                parts = line.item_key.split(":")
                item_kind = parts[0]
                item_id = int(parts[1])

                line_total = round(Decimal(str(line.quantity)) * Decimal(str(line.unit_price)), 2)
                if sale_type == "cash":
                    paid_amount = line_total
                else:
                    paid_amount = min(remaining_paid, line_total)
                    remaining_paid -= paid_amount

                created_lines.append(
                    await self.create_sale_record(
                        client_id,
                        item_kind,
                        item_id,
                        line.quantity,
                        line.unit,
                        line.unit_price,
                        sale_type,
                        sale_date,
                        notes,
                        paid_amount,
                        document_id=doc_id,
                        custom_item_name=line.custom_item_name,
                        skip_credit_check=True,
                    )
                )

            await self.session.commit()

            created = await self.doc_repo.get_by_id(doc_id)
            invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
            emit(
                DomainEvent(
                    "update",
                    "sale_document",
                    doc_id,
                    f"{len(lines)} ligne(s)",
                    before=dict(before),
                    after=created.model_dump() if created else None,
                )
            )

            return {
                "mode": "document",
                "document_id": doc_id,
                "print_doc_type": "sale_document",
                "print_item_id": doc_id,
                "line_count": len(lines),
                "first_line_kind": created_lines[0][0],
                "first_line_id": created_lines[0][1],
            }

        # Keep as single line sale
        line = lines[0]
        parts = line.item_key.split(":")
        item_kind = parts[0]
        item_id = int(parts[1])

        # Reverse and recreate
        if not await self.reverse_sale(kind, row_id):
            raise ValueError("Impossible de modifier cette vente.")

        paid_amount = (
            Decimal(str(line.quantity)) * Decimal(str(line.unit_price))
            if sale_type == "cash"
            else prev_amount_paid
        )

        new_kind, new_sale_id = await self.create_sale_record(
            client_id,
            item_kind,
            item_id,
            line.quantity,
            line.unit,
            line.unit_price,
            sale_type,
            sale_date,
            notes,
            paid_amount,
            custom_item_name=line.custom_item_name,
            allow_overlimit=schema.allow_overlimit,
        )

        await self.session.commit()

        after = await self.sale_repo.get_sale_detail(new_kind, new_sale_id)
        invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
        emit(
            DomainEvent(
                "update",
                "sale",
                row_id,
                f"{item_kind} #{item_id} qty={line.quantity} {line.unit}",
                before=dict(before),
                after=after,
            )
        )

        return {
            "mode": "line",
            "document_id": None,
            "print_doc_type": "sale_finished" if new_kind == "finished" else "sale_raw",
            "print_item_id": new_sale_id,
            "line_count": 1,
            "first_line_kind": new_kind,
            "first_line_id": new_sale_id,
        }

    async def delete_sale_by_id(self, kind: str, row_id: int) -> bool:
        before = await self.sale_repo.get_sale_detail(kind, row_id)
        if not before:
            return False

        if before.get("client_id"):
            refs = {(kind, row_id)}
            if await self.doc_repo.document_has_linked_payments(0, int(before["client_id"]), refs):
                raise ConflictError("Cette vente est liée à des versements. Retirez ou annulez d'abord les versements avant de la supprimer.")

        ok = await self.reverse_sale(kind, row_id)
        if ok:
            await self.session.commit()
            invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard")
            emit(DomainEvent("delete", "sale", row_id, f"Suppression vente {kind}", before=dict(before), after=None))
        return ok
