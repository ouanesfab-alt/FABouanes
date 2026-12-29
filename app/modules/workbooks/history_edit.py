from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from defusedxml.minidom import parseString
from openpyxl import load_workbook
from openpyxl.utils.datetime import to_excel

from app.modules.workbooks.writer import Conflict, Prepared, check_package, ledger_rows, snapshot


def corrected_rows(rows, change):
    index = change["index"]
    if rows[index] != change["before"]:
        raise Conflict("La ligne a changé depuis son ouverture.")
    updated = list(rows)
    running = Decimal(rows[index - 1][4]) if index else Decimal(0)
    for position in range(index, len(rows)):
        values = change["after"] if position == index else rows[position][:4]
        running += Decimal(values[2]) - Decimal(values[3])
        if abs(running) >= 10**13:
            raise Conflict("Solde trop élevé pour Excel.")
        updated[position] = [*values, str(running.quantize(Decimal("0.01")))]
    return updated


def _element(parent, tag):
    return next((child for child in parent.childNodes if child.localName == tag), None)


def _write_cell(document, row, column, value, *, string=False):
    number = row.getAttribute("r")
    ref = column + number
    cells = [child for child in row.childNodes if child.localName == "c"]
    cell = next((child for child in cells if child.getAttribute("r") == ref), None)
    if cell is None:
        cell = document.createElement("c")
        cell.setAttribute("r", ref)
        following = next((child for child in cells if child.getAttribute("r")[0] > column), None)
        row.insertBefore(cell, following)
    formula = _element(cell, "f")
    if formula is not None:
        if column != "E":
            raise Conflict(f"{ref} est une formule. Modifiez-la dans Excel.")
        expression = "".join(child.data for child in formula.childNodes if child.nodeType == child.TEXT_NODE)
        compact = "".join(expression.upper().split()).replace("$", "")
        if not (compact in {f"E{int(number)-1}+C{number}-D{number}", f"C{number}-D{number}"}
                or re.fullmatch(r'(?:\(INDIRECT\("E"&\(ROW\(\)-1\)\)\)\+)?(TABLEAU\d+)\[\[#THISROW\],\[MONTANTAPAYER\]\]-\1\[\[#THISROW\],\[VERSEMENT\]\]', compact)):
            raise Conflict(f"Vérifiez la formule de {ref} dans Excel.")
    for child in list(cell.childNodes):
        if child.localName in {"v", "is"}:
            cell.removeChild(child)
    cell.setAttribute("t", "inlineStr" if string else "n")
    node = document.createElement("is" if string else "v")
    cell.appendChild(node)
    if string:
        node = node.appendChild(document.createElement("t"))
    node.appendChild(document.createTextNode(str(value)))


def prepare_correction(path, sheet, rows, change, digest):
    source = snapshot(path)
    if sha256(source).hexdigest() != digest:
        raise Conflict("Le classeur a changé. Actualisez la fiche.")
    updated = corrected_rows(rows, change)
    index = change["index"]
    output = BytesIO()
    with ZipFile(BytesIO(source)) as archive:
        check_package(archive)
        workbook = load_workbook(BytesIO(source), read_only=True, data_only=True, keep_links=False)
        try:
            worksheet = workbook[sheet]
            filename = worksheet._worksheet_path
            positions = list(ledger_rows(worksheet))
            epoch = workbook.epoch
        finally:
            workbook.close()
        if len(positions) != len(rows) or positions[index][0] != change["number"]:
            raise Conflict("Position de la ligne à vérifier.")
        with parseString(archive.read(filename)) as document:
            if document.getElementsByTagName("sheetProtection") or document.getElementsByTagName("mergeCells"):
                raise Conflict("Feuille protégée ou cellules fusionnées.")
            elements = {int(row.getAttribute("r")): row for row in document.getElementsByTagName("row")}
            target = elements[change["number"]]
            for offset, column in enumerate("ABCD"):
                value = updated[index][offset]
                if value == rows[index][offset]:
                    continue
                as_text = column == "B"
                if column == "A":
                    day = date.fromisoformat(value)
                    as_text = not isinstance(positions[index][1][0], date)
                    value = day.strftime("%d/%m/%Y") if as_text else int(to_excel(day, epoch))
                _write_cell(document, target, column, value, string=as_text)
            for position in range(index, len(updated)):
                if updated[position][4] != rows[position][4]:
                    _write_cell(document, elements[positions[position][0]], "E", updated[position][4])
            xml = document.toxml(encoding="UTF-8")
        with ZipFile(output, "w") as target_zip:
            for info in archive.infolist():
                target_zip.writestr(info, xml if info.filename == filename else archive.read(info))
    return Prepared(digest, output.getvalue(), Decimal(updated[-1][4]))
