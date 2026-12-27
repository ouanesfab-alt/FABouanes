from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISREG
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.modules.workbooks.presentation import cell_style, dimensions, display, table_styles

PAGE_SIZE = 100
MAX_COLUMNS = 26


@dataclass(frozen=True)
class Book:
    name: str
    key: str
    modified: datetime


@dataclass(frozen=True)
class Page:
    sheets: tuple[str, ...]
    columns: tuple[str, ...]
    rows: list[list[str]]
    has_next: bool
    clipped: bool
    widths: list[float]
    heights: list[float]
    classes: list[list[int]]
    styles: list[str]


class MissingPage(IndexError):
    pass


class UnreadableWorkbook(Exception):
    pass


def list_books(folder: Path) -> list[Book]:
    books = []
    for path in folder.iterdir():
        if path.suffix.casefold() != ".xlsx" or path.name.startswith("~$"):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        key = sha256(path.name.encode()).hexdigest()
        books.append(Book(path.name, key, datetime.fromtimestamp(info.st_mtime)))
    return sorted(books, key=lambda book: book.name.casefold())


def read_page(path: Path, sheet: int, page: int, *, last_row: int | None = None) -> Page:
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError
    try:
        with ExitStack() as stack:
            source = stack.enter_context(path.open("rb"))
            with ZipFile(source) as archive:
                if sum(member.file_size for member in archive.infolist()) > 64 * 1024 * 1024:
                    raise UnreadableWorkbook
            cached = load_workbook(source, read_only=True, data_only=True, keep_links=False)
            stack.callback(cached.close)
            sheets = tuple(item.title for item in cached.worksheets if item.sheet_state == "visible")
            if not 0 <= sheet < len(sheets) or not 1 <= page <= 1000:
                raise MissingPage
            title = sheets[sheet]
            worksheet = cached[title]
            formulas = load_workbook(source, read_only=True, data_only=False, keep_links=False)
            stack.callback(formulas.close)
            width = worksheet.max_column or MAX_COLUMNS
            columns = tuple(get_column_letter(index) for index in range(1, min(width, MAX_COLUMNS) + 1))
            start = max(1, last_row - 11) if last_row else (page - 1) * PAGE_SIZE + 1
            with ZipFile(source) as archive:
                bands = table_styles(archive, worksheet._worksheet_path, len(columns), start, PAGE_SIZE)
            bounds = dict(min_row=start, max_row=last_row or start + PAGE_SIZE, max_col=len(columns))
            values = worksheet.iter_rows(**bounds, values_only=True)
            cells = formulas[title].iter_rows(**bounds)
            rows = []
            classes = []
            styles = {}
            has_next = False
            for row, raw in zip(values, cells, strict=True):
                if len(rows) == PAGE_SIZE:
                    has_next = True
                    break
                row_classes = []
                for column, cell in enumerate(raw):
                    rules = bands.get((len(rows), column), "") + cell_style(cell)
                    row_classes.append(styles.setdefault(rules, len(styles)))
                classes.append(row_classes)
                rows.append([
                    "Formule sans résultat enregistré"
                    if value is None and cell.data_type == "f" else display(value, cell.number_format or "")
                    for value, cell in zip(row, raw, strict=True)
                ])
            with ZipFile(source) as archive:
                widths, heights = dimensions(archive, worksheet._worksheet_path, len(columns), start, len(rows))
            return Page(sheets, columns, rows, has_next, width > MAX_COLUMNS, widths, heights, classes, list(styles))
    except (OSError, UnreadableWorkbook, MissingPage):
        raise
    except Exception as error:
        raise UnreadableWorkbook from error
