from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date
from functools import lru_cache
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import bindparam, select, text

from app.core.models import FinishedProduct
from app.modules.workbooks.designation import normalize
from app.modules.workbooks.folders import link_key, scoped_books, storage_key
from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.reader import MissingPage, UnreadableWorkbook, read_page
from app.modules.workbooks.sync import inspect_history, link_for, money, pending, record
from app.modules.workbooks.writer import Conflict, snapshot


@lru_cache(maxsize=1024)
def _digest(path, version):
    return sha256(snapshot(path)).hexdigest()


@lru_cache(maxsize=512)
def _sheets(path, digest):
    return read_page(path, 0, 1).sheets


def _changes(folder, books, links):
    changes = []
    states = {}
    for link in links:
        book = books[link["book_key"]]
        path = folder / book.name
        item = {"book": book.key, "name": book.name, "sheet": None}
        states[book.key] = "linked"
        if link["queued"]:
            states[book.key] = "pending"
            continue
        if path.with_name("~$" + book.name).exists():
            states[book.key] = "locked"
            continue
        try:
            info = path.stat()
            version = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            digest = _digest(path, version)
            if digest == link["digest"]:
                continue
            item["digest"] = digest
            sheets = _sheets(path, digest)
            if link["sheet"] in sheets:
                item["sheet"] = sheets.index(link["sheet"])
        except (OSError, Conflict, UnreadableWorkbook, MissingPage):
            pass
        states[book.key] = "review"
        changes.append(item)
    return sorted(changes, key=lambda item: item["name"].casefold()), states


async def changes_in_folder(db, folder):
    files = await asyncio.to_thread(scoped_books, folder)
    books = {storage_key(folder, book.key.split(".")[-1]): book for book in files}
    if not books:
        return [], {}
    query = text("""
        SELECT link.book_key, link.sheet, link.digest, EXISTS (
            SELECT 1 FROM register_events event
            WHERE event.book_key = link.book_key AND event.synced_at IS NULL
        ) AS queued
        FROM register_links link WHERE link.book_key IN :keys
    """).bindparams(bindparam("keys", expanding=True))
    links = (await db.execute(query, {"keys": list(books)})).mappings().all()
    return await asyncio.to_thread(_changes, folder, books, links)


def _identity(row):
    return row[0], normalize(row[1]), money(row[2]), money(row[3])


def automatic_form(row, products):
    day, label, debit, credit = _identity(row)
    if date.fromisoformat(day) > date.today():
        raise Conflict("Date future.")
    form = {"day": day, "token": str(uuid4()), "source": "excel"}
    if debit == 0 and credit > 0 and label == "versement":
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
        raise Conflict("Classeur non associé.")
    if link["digest"] == digest:
        return 0
    path = folder / selected.name
    lock = path.with_name("~$" + path.name)
    if lock.exists() or await pending(db, key):
        raise Conflict("Classeur ouvert ou synchronisation en attente.")
    history = await asyncio.to_thread(inspect_history, path, link["sheet"])
    start = len(link["history"])
    added = history.rows[start:]
    if history.digest != digest or history.rows[:start] != link["history"] or not 1 <= len(added) <= 50:
        raise Conflict("Vérifiez les modifications du classeur.")
    previous = {_identity(row) for row in link["history"]}
    products = (await db.execute(select(FinishedProduct.id, FinishedProduct.name, FinishedProduct.sale_price))).all()
    forms = []
    for row in added:
        identity = _identity(row)
        if identity in previous:
            raise Conflict("Doublon possible.")
        previous.add(identity)
        forms.append(automatic_form(row, products))
    for index, form in enumerate(forms, start + 1):
        prefix = replace(history, rows=history.rows[:index], balance=money(history.rows[index - 1][4]))
        await record(db, key, form, actor, external=prefix, path=path)
    if lock.exists():
        raise Conflict("Le classeur a été rouvert.")
    return len(forms)
