import pytest
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.table import Table, TableStyleInfo

from app.modules.workbooks.reader import list_books, read_page


def test_dynamic_list_excludes_locks_and_subfolders(tmp_path):
    for name in ("Test.XLSX", "~$Test.xlsx", "Notes.txt"):
        (tmp_path / name).touch()
    (tmp_path / "old.xlsx").mkdir()
    assert [entry.name for entry in list_books(tmp_path)] == ["Test.XLSX"]
    (tmp_path / "New.xlsx").touch()
    assert [entry.name for entry in list_books(tmp_path)] == ["New.xlsx", "Test.XLSX"]


def test_visible_sheets_paging_and_formulas(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Historique"
    workbook.create_sheet("Masqué").sheet_state = "hidden"
    sheet = workbook.create_sheet("Actuel")
    for number in range(101):
        sheet.append([number, "=1+2"])
    target = tmp_path / "book.xlsx"
    workbook.save(target)
    first = read_page(target, 1, 1)
    assert first.sheets == ("Historique", "Actuel")
    assert len(first.rows) == 100 and first.has_next
    assert first.rows[0][1] == "Formule sans résultat enregistré"
    last = read_page(target, 1, 2)
    assert len(last.rows) == 1 and not last.has_next
    assert last.rows[0][0] == "100"
    with pytest.raises(IndexError):
        read_page(target, 2, 1)


def test_sheet_presentation_and_currency(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.column_dimensions["B"].width = 36
    sheet.row_dimensions[1].height = 35.25
    sheet["B1"] = "Désignation"
    sheet["B1"].font = Font(name="Calibri", bold=True, italic=True, size=20, color="FFFFFF")
    sheet["B1"].fill = PatternFill("solid", fgColor="103050")
    for row, value in enumerate([12000, -2400, 0], 2):
        sheet.cell(row, 2, value).number_format = '[$DZD] #,##0;[$DZD] (#,##0);[$DZD] "-"'
    path = tmp_path / "styles.xlsx"
    workbook.save(path)
    page = read_page(path, 0, 1)
    assert page.widths[1] == 36
    assert page.heights[0] == 35.25
    style = page.styles[page.classes[0][1]]
    for expected in ["font-weight:bold", "font-style:italic", "font-size:20pt", "#103050", "#FFFFFF"]:
        assert expected in style
    assert [row[1] for row in page.rows[1:]] == ["DZD 12\u202f000", "DZD (2\u202f400)", "DZD –"]


def test_table_bands_follow_sheet_rows_across_pages(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Titre"])
    sheet.append(["Montant"])
    for number in range(101):
        sheet.append([number])
    table = Table(displayName="Ventes", ref="A2:A103")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium15", showRowStripes=True)
    sheet.add_table(table)
    path = tmp_path / "table.xlsx"
    workbook.save(path)
    first = read_page(path, 0, 1)
    second = read_page(path, 0, 2)
    assert "background-color" in first.styles[first.classes[1][0]]
    assert first.styles[first.classes[2][0]] == second.styles[second.classes[0][0]]
    assert second.classes[0] != second.classes[1]
