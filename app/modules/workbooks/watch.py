from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import date
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from sqlalchemy import bindparam, select, text

from app.core.models import Client, FinishedProduct
from app.core.uow import load_for_update
from app.modules.workbooks.designation import normalize
from app.modules.workbooks.folders import link_key, scoped_books, storage_key
from app.modules.workbooks.outbound import net_amount, queue_exports, unpublished
from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.reader import MissingPage, UnreadableWorkbook, read_page
from app.modules.workbooks.reconciliation import reconcile
from app.modules.workbooks.sync import approve_refresh, inspect_history, link_for, money, pending, record
from app.modules.workbooks.writer import Conflict, check_package, ledger_rows, snapshot


@lru_cache(maxsize=1024)
def _digest(path, version):
    return sha256(snapshot(path)).hexdigest()


@lru_cache(maxsize=512)
def _sheets(path, digest):
    return read_page(path, 0, 1).sheets


@lru_cache(maxsize=512)
def _import_size(path, digest):
    source = BytesIO(snapshot(path))
    with ZipFile(source) as archive:
        check_package(archive)
    try:
        workbook = load_workbook(source, read_only=True, data_only=True, keep_links=False)
        try:
            sheets = [sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"]
            if len(sheets) != 1:
                return 0
            return sum(1 for _ in ledger_rows(sheets[0]))
        finally:
            workbook.close()
    except Exception as exc:
        raise UnreadableWorkbook from exc


def _file_digest(path):
    info = path.stat()
    return _digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def _changes(folder, books, links, imports, outbound):
    changes = []
    states = {}
    for link in links:
        book = books[link["book_key"]]
        path = folder / book.name
        item = {"book": book.key, "name": book.name, "sheet": None}
        states[book.key] = "linked"
        if link["queued"]:
            states[book.key] = "pending"
            if not path.with_name("~$" + book.name).exists():
                changes.append({**item, "retry": True})
            continue
        if path.with_name("~$" + book.name).exists():
            states[book.key] = "locked"
            if link["client_id"] in outbound:
                states[book.key] = "pending"
                continue
        try:
            digest = _file_digest(path)
            if digest == link["digest"] and link["client_id"] not in outbound:
                continue
            item["digest"] = digest
            sheets = _sheets(path, digest)
            if link["sheet"] in sheets:
                item["sheet"] = sheets.index(link["sheet"])
        except (OSError, Conflict, UnreadableWorkbook, MissingPage):
            pass
        states[book.key] = "review"
        changes.append(item)
    if imports:
        names = Counter(normalize(Path(book.name).stem) for book in books.values())
        for book in books.values():
            name = normalize(Path(book.name).stem)
            if book.key in states or names[name] != 1 or name not in imports:
                continue
            path = folder / book.name
            try:
                digest = _file_digest(path)
                count = _import_size(path, digest)
            except (OSError, Conflict, UnreadableWorkbook, BadZipFile):
                continue
            total, has_writes = imports[name]
            if count > total or (count == total and has_writes):
                if has_writes and path.with_name("~$" + book.name).exists():
                    states[book.key] = "pending"
                    continue
                states[book.key] = "review"
                changes.append({"book": book.key, "name": book.name, "sheet": 0, "digest": digest})
    return sorted(changes, key=lambda item: item["name"].casefold()), states


async def changes_in_folder(db, folder, *, recover=False):
    files = await asyncio.to_thread(scoped_books, folder)
    books = {storage_key(folder, book.key.split(".")[-1]): book for book in files}
    if not books:
        return [], {}
    query = text("""
        SELECT link.book_key, link.sheet, link.digest, link.client_id, EXISTS (
            SELECT 1 FROM register_events event
            WHERE event.book_key = link.book_key AND event.synced_at IS NULL
        ) AS queued
        FROM register_links link WHERE link.book_key IN :keys
    """).bindparams(bindparam("keys", expanding=True))
    links = (await db.execute(query, {"keys": list(books)})).mappings().all()
    outbound = await unpublished(db, [link["client_id"] for link in links]) if recover else {}
    imports = {}
    if recover and len(links) < len(books):
        candidates = await db.execute(text("""
            SELECT client.name, count(*) FILTER (WHERE history.source='import_excel') AS total,
                   bool_or(history.source='app') AS has_writes FROM clients client
            JOIN client_history history ON history.client_id=client.id
            WHERE NOT EXISTS (SELECT 1 FROM register_links link WHERE link.client_id=client.id)
            GROUP BY client.id, client.name
            HAVING bool_or(history.source='import_excel')
        """))
        imports = {normalize(row.name): (row.total, row.has_writes) for row in candidates}
    return await asyncio.to_thread(_changes, folder, books, links, imports, outbound)


def row_identity(row):
    return row[0], normalize(row[1]), money(row[2]), money(row[3])


def automatic_form(row, products):
    day, label, debit, credit = row_identity(row)
    if date.fromisoformat(day) > date.today():
        raise Conflict("Date future.")
    form = {"day": day, "token": str(uuid4()), "source": "excel"}
    if debit == 0 and credit > 0 and label in {"versement", "verse"}:
        return {**form, "kind": "versement", "amount": str(credit)}
    if debit <= 0 or credit not in (0, debit):
        raise Conflict("Nature du paiement à vérifier.")
    form.update(kind="credit" if not credit else "cash", line_0_name=row[1],
                line_0_qty="1", line_0_amount=str(debit))
    line = preview_form(form, products).lines[0]
    product = next((item for item in products if item.id == line.stock_id), None)
    if not product or not line.kg or not product.sale_price or line.kg * product.sale_price != debit:
        raise Conflict("Produit, quantité ou tarif à vérifier.")
    form["line_0_stock"] = str(product.id)
    return form


async def import_additions(db, folder, book, digest, actor):
    key = link_key(folder, book)
    files = await asyncio.to_thread(scoped_books, folder)
    selected = next((item for item in files if item.key == book), None)
    link = await link_for(db, key, lock=True)
    if not link or not selected:
        raise Conflict("Fiche à vérifier.")
    await load_for_update(db, Client, link["client_id"])
    exports = (await unpublished(db, [link["client_id"]])).get(link["client_id"], [])
    if link["digest"] == digest and not exports:
        return 0
    path = folder / selected.name
    lock = path.with_name("~$" + path.name)
    if exports and lock.exists():
        raise Conflict("Fermez Excel pour publier les opérations ERP.")
    if await pending(db, key):
        raise Conflict("Synchronisation en attente.")
    history = await asyncio.to_thread(inspect_history, path, link["sheet"], link["history"])
    if history.digest != digest:
        raise Conflict("Le fichier a changé pendant la lecture.")
    if history.rows == link["history"]:
        if history.digest != link["digest"]:
            if lock.exists():
                raise Conflict("Fermez le fichier Excel pour reprendre la synchronisation.")
            await approve_refresh(db, key, history)
        if not exports:
            return 0
    return await record_additions(db, key, path, link["history"], history, actor, exports=exports)


async def record_additions(db, key, path, baseline, history, actor, *, exports=()):
    start = len(baseline)
    added = history.rows[start:]
    if history.rows[:start] != baseline or len(added) > 50 or not (added or exports):
        raise Conflict("Vérifiez les modifications du classeur.")
    previous = {row_identity(row) for row in baseline}
    erp_amounts = {(item.operation_date.isoformat(), money(item.debit), money(item.credit)) for item in exports}
    delta = net_amount(exports)
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price))).all()
    forms = []
    for row in added:
        identity = row_identity(row)
        if identity in previous or (identity[0], identity[2], identity[3]) in erp_amounts:
            raise Conflict("Doublon possible.")
        previous.add(identity)
        forms.append(automatic_form(row, products))
    for index, form in enumerate(forms, start + 1):
        prefix = replace(history, rows=history.rows[:index], balance=money(history.rows[index - 1][4]))
        await record(db, key, form, actor, external=prefix, path=path, export_delta=delta)
    if exports:
        await queue_exports(db, key, path, actor, exports)
    if await asyncio.to_thread(lambda: sha256(snapshot(path)).hexdigest()) != history.digest:
        raise Conflict("Le classeur a changé pendant l’import.")
    await reconcile(db, key)
    return len(forms)
