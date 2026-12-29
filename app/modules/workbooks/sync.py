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
from uuid import UUID, uuid4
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
from app.modules.workbooks.history_edit import corrected_rows, prepare_correction
from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.reconciliation import journal, reconcile
from app.modules.workbooks.writer import Conflict, Entry, check_package, ledger_rows, prepare, publish, snapshot


@dataclass(frozen=True)
class History:
    digest: str
    rows: list[list[str]]
    balance: Decimal
    last_row: int = 0
    positions: tuple[int, ...] = ()
    retained_dates: tuple[int, ...] = ()


def money(value) -> Decimal:
    try:
        amount = Decimal(str(value).replace(",", "."))
        if amount.is_finite() and abs(amount) < 10**13 and round(amount, 2) == amount:
            return round(amount, 2)
    except ArithmeticError:
        pass
    raise Conflict("Montant invalide ou précision supérieure au centime.")


def _cell_amount(value, column, number):
    try:
        return money(0 if value in (None, "") else value)
    except Conflict as exc:
        raise Conflict(f"Ligne {number} · {column}{number} : {exc}") from exc


def inspect_history(path: Path, sheet: str | None, reference=()) -> History:
    return inspect_bytes(snapshot(path), sheet, reference)


def inspect_bytes(data: bytes, sheet: str | None, reference=()) -> History:
    with ZipFile(BytesIO(data)) as archive:
        check_package(archive)
    workbook = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    rows = []
    positions = []
    retained_dates = []
    balance = Decimal(0)
    try:
        if sheet is None:
            visible = [item.title for item in workbook.worksheets if item.sheet_state == "visible"]
            if len(visible) != 1:
                raise Conflict("Sélectionnez la feuille à contrôler.")
            sheet = visible[0]
        if sheet not in workbook.sheetnames or workbook[sheet].sheet_state != "visible":
            raise Conflict("Feuille indisponible.")
        for number, (raw_day, label, debit, credit, running) in ledger_rows(workbook[sheet]):
            day = parse_flexible_date(raw_day, fallback_to_today=False) if raw_day else None
            debit = _cell_amount(debit, "C", number)
            credit = _cell_amount(credit, "D", number)
            balance += debit - credit
            if not day and len(rows) < len(reference):
                old = reference[len(rows)]
                if (normalize(old[1]) == normalize(str(label or "")) and
                        (money(old[2]), money(old[3]), money(old[4])) == (debit, credit, balance)):
                    day = old[0]
                    retained_dates.append(number)
            if not day:
                raise Conflict(f"Ligne {number} · A{number} : date manquante ou non reconnue. Format : JJ/MM/AAAA.")
            if running in (None, ""):
                raise Conflict(f"Ligne {number} · E{number} : solde non calculé. Attendu : {balance} DA. "
                               "Recalculez et enregistrez le classeur dans Excel.")
            actual = _cell_amount(running, "E", number)
            if balance != actual:
                raise Conflict(f"Ligne {number} · E{number} : solde incohérent. "
                               f"Excel : {actual} DA · Attendu : {balance} DA.")
            rows.append([day, str(label or ""), str(debit), str(credit), str(money(balance))])
            positions.append(number)
        if not rows:
            raise Conflict("Aucune opération à rapprocher.")
        return History(sha256(data).hexdigest(), rows, balance, number, tuple(positions), tuple(retained_dates))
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


def check_import_history(history, existing):
    incoming = Counter((day, normalize(label), money(debit), money(credit), money(balance))
                       for day, label, debit, credit, balance in history.rows)
    if len({item[:4] for item in incoming}) != len(history.rows):
        raise Conflict("Doublon possible dans le classeur.")
    known = Counter((item.operation_date.isoformat(), normalize(item.designation), money(item.montant_achat),
                     money(item.montant_verse), money(item.solde_cumule)) for item in existing)
    if known - incoming:
        raise Conflict("L’historique ERP contient des lignes absentes ou différentes dans Excel.")
    return known


async def attach(db, key, sheet, client_id, history, actor, *, export_delta=None):
    client = await load_for_update(db, Client, client_id)
    if not client:
        raise Conflict("Client inconnu.")
    if await db.scalar(text("SELECT 1 FROM register_links WHERE client_id=:client OR book_key=:key"),
                       {"client": client_id, "key": key}):
        raise Conflict("Ce client ou ce classeur est déjà utilisé.")
    existing = (await db.execute(select(ClientHistory).where(ClientHistory.client_id == client_id))).scalars().all()
    if export_delta is not None:
        existing = [item for item in existing if item.source == "import_excel"]
        if len(existing) != len(history.rows) or client.opening_credit != history.balance:
            raise Conflict("L’historique importé ne correspond pas au solde d’ouverture.")
    known = check_import_history(history, existing)
    current = await debt(db, client_id)
    if export_delta is not None:
        if current != history.balance + export_delta:
            raise Conflict("Le solde ERP ne correspond pas aux opérations à publier.")
    elif current != history.balance:
        if current or existing or client.opening_credit or await db.scalar(text("""
            SELECT EXISTS (SELECT 1 FROM sales WHERE client_id=:client
                           UNION ALL SELECT 1 FROM raw_sales WHERE client_id=:client
                           UNION ALL SELECT 1 FROM payments WHERE client_id=:client)
        """), {"client": client_id}):
            raise Conflict("Le solde ERP diffère du solde Excel. Rapprochez les soldes avant de continuer.")
        client.opening_credit = history.balance
    for position, (day, label, debit, credit, balance) in enumerate(history.rows, 1):
        signature = (day, normalize(label), money(debit), money(credit), money(balance))
        if known[signature]:
            continue
        if any(item[0] == day and item[2:4] == signature[2:4] for item in known):
            raise Conflict(f"Doublon possible à la position {position} : vérifiez la désignation.")
        db.add(ClientHistory(client_id=client_id, operation_date=date.fromisoformat(day), designation=label,
                             montant_achat=money(debit), montant_verse=money(credit), solde_cumule=money(balance),
                             ordre_import=position, source="import_excel"))
    await db.flush()
    if await debt(db, client_id) != history.balance + (export_delta or 0):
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
            raise Conflict(f"Choisissez le produit du stock pour « {line.label} ».")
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


async def active_events(db, key, *, limit=None, event_id=None):
    return (await db.execute(text("""
        SELECT id, operation, expected_digest,
               id = (SELECT max(id) FROM register_events WHERE book_key=:key) AS is_latest
        FROM register_events AS event
        WHERE book_key=:key AND synced_at IS NOT NULL AND operation->'reference'->>'type' NOT IN ('cancel', 'history')
          AND id=COALESCE(CAST(:event_id AS bigint),id)
          AND NOT EXISTS (
            SELECT 1 FROM register_events AS reversal
            WHERE reversal.book_key=:key AND reversal.operation->'reference'->>'type'='cancel'
              AND reversal.operation->'reference'->>'id'=event.id::text
          )
        ORDER BY id DESC LIMIT :limit
    """), {"key": key, "limit": limit, "event_id": event_id})).mappings().all()


async def last_active(db, key, event_id=None):
    events = await active_events(db, key, limit=1, event_id=event_id)
    return events[0] if events else None


async def _cancel(db, event, event_id, client_id, day):
    if not event or event["id"] != event_id:
        raise Conflict("Cette opération ne peut plus être annulée.")
    operation = event["operation"]
    reference = operation["reference"]
    if any(line[0].startswith("raw:") for line in reference.get("lines", [])):
        raise Conflict("Cette vente contient une matière première. Vérifiez le bon dans Opérations.")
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


def _signature(key, actor, form):
    fields = {name: value for name, value in form.items() if name not in {"csrf_token", "action", "token"}}
    return sha256(json.dumps([key, actor, fields], sort_keys=True).encode()).hexdigest()


async def record(db, key, form, actor, *, external=None, path: Path | None = None, reviewed_event=None,
                 export_delta=Decimal(0)):
    link = await link_for(db, key, lock=True)
    if not link:
        raise Conflict("Vérifiez le compte client.")
    token = str(UUID(form["token"]))
    signature = _signature(key, actor, form)
    existing = await db.scalar(text("SELECT operation FROM register_events WHERE token=:token"), {"token": token})
    if existing is not None:
        if existing["signature"] != signature:
            raise Conflict("Cette validation a déjà servi pour une opération différente. Rechargez la fiche.")
        return
    client_id = link["client_id"]
    await load_for_update(db, Client, client_id)
    queue = await pending(db, key)
    if any("history_edit" in event["operation"] for event in queue):
        raise Conflict("Une correction de l’historique attend encore Excel.")
    if external and (queue or external.rows[:len(link["history"])] != link["history"]):
        raise Conflict("Le registre ne correspond plus à la version examinée.")
    before = money(queue[-1]["operation"]["balance"]) if queue else link["balance"]
    if (export_delta and not external) or await debt(db, client_id) != before + export_delta:
        raise Conflict("Le solde ERP a changé en dehors du registre. Rapprochement nécessaire.")
    event = await last_active(db, key, reviewed_event) if form["kind"] == "cancel" and not queue else None
    operation = await _execute_operation(db, form, client_id, before, event, export_delta=export_delta)
    balance = money(operation["balance"])
    target = None
    if external:
        target = external.digest
        if path:
            await _verify_file(path, target, reading=True)
        added = external.rows[len(link["history"]):]
        rows = operation["rows"]
        if (external.balance != balance or len(added) != len(rows)
                or any(old[0] != new[0] or old[2:] != new[2:] for old, new in zip(added, rows, strict=True))):
            raise Conflict("Les dates, montants ou soldes ne correspondent pas aux ajouts Excel.")
        operation["excel_rows"] = added
        await _update_history(db, key, external)
    elif path is not None:
        target = await asyncio.to_thread(_preflight, path, link, queue, _event_entries(operation), balance)
    operation["signature"] = signature
    await _save_event(db, key, actor, token, operation, target, external is not None)
    if not external or form.get("source") != "excel":
        await reconcile(db, key)


async def _execute_operation(db, form, client_id, before, event, *, export_delta=Decimal(0)):
    day = date.fromisoformat(form["day"])
    kind = form["kind"]
    if kind in {"cash", "credit"}:
        entries, reference = await _sale(db, form, client_id, kind, day)
    elif kind == "cancel":
        entries, reference = await _cancel(db, event, int(form["event"]), client_id, day)
    elif kind in {"versement", "avance"}:
        amount = money(form["amount"])
        if amount <= 0 or (kind == "versement" and amount > before + export_delta):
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
    if await debt(db, client_id) != balance + export_delta:
        raise Conflict("Écart de solde après l’opération.")
    return {"rows": rows, "balance": str(balance), "reference": reference, "journal": journal(rows)}


async def _verify_file(path, target, *, reading=False):
    try:
        current = await asyncio.to_thread(lambda: sha256(snapshot(path)).hexdigest())
    except OSError as exc:
        raise Conflict("Classeur indisponible : relancez le rapprochement.") from exc
    if current != target or (not reading and path.with_name("~$" + path.name).exists()):
        raise Conflict("Le classeur a changé ou a été rouvert depuis le rapprochement.")


async def _update_history(db, key, history):
    await db.execute(text("""
        UPDATE register_links SET digest=:digest, balance=:balance, history=CAST(:history AS jsonb)
        WHERE book_key=:key
    """), {"key": key, "digest": history.digest, "balance": history.balance, "history": json.dumps(history.rows)})


async def _save_event(db, key, actor, token, operation, target, done):
    await db.execute(text("""
        INSERT INTO register_events(token, book_key, actor, operation, synced_at, expected_digest)
        VALUES (:token, :key, :actor, CAST(:operation AS jsonb), CASE WHEN :done THEN now() END, :digest)
    """), {"token": token, "key": key, "actor": actor, "operation": json.dumps(operation),
           "done": done, "digest": target})
    register_post_commit_hook(lambda: invalidate_cache_domains("sales_sellable_items", "sales", "client", "dashboard"))


async def apply_revision(db, key, actor, path, history, plan):
    link = await link_for(db, key, lock=True)
    if not link or link["digest"] != plan.before or await pending(db, key):
        raise Conflict("La version du registre a changé.")
    client_id = link["client_id"]
    await load_for_update(db, Client, client_id)
    balance = await debt(db, client_id)
    if balance != link["balance"]:
        raise Conflict("Le solde ERP a changé. Vérifiez à nouveau les différences.")
    await _verify_file(path, history.digest)
    for step in plan.steps:
        operation = await _execute_operation(db, step.form, client_id, balance, step.event)
        balance = money(operation["balance"])
        if step.event:
            operation["removed_excel_rows"] = step.rows
        else:
            rows = operation["rows"]
            if len(rows) != len(step.rows) or any(
                row[0] != expected[0] or row[2:4] != expected[2:4]
                for row, expected in zip(rows, step.rows, strict=True)
            ):
                raise Conflict("Les montants de la correction ne correspondent pas à Excel.")
            operation["excel_rows"] = step.rows
        operation["signature"] = _signature(key, actor, step.form)
        await _save_event(db, key, actor, str(uuid4()), operation, history.digest, True)
    if balance != history.balance:
        raise Conflict("Le solde après correction ne correspond pas à Excel.")
    await _verify_file(path, history.digest)
    await _update_history(db, key, history)
    await reconcile(db, key)


def _checked_correction(path, link, change):
    result = prepare_correction(path, link["sheet"], link["history"], change, link["digest"])
    expected = corrected_rows(link["history"], change)
    verified = inspect_bytes(result.data, link["sheet"], expected)
    if verified.rows != expected:
        raise Conflict("La vérification de la correction a échoué.")
    return result


async def edit_history(db, key, path, actor, form):
    link = await link_for(db, key, lock=True)
    if not link or form["digest"] != link["digest"] or await pending(db, key):
        raise Conflict("Le registre a changé. Actualisez la fiche.")
    client = await load_for_update(db, Client, link["client_id"])
    report = await reconcile(db, key)
    index = int(form["index"])
    if not 0 <= index < report["protected"]:
        raise Conflict("Cette opération doit être corrigée dans le registre des ventes.")
    day = date.fromisoformat(form["day"])
    label = form["label"].strip()
    if day > date.today() or len(label) > 500 or any(ord(char) < 32 for char in label):
        raise Conflict("Vérifiez la date et la désignation.")
    debit = money(form["debit"].strip() or 0)
    credit = money(form["credit"].strip() or 0)
    if debit < 0 or credit < 0 or (not debit and not credit and not label):
        raise Conflict("Vérifiez les montants de la ligne.")
    original = link["history"][index]
    after = [day.isoformat(), label, str(debit), str(credit)]
    if original[:4] == after:
        return link["digest"]
    change = {"index": index, "number": int(form["number"]), "before": original, "after": after}
    updated = corrected_rows(link["history"], change)
    identities = [(row[0], normalize(row[1]), *row[2:4]) for row in updated]
    if identities.count(identities[index]) > 1:
        raise Conflict("Une ligne identique existe déjà.")
    result = await asyncio.to_thread(_checked_correction, path, link, change)
    delta = result.balance - link["balance"]
    if delta and client.opening_credit != report["opening"]:
        raise Conflict("Écart avec le solde d’ouverture ERP. Vérifiez le compte.")
    records = (await db.execute(select(ClientHistory).where(
        ClientHistory.client_id == client.id, ClientHistory.source == "import_excel",
        ClientHistory.sale_id.is_(None), ClientHistory.raw_sale_id.is_(None), ClientHistory.payment_id.is_(None)
    ).with_for_update())).scalars().all()
    lookup = {}
    for item in records:
        identity = (item.operation_date.isoformat(), normalize(item.designation), money(item.montant_achat),
                    money(item.montant_verse), money(item.solde_cumule))
        lookup[identity] = None if identity in lookup else item
    for position in range(index, report["protected"]):
        if position != index and not delta:
            break
        stamp, name, charge, payment, balance = link["history"][position]
        item = lookup.get((stamp, normalize(name), money(charge), money(payment), money(balance)))
        if item is None:
            raise Conflict("Ligne d’historique ERP absente ou ambiguë.")
        if position == index:
            item.operation_date, item.designation = day, label
            item.montant_achat, item.montant_verse = debit, credit
        item.solde_cumule = money(updated[position][4])
    client.opening_credit += delta
    await db.flush()
    if delta:
        await db.execute(text("SELECT recalc_client_history_balances(CAST(:client AS bigint))"), {"client": client.id})
    operation = {"reference": {"type": "history", "id": index}, "rows": [], "history_edit": change,
                 "balance": str(result.balance), "signature": _signature(key, actor, form)}
    await _save_event(db, key, actor, str(UUID(form["token"])), operation, result.after, False)
    await reconcile(db, key)
    return result.after


async def synchronize(db, key, path, *, stage_only=False):
    link = await link_for(db, key, lock=True)
    queue = await pending(db, key)
    if not queue or not link:
        return False
    await reconcile(db, key)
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
        if "history_edit" in operation:
            result = await asyncio.to_thread(_checked_correction, path, link, operation["history_edit"])
        else:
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
    rows = (corrected_rows(link["history"], operation["history_edit"]) if "history_edit" in operation
            else link["history"] + operation["rows"])
    await db.execute(text("""
        UPDATE register_links SET digest=:target, balance=:balance, history=CAST(:rows AS jsonb)
        WHERE book_key=:key
    """), {"target": target, "balance": money(operation["balance"]), "rows": json.dumps(rows), "key": key})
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
        raise Conflict("Fiche introuvable.")
    if link["history"] != history.rows or link["balance"] != history.balance:
        raise Conflict("Écritures différentes : régularisez les lignes dans Excel ou l’ERP avant la reprise.")
    await db.execute(text("UPDATE register_links SET digest=:digest WHERE book_key=:key"),
                     {"digest": history.digest, "key": key})
    await db.execute(text("UPDATE register_events SET expected_digest=NULL WHERE book_key=:key AND synced_at IS NULL"),
                     {"key": key})
