from __future__ import annotations

import re
from datetime import date, datetime
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring, iterparse
from openpyxl.packaging.relationship import get_dependents, get_rels_path
from openpyxl.utils import range_boundaries


def table_styles(archive: ZipFile, path: str, width: int, start: int, count: int) -> dict[tuple[int, int], str]:
    styles = {}
    relations = get_rels_path(path)
    if relations not in archive.namelist():
        return styles
    for relation in get_dependents(archive, relations):
        if not relation.Type.endswith("/table") or relation.TargetMode == "External":
            continue
        table = fromstring(archive.read(relation.Target))
        style = table.find("{*}tableStyleInfo")
        if style is None or style.get("name") != "TableStyleMedium15":
            continue
        left, top, right, bottom = range_boundaries(table.get("ref"))
        header = int(table.get("headerRowCount", "1"))
        stripes = style.get("showRowStripes") in {"1", "true"}
        for row in range(max(start, top), min(bottom + 1, start + count)):
            if row < top + header:
                rules = "background-color:#303740;color:#fff;font-weight:bold;"
            elif stripes and (row - top - header) % 2 == 0:
                rules = "background-color:#e7ebef;"
            else:
                continue
            for column in range(max(1, left), min(width, right) + 1):
                styles[row - start, column - 1] = rules
    return styles


def dimensions(archive: ZipFile, path: str, width: int, start: int, count: int):
    widths = [14.0] * width
    heights = [15.0] * count
    with archive.open(path) as source:
        for _, element in iterparse(source, events=("start",)):
            tag = element.tag.rsplit("}", 1)[-1]
            if tag == "col" and "width" in element.attrib:
                first = max(1, int(element.get("min")))
                last = min(width, int(element.get("max")))
                for column in range(first, last + 1):
                    widths[column - 1] = min(100, max(2, float(element.get("width"))))
            elif tag == "row":
                offset = int(element.get("r", "0")) - start
                if offset >= count:
                    break
                if offset >= 0 and "ht" in element.attrib:
                    heights[offset] = min(409, max(1, float(element.get("ht"))))
            element.clear()
    return widths, heights


def display(value: object, number_format: str = "") -> str:
    if isinstance(value, datetime) and value.time() != datetime.min.time():
        return value.strftime("%d/%m/%Y %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%d/%m/%y" if number_format.startswith("dd/mm/yy;") else "%d/%m/%Y")
    if isinstance(value, (int, float)) and "[$DZD]" in number_format:
        if not value and '"-"' in number_format:
            return "DZD –"
        precision = 2 if ".00" in number_format.split(";")[0] else 0
        amount = f"{abs(value):,.{precision}f}".replace(",", "\u202f").replace(".", ",")
        return f"DZD ({amount})" if value < 0 else f"DZD {amount}"
    return "" if value is None else str(value)


def rgb(color) -> str | None:
    if color and color.type == "rgb" and re.fullmatch("[0-9a-fA-F]{8}", color.rgb):
        return "#" + color.rgb[-6:]
    return None


def cell_style(cell) -> str:
    rules = []
    font = cell.font
    if font:
        if font.bold:
            rules.append("font-weight:bold")
        if font.italic:
            rules.append("font-style:italic")
        if font.underline:
            rules.append("text-decoration:underline")
        if font.name in {"Calibri", "Arial", "Cambria", "Times New Roman", "Aptos"}:
            rules.append(f"font-family:{font.name},sans-serif")
        if font.sz:
            rules.append(f"font-size:{min(72, max(6, font.sz)):g}pt")
        if color := rgb(font.color):
            rules.append(f"color:{color}")
    if cell.fill and cell.fill.patternType == "solid" and (color := rgb(cell.fill.fgColor)):
        rules.append(f"background-color:{color}")
    alignment = cell.alignment
    if alignment and alignment.horizontal in {"left", "right", "center", "justify"}:
        rules.append(f"text-align:{alignment.horizontal}")
    elif cell.data_type in {"n", "d", "f"}:
        rules.append("text-align:right")
    if alignment and alignment.vertical in {"top", "bottom", "center"}:
        rules.append("vertical-align:middle" if alignment.vertical == "center" else f"vertical-align:{alignment.vertical}")
    if cell.border:
        for edge in ("top", "bottom", "left", "right"):
            side = getattr(cell.border, edge)
            if side and side.style:
                size = {"medium": 2, "thick": 3}.get(side.style, 1)
                rules.append(f"border-{edge}:{size}px solid {rgb(side.color) or '#444'}")
    return ";".join(rules)
