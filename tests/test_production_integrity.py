import asyncio
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update
from starlette.datastructures import FormData

from app.core.async_db import get_async_sessionmaker
from app.core.models import FinishedProduct, ProductionBatch, RawMaterial, StockMovement
from app.core.uow import _post_commit_hooks, unit_of_work
from app.modules.accounting.service import AccountingService
from app.modules.catalog import repository, stock_service
from app.modules.production import service, web
from app.modules.production.schemas import ProductionCreateSchema


@pytest.mark.integration
@pytest.mark.parametrize("recipe_format", ["items", "arrays"])
def test_http_production_roundtrip_preserves_cost_and_stock_history(erp_client, recipe_format):
    from app.core.models import ProductionBatchItem

    async def setup():
        async with unit_of_work() as session:
            material = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=4)
            product = FinishedProduct(name=uuid4().hex, stock_qty=2, avg_cost=8)
            session.add_all([material, product])
            await session.flush()
            return material.id, product.id

    raw_id, product_id = erp_client.portal.call(setup)
    endpoint = "/api/v1/production-batches"
    payload = {
        "finished_product_id": product_id, "output_quantity": "2",
        "items": [{"raw_material_id": raw_id, "quantity": "3"}],
    }

    async def snapshot():
        async with unit_of_work() as session:
            raw = await session.get(RawMaterial, raw_id)
            product = await session.get(FinishedProduct, product_id)
            movements = (await session.execute(select(
                StockMovement.item_kind, StockMovement.direction, StockMovement.quantity
            ).where(
                StockMovement.reference_type == "production",
                ((StockMovement.item_kind == "raw") & (StockMovement.item_id == raw_id))
                | ((StockMovement.item_kind == "finished") & (StockMovement.item_id == product_id))
            ).order_by(StockMovement.id))).all()
            return raw.stock_qty, product.stock_qty, product.avg_cost, movements

    async def cleanup():
        async with unit_of_work() as session:
            batches = select(ProductionBatch.id).where(ProductionBatch.finished_product_id == product_id)
            await session.execute(delete(ProductionBatchItem).where(ProductionBatchItem.batch_id.in_(batches)))
            await session.execute(delete(ProductionBatch).where(ProductionBatch.finished_product_id == product_id))
            for kind, identifier in (("finished", product_id), ("raw", raw_id)):
                await session.execute(delete(StockMovement).where(
                    StockMovement.item_kind == kind, StockMovement.item_id == identifier
                ))
            await session.execute(delete(FinishedProduct).where(FinishedProduct.id == product_id))
            await session.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))

    try:
        rejected = erp_client.post(endpoint, json={**payload, "items": payload["items"] * 4})
        assert rejected.status_code == 400
        assert erp_client.portal.call(snapshot) == (10, 2, 8, [])
        if recipe_format == "arrays":
            payload.pop("items")
            payload.update({"raw_material_id[]": [raw_id], "quantity[]": [3]})
        response = erp_client.post(endpoint, json=payload)
        assert response.status_code == 201
        assert response.json()["success"] is True
        batch = response.json()["data"]["batch"]
        assert Decimal(str(batch["production_cost"])) == 12
        path = f"{endpoint}/{batch['id']}"
        detail = erp_client.get(path)
        assert detail.status_code == 200
        line, = detail.json()["data"]["items"]
        assert line["raw_material_id"] == raw_id
        history = [("raw", "out", 3), ("finished", "in", 2)]
        assert erp_client.portal.call(snapshot) == (7, 4, 7, history)
        assert erp_client.delete(path).status_code == 200
        assert erp_client.delete(path).status_code == 404
        assert erp_client.get(path).status_code == 404
        history.extend([("raw", "in", 3), ("finished", "out", 2)])
        assert erp_client.portal.call(snapshot) == (10, 2, 8, history)
    finally:
        erp_client.portal.call(cleanup)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_saved_recipe_search_matches_name_before_notes():
    from app.core.models import SavedRecipe
    from app.modules.assistant.rag import search_saved_recipes

    marker = uuid4().hex
    async with unit_of_work() as setup:
        product = FinishedProduct(name=marker)
        setup.add(product)
        await setup.flush()
        product_id = product.id
        primary = SavedRecipe(finished_product_id=product_id, name=marker)
        secondary = SavedRecipe(finished_product_id=product_id, name="Autre", notes=marker)
        setup.add_all([primary, secondary])
        await setup.flush()
        expected = [primary.id, secondary.id]
    try:
        results = await asyncio.to_thread(search_saved_recipes, marker)
        assert [row["id"] for row in results] == expected
        assert await asyncio.to_thread(search_saved_recipes, marker, 1) == results[:1]
    finally:
        async with unit_of_work() as cleanup:
            await cleanup.execute(delete(SavedRecipe).where(SavedRecipe.finished_product_id == product_id))
            await cleanup.execute(delete(FinishedProduct).where(FinishedProduct.id == product_id))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_production_cancel_restores_cost_before_rounding():
    async with get_async_sessionmaker()() as session:
        material = RawMaterial(name=uuid4().hex, stock_qty=1100, avg_cost=10)
        product = FinishedProduct(name=uuid4().hex, stock_qty=1, avg_cost=Decimal("1.2345"))
        session.add_all([material, product])
        await session.flush()
        with (
            patch.object(service, "log_activity"),
            patch.object(service, "audit_event"),
            patch.object(service, "mark_backup_needed"),
            patch.object(stock_service, "emit"),
        ):
            result = await service.create_production_from_form({
                "finished_product_id": product.id, "output_quantity": "1000",
                "raw_material_id[]": [material.id], "quantity[]": ["1050"],
            }, db=session)
            assert result["waste_quantity"] == 50
            assert result["yield_rate"] == Decimal("95.24")
            await session.refresh(product)
            assert product.stock_qty == 1001
            assert product.avg_cost == round(Decimal("10501.2345") / 1001, 4)
            assert await service.delete_production_by_id(result["batch_id"], db=session)
            assert not await service.delete_production_by_id(result["batch_id"], db=session)
        await session.refresh(product)
        await session.refresh(material)
        assert (material.stock_qty, material.avg_cost) == (1100, 10)
        assert (product.stock_qty, product.avg_cost) == (1, Decimal("1.2345"))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancel_after_restock_includes_zero_cost_material():
    from app.modules.purchases.service import PurchaseService

    async with get_async_sessionmaker()() as session:
        material = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=0)
        product = FinishedProduct(name=uuid4().hex, stock_qty=2, avg_cost=5)
        session.add_all([material, product])
        await session.flush()
        with (
            patch.object(service, "log_activity"),
            patch.object(service, "audit_event"),
            patch.object(service, "mark_backup_needed"),
            patch.object(stock_service, "emit"),
        ):
            result = await service.create_production_from_form({
                "finished_product_id": product.id, "output_quantity": "8",
                "raw_material_id[]": [material.id], "quantity[]": ["10"],
            }, db=session)
            purchases = PurchaseService(session)
            await purchases.create_purchase_record(None, "raw", material.id, 10, "kg", 10, date.today(), "")
            await purchases.create_purchase_record(None, "finished", product.id, 10, "kg", 11, date.today(), "")
            assert await service.delete_production_by_id(result["batch_id"], db=session)
        await session.refresh(material)
        await session.refresh(product)
        assert (material.stock_qty, material.avg_cost) == (20, 5)
        assert (product.stock_qty, product.avg_cost) == (12, 10)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_concurrent_production_cancellations_restore_stock_once(monkeypatch):
    for channel in ("log_activity", "audit_event", "mark_backup_needed"):
        monkeypatch.setattr(service, channel, lambda *args, **kwargs: None)
    monkeypatch.setattr(stock_service, "emit", lambda event: None)
    async with unit_of_work() as setup:
        material = RawMaterial(name=uuid4().hex, stock_qty=20, avg_cost=4)
        product = FinishedProduct(name=uuid4().hex, stock_qty=12, avg_cost=5)
        setup.add_all([material, product])
        await setup.flush()
        raw_id, product_id = material.id, product.id
        result = await service.create_production_from_form({
            "finished_product_id": product_id, "output_quantity": "8",
            "raw_material_id[]": [raw_id], "quantity[]": ["10"],
        }, db=setup)
        batch_id = result["batch_id"]
    gate = asyncio.Barrier(2)
    movements = (
        ((StockMovement.item_kind == "raw") & (StockMovement.item_id == raw_id))
        | ((StockMovement.item_kind == "finished") & (StockMovement.item_id == product_id))
    )

    async def cancel():
        async with unit_of_work() as session:
            batch = await session.get(ProductionBatch, batch_id)
            await gate.wait()
            return await service.delete_production_by_id(batch.id, db=session)

    try:
        outcomes = await asyncio.wait_for(asyncio.gather(cancel(), cancel()), timeout=10)
        assert sorted(outcomes) == [False, True]
        async with get_async_sessionmaker()() as observer:
            assert await observer.get(ProductionBatch, batch_id) is None
            assert (await observer.get(RawMaterial, raw_id)).stock_qty == 20
            assert (await observer.get(FinishedProduct, product_id)).stock_qty == 12
            reversals = select(StockMovement.item_kind).where(movements, StockMovement.reason == "reverse_production")
            assert sorted((await observer.scalars(reversals)).all()) == ["finished", "raw"]
    finally:
        async with unit_of_work() as cleanup:
            await stock_service.reverse_production(batch_id, db=cleanup)
            await cleanup.execute(delete(StockMovement).where(movements))
            await cleanup.execute(delete(FinishedProduct).where(FinishedProduct.id == product_id))
            await cleanup.execute(delete(RawMaterial).where(RawMaterial.id == raw_id))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_interrupted_production_never_publishes_changes(monkeypatch):
    publications = []
    for channel in ("log_activity", "audit_event", "mark_backup_needed"):
        monkeypatch.setattr(service, channel, lambda *args, name=channel, **kwargs: publications.append(name))
    monkeypatch.setattr(stock_service, "emit", lambda event: publications.append("emit"))
    with pytest.raises(RuntimeError, match="interruption"):
        async with unit_of_work() as session:
            material = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=10)
            product = FinishedProduct(name=uuid4().hex)
            session.add_all([material, product])
            await session.flush()
            result = await service.create_production_from_form({
                "finished_product_id": product.id, "output_quantity": "2",
                "raw_material_id[]": [material.id], "quantity[]": ["3"],
            }, db=session)
            assert await service.delete_production_by_id(result["batch_id"], db=session)
            raise RuntimeError("interruption")
    async with get_async_sessionmaker()() as observer:
        assert not await observer.scalar(select(StockMovement.id).where(
            StockMovement.reference_type == "production", StockMovement.reference_id == result["batch_id"]
        ))
    assert publications == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_production_cannot_be_reversed_using_stale_stock():
    async with get_async_sessionmaker()() as session:
        product = FinishedProduct(name=uuid4().hex, stock_qty=10, avg_cost=3)
        session.add(product)
        await session.flush()
        batch = ProductionBatch(finished_product_id=product.id, output_quantity=10, production_date=date.today())
        session.add(batch)
        await session.flush()
        await session.execute(update(FinishedProduct).where(FinishedProduct.id == product.id)
                              .values(stock_qty=7).execution_options(synchronize_session=False))
        assert product.stock_qty == 10
        with patch.object(stock_service, "emit"):
            assert not await stock_service.reverse_production(batch.id, db=session)
        await session.refresh(product)
        assert product.stock_qty == 7
        assert await session.get(ProductionBatch, batch.id) is not None
        assert not await session.scalar(select(StockMovement.id).where(
            StockMovement.reference_type == "production", StockMovement.reference_id == batch.id
        ))


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["raw", "finished"])
async def test_stock_audit_checks_only_latest_movement(kind):
    async with get_async_sessionmaker()() as session:
        model = RawMaterial if kind == "raw" else FinishedProduct
        item = model(name=uuid4().hex, stock_qty=4, avg_cost=2)
        session.add(item)
        await session.flush()
        for quantity in (3, 4):
            session.add(StockMovement(item_kind=kind, item_id=item.id, direction="in", quantity=1,
                                      stock_before=quantity - 1, stock_after=quantity))
            await session.flush()
            report = await AccountingService.reconcile_stock_balance(session)
            assert not report.get("error")
            issues = [entry for entry in report["discrepancies"] if entry["name"] == item.name]
            if quantity == 3:
                assert len(issues) == 1
                assert issues[0]["last_stock_after"] == 3
            else:
                assert not issues


def test_production_api_accepts_equivalent_recipes_and_rejects_partial_lines():
    base = {"finished_product_id": 1, "output_quantity": "1"}
    items = [{"raw_material_id": 2, "quantity": "1.2345"}]
    structured = ProductionCreateSchema(**base, items=items)
    legacy = ProductionCreateSchema(**base, raw_material_ids=[2], quantities=["1.2345"])
    assert structured.items == legacy.items
    for quantities in (["1"], ["1", "0"], ["1", "-1"], ["1", "1.00001"]):
        with pytest.raises(ValueError):
            ProductionCreateSchema(**base, raw_material_ids=[2, 3], quantities=quantities)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_production_quantities_reversal_and_rejected_lines():
    async with get_async_sessionmaker()() as session:
        material = RawMaterial(name=str(uuid4()), stock_qty=Decimal("10"), avg_cost=Decimal("3.4567"))
        product = FinishedProduct(name=str(uuid4()))
        session.add_all([material, product])
        await session.flush()
        form = {
            "finished_product_id": product.id,
            "output_quantity": "1.0001",
            "raw_material_id[]": [material.id, material.id],
        }
        for quantities in (["1"], ["1", "0"], ["1", "-1"], ["1", "abc"], ["1", "1.00001"], ["6", "6"]):
            with pytest.raises(ValueError):
                await service.create_production_from_form({**form, "quantity[]": quantities}, db=session)
        batches = select(ProductionBatch).where(ProductionBatch.finished_product_id == product.id)
        assert not (await session.scalars(batches)).all()
        assert material.stock_qty == 10
        with (
            patch.object(service, "log_activity"),
            patch.object(service, "audit_event"),
            patch.object(service, "mark_backup_needed"),
            patch("app.modules.catalog.stock_service.emit"),
        ):
            for _iteration in range(2):
                result = await service.create_production_from_form(
                    {**form, "quantity[]": ["1.2345", "0.0001"]}, db=session
                )
                await session.refresh(material)
                assert material.stock_qty == Decimal("8.7654")
                today = date.today().isoformat()
                rows, total = await repository.list_production_batches(product.name, today, today, db=session)
                assert total == 1
                assert rows[0]["output_quantity"] == Decimal("1.0001")
                assert await repository.list_production_batches(product.name, page=2, db=session) == ([], 1)
                assert await service.delete_production_by_id(result["batch_id"], db=session)
                await session.refresh(material)
                await session.refresh(product)
                assert material.stock_qty == 10
                assert material.avg_cost == Decimal("3.4567")
                assert product.stock_qty == 0
                movements = await session.scalars(
                    select(StockMovement).where(StockMovement.reference_type == "production",
                                                StockMovement.reference_id == result["batch_id"])
                )
                assert sorted(move.quantity for move in movements if move.item_kind == "raw") == [
                    Decimal("0.0001"), Decimal("0.0001"), Decimal("1.2345"), Decimal("1.2345")
                ]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_production_redirect_rolls_back_flush_and_discards_hooks():
    maker = get_async_sessionmaker()
    name = str(uuid4())
    request = AsyncMock()
    request.form.return_value = FormData({
        "finished_product_id": "1", "output_quantity": "1", "production_date": date.today().isoformat(),
        "raw_material_id[]": "1", "quantity[]": "1",
    })
    hooks = []
    token = _post_commit_hooks.set(hooks)

    async def fail_after_flush(form, db):
        db.add(RawMaterial(name=name))
        await db.flush()
        hooks.append(lambda: None)
        raise ValueError("Échec après écriture")

    try:
        async with maker() as session, maker() as observer:
            with (
                patch.object(web, "require_permission", return_value=None),
                patch.object(web, "csrf_protect", new_callable=AsyncMock),
                patch.object(web, "flash"),
                patch.object(web, "set_state_value"),
                patch.object(web, "create_production_from_form", fail_after_flush),
            ):
                response = await web.new_production_submit(request, session)
            assert response.status_code == 303
            assert not session.in_transaction()
            assert hooks == []
            assert await observer.scalar(select(RawMaterial).where(RawMaterial.name == name)) is None
    finally:
        _post_commit_hooks.reset(token)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_catalog_stock_filters_and_recipe_pagination():
    async with get_async_sessionmaker()() as session:
        material = RawMaterial(name=str(uuid4()), stock_qty=Decimal("1.2345"), threshold_qty=2)
        product = FinishedProduct(name=str(uuid4()), stock_qty=Decimal("3.0001"))
        session.add_all([material, product])
        await session.flush()
        rows, total = await repository.list_raw_materials(material.name, "low", db=session)
        assert total == 1 and rows[0]["is_low_stock"] == 1
        assert rows[0]["stock_qty"] == Decimal("1.2345")
        rows, total = await repository.list_finished_products(product.name, db=session)
        assert total == 1 and rows[0]["stock_qty"] == Decimal("3.0001")
        lines = [{"material": material.model_dump(), "qty": "1.2345"}]
        recipe = await service.save_recipe_definition(product.id, product.name, "", lines, None, db=session)
        lines[0]["qty"] = "0.0012"
        updated = await service.save_recipe_definition(product.id, product.name, "modifiée", lines, None, db=session)
        await session.flush()
        assert updated == recipe
        rows, total = await repository.list_recipes(page_size=1, db=session)
        assert rows[0]["id"] == recipe and rows[0]["notes"] == "modifiée"
        assert await repository.list_recipes(page=total + 1, page_size=1, db=session) == ([], total)
        saved = await repository.load_saved_recipes(db=session)
        current = next(entry for entry in saved if entry["id"] == recipe)
        assert len(current["items"]) == 1
        assert Decimal(str(current["items"][0]["quantity"])) == Decimal("0.0012")


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("kind", ["raw", "finished"])
async def test_purchase_reversal_after_partial_consumption(kind):
    async with get_async_sessionmaker()() as session:
        model = RawMaterial if kind == "raw" else FinishedProduct
        item = model(name=str(uuid4()), stock_qty=10, avg_cost=20)
        session.add(item)
        await session.flush()
        with patch.object(stock_service, "emit"):
            purchase = await stock_service.create_purchase_record(
                None, kind, 10, 40, date.today().isoformat(), "", item_id=item.id, db=session
            )
            assert item.stock_qty == 20 and item.avg_cost == 30
            item.stock_qty = Decimal("18")
            await session.flush()
            assert await stock_service.reverse_purchase(purchase, db=session)
            await session.refresh(item)
            assert item.stock_qty == 8
            assert item.avg_cost == Decimal("17.5")
            assert not await stock_service.reverse_purchase(purchase, db=session)


@pytest.mark.asyncio
async def test_reconciliation_subreports_preserve_technical_failures():
    async with get_async_sessionmaker()() as session:
        with patch.object(session, "execute", side_effect=RuntimeError("indisponible")):
            for check in (AccountingService.reconcile_supplier_balances, AccountingService.reconcile_stock_balance):
                result = await check(session)
                assert result["ok"] is False and result["error"]
        with patch("app.modules.accounting.scf_service.SCFService.get_balance_generale", side_effect=RuntimeError):
            result = await AccountingService.reconcile_scf_balance(session)
            assert result["ok"] is False and result["error"]
