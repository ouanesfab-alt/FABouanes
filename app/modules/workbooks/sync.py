from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

from openpyxl import load_workbook
from sqlalchemy import select, text

from app.core.models import Client, ClientHistory, FinishedProduct, Payment, RawSale, Sale, SaleDocument
from app.core.uow import load_for_update, register_post_commit_hook, unit_of_work
from app.infra.perf_cache import invalidate_cache_domains
from app.modules.admin.excel_import_service import parse_flexible_date
from app.modules.payments.service import PaymentsService, delete_payment_by_id
from app.modules.sales.repository import SaleDocumentRepository
from app.modules.sales.schemas import SaleFormSchema
from app.modules.sales.service import SalesService
from app.modules.workbooks.designation import PRODUCTS, normalize
from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.writer import Conflict, Entry, check_package, ledger_rows, prepare, publish, snapshot


@dataclass(frozen=True)
class History:
    digest: str
    rows: list[list[str]]
    balance: Decimal
    last_row: int = 0


def money(value) -> Decimal:
    try:
        amount = Decimal(str(value).replace(",", "."))
        if amount.is_finite() and abs(amount) < 10**13 and round(amount, 2) == amount:
            return round(amount, 2)
    except ArithmeticError:
        pass
    raise Conflict("Montant invalide ou précision supérieure au centime.")


def inspect_history(path: Path, sheet: str) -> History:
    data = snapshot(path)
    with ZipFile(BytesIO(data)) as archive:
        check_package(archive)
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    rows = []
    balance = Decimal(0)
    try:
        if sheet not in workbook.sheetnames or workbook[sheet].sheet_state != "visible":
            raise Conflict("Feuille indisponible.")
        for number, (raw_day, label, debit, credit, running) in ledger_rows(workbook[sheet]):
            day = parse_flexible_date(raw_day, fallback_to_today=False) if raw_day else None
            if not day:
                raise Conflict(f"Ligne {number} : date manquante ou non reconnue.")
            debit, credit = money(debit or 0), money(credit or 0)
            balance += debit - credit
            if running is None or balance != money(running):
                raise Conflict(f"Ligne {number} : solde incohérent ou non calculé.")
            rows.append([day, str(label or ""), str(debit), str(credit), str(money(balance))])
        if not rows:
            raise Conflict("Aucune opération à rapprocher.")
        return History(sha256(data).hexdigest(), rows, balance, number)
    finally:
        workbook.close()


async def debt(db, client_id):
    return money(await db.scalar(text("SELECT current_debt FROM clients_with_stats WHERE id=:client"),
                               {"client": client_id}))


async def link_for(db, key, *, lock=False):
    query = "SELECT * FROM register_links WHERE book_key=:key"
    if lock:
        query += " FOR UPDATE"
    return (await db.execute(text(query), {"key": key})).mappings().one_or_none()


async def attach(db, key, sheet, client_id, history, actor):
    client = await load_for_update(db, Client, client_id)
    if not client:
        raise Conflict("Client inconnu.")
    if await db.scalar(text("SELECT 1 FROM register_links WHERE client_id=:client OR book_key=:key"),
                       {"client": client_id, "key": key}):
        raise Conflict("Classeur ou client déjà associé.")
    existing = (await db.execute(select(ClientHistory).where(ClientHistory.client_id == client_id))).scalars().all()
    known = Counter(
        (item.operation_date.isoformat(), normalize(item.designation), money(item.montant_achat), money(item.montant_verse))
        for item in existing
    )
    current = await debt(db, client_id)
    if current != history.balance:
        if current or existing or client.opening_credit:
            raise Conflict("Le solde ERP diffère du solde Excel. Rapprochez les soldes avant de continuer.")
        client.opening_credit = history.balance
    seen = set()
    for position, (day, label, debit, credit, balance) in enumerate(history.rows, 1):
        signature = (day, normalize(label), money(debit), money(credit))
        if known[signature]:
            known[signature] -= 1
            continue
        if signature in seen or any(item[0] == day and item[2:] == signature[2:] for item in known):
            raise Conflict(f"Doublon possible à la position {position} : vérifiez la désignation.")
        seen.add(signature)
        db.add(ClientHistory(client_id=client_id, operation_date=date.fromisoformat(day), designation=label,
                             montant_achat=money(debit), montant_verse=money(credit), solde_cumule=money(balance),
                             ordre_import=position, source="import_excel"))
    await db.flush()
    if await debt(db, client_id) != history.balance:
        raise Conflict("Solde après reprise incorrect.")
    await db.execute(text("""
        INSERT INTO register_links(book_key, sheet, client_id, digest, balance, history, linked_by)
        VALUES (:key, :sheet, :client, :digest, :balance, CAST(:history AS jsonb), :actor)
    """), {"key": key, "sheet": sheet, "client": client_id, "digest": history.digest, "balance": history.balance,
           "history": json.dumps(history.rows), "actor": actor})


async def pending(db, key):
    return (await db.execute(text("""
        SELECT * FROM register_events WHERE book_key=:key AND synced_at IS NULL ORDER BY id
    """), {"key": key})).mappings().all()


async def _sale(db, form, client_id, kind, day):
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price))).all()
    draft = preview_form(form, products)
    lines = []
    entries = []
    suggestions = {}
    for line in draft.lines:
        if line.reason or not line.kg or line.kg != round(line.kg, 4):
            raise Conflict("Confirmez chaque produit, unité et tarif avant la vente.")
        code = next((code for code, name in PRODUCTS.items() if name == line.product), "custom")
        if not line.stock_id and not form.get("entries"):
            raise Conflict(f"Associez « {line.label} » à un produit du stock.")
        product_id = line.stock_id or int(form.get("item_" + code) or 0)
        product = await load_for_update(db, FinishedProduct, product_id)
        if not product:
            raise Conflict(f"Choisissez le produit du stock pour {line.product}.")
        if form.get("source") == "excel" and (
            not product.sale_price or line.kg * product.sale_price != line.total or product.stock_qty < line.kg
        ):
            raise Conflict("Tarif ou stock à vérifier avant import.")
        alias = normalize(line.label) if line.stock_id else (code if code != "custom" else normalize(form["alias"]))
        suggestions[alias] = {"product": product_id, "rate": str(round(line.total / line.kg, 6).normalize()),
                              "day": day.isoformat()}
        lines.append(dict(item_key=f"finished:{product_id}", quantity=line.quantity,
                          unit=line.unit, unit_price=line.unit_price))
        label = f"{line.quantity:f} {line.unit} · {product.name}"
        entries.append(Entry(day, label, line.total, line.total if kind == "cash" else Decimal(0)))
    schema = SaleFormSchema(client_id=client_id, sale_date=day, sale_type=kind, lines=lines)
    created = await SalesService(db).create_sale_from_form(schema)
    return entries, {"type": created["print_doc_type"], "id": created["print_item_id"], "suggestions": suggestions,
                     "lines": [[item["item_key"], str(item["quantity"]), item["unit"], str(item["unit_price"])]
                               for item in lines]}


async def prior_rates(db, key, day):
    rows = (await db.execute(text("""
        SELECT DISTINCT ON (hint.key) hint.key, hint.value
        FROM register_events event
        CROSS JOIN LATERAL jsonb_each(event.operation->'reference'->'suggestions') hint
        WHERE event.book_key=:key AND hint.value->>'day' <= :day
          AND NOT EXISTS (
            SELECT 1 FROM register_events reversal WHERE reversal.book_key=:key
            AND reversal.operation->'reference'->>'type'='cancel'
            AND reversal.operation->'reference'->>'id'=event.id::text
          )
        ORDER BY hint.key, hint.value->>'day' DESC, event.id DESC
    """), {"key": key, "day": day.isoformat()})).all()
    return {alias: {**hint, "rate": format(Decimal(hint["rate"]), "f")} for alias, hint in rows}


async def last_active(db, key):
    return (await db.execute(text("""
        SELECT id, operation FROM register_events AS event
        WHERE book_key=:key AND synced_at IS NOT NULL AND operation->'reference'->>'type' <> 'cancel'
          AND NOT EXISTS (
            SELECT 1 FROM register_events AS reversal
            WHERE reversal.book_key=:key AND reversal.operation->'reference'->>'type'='cancel'
              AND reversal.operation->'reference'->>'id'=event.id::text
          )
        ORDER BY id DESC LIMIT 1
    """), {"key": key})).mappings().one_or_none()


async def _cancel(db, key, event_id, client_id, day):
    event = await last_active(db, key)
    if not event or event["id"] != event_id:
        raise Conflict("Cette opération ne peut plus être annulée.")
    operation = event["operation"]
    reference = operation["reference"]
    identifier = reference["id"]
    rows = operation["rows"]
    if day < date.fromisoformat(rows[0][0]):
        raise Conflict("La date d’annulation précède l’opération.")
    if reference["type"] in {"avance", "versement"}:
        payment = await load_for_update(db, Payment, identifier)
        if (not payment or payment.client_id != client_id or payment.amount != money(rows[0][3])
                or payment.payment_type != reference["type"] or payment.payment_date.isoformat() != rows[0][0]):
            raise Conflict("Le paiement a été modifié dans l’ERP.")
        if not await delete_payment_by_id(identifier, db=db):
            raise Conflict("Versement introuvable.")
    else:
        document = None
        if reference["type"] == "sale_document":
            document = await load_for_update(db, SaleDocument, identifier)
            if not document or document.client_id != client_id or await db.scalar(
                select(RawSale.id).where(RawSale.document_id == identifier)
            ):
                raise Conflict("Document modifié.")
        condition = Sale.document_id == identifier if document else Sale.id == identifier
        sales = (await db.execute(select(Sale).where(condition).order_by(Sale.id).with_for_update())).scalars().all()
        if len(sales) != len(rows):
            raise Conflict("Le contenu de la vente a changé.")
        for sale, line, row in zip(sales, reference["lines"], rows, strict=True):
            if (sale.client_id != client_id or sale.sale_date.isoformat() != row[0] or sale.total != money(row[2])
                    or line[0] != f"finished:{sale.finished_product_id}" or sale.quantity != Decimal(line[1])
                    or sale.unit != line[2] or sale.unit_price != Decimal(line[3])
                    or (not document and sale.document_id is not None)):
                raise Conflict("La vente a été modifiée dans l’ERP.")
        refs = {("finished", sale.id) for sale in sales}
        if await SaleDocumentRepository(db).document_has_linked_payments(identifier if document else 0, client_id, refs):
            raise Conflict("Annulez d’abord les paiements liés.")
        for sale in sales:
            if not await SalesService(db).reverse_sale("finished", sale.id, recalc=False):
                raise Conflict("Annulation impossible.")
        if document:
            await db.delete(document)
    return [Entry(day, "Annulation · " + label, -money(debit), -money(credit))
            for _, label, debit, credit, _ in rows], {"type": "cancel", "id": event_id}


def _event_entries(operation) -> list[Entry]:
    return [Entry(date.fromisoformat(day), label, money(debit), money(credit))
            for day, label, debit, credit, _ in operation["rows"]]


def _preflight(path: Path, link, queue, entries: list[Entry], balance: Decimal) -> str | None:
    planned = [entry for event in queue for entry in _event_entries(event["operation"])]
    planned.extend(entries)
    try:
        result = prepare(path, link["sheet"], planned, link["balance"], link["digest"])
    except OSError:
        return None
    if result.balance != balance:
        raise Conflict("Le solde Excel prévu diffère du solde ERP.")
    return None if queue else result.after


async def record(db, key, form, actor, *, external=None, path: Path | None = None):
    link = await link_for(db, key, lock=True)
    if not link:
        raise Conflict("Associez ce classeur à un client.")
    token = str(UUID(form["token"]))
    fields = {name: value for name, value in form.items() if name not in {"csrf_token", "action", "token"}}
    signature = sha256(json.dumps([key, actor, fields], sort_keys=True).encode()).hexdigest()
    existing = await db.scalar(text("SELECT operation FROM register_events WHERE token=:token"), {"token": token})
    if existing is not None:
        if existing["signature"] != signature:
            raise Conflict("Cette validation a déjà servi pour une opération différente. Rechargez la fiche.")
        return
    client_id = link["client_id"]
    await load_for_update(db, Client, client_id)
    queue = await pending(db, key)
    if external and (queue or external.rows[:len(link["history"])] != link["history"]):
        raise Conflict("Le registre ne correspond plus à la version examinée.")
    before = money(queue[-1]["operation"]["balance"]) if queue else link["balance"]
    if await debt(db, client_id) != before:
        raise Conflict("Le solde ERP a changé en dehors du registre. Rapprochement nécessaire.")
    day = date.fromisoformat(form["day"])
    kind = form["kind"]
    if kind in {"cash", "credit"}:
        entries, reference = await _sale(db, form, client_id, kind, day)
    elif kind == "cancel" and not queue:
        entries, reference = await _cancel(db, key, int(form["event"]), client_id, day)
    elif kind in {"versement", "avance"}:
        amount = money(form["amount"])
        if amount <= 0 or (kind == "versement" and amount > before):
            raise Conflict("Montant invalide : utilisez une avance pour le dépassement.")
        payment_id = await PaymentsService(db).create_payment_record(
            client_id=client_id, amount=amount, payment_date=day, notes=kind.capitalize(), payment_type=kind
        )
        entries = [Entry(day, kind.capitalize(), Decimal(0), amount)]
        reference = {"type": kind, "id": payment_id}
    else:
        raise Conflict("Type d’opération inconnu.")
    balance = before
    rows = []
    for entry in entries:
        balance += entry.debit - entry.credit
        rows.append([day.isoformat(), entry.label, str(money(entry.debit)), str(money(entry.credit)), str(money(balance))])
    await db.flush()
    if await debt(db, client_id) != balance:
        raise Conflict("Écart de solde après l’opération.")
    operation = {"rows": rows, "balance": str(balance), "reference": reference, "signature": signature}
    target = None
    if external:
        target = external.digest
        if path:
            try:
                current = await asyncio.to_thread(lambda: sha256(snapshot(path)).hexdigest())
            except OSError as exc:
                raise Conflict("Classeur indisponible : relancez le rapprochement.") from exc
            if current != target:
                raise Conflict("Le classeur a changé depuis le rapprochement.")
        added = external.rows[len(link["history"]):]
        if (external.balance != balance or len(added) != len(rows)
                or any(old[0] != new[0] or old[2:] != new[2:] for old, new in zip(added, rows, strict=True))):
            raise Conflict("Les dates, montants ou soldes ne correspondent pas aux ajouts Excel.")
        await db.execute(text("""
            UPDATE register_links SET digest=:digest, balance=:balance, history=CAST(:history AS jsonb)
            WHERE book_key=:key
        """), {"key": key, "digest": external.digest, "balance": balance, "history": json.dumps(external.rows)})
    elif path is not None:
        target = await asyncio.to_thread(_preflight, path, link, queue, _event_entries(operation), balance)
    await db.execute(text("""
        INSERT INTO register_events(token, book_key, actor, operation, synced_at, expected_digest)
        VALUES (:token, :key, :actor, CAST(:operation AS jsonb), CASE WHEN :done THEN now() END, :digest)
    """), {"token": token, "key": key, "actor": actor, "operation": json.dumps(operation),
           "done": external is not None, "digest": target})
    register_post_commit_hook(lambda: invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard"))


async def synchronize(db, key, path, *, stage_only=False):
    link = await link_for(db, key, lock=True)
    queue = await pending(db, key)
    if not queue or not link:
        return False
    event = queue[0]
    if not stage_only and not event["expected_digest"]:
        return False
    operation = event["operation"]
    target = event["expected_digest"]
    current = await asyncio.to_thread(lambda: sha256(snapshot(path)).hexdigest())
    if current != target:
        if current != link["digest"]:
            raise Conflict("Le fichier a changé : rapprochez les différences.")
        if stage_only and target:
            return True
        entries = _event_entries(operation)
        result = await asyncio.to_thread(prepare, path, link["sheet"], entries, link["balance"], current)
        if result.balance != money(operation["balance"]) or (target and result.after != target):
            raise Conflict("La vérification de la reprise a échoué.")
        target = result.after
        if stage_only:
            await db.execute(text("UPDATE register_events SET expected_digest=:target WHERE id=:id"),
                             {"target": target, "id": event["id"]})
            return True
        await asyncio.to_thread(publish, path, result)
    elif stage_only:
        return True
    await db.execute(text("""
        UPDATE register_links SET digest=:target, balance=:balance, history=history || CAST(:rows AS jsonb)
        WHERE book_key=:key
    """), {"target": target, "balance": money(operation["balance"]), "rows": json.dumps(operation["rows"]), "key": key})
    await db.execute(text("UPDATE register_events SET synced_at=now() WHERE id=:id"), {"id": event["id"]})
    return True


async def drain(key, path):
    while True:
        async with unit_of_work() as db:
            if not await synchronize(db, key, path, stage_only=True):
                return
        async with unit_of_work() as db:
            await synchronize(db, key, path)


async def approve_refresh(db, key, history):
    link = await link_for(db, key, lock=True)
    if not link:
        raise Conflict("Association introuvable.")
    if link["history"] != history.rows or link["balance"] != history.balance:
        raise Conflict("Écritures différentes : régularisez les lignes dans Excel ou l’ERP avant la reprise.")
    await db.execute(text("UPDATE register_links SET digest=:digest WHERE book_key=:key"),
                     {"digest": history.digest, "key": key})
    await db.execute(text("UPDATE register_events SET expected_digest=NULL WHERE book_key=:key AND synced_at IS NULL"),
                     {"key": key})
