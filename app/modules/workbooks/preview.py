from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.modules.workbooks.designation import ALIASES, PRODUCTS, Suggestion, interpret, normalize, positive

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
