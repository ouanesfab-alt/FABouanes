from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from itertools import zip_longest
from typing import Mapping

from sqlalchemy import text

from app.modules.catalog.stock_service import qty_to_kg
from app.modules.workbooks.preview import preview_form
from app.modules.workbooks.sync import active_events
from app.modules.workbooks.watch import automatic_form, row_identity
from app.modules.workbooks.writer import Conflict


@dataclass(frozen=True)
class RevisionStep:
    form: dict
    rows: list[list[str]]
    event: Mapping | None = None

    def confirmation(self):
        return {key: value for key, value in self.form.items() if key != "token"}


@dataclass(frozen=True)
class RevisionPlan:
    before: str
    steps: list[RevisionStep]
    stocks: list[tuple[str, str, str]]

    @property
    def has_additions(self):
        return any(not step.event for step in self.steps)


def compare_rows(previous, current):
    old_keys = [tuple(row[:4]) for row in previous]
    new_keys = [tuple(row[:4]) for row in current]
    common = set(old_keys) & set(new_keys)
    old_anchors = [index for index, key in enumerate(old_keys) if key in common]
    new_anchors = [index for index, key in enumerate(new_keys) if key in common]
    if [old_keys[index] for index in old_anchors] != [new_keys[index] for index in new_anchors]:
        return [(index, old, new) for index, (old, new) in
                enumerate(zip_longest(previous, current), 1) if old != new], False
    changes = []
    old_start = new_start = 0
    for old_end, new_end in zip(old_anchors + [len(previous)], new_anchors + [len(current)], strict=True):
        if old_end != old_start or new_end != new_start:
            pairs = zip_longest(previous[old_start:old_end], current[new_start:new_end])
            for offset, (old, new) in enumerate(pairs):
                position = old_start if old else new_start
                changes.append((position + offset + 1, old, new))
        old_start, new_start = old_end + 1, new_end + 1
    return changes, True


def _match_events(events, link, changes):
    candidates = defaultdict(list)
    for event in events:
        operation = event["operation"]
        rows = operation["rows"]
        if len(rows) != 1:
            continue
        original = operation.get("excel_rows", rows)[0]
        if event["is_latest"] and event["expected_digest"] == link["digest"] and "excel_rows" not in operation:
            last = link["history"][-1]
            if last[0] == original[0] and last[2:] == original[2:]:
                original = last
        candidates[tuple(original[:4])].append(event)

    removals = []
    for position, old, _ in reversed(changes):
        if not old:
            continue
        matches = candidates[tuple(old[:4])]
        if len(matches) != 1:
            raise Conflict(f"Position {position} : aucune opération simple identifiée avec certitude.")
        event = matches[0]
        form = {"kind": "cancel", "day": date.today().isoformat(), "event": str(event["id"])}
        removals.append(RevisionStep(form, [old], event))
    return removals


def _group_revision(events, previous, current, protected, products, changes):
    touched = {tuple(old[:4]) for _, old, _ in changes if old}
    for event in events:
        operation = event["operation"]
        rows = operation.get("excel_rows", operation["rows"])
        if len(rows) < 2 or not any(tuple(row[:4]) in touched for row in rows):
            continue
        indices = [index for index in range(protected, len(previous)) if previous[index][:4] == rows[0][:4]]
        if len(indices) != 1:
            raise Conflict("Bon ambigu : vérifiez les lignes identiques.")
        start = indices[0]
        end = start + len(rows)
        stop = end + len(current) - len(previous)
        if (stop < start or previous[:start] != current[:start]
                or [row[:4] for row in previous[start:end]] != [row[:4] for row in rows]
                or [row[:4] for row in previous[end:]] != [row[:4] for row in current[stop:]]):
            raise Conflict("Corrigez un seul bon groupé à la fois.")
        cancel = {"kind": "cancel", "day": date.today().isoformat(), "event": str(event["id"])}
        steps = [RevisionStep(cancel, previous[start:end], event)]
        updated = current[start:stop]
        if not updated:
            return steps
        if len(updated) > 50:
            raise Conflict("Un bon accepte 50 articles maximum.")
        sale = {"source": "excel"}
        for index, row in enumerate(updated):
            line = automatic_form(row, products)
            if (line["kind"] not in {"cash", "credit"} or line["kind"] != sale.setdefault("kind", line["kind"])
                    or line["day"] != sale.setdefault("day", line["day"])):
                raise Conflict("Un bon groupé exige une seule date et un seul mode de vente.")
            for name, value in line.items():
                if name.startswith("line_0_"):
                    sale[f"line_{index}_{name[7:]}"] = value
        steps.append(RevisionStep(sale, updated))
        return steps
    return None


def _stock_impact(steps, products):
    catalog = {item.id: item for item in products}
    remaining = {}
    for step in steps:
        if step.event:
            lines = step.event["operation"]["reference"].get("lines")
            if not lines:
                continue
            if any(key.startswith("raw:") for key, *_ in lines):
                raise Conflict("Ce bon contient une matière première. Vérifiez-le dans Opérations.")
            movements = [(int(key.split(":")[1]), qty_to_kg(quantity, unit)) for key, quantity, unit, _ in lines]
        elif step.form["kind"] in {"cash", "credit"}:
            movements = [(line.stock_id, -line.kg) for line in preview_form(step.form, products).lines]
        else:
            continue
        for product_id, delta in movements:
            product = catalog[product_id]
            remaining[product_id] = remaining.get(product_id, product.stock_qty) + delta
            if remaining[product_id] < 0:
                raise Conflict(f"Stock insuffisant : {product.name}.")
    return [(catalog[identifier].name, format(catalog[identifier].stock_qty.normalize(), "f"),
             format(stock.normalize(), "f")) for identifier, stock in remaining.items()]


async def plan_revision(db, key, link, history, products, changes):
    if not 1 <= len(changes) <= 50 or not any(old for _, old, _ in changes):
        raise Conflict("Rapprochement manuel nécessaire.")
    net_rows = await db.scalar(text("""
        SELECT COALESCE(SUM(CASE WHEN operation ? 'removed_excel_rows' THEN -jsonb_array_length(operation->'removed_excel_rows')
                                 WHEN operation ? 'removed_excel_row' THEN -1
                                 ELSE jsonb_array_length(operation->'rows') END), 0)
        FROM register_events WHERE book_key=:key AND synced_at IS NOT NULL
    """), {"key": key})
    protected = len(link["history"]) - net_rows
    if not 1 <= protected <= len(link["history"]) or link["history"][:protected] != history.rows[:protected]:
        raise Conflict("L’historique initial du client a changé. Rapprochement manuel nécessaire.")
    previous = Counter(row_identity(row) for row in link["history"])
    current = Counter(row_identity(row) for row in history.rows)
    for _, old, new in changes:
        if (old and previous[row_identity(old)] != 1) or (new and current[row_identity(new)] != 1):
            raise Conflict("Doublon possible. Vérifiez les lignes dans Excel.")
    events = await active_events(db, key)
    steps = _group_revision(events, link["history"], history.rows, protected, products, changes)
    if not steps:
        steps = _match_events(events, link, changes)
        steps.extend(RevisionStep(automatic_form(new, products), [new]) for _, _, new in changes if new)
    return RevisionPlan(link["digest"], steps, _stock_impact(steps, products))
