from __future__ import annotations

import asyncio
from dataclasses import replace
from hashlib import sha256

from sqlalchemy import select, text

from app.core.events import emit
from app.core.models import Client, ClientHistory
from app.core.uow import load_for_update, register_post_commit_hook
from app.modules.clients.schemas import ClientCreateSchema
from app.modules.clients.service import ClientService
from app.modules.workbooks.designation import normalize
from app.modules.workbooks.folders import link_key
from app.modules.workbooks.outbound import net_amount, unpublished
from app.modules.workbooks.reader import read_page
from app.modules.workbooks.sync import attach, check_import_history, inspect_history, link_for, money
from app.modules.workbooks.watch import record_additions
from app.modules.workbooks.writer import Conflict, snapshot


def _imported_rows(existing):
    if not existing or existing[0].ordre_import not in (0, 1):
        return []
    rows = []
    for position, item in enumerate(existing, existing[0].ordre_import):
        if (item.ordre_import != position or item.source != "import_excel"
                or item.payment_id or item.sale_id or item.raw_sale_id):
            return []
        rows.append([item.operation_date.isoformat(), item.designation or "", str(money(item.montant_achat)),
                     str(money(item.montant_verse)), str(money(item.solde_cumule))])
    return rows


def _matches_prefix(previous, rows):
    return bool(previous) and len(rows) >= len(previous) and all(
        old[0] == new[0] and normalize(old[1]) == normalize(new[1]) and old[2:] == new[2:]
        for old, new in zip(previous, rows[:len(previous)], strict=True)
    )


async def open_client(db, folder, books, book, actor, confirmation="", *, automatic=False, sheet="", recovery_digest=None):
    key = link_key(folder, book)
    selected = next((item for item in books if item.key == book), None)
    if not selected:
        raise Conflict("Classeur introuvable.")
    path = folder / selected.name
    link = await link_for(db, key)
    if link:
        if confirmation:
            raise Conflict("Cette fiche a déjà été ouverte. Rouvrez-la.")
        sheets = (await asyncio.to_thread(read_page, path, 0, 1)).sheets
        if link["sheet"] not in sheets:
            raise Conflict("Feuille du client introuvable.")
        return {"linked": True, "sheet": sheets.index(link["sheet"])}

    name = path.stem.strip()
    if not name or sum(normalize(item.name[:-5]) == normalize(name) for item in books) != 1:
        raise Conflict("Plusieurs classeurs possibles. Vérifiez le client.")
    lock = path.with_name("~$" + path.name)
    if lock.exists() and recovery_digest is None:
        raise Conflict("Fermez Excel avant la première synchronisation.")
    sheets = (await asyncio.to_thread(read_page, path, 0, 1)).sheets
    if not sheet and len(sheets) != 1:
        if automatic:
            return {"linked": False, "sheets": sheets}
        raise Conflict("Choisissez la feuille du registre.")
    sheet = sheet or sheets[0]
    if sheet not in sheets:
        raise Conflict("Feuille indisponible.")
    clients = (await db.execute(text("""
        SELECT id, name, current_debt, opening_credit, total_sales, total_versements, total_avances
        FROM clients_with_stats
    """))).all()
    candidates = [client for client in clients if normalize(client.name) == normalize(name)]
    if len(candidates) > 1:
        raise Conflict("Plusieurs clients portent ce nom.")
    client = candidates[0] if candidates else None
    existing = []
    if client:
        await load_for_update(db, Client, client.id)
        link = await link_for(db, key)
        if link and link["client_id"] == client.id and link["sheet"] in sheets:
            return {"linked": True, "sheet": sheets.index(link["sheet"])}
        if await db.scalar(text("SELECT 1 FROM register_links WHERE client_id=:client"), {"client": client.id}):
            raise Conflict("Ce client possède déjà un autre classeur.")
        existing = (await db.execute(select(ClientHistory).where(ClientHistory.client_id == client.id)
                                     .order_by(ClientHistory.ordre_import, ClientHistory.id))).scalars().all()
    exports = []
    if automatic and client and any(item.source == "app" for item in existing):
        if lock.exists():
            raise Conflict("Fermez Excel pour publier les opérations ERP.")
        exports = (await unpublished(db, [client.id])).get(client.id, [])
        if not exports or len(exports) != sum(item.source == "app" for item in existing):
            raise Conflict("Des opérations ERP ne peuvent pas être identifiées.")
        existing = [item for item in existing if item.source != "app"]
    previous = _imported_rows(existing)
    history = await asyncio.to_thread(inspect_history, path, sheet, previous)
    matched = _matches_prefix(previous, history.rows)
    if history.retained_dates and not matched:
        raise Conflict("Dates historiques à vérifier : les lignes du classeur ne correspondent pas au compte.")
    if recovery_digest is not None and (not matched or recovery_digest != history.digest
                                        or (len(history.rows) <= len(previous) and not exports)):
        raise Conflict("Reprise impossible : vérifiez la version et l’historique du classeur.")
    baseline = history
    delta = net_amount(exports)
    if exports or (existing and len(existing) < len(history.rows)):
        if (not automatic or not matched or client.current_debt != client.opening_credit + delta
                or client.opening_credit != money(previous[-1][4])):
            raise Conflict("Les opérations précédentes ne correspondent pas à l’historique ERP.")
        count = len(previous)
        baseline = replace(history, rows=history.rows[:count], positions=history.positions[:count],
                           last_row=history.positions[count - 1], balance=money(previous[-1][4]))
    if client and client.current_debt != baseline.balance + delta and (
        existing or client.opening_credit or client.total_sales or client.total_versements or client.total_avances
    ):
        raise Conflict(f"Soldes différents : Excel {baseline.balance} DA · ERP {client.current_debt} DA.")
    check_import_history(baseline, existing)
    identity = client.id if client else "new"
    stamp = sha256(f"{key}:{actor}:{identity}:{sheet}:{history.digest}".encode()).hexdigest()
    if not confirmation and not automatic:
        return {"linked": False, "name": client.name if client else name, "create": not client,
                "balance": str(history.balance), "confirmation": stamp}
    if not automatic and confirmation != stamp:
        raise Conflict("Le client ou le fichier a changé. Rouvrez la fiche.")
    events = []
    if not client:
        client = await ClientService(db).create_client(ClientCreateSchema(name=name), _pending_events=events)
    await attach(db, key, sheet, client.id, baseline, actor, export_delta=delta if exports else None)
    if baseline is not history:
        await record_additions(db, key, path, baseline.rows, history, actor, exports=exports)
    if ((lock.exists() and (recovery_digest is None or exports))
            or await asyncio.to_thread(lambda: sha256(snapshot(path)).hexdigest()) != history.digest):
        raise Conflict("Le fichier a changé pendant la synchronisation.")
    for event in events:
        register_post_commit_hook(lambda event=event: emit(event))
    result = {"linked": True, "sheet": sheets.index(sheet)}
    if baseline is not history:
        result["imported"] = len(history.rows) - len(baseline.rows)
    return result
