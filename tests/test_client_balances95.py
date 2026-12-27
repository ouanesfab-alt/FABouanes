import base64
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile, ZipInfo

from fastapi import HTTPException, UploadFile
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import clients as api
from app.core.exceptions import ConflictError, ValidationError
from app.core.models import Client, FinishedProduct, Payment, Sale, SaleDocument, Supplier
from app.core.security import encrypt_val
from app.core.uow import unit_of_work
from app.modules.clients import directory_service, service
from app.modules.clients.schemas import ClientCreateSchema, ClientUpdateSchema
from app.modules.clients.service import ClientService
from app.modules.payments.service import PaymentsService


@pytest.fixture
def run_db(erp_client, monkeypatch):
    monkeypatch.setattr(service, "emit", Mock())

    def run(workflow):
        async def execute():
            async with unit_of_work() as outer:
                connection = await outer.connection()
                async with AsyncSession(
                    bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
                ) as session:
                    await workflow(session, ClientService(session))
                await outer.rollback()

        erp_client.portal.call(execute)

    return run


def unique_name():
    return "Balance" + secrets.token_hex(6)


def test_allocations_recalculate_document_timeline_and_live_debt(run_db):
    async def workflow(session, clients):
        name = unique_name()
        client = await clients.create_client(ClientCreateSchema(name=name, opening_credit=10))
        product = FinishedProduct(name=name)
        today = date.today()
        document = SaleDocument(client_id=client.id, doc_number=name, sale_type="credit", sale_date=today)
        session.add_all([product, document])
        await session.flush()
        sales = [
            Sale(
                client_id=client.id,
                document_id=document.id,
                finished_product_id=product.id,
                quantity=1,
                unit="kg",
                unit_price=price,
                total=price,
                sale_type="credit",
                balance_due=price,
                sale_date=today,
            )
            for price in (20, 40)
        ]
        session.add_all(sales)
        await session.flush()
        payments = PaymentsService(session)
        payment_id = await payments.create_payment_record(client.id, Decimal("32.15"), today, name)
        payment = await session.get(Payment, payment_id)
        assert [Decimal(row["amount"]) for row in json.loads(payment.allocation_meta)] == [20, Decimal("12.15")]
        await session.refresh(document)
        assert (document.total, document.amount_paid, document.balance_due) == (60, Decimal("32.15"), Decimal("27.85"))
        detail = await clients.get_client_detail_context(client.id)
        assert detail["timeline"][-1]["running_balance"] == 37.85
        assert await clients.repo.get_balance(client.id) == await payments.get_client_balance(client.id) == 37.85
        await payments.reverse_payment_allocations(payment.model_dump())
        await session.delete(payment)
        await session.flush()
        await session.refresh(document)
        assert (document.amount_paid, document.balance_due) == (0, 60)
        assert [sale.balance_due for sale in sales] == [20, 40]
        assert await clients.repo.get_balance(client.id) == 70

    run_db(workflow)


def history_row(when, index=0, balance=45):
    return {
        "date": when,
        "ordre_import": index,
        "designation": "Ancien solde" if not index else "Report",
        "montant_achat": 0,
        "montant_verse": 0,
        "solde_cumule": balance,
    }


def test_history_import_rebuilds_key_normalizes_dates_and_preserves_phone(run_db, monkeypatch):
    name = unique_name()
    dates = ["2025-02-01", "2025-1-2", datetime(2025, 1, 3, 10), date(2025, 1, 4)]
    rows = [history_row(when, index) for index, when in enumerate(dates)]
    parsed = {"client_name": name, "phone": "0555 123 456", "rows": rows}
    monkeypatch.setattr(service, "parse_client_history_excel", Mock(return_value=parsed))

    async def workflow(session, clients):
        with pytest.raises(ValueError, match="existe pas"):
            await clients.import_client_history_from_excel("missing.xlsx", -1)
        legacy = Client(name=name)
        session.add(legacy)
        await session.flush()
        assert await api._fetch_client_history(legacy.id, 1, 10, session) == ([], 0)
        report = await clients.import_client_history_from_excel("legacy.xlsx", legacy.id)
        assert report["nb_lignes"] == 4
        page, total = await api._fetch_client_history(legacy.id, 1, 2, session)
        assert total == 4
        assert [row["type_operation"] for row in page] == ["ouverture", "achat"]
        assert [row["operation_date"] for row in page] == ["2025-02-01", "2025-01-02"]
        parsed.update(phone="0666123456", rows=[history_row(date.today(), balance=12.35)])
        await clients.import_client_history_from_excel("legacy.xlsx")
        context = await clients.get_history_page_context(legacy.id)
        assert context["total"] == 1
        assert context["client_balance"] == 12.35
        assert context["client"]["phone"] == "+213555123456"
        await session.flush()
        assert await session.scalar(select(Client.phone).where(Client.id == legacy.id)) != context["client"]["phone"]

    run_db(workflow)


def test_bad_dates_roll_back_batch_and_keep_preview_for_retry(run_db, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "IMPORT_DIR", tmp_path)
    name = unique_name()
    parsed = {"client_name": name, "rows": []}
    monkeypatch.setattr(service, "parse_client_history_excel", Mock(return_value=parsed))

    async def workflow(session, clients):
        for invalid in ("impossible", None, 123):
            parsed["rows"] = [history_row(invalid)]
            with pytest.raises(ValueError, match="historique"):
                await clients.import_client_history_from_excel("broken.xlsx")
            await session.rollback()
        for invalid in ("2025-02-30", None):
            token = clients._save_client_import_preview(
                [
                    {"name": name, "phone": "", "address": ""},
                    {"name": unique_name(), "phone": "", "address": "", "history_rows": [history_row(invalid)]},
                ]
            )
            report = await clients.import_clients_from_preview(token)
            assert report["created"] == report["updated"] == 0
            assert "historique" in report["errors"][0]
            assert clients._preview_path(token).exists()
            assert await clients.repo.find_by_name(name) is None

    run_db(workflow)


def test_direct_import_keeps_contacts_encrypted_and_rejects_duplicate_rename(run_db, monkeypatch, tmp_path):
    name = unique_name()
    monkeypatch.setattr(service, "IMPORT_DIR", tmp_path)
    monkeypatch.setattr("app.infra.storage.mark_backup_needed", Mock())
    parsed = {"client_name": name, "history_count": 1, "rows": [history_row(date.today())]}
    monkeypatch.setattr(service, "parse_client_history_excel", Mock(return_value=parsed))

    async def workflow(session, clients):
        untouched = await clients.create_client(ClientCreateSchema(name=unique_name(), phone="0555123456"))
        result = await clients.import_clients_from_files([UploadFile(BytesIO(b"data"), filename="new.xlsx")])
        assert result["created"] == 1, result["errors"]
        assert await session.scalar(select(Client.phone).where(Client.id == untouched.id)) != untouched.phone
        with pytest.raises(ConflictError):
            await clients.update_client(untouched.id, ClientUpdateSchema(name=name))
        assert (await clients.repo.find_by_name(name)).opening_credit == 45

    run_db(workflow)


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "IMPORT_DIR", tmp_path)
    monkeypatch.setattr(api, "require_api_user", Mock())
    return ClientService(AsyncMock(spec=AsyncSession))


@pytest.mark.asyncio
async def test_invalid_expired_and_duplicate_previews_never_write(clients, monkeypatch):
    monkeypatch.setattr(service, "time", lambda: 10)
    expired = clients._save_client_import_preview([{"name": "First"}])
    monkeypatch.setattr(service, "time", lambda: 4000)
    malformed = clients._save_client_import_preview({"name": "Unknown"})
    for token, message in [("...", "Jeton"), (expired, "expiree"), (malformed, "invalide")]:
        result = await clients.import_clients_from_preview(token)
        assert message in result["errors"][0]
        assert not result["preview"]
    assert not clients._preview_path(expired).exists()
    token = clients._save_client_import_preview([{"name": "A"}, {"name": " a "}, {"filename": "blank.xlsx"}])
    result = await clients.import_clients_from_preview(token)
    assert len(result["errors"]) == 2
    assert "blank.xlsx" in result["errors"][1]
    clients.repo.session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_files_collect_errors_and_duplicates_before_import(clients, monkeypatch, tmp_path):
    def parse(path, **kwargs):
        assert Path(path).read_bytes() == b"book"
        return {"client_name": "Client inconnu" if "blank" in path else "Alpha", "history_count": 0}

    def locked(path, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(service, "parse_client_history_excel", parse)
    monkeypatch.setattr(clients.repo, "find_by_name", AsyncMock(return_value=None))
    stream = BytesIO(b"book")
    stream.seek = Mock(side_effect=OSError)
    files = [
        None,
        SimpleNamespace(filename="old.csv"),
        SimpleNamespace(filename="blank.xlsx", save=lambda path: path.write_bytes(b"book")),
        SimpleNamespace(filename="first.xlsx", file=stream),
        UploadFile(BytesIO(b"book"), filename="second.xlsx"),
        SimpleNamespace(filename="bad.xlsx", save=locked),
    ]
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked)
        result = await clients.import_clients_from_files(files)
    assert result["created"] == 0
    assert len(result["preview"]) == 1
    assert [error.split(":")[0] for error in result["errors"]] == [
        "old.csv",
        "blank.xlsx",
        "bad.xlsx",
        "Doublon dans les fichiers",
    ]
    clients._save_uploaded_file(bytearray(b"raw"), tmp_path / "raw.xlsx")
    assert (tmp_path / "raw.xlsx").read_bytes() == b"raw"


@pytest.mark.asyncio
async def test_legacy_timeline_and_empty_repository_results(clients, monkeypatch):
    assert await clients._decrypt_clients([]) == []
    draft = Client(name="Draft")
    assert await clients._decrypt_clients([draft]) == [draft]
    clients.repo.session.execute.return_value = Mock(first=Mock(return_value=None))
    stats = await clients.repo.get_history_stats(-1)
    assert stats == {"nb_excel": 0, "nb_app": 0, "total_achats": 0, "total_versements": 0}
    monkeypatch.setattr(clients, "get_client", AsyncMock(return_value=draft))
    event = {
        "event_date": SimpleNamespace(isoformat=lambda: "2025-05-01T10:00"),
        "event_type": "sale_raw",
        "quantity": "unknown",
        "item_name": "Farine",
        "unit": "kg",
        "purchase_amount": 10,
        "payment_amount": 0,
    }
    monkeypatch.setattr(clients.repo, "get_timeline", AsyncMock(return_value=[event]))
    context = await clients.get_client_detail_context(-95001)
    assert context["timeline"][0]["event_date"] == "2025-05-01"
    assert "0.00 kg" in context["timeline"][0]["designation"]
    assert context["client_balance"] == 10


@pytest.mark.asyncio
async def test_delete_handles_operation_added_after_precheck(clients, monkeypatch):
    monkeypatch.setattr(clients.repo, "get_by_id", AsyncMock(return_value=Client(id=1, name="Linked")))
    monkeypatch.setattr(clients, "has_operations", AsyncMock(return_value=False))
    monkeypatch.setattr(clients.repo, "delete", AsyncMock(side_effect=IntegrityError("delete", {}, Exception())))
    with pytest.raises(ValidationError, match="historique"):
        await clients.delete_client(1)


@pytest.mark.asyncio
async def test_directory_skips_incomplete_key_rows_and_matches_decrypted_address(clients):
    key = os.urandom(32)
    contact = {"id": 9, "contact_type": "Client", "name": "Alpha", "phone": "", "address": encrypt_val("Oran", key)}
    session = clients.repo.session
    session.execute.side_effect = [
        Mock(all=lambda: [SimpleNamespace(_mapping=contact)]),
        Mock(all=lambda: [(1,), (9, base64.b64encode(key))]),
    ]
    result = await directory_service._build_contacts_context("client", "oran", "Oran", session)
    assert result["contacts"][0]["address"] == "Oran"


@pytest.mark.asyncio
async def test_missing_client_and_failed_shred(clients, monkeypatch):
    session = clients.repo.session
    session.get.return_value = None
    session.execute.return_value = Mock(scalar=lambda: None)
    monkeypatch.setattr(api, "client_payload", AsyncMock(return_value=None))
    for endpoint, args in [
        (api.api_get_client_detail, (None, -1)),
        (api.api_update_client, (-1, ClientUpdateSchema(name="Lost"), None)),
        (api.api_shred_client, (None, -1)),
        (api.api_client_history, (None, -1)),
    ]:
        with pytest.raises(HTTPException) as error:
            await endpoint(*args, db=session)
        assert error.value.status_code == 404
    monkeypatch.setattr(ClientService, "get_client", AsyncMock(return_value=Client(id=1, name="Test")))
    monkeypatch.setattr(ClientService, "shred_client", AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as error:
        await api.api_shred_client(None, 1, session)
    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_supplier_partial_edit_and_disappearing_record(clients, monkeypatch):
    session = clients.repo.session
    supplier = Supplier(id=3, name="Supplier", address="Oran")
    session.get.side_effect = [supplier, None, None]
    monkeypatch.setattr(api, "supplier_payload", AsyncMock(return_value={"name": "Supplier"}))
    audit = Mock()
    monkeypatch.setattr(api, "audit_event", audit)
    payload = api.SupplierUpdateSchema(name="Supplier", phone="123", notes="cash")
    await api.api_update_supplier(3, payload, None, session)
    assert (supplier.phone, supplier.notes, supplier.address) == ("123", "cash", "Oran")
    for endpoint, args in [(api.api_update_supplier, (3, payload, None)), (api.api_delete_supplier, (None, 3))]:
        with pytest.raises(HTTPException) as error:
            await endpoint(*args, db=session)
        assert error.value.status_code == 404
    session.commit.assert_awaited_once()
    audit.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["raw_material", "finished_product"])
async def test_catalog_delete_conflicts(clients, monkeypatch, kind):
    monkeypatch.setattr(api, f"{kind}_payload", AsyncMock(return_value={"id": 12}))
    monkeypatch.setattr(api.CatalogService, f"delete_{kind}", AsyncMock(return_value=False))
    with pytest.raises(HTTPException) as error:
        await getattr(api, f"api_delete_{kind}")(None, 12, clients.repo.session)
    assert error.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize("declared", [False, True])
async def test_declared_and_streamed_size_limits(clients, bulk, declared, monkeypatch, tmp_path):
    limit = 50 * 1024 * 1024
    upload = UploadFile(
        BytesIO(), filename="batch.zip" if bulk else "single.xlsx", size=limit + 1 if declared else None
    )
    upload.read = AsyncMock(side_effect=[bytes(65536)] * 801)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    with monkeypatch.context() as patch:
        if not bulk and not declared:
            patch.setattr(os, "unlink", Mock(side_effect=PermissionError))
        with pytest.raises(HTTPException) as error:
            if bulk:
                await api.bulk_import_client_history(None, upload, clients.repo.session)
            else:
                await api.import_client_history(None, upload, None, True)
    assert error.value.status_code == 400
    assert "50 Mo" in str(error.value.detail)
    assert upload.read.await_count == (0 if declared else 801)


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", [False, True])
async def test_invalid_upload_and_unavailable_worker(clients, monkeypatch, tmp_path, locked):
    enqueue = AsyncMock(side_effect=RuntimeError("worker unavailable"))
    monkeypatch.setattr("app.infra.worker.enqueue_background_task", enqueue)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    with pytest.raises(HTTPException) as invalid:
        await api.import_client_history(None, UploadFile(BytesIO(), filename="old.csv"), 2, False)
    assert invalid.value.status_code == 400
    with monkeypatch.context() as patch:
        if locked:
            patch.setattr(os, "unlink", Mock(side_effect=PermissionError))
        with pytest.raises(HTTPException) as error:
            await api.import_client_history(None, UploadFile(BytesIO(b"data"), filename="one.xlsx"), 2, False)
    assert "worker unavailable" in error.value.detail["message"]
    enqueue.assert_awaited_once()
    assert Path(enqueue.await_args.args[1]).exists() == locked


def archive(*names):
    stream = BytesIO()
    with ZipFile(stream, "w") as zipped:
        for name in names:
            zipped.writestr(name, b"data")
    stream.seek(0)
    return UploadFile(stream, filename="batch.zip")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid", "expanded", "outside"])
async def test_archive_rejection_before_client_writes(clients, monkeypatch, failure, tmp_path):
    upload = archive("../bad.xlsx" if failure == "invalid" else "one.xlsx")
    if failure == "expanded":
        info = ZipInfo("one.xlsx")
        info.file_size = 100 * 1024 * 1024 + 1
        monkeypatch.setattr(ZipFile, "infolist", lambda self: [info])
    if failure == "outside":
        monkeypatch.setattr(ZipFile, "extract", lambda *args: str(tmp_path / "outside.xlsx"))
    with pytest.raises(HTTPException) as error:
        await api.bulk_import_client_history(None, upload, clients.repo.session)
    assert error.value.status_code == 400
    assert ("100 Mo" if failure == "expanded" else "Chemin") in error.value.detail
    clients.repo.session.execute.assert_not_awaited()


def test_failed_zip_member_cannot_commit_with_next_client(run_db, monkeypatch):
    bad, good = unique_name(), unique_name()

    def parse(path, **kwargs):
        name = Path(path).stem
        return {"client_name": name, "rows": [history_row(None if name == bad else date.today())]}

    monkeypatch.setattr(service, "parse_client_history_excel", parse)
    monkeypatch.setattr(api, "require_api_user", Mock())

    async def workflow(session, clients):
        report = await api.bulk_import_client_history(None, archive(f"{bad}.xlsx", f"{good}.xlsx"), session)
        assert report["importes"] == report["erreurs"] == 1
        assert report["detail_erreurs"][0]["fichier"] == f"{bad}.xlsx"
        assert await clients.repo.find_by_name(bad) is None
        imported = await clients.repo.find_by_name(good)
        assert imported.opening_credit == 45
        events = [call.args[0] for call in service.emit.call_args_list]
        assert [(event.action, event.entity_id) for event in events] == [
            ("create", imported.id),
            ("update", imported.id),
        ]

    run_db(workflow)
