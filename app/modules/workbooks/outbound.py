from __future__ import annotations

import asyncio
from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.core.uow import register_post_commit_hook
from app.modules.workbooks.reconciliation import journal
from app.modules.workbooks.sync import _event_entries, _preflight, _save_event, drain, link_for, money
from app.modules.workbooks.writer import Conflict


async def unpublished(db, clients):
    if not clients:
        return {}
    rows = await db.execute(text("""
        WITH candidates AS (
            SELECT h.id, h.client_id, h.operation_date, h.designation, h.montant_achat AS debit,
                   h.montant_verse AS credit,
                   CASE WHEN payment.id IS NOT NULL THEN payment.payment_type
                        WHEN COALESCE(sale.document_id,raw.document_id) IS NOT NULL THEN 'sale_document'
                        WHEN sale.id IS NOT NULL THEN 'sale_finished'
                        WHEN raw.id IS NOT NULL THEN 'sale_raw' END AS kind,
                   COALESCE(payment.id, sale.document_id, raw.document_id, sale.id, raw.id) AS identifier,
                   CASE WHEN sale.id IS NOT NULL THEN 'finished:' || sale.finished_product_id
                        WHEN raw.id IS NOT NULL THEN 'raw:' || raw.raw_material_id END AS product,
                   COALESCE(sale.quantity,raw.quantity) AS quantity, COALESCE(sale.unit,raw.unit) AS unit,
                   COALESCE(sale.unit_price,raw.unit_price) AS price,
                   COALESCE(sale.id,raw.id) AS line_id
            FROM client_history h
            LEFT JOIN sales sale ON h.sale_id=sale.id AND sale.client_id=h.client_id
            LEFT JOIN raw_sales raw ON h.raw_sale_id=raw.id AND raw.client_id=h.client_id
            LEFT JOIN payments payment ON h.payment_id=payment.id AND payment.client_id=h.client_id
            WHERE h.source='app' AND h.client_id=ANY(CAST(:clients AS bigint[]))
        )
        SELECT candidate.* FROM candidates candidate
        WHERE NOT EXISTS (
            SELECT 1 FROM register_links link JOIN register_events event ON event.book_key=link.book_key
            WHERE link.client_id=candidate.client_id
              AND event.operation->'reference'->>'type'=candidate.kind
              AND event.operation->'reference'->>'id'=candidate.identifier::text
        )
        ORDER BY candidate.id
    """), {"clients": list(clients)})
    result = defaultdict(list)
    for row in rows:
        result[row.client_id].append(row)
    return result


def net_amount(items):
    return sum((money(item.debit) - money(item.credit) for item in items), Decimal(0))


def plan_exports(items, balance):
    groups = defaultdict(list)
    for item in items:
        if item.kind not in {"versement", "avance", "sale_finished", "sale_raw", "sale_document"}:
            raise Conflict("Une ligne ERP ne correspond à aucune opération vérifiable.")
        groups[item.kind, item.identifier].append(item)
    operations = []
    for (kind, identifier), group in groups.items():
        reference = {"type": kind, "id": identifier}
        rows = []
        for item in sorted(group, key=lambda row: ((row.product or "").startswith("raw:"), row.line_id)):
            debit, credit = money(item.debit), money(item.credit)
            if kind in {"versement", "avance"}:
                if debit or credit <= 0 or len(group) != 1:
                    raise Conflict("Versement ERP incohérent.")
                label = kind.capitalize()
            else:
                if not item.product or debit <= 0 or credit not in (0, debit):
                    raise Conflict("Vente ERP à vérifier.")
                label = item.designation
                reference.setdefault("lines", []).append(
                    [item.product, format(item.quantity, "f"), item.unit, format(item.price, "f")]
                )
            balance += debit - credit
            rows.append([item.operation_date.isoformat(), label, str(debit), str(credit), str(money(balance))])
        operations.append({"reference": reference, "rows": rows, "journal": journal(rows),
                           "balance": str(money(balance)), "source": "erp"})
    return operations


async def queue_exports(db, key, path, actor, items):
    link = await link_for(db, key, lock=True)
    operations = plan_exports(items, link["balance"])
    entries = [entry for operation in operations for entry in _event_entries(operation)]
    await asyncio.to_thread(_preflight, path, link, [], entries, money(operations[-1]["balance"]))
    for operation in operations:
        await _save_event(db, key, actor, str(uuid4()), operation, None, False)
    if not path.with_name("~$" + path.name).exists():
        register_post_commit_hook(lambda: drain(key, path))
