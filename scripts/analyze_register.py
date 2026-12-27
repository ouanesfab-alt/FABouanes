"""Lecture seule : python -m scripts.analyze_register "chemin du registre"."""

import argparse
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from app.modules.workbooks.designation import PRODUCTS, interpret, normalize


def day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for pattern in ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(value).strip(), pattern).date()
        except ValueError:
            continue
    return None


def analyze(folder: Path):
    counts = Counter()
    headers = Counter()
    rates = defaultdict(lambda: defaultdict(list))
    units = Counter()
    for path in sorted(folder.glob("*.xlsx")):
        if path.name.startswith("~$"):
            continue
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            counts["files"] += 1
            if len(workbook.worksheets) != 1:
                counts["unexpected_layout"] += 1
                continue
            sheet = workbook.worksheets[0]
            sheet.reset_dimensions()
            found = False
            for index, row in enumerate(sheet.iter_rows(max_col=5, values_only=True), 1):
                when, label, amount, payment, _ = row
                if not found:
                    if "designation" in normalize(str(label)):
                        found = True
                        headers[index] += 1
                    continue
                if not label or not isinstance(amount, (int, float)) or amount <= 0:
                    continue
                counts["positive_with_label"] += 1
                if payment:
                    counts["also_payment"] += 1
                    continue
                if re.search(r"\+|\bet\b", str(label), re.I):
                    counts["compound_marker"] += 1
                    continue
                try:
                    result = interpret(str(label), amount)
                except ValueError:
                    counts["invalid"] += 1
                    continue
                counts[result.reason or "explicit"] += 1
                if result.kg is None:
                    continue
                units[result.unit] += 1
                stamp = day(when)
                if stamp is None:
                    counts["undated_explicit"] += 1
                    continue
                rates[result.product][stamp].append(result)
            if not found:
                counts["missing_header"] += 1
        finally:
            workbook.close()
    return counts, headers, units, rates


def evaluate(rates):
    outcomes = Counter()
    for code, product in PRODUCTS.items():
        previous = set()
        for stamp, rows in sorted(rates.get(product, {}).items()):
            for row in rows:
                masked = interpret(f"{row.quantity:f} {code}", row.total, previous)
                if not previous:
                    outcomes["no_history"] += 1
                elif masked.reason:
                    outcomes[masked.reason] += 1
                elif masked.kg == row.kg:
                    outcomes["correct"] += 1
                else:
                    outcomes["wrong"] += 1
            previous = {row.total / row.kg for row in rows}
    return outcomes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    counts, headers, units, rates = analyze(parser.parse_args().folder)
    if not counts["files"]:
        parser.error("Aucun classeur trouvé")
    print(counts, headers, units)
    for product, days in rates.items():
        prices = Counter(
            (row.total / row.kg).quantize(Decimal("0.01")) for rows in days.values() for row in rows
        )
        print(product, len(days), "jours", [(str(price), count) for price, count in prices.most_common(5) if count >= 5])
    print("Tarifs du dernier jour disponible par produit, unité masquée :", evaluate(rates))
