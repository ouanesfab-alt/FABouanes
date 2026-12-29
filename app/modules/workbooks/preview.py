from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.modules.workbooks.designation import (
    ALIASES, LINE, PRODUCTS, WEIGHTS, Suggestion, interpret, normalize, positive, unit_weights,
)

EXPORTED_LINE = re.compile(
    r"(?P<count>[0-9]+(?:[.,][0-9]+)?) (?P<unit>kg|qt|sac \((?P<bag>25|40|50)kg\)) · (?P<name>.+)"
)
SEPARATOR = re.compile(r"\s*(?:\+|\bet\b|\n)\s*", re.IGNORECASE)
ENTRY = re.compile(
    r"(?P<label>.+?)(?:\s*[:=]\s*|\s+)"
    r"(?P<amount>(?:[0-9]{1,3}(?: [0-9]{3}){1,3}|[0-9]{1,12})(?:[,.][0-9]{1,2})?)\s*(?:DA)?",
    re.IGNORECASE,
)
RATE = re.compile(r"[0-9]{1,9}(?:[.,][0-9]{1,6})?")


@dataclass(frozen=True)
class Preview:
    lines: tuple[Suggestion, ...]

    @property
    def total(self) -> Decimal:
        return sum((line.total for line in self.lines), Decimal(0))

    @property
    def kg(self) -> Decimal | None:
        weight = Decimal(0)
        for line in self.lines:
            if line.kg is None:
                return None
            weight += line.kg
        return weight


def catalog_rates(items: list[dict]) -> dict[str, str]:
    matches = {code: [] for code in PRODUCTS}
    aliases = {normalize(product): code for code, product in PRODUCTS.items()}
    for item in items:
        if not item["key"].startswith("finished:"):
            continue
        code = aliases.get(normalize(item["label"].removesuffix(" - produit final")))
        if code:
            matches[code].append(item["sale_price"])
    return {
        code: format(Decimal(str(values[0])).normalize(), "f")
        for code, values in matches.items()
        if len(values) == 1 and values[0] and values[0] > 0
    }


def preview(text: str, rates: Mapping[str, str]) -> Preview:
    if not text.strip() or len(text) > 4000:
        raise ValueError("Saisissez entre 1 et 4 000 caractères.")
    alias = normalize(rates.get("alias", ""))
    products = dict(PRODUCTS)
    if alias:
        if (alias in PRODUCTS or alias in ALIASES or alias == "et" or not re.fullmatch("[a-z ]{1,40}", alias)
                or alias in {"kg", "qt", "q", "sac", "versement", "avance", "ancien solde"}):
            raise ValueError("Abréviation réservée ou invalide.")
        products["custom"] = alias
    prices = {}
    for code, product in products.items():
        value = rates.get(code, "").strip()
        if value:
            if not RATE.fullmatch(value):
                raise ValueError(f"Tarif invalide pour {product}.")
            prices[product] = positive(value)
    entries = SEPARATOR.split(text.strip())
    if len(entries) > 50:
        raise ValueError("Limite de 50 lignes par aperçu.")
    lines = []
    for position, entry in enumerate(entries, 1):
        match = ENTRY.fullmatch(" ".join(entry.split()))
        if not match or not any(char.isalpha() for char in match["label"]):
            raise ValueError(f"Ligne {position} : indiquez une désignation et son montant total en DA.")
        label = match["label"]
        amount = match["amount"].replace(" ", "")
        result = interpret(label, amount, alias=alias)
        if result.product in prices:
            result = interpret(label, amount, [prices[result.product]], alias=alias)
        lines.append(result)
    return Preview(tuple(lines))


def form_rows(form):
    indices = sorted({int(match[1]) for key in form if (match := re.fullmatch(r"line_([0-9]{1,2})_\w+", key))})
    return [
        {field: form.get(f"line_{index}_{field}", "").strip() for field in ("name", "qty", "unit", "amount", "stock")}
        for index in indices
    ]


def product_aliases(name):
    catalog = {**PRODUCTS, "fin": "Aliment Finition", "dem": "Aliment Démarrage", "ov": "Aliment Ovin"}
    label = normalize(name)
    for code, product in catalog.items():
        full = normalize(product)
        short = full.removeprefix("aliment ")
        if label in {full, short}:
            return sorted({code, short, full} - {label})
    return []


def preview_form(form, products) -> Preview:
    rows = form_rows(form)
    if len(rows) > 50:
        raise ValueError("Limite de 50 lignes par opération.")
    if rows and form.get("entries"):
        raise ValueError("Utilisez un seul mode de saisie par opération.")
    if not rows:
        return preview(form.get("entries", ""), form)
    catalog = {str(item.id): item for item in products}
    aliases = {}
    for item in products:
        for alias in {normalize(item.name), *product_aliases(item.name)}:
            aliases.setdefault(alias, []).append(item)
    lines = []
    for index, row in enumerate(rows, 1):
        label = row["name"]
        amount = "".join(row["amount"].split())
        if not label or len(label) > 150 or not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,2})?", amount):
            raise ValueError(f"Ligne {index} : indiquez la désignation et le montant total en DA.")
        if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,4})?", row["qty"]):
            raise ValueError(f"Ligne {index} : vérifiez la quantité.")
        quantity, total = positive(row["qty"]), positive(amount)
        allowed = WEIGHTS
        parsed = EXPORTED_LINE.fullmatch(normalize(label)) or LINE.fullmatch(normalize(label))
        if parsed and normalize(label) not in aliases:
            count = positive(parsed["count"])
            if count >= 10**9 or count != round(count, 4) or quantity not in (1, count):
                raise ValueError(f"Ligne {index} : vérifiez la quantité dans la désignation.")
            unit = parsed["unit"] or ""
            if parsed["bag"] and not unit.startswith("sac"):
                raise ValueError(f"Ligne {index} : conditionnement incohérent.")
            quantity = count
            allowed = unit_weights(unit, parsed["bag"])
            label = parsed["name"]
        matches = aliases.get(normalize(label), [])
        item = matches[0] if len(matches) == 1 else None
        if row["stock"]:
            chosen = catalog.get(row["stock"])
            if not chosen or (matches and chosen not in matches):
                raise ValueError(f"Ligne {index} : le produit ne correspond pas à la désignation.")
            item = chosen
        reason = None
        if row["unit"]:
            if row["unit"] not in {str(weight) for weight in allowed}:
                raise ValueError(f"Ligne {index} : unité non reconnue.")
            weights = (int(row["unit"]),)
        elif len(allowed) == 1:
            weights = allowed
        elif item and item.sale_price > 0:
            weights = tuple(weight for weight in allowed if quantity * weight * item.sale_price == total)
            if not weights:
                reason = "price_mismatch"
        else:
            weights = ()
            reason = "missing_rate"
        if not item and not weights:
            reason = "unrecognized"
        name = normalize(label)
        product = item.name if item else PRODUCTS.get(ALIASES.get(name, name))
        lines.append(Suggestion(label, total, product, quantity, weights, reason,
                                item.id if item else None))
    return Preview(tuple(lines))
