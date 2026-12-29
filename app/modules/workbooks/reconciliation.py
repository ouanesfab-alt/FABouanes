from collections import defaultdict
from decimal import Decimal

from sqlalchemy import text

from app.core.exceptions import ValidationError
from app.modules.accounting.scf_service import SCFService
from app.modules.catalog.stock_service import qty_to_kg
from app.modules.workbooks.writer import Conflict


def journal(rows):
    entries = []
    for day, _, charge, receipt, _ in rows:
        charge, receipt = Decimal(charge), Decimal(receipt)
        if charge and receipt and charge != receipt:
            raise Conflict("Une vente au comptant doit être intégralement réglée.")
        debit, credit = ("530" if receipt else "411"), ("700" if charge else "411")
        amount = charge or receipt
        if amount < 0:
            debit, credit = credit, debit
        lines = [{"compte": debit, "debit": str(abs(amount)), "date": day},
                 {"compte": credit, "credit": str(abs(amount)), "date": day}]
        try:
            SCFService.validate_journal_entry(lines)
        except ValidationError as exc:
            raise Conflict("Écriture comptable invalide.") from exc
        entries.extend(lines)
    return entries


def _check_sale(event_id, row, line, sale, movements):
    key, quantity, unit, price = line
    total = Decimal(row[2])
    if (sale.sale_date.isoformat() != row[0] or sale.total != total
            or sale.sale_type != ("cash" if Decimal(row[3]) else "credit")
            or sale.amount_paid + sale.balance_due != total
            or (sale.sale_type == "cash" and sale.amount_paid != total)
            or sale.amount_paid < 0 or sale.balance_due < 0
            or key != f"{sale.item_kind}:{sale.item_id}" or sale.quantity != Decimal(quantity)
            or sale.unit != unit or sale.unit_price != Decimal(price)):
        raise Conflict(f"Vente incohérente · opération n° {event_id}.")
    moves = movements[sale.item_kind, sale.id]
    weight = qty_to_kg(quantity, unit)
    if (len(moves) != 1 or moves[0].item_id != sale.item_id or moves[0].quantity != weight
            or moves[0].direction != "out" or moves[0].unit != "kg"
            or moves[0].stock_before - moves[0].stock_after != weight):
        raise Conflict(f"Mouvement de stock incohérent · vente n° {sale.id}.")


async def reconcile(db, key):
    link = (await db.execute(text("""
        SELECT l.client_id, l.balance, l.history, c.current_debt
        FROM register_links l JOIN clients_with_stats c ON c.id=l.client_id WHERE l.book_key=:key
    """), {"key": key})).one()
    events = (await db.execute(text("""
        SELECT id, operation, synced_at FROM register_events WHERE book_key=:key ORDER BY id
    """), {"key": key})).all()
    active = {}
    adjustments = {}
    count = 0
    for event in events:
        operation = event.operation
        reference = operation["reference"]
        if reference["type"] == "history":
            change = operation["history_edit"]
            original, replacement = change["before"], change["after"]
            adjustments[event.id] = (Decimal(replacement[2]) - Decimal(replacement[3])
                                     - Decimal(original[2]) + Decimal(original[3]))
            continue
        if event.synced_at:
            if "removed_excel_rows" in operation:
                count -= len(operation["removed_excel_rows"])
            elif "removed_excel_row" in operation:
                count -= 1
            else:
                count += len(operation["rows"])
        if reference["type"] == "cancel":
            original = active.pop(reference["id"], None)
            if not original or [(Decimal(row[2]), Decimal(row[3])) for row in original["rows"]] != [
                (-Decimal(row[2]), -Decimal(row[3])) for row in operation["rows"]
            ]:
                raise Conflict("Annulation sans contrepartie concordante.")
        else:
            active[event.id] = operation
    protected = len(link.history) - count
    if not 1 <= protected <= len(link.history):
        raise Conflict("Historique du registre incomplet.")
    opening = Decimal(link.history[protected - 1][4])
    running = synced = opening - sum(adjustments.get(event.id, 0) for event in events if event.synced_at)
    opening = running + sum(adjustments.values())
    for event in events:
        operation = event.operation
        rows = operation["rows"]
        running += adjustments.get(event.id, 0)
        expected = journal(rows)
        if operation.get("journal", expected) != expected:
            raise Conflict(f"Écriture déséquilibrée · opération n° {event.id}.")
        for row in rows:
            running += Decimal(row[2]) - Decimal(row[3])
            if running != Decimal(row[4]):
                raise Conflict(f"Solde cumulé incorrect · opération n° {event.id}.")
        if running != Decimal(operation["balance"]):
            raise Conflict(f"Solde incorrect · opération n° {event.id}.")
        if event.synced_at:
            synced = running
    if running != link.current_debt or synced != link.balance or synced != Decimal(link.history[-1][4]):
        raise Conflict("Écart entre le solde client, le registre et les opérations en attente.")

    params = {"client": link.client_id}
    payments = {row.id: row for row in (await db.execute(text("""
        SELECT id, amount, payment_date, payment_type FROM payments WHERE client_id=:client
    """), params))}
    sales = defaultdict(list)
    for sale in await db.execute(text("""
        SELECT id, sale_date, total, amount_paid, balance_due, sale_type, finished_product_id AS item_id, quantity,
               unit, unit_price, document_id, 'finished' AS item_kind FROM sales WHERE client_id=:client
        UNION ALL
        SELECT id, sale_date, total, amount_paid, balance_due, sale_type, raw_material_id, quantity,
               unit, unit_price, document_id, 'raw' FROM raw_sales WHERE client_id=:client
        ORDER BY item_kind, id
    """), params):
        group = ("sale_document", sale.document_id) if sale.document_id else ("sale_" + sale.item_kind, sale.id)
        sales[group].append(sale)
    documents = {row.id: row for row in (await db.execute(text("""
        SELECT id, sale_type, sale_date, total, amount_paid, balance_due FROM sale_documents WHERE client_id=:client
    """), params))}
    movements = defaultdict(list)
    for move in await db.execute(text("""
        SELECT m.* FROM stock_movements m JOIN sales s ON s.id=m.reference_id
        WHERE s.client_id=:client AND m.item_kind='finished' AND m.reference_type='sale' AND m.reason='create_sale'
        UNION ALL
        SELECT m.* FROM stock_movements m JOIN raw_sales s ON s.id=m.reference_id
        WHERE s.client_id=:client AND m.item_kind='raw' AND m.reference_type='raw_sale' AND m.reason='create_sale'
    """), params):
        movements[move.item_kind, move.reference_id].append(move)

    billed = received = Decimal(0)
    for event_id, operation in active.items():
        reference = operation["reference"]
        kind, identifier = reference["type"], reference["id"]
        rows = operation["rows"]
        if kind in {"versement", "avance"}:
            payment = payments.pop(identifier, None)
            if (not payment or len(rows) != 1 or payment.payment_type != kind
                    or payment.payment_date.isoformat() != rows[0][0] or payment.amount != Decimal(rows[0][3])):
                raise Conflict(f"Paiement incohérent · opération n° {event_id}.")
            received += payment.amount
            continue
        items = sales.pop((kind, identifier), [])
        if len(items) != len(rows) or len(items) != len(reference["lines"]):
            raise Conflict(f"Vente manquante ou modifiée · opération n° {event_id}.")
        for row, line, sale in zip(rows, reference["lines"], items, strict=True):
            _check_sale(event_id, row, line, sale, movements)
            billed += sale.total
            if sale.sale_type == "cash":
                received += sale.amount_paid
        if kind == "sale_document":
            doc = documents.get(identifier)
            if (not doc or doc.sale_date != items[0].sale_date or doc.sale_type != items[0].sale_type
                    or doc.total != sum(item.total for item in items)
                    or doc.amount_paid != sum(item.amount_paid for item in items)
                    or doc.balance_due != sum(item.balance_due for item in items)):
                raise Conflict(f"Totaux du bon n° {identifier} incohérents.")
    if opening + billed - received != running:
        raise Conflict("Écart entre les ventes, les encaissements et la créance.")
    return {"opening": opening, "billed": billed, "received": received, "balance": running,
            "count": len(active), "protected": protected}
