from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook
from openpyxl.utils.datetime import to_excel

from app.modules.workbooks.designation import normalize


class Conflict(ValueError):
    pass


@dataclass(frozen=True)
class Entry:
    day: date
    label: str
    debit: Decimal
    credit: Decimal


@dataclass(frozen=True)
class Prepared:
    before: str
    data: bytes
    balance: Decimal

    @property
    def after(self) -> str:
        return sha256(self.data).hexdigest()


def snapshot(path: Path) -> bytes:
    info = path.lstat()
    if not S_ISREG(info.st_mode) or info.st_size > 32 * 1024 * 1024:
        raise Conflict("Classeur indisponible ou trop volumineux.")
    return path.read_bytes()


def check_package(archive: ZipFile) -> None:
    names = archive.namelist()
    if len(set(names)) != len(names) or any(name.startswith("_xmlsignatures/") for name in names):
        raise Conflict("Classeur signé ou structure non prise en charge.")
    if sum(member.file_size for member in archive.infolist()) > 64 * 1024 * 1024:
        raise Conflict("Classeur trop volumineux.")


def find_header(row) -> bool:
    labels = [normalize(str(value)) for value in row[:5]]
    return labels[:2] == ["date", "designation"] and labels[2] in {
        "montant a payer", "montant achat", "achat"
    } and labels[3] == "versement" and labels[4] in {"reste a payer", "solde"}


def ledger_rows(sheet):
    header = None
    for number, row in enumerate(sheet.iter_rows(max_col=5, values_only=True), 1):
        if number > 100000:
            raise Conflict("Feuille trop longue.")
        if header is None:
            if find_header(row):
                header = number
            elif number >= 20:
                break
        elif any(value not in (None, "") for value in row[:4]):
            yield number, row
    if header is None:
        raise Conflict("Colonnes Date, Désignation, Achat, Versement et Solde requises.")


def _styles(xml: bytes) -> tuple[bytes, int]:
    match = re.search(rb'<cellXfs count="(\d+)">', xml)
    if not match or b"</cellXfs>" not in xml:
        raise Conflict("Styles du classeur non pris en charge.")
    count = int(match[1])
    formats = b"".join(
        (f'<xf numFmtId="{number}" fontId="0" fillId="0" borderId="0" xfId="0" '
         f'applyAlignment="1" applyNumberFormat="1"><alignment horizontal="{align}" vertical="center"/></xf>').encode()
        for number, align in [(14, "center"), (0, "left"), (4, "right")]
    )
    if formats + b"</cellXfs>" in xml:
        return xml, count - 3
    xml = xml[:match.start(1)] + str(count + 3).encode() + xml[match.end(1):]
    return xml.replace(b"</cellXfs>", formats + b"</cellXfs>", 1), count


def _styled_row(original: bytes, index: int, entry: Entry, balance: Decimal, epoch, base: int) -> bytes:
    row = fromstring(b'<root xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac">'
                     + original + b'</root>')[0]
    cells = {cell.get("r"): cell for cell in row}
    if len(row) != len(cells) or any(ref not in {f"{col}{index}" for col in "ABCDE"} for ref in cells):
        raise Conflict("Ligne cible non standard.")
    if any(len(cell) and not (ref == f"E{index}" and cell.find("f") is not None) for ref, cell in cells.items()):
        raise Conflict("La ligne cible contient déjà des données.")
    if f"E{index}" in cells:
        formula = cells[f"E{index}"].findtext("f")
        if formula is not None:
            compact = "".join(formula.split()).upper()
            structured = re.fullmatch(
                r'\(INDIRECT\("E"&\(ROW\(\)-1\)\)\)\+(TABLEAU\d+)\[\[#THISROW\],\[MONTANTAPAYER\]\]'
                r'-\1\[\[#THISROW\],\[VERSEMENT\]\]', compact
            )
            if compact != f"E{index-1}+C{index}-D{index}" and not structured:
                raise Conflict("Formule non reconnue dans la ligne cible.")
    if not entry.label.strip() or len(entry.label) > 500 or re.search(r"[\x00-\x1f]", entry.label):
        raise Conflict("Désignation invalide.")
    for amount in (entry.debit, entry.credit, balance):
        if not amount.is_finite() or amount != amount.quantize(Decimal(".01")) or abs(amount) >= 10**13:
            raise Conflict("Montant non représentable dans Excel.")
    values = [
        f"<v>{int(to_excel(entry.day, epoch))}</v>",
        f"<is><t>{escape(entry.label)}</t></is>",
        f"<v>{entry.debit:f}</v>",
        f"<v>{entry.credit:f}</v>",
        f"<f>E{index-1}+C{index}-D{index}</f><v>{balance:f}</v>",
    ]
    parts = [f'<row r="{index}" ht="23" customHeight="1">']
    for column, value in zip("ABCDE", values, strict=True):
        ref = f"{column}{index}"
        style = base + {"A": 0, "B": 1}.get(column, 2)
        kind = ' t="inlineStr"' if column == "B" else ""
        parts.append(f'<c r="{ref}" s="{style}"{kind}>{value}</c>')
    return ("".join(parts) + "</row>").encode()


def prepare(path: Path, sheet: str, entries: list[Entry], opening: Decimal, before: str) -> Prepared:
    source = snapshot(path)
    if sha256(source).hexdigest() != before or not entries:
        raise Conflict("Le classeur a changé ou l’opération est vide.")
    output = BytesIO()
    with ZipFile(BytesIO(source)) as archive:
        check_package(archive)
        workbook = load_workbook(BytesIO(source), read_only=True, data_only=True, keep_links=False)
        try:
            if sheet not in workbook.sheetnames or workbook[sheet].sheet_state != "visible":
                raise Conflict("Feuille indisponible.")
            worksheet = workbook[sheet]
            name = worksheet._worksheet_path
            epoch = workbook.epoch
            last = None
            for last in ledger_rows(worksheet):
                pass
            if last is None or not isinstance(last[1][4], (int, float)) or Decimal(str(last[1][4])) != opening:
                raise Conflict("Solde Excel différent du solde attendu ou non calculé.")
            index = last[0]
        finally:
            workbook.close()
        xml = archive.read(name)
        styles, base = _styles(archive.read("xl/styles.xml"))
        if b"<sheetProtection" in xml or b"<mergeCells" in xml:
            raise Conflict("Feuille protégée ou cellules fusionnées.")
        balance = opening
        for entry in entries:
            index += 1
            balance += entry.debit - entry.credit
            pattern = rb'<row r="' + str(index).encode() + rb'"(?: [^>]*)?(?<!/)>(?:(?!<row ).)*?</row>'
            match = re.search(pattern, xml, re.DOTALL)
            if match:
                replacement = _styled_row(match.group(), index, entry, balance, epoch, base)
                xml = xml[:match.start()] + replacement + xml[match.end():]
            else:
                following = next((row for row in re.finditer(rb'<row r="(\d+)"', xml) if int(row[1]) >= index), None)
                if b"<tableParts" in xml or (following and int(following[1]) == index):
                    raise Conflict("Aucune ligne préformatée disponible à la suite de l’historique.")
                replacement = _styled_row(b"<row/>", index, entry, balance, epoch, base)
                if following:
                    xml = xml[:following.start()] + replacement + xml[following.start():]
                else:
                    dimension = re.search(rb'<dimension ref="[A-Z]+\d+:[A-Z]+(\d+)"', xml)
                    if not dimension or int(dimension[1]) != index - 1 or xml.count(b"</sheetData>") != 1:
                        raise Conflict("Impossible d’étendre la feuille sans toucher à l’historique.")
                    xml = xml[:dimension.start(1)] + str(index).encode() + xml[dimension.end(1):]
                    xml = xml.replace(b"</sheetData>", replacement + b"</sheetData>", 1)
        with ZipFile(output, "w") as target:
            changes = {name: xml, "xl/styles.xml": styles}
            for info in archive.infolist():
                target.writestr(info, changes[info.filename] if info.filename in changes else archive.read(info))
    data = output.getvalue()
    verified = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        if Decimal(str(verified[sheet].cell(index, 5).value)) != balance:
            raise Conflict("Échec du contrôle du solde après écriture.")
    finally:
        verified.close()
    return Prepared(before, data, balance)


def _backup(path: Path, source: bytes, digest: str) -> None:
    root = Path(os.getenv("FAB_DATA_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "FABOuanes")
    directory = root / "register-backups"
    directory.mkdir(parents=True, exist_ok=True)
    key = sha256(os.path.normcase(str(path.resolve())).encode()).hexdigest()
    destination = directory / (key + ".bak")
    with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with temporary.open("wb") as stream:
            stream.write(source)
            stream.flush()
            os.fsync(stream.fileno())
        if sha256(snapshot(temporary)).hexdigest() != digest:
            raise Conflict("Échec du contrôle de la sauvegarde Excel.")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def publish(path: Path, result: Prepared) -> None:
    source = snapshot(path)
    current = sha256(source).hexdigest()
    if current == result.after:
        return
    if current != result.before:
        raise Conflict("Modification externe : rapprochement nécessaire.")
    if path.with_name("~$" + path.name).exists():
        raise Conflict("Classeur ouvert ou modifié.")
    _backup(path, source, current)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(result.data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(4):
            if attempt:
                time.sleep(0.05 * 2 ** (attempt - 1))
            if path.with_name("~$" + path.name).exists() or sha256(snapshot(path)).hexdigest() != current:
                raise Conflict("Classeur ouvert ou modifié.")
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
    finally:
        temporary.unlink(missing_ok=True)
