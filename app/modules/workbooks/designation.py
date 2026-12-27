from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

PRODUCTS = {
    "bv": "Aliment Bovin",
    "vl": "Aliment Vache Laitière",
    "cr": "Aliment Croissance",
    "sp": "Aliment Sans Produit",
}
BAGS = (25, 40, 50)
WEIGHTS = (1, *BAGS, 100)
LINE = re.compile(
    r"(?P<count>[0-9]+(?:[.,][0-9]+)?)\s*"
    r"(?:(?P<unit>quintaux|quintal|qts?|qx?|kgs?|sacs?)\s*"
    r"(?:(?:de\s+)?(?P<bag>25|40|50)\s*kg\s*)?)?"
    r"(?P<name>[a-z ]+)"
)


def normalize(value: str) -> str:
    letters = unicodedata.normalize("NFD", value.casefold())
    return " ".join("".join(char for char in letters if not unicodedata.combining(char)).split())


ALIASES = {"croissance": "cr", **{normalize(name): code for code, name in PRODUCTS.items()}}


@dataclass(frozen=True)
class Suggestion:
    label: str
    total: Decimal
    product: str | None
    quantity: Decimal | None
    candidates: tuple[int, ...]
    reason: str | None
    stock_id: int | None = None

    @property
    def kg(self) -> Decimal | None:
        if self.reason or self.quantity is None:
            return None
        return self.quantity * self.candidates[0]

    @property
    def unit_price(self) -> Decimal | None:
        return self.total / self.quantity if self.kg is not None else None

    @property
    def unit(self) -> str | None:
        if self.reason:
            return None
        weight = self.candidates[0]
        return {1: "kg", 100: "qt"}.get(weight, f"sac ({weight}kg)")


def positive(value: object) -> Decimal:
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation as error:
        raise ValueError("Nombre invalide") from error
    if not number.is_finite() or number <= 0:
        raise ValueError("Nombre positif requis")
    return number


def unit_weights(unit: str, bag: str | None) -> tuple[int, ...]:
    if unit.startswith("q"):
        return (100,)
    if unit.startswith("kg"):
        return (1,)
    if unit.startswith("sac"):
        return (int(bag),) if bag else BAGS
    return WEIGHTS


def interpret(
    label: str, amount: object, rates_per_kg: Iterable[object] = (), *, historical: bool = False, alias: str = ""
) -> Suggestion:
    """Compare le total aux tarifs applicables à la date et aux conditions de la vente."""
    total = positive(amount)
    match = LINE.fullmatch(normalize(label))
    if not match:
        return Suggestion(label, total, None, None, (), "unrecognized")
    name = match["name"]
    product = PRODUCTS.get(ALIASES.get(name, name))
    if not product and alias and name == alias:
        product = alias
    quantity = positive(match["count"])
    unit = match["unit"] or ""
    if not product or (match["bag"] and not unit.startswith("sac")):
        return Suggestion(label, total, None, quantity, (), "unrecognized")

    weights = unit_weights(unit, match["bag"])

    rates = {positive(rate) for rate in rates_per_kg}
    candidates = tuple(
        weight for weight in weights if any(quantity * weight * rate == total for rate in rates)
    )
    reason = None
    if not rates:
        candidates = weights
        if len(weights) > 1:
            reason = "missing_rate"
    elif not candidates:
        candidates = weights
        reason = "price_mismatch"
    elif len(candidates) > 1:
        reason = "ambiguous"
    elif historical and len(weights) > 1:
        reason = "confirm_history"
    return Suggestion(label, total, product, quantity, candidates, reason)
