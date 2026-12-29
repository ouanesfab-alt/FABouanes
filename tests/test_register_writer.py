import os
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from app.modules.workbooks.writer import Conflict, Entry, prepare, publish


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "registre.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Client"])
    sheet.append(["Date", "Désignation", "Montant à payer", "Versement", "Reste à payer"])
    sheet.append([date(2025, 1, 1), "Ancien solde", 100, None, 100])
    sheet["E4"] = "=E3+C4-D4"
    sheet["E50"].number_format = "#,##0"
    workbook.save(path)
    return path


def operation():
    return [
        Entry(date(2026, 1, 2), "Aliment Bovin", Decimal("2400"), Decimal("0")),
        Entry(date(2026, 1, 2), "Aliment Croissance", Decimal("12000"), Decimal("0")),
        Entry(date(2026, 1, 2), "Versement", Decimal("0"), Decimal("400")),
    ]


@pytest.mark.parametrize("external_edit", [False, True])
def test_retry_rechecks_original(ledger, monkeypatch, external_edit):
    result = prepare(ledger, "Sheet", operation(), Decimal(100), sha256(ledger.read_bytes()).hexdigest())
    replace = os.replace
    attempts = []

    def transient_lock(source, target):
        if target != ledger:
            return replace(source, target)
        attempts.append(target)
        if len(attempts) == 1:
            if external_edit:
                ledger.write_bytes(b"edited")
            raise PermissionError
        replace(source, target)

    monkeypatch.setattr(os, "replace", transient_lock)
    if external_edit:
        with pytest.raises(Conflict):
            publish(ledger, result)
        assert ledger.read_bytes() == b"edited" and len(attempts) == 1
    else:
        publish(ledger, result)
        assert ledger.read_bytes() == result.data and len(attempts) == 2


def test_append_preserves_history_and_replay(ledger, monkeypatch, tmp_path):
    monkeypatch.setenv("FAB_DATA_DIR", str(tmp_path / "settings"))
    original = ledger.read_bytes()
    before = sha256(original).hexdigest()
    result = prepare(ledger, "Sheet", operation(), Decimal("100"), before)
    assert ledger.read_bytes() == original
    assert result.balance == 14100
    publish(ledger, result)
    publish(ledger, result)
    backups = list((tmp_path / "settings" / "register-backups").glob("*.bak"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    with ZipFile(BytesIO(original)) as old, ZipFile(ledger) as new:
        for name in old.namelist():
            if name not in {"xl/worksheets/sheet1.xml", "xl/styles.xml"}:
                assert old.read(name) == new.read(name)
        sheet = "xl/worksheets/sheet1.xml"
        assert old.read(sheet).split(b'<row r="4"')[0] == new.read(sheet).split(b'<row r="4"')[0]
    values = load_workbook(ledger, data_only=True).active
    assert values["E6"].value == 14100
    assert values["B4"].value == "Aliment Bovin"
    assert values["B7"].value is None
    assert load_workbook(ledger).active["E5"].value == "=E4+C5-D5"


def test_reject_stale_balance_locked_and_external_edit(ledger):
    before = sha256(ledger.read_bytes()).hexdigest()
    with pytest.raises(Conflict):
        prepare(ledger, "Sheet", operation(), Decimal("0"), before)
    result = prepare(ledger, "Sheet", operation(), Decimal("100"), before)
    lock = ledger.with_name("~$" + ledger.name)
    lock.touch()
    with pytest.raises(Conflict):
        publish(ledger, result)
    lock.unlink()
    ledger.write_bytes(b"edited")
    with pytest.raises(Conflict):
        publish(ledger, result)
    assert ledger.read_bytes() == b"edited"


def test_interrupted_publish_preserves_original(ledger, monkeypatch):
    original = ledger.read_bytes()
    result = prepare(ledger, "Sheet", operation(), Decimal("100"), sha256(original).hexdigest())

    def interrupt(*args):
        raise PermissionError

    monkeypatch.setattr("os.replace", interrupt)
    with pytest.raises(PermissionError):
        publish(ledger, result)
    assert ledger.read_bytes() == original
    assert list(ledger.parent.iterdir()) == [ledger]


def test_extend_simple_sheet_without_empty_rows(ledger):
    workbook = load_workbook(ledger)
    workbook.active.delete_rows(4, 47)
    workbook.save(ledger)
    result = prepare(ledger, "Sheet", operation(), Decimal("100"), sha256(ledger.read_bytes()).hexdigest())
    sheet = load_workbook(BytesIO(result.data), read_only=True, data_only=True).active
    assert sheet.max_row == 6 and sheet["E6"].value == 14100


def test_formula_in_future_row_must_not_be_replaced(ledger):
    workbook = load_workbook(ledger)
    workbook.active["E4"] = "=SUM(C3:C40)"
    workbook.save(ledger)
    original = ledger.read_bytes()
    with pytest.raises(Conflict):
        prepare(ledger, "Sheet", operation(), Decimal("100"), sha256(original).hexdigest())
    assert ledger.read_bytes() == original
