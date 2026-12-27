import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.core.async_db import get_async_sessionmaker
from app.core.exceptions import ConflictError, NotFoundError, ValidationError
from app.core.models import (
    Client,
    FinishedProduct,
    Payment,
    ProductionBatch,
    ProductionBatchItem,
    Purchase,
    PurchaseDocument,
    RawMaterial,
    RawSale,
    Sale,
    SaleDocument,
    StockMovement,
    Supplier,
    SupplierPayment,
)
from app.core.request_state import push_request_state, reset_request_state
from app.modules.catalog import repository, schemas, search_web, service
from app.modules.catalog import stock_service as stock

pytestmark = pytest.mark.integration
KINDS = [("raw", RawMaterial, RawSale), ("finished", FinishedProduct, Sale)]


@pytest_asyncio.fixture
async def db():
    async with get_async_sessionmaker()() as session:
        yield session


async def ledger(db, kind, item):
    await db.flush()
    return (await db.execute(
        select(StockMovement.reason, StockMovement.quantity, StockMovement.stock_before, StockMovement.stock_after)
        .where(StockMovement.item_kind == kind, StockMovement.item_id == item.id)
        .order_by(StockMovement.id)
    )).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,model,sale_model", KINDS)
async def test_credit_sale_return_after_restock_preserves_value_and_clears_initial_payment(db, kind, model, sale_model):
    item = model(name=uuid4().hex, stock_qty=50, avg_cost=4)
    client = Client(name=uuid4().hex)
    db.add_all([item, client])
    await db.flush()
    document = SaleDocument(client_id=client.id, sale_type="credit", sale_date=date.today(), doc_number=uuid4().hex)
    db.add(document)
    await db.flush()
    request = SimpleNamespace(session={})
    token = push_request_state(user=SimpleNamespace(username="operator"), request=request)
    try:
        _, sale_id = await stock.create_sale_record(
            client.id, kind, item.id, 1, "sac 25 kg", 75, "", date.today().isoformat(), "",
            amount_paid_input=25, document_id=document.id, db=db,
        )
    finally:
        reset_request_state(token)
    assert request.session["_flashes"][0][0] == "warning"
    await db.refresh(document)
    assert (document.total, document.amount_paid, document.balance_due) == (75, 25, 50)
    sale = await db.get(sale_model, sale_id)
    assert (sale.profit_amount, sale.cost_price_snapshot) == (-25, 4)
    payment = await db.scalar(select(Payment).where(Payment.client_id == client.id))
    assert payment.is_initial_payment and payment.amount == 25
    assert await db.scalar(select(StockMovement.created_by_username).where(
        StockMovement.item_kind == kind, StockMovement.item_id == item.id
    )) == "operator"
    purchase_id = await stock.create_purchase_record(None, kind, 25, 10, "", "", item_id=item.id, db=db)
    assert (item.stock_qty, item.avg_cost) == (50, 7)
    assert await stock.reverse_sale(kind, sale_id, db=db)
    assert not await stock.reverse_sale(kind, sale_id, db=db)
    assert (item.stock_qty, item.avg_cost) == (75, 6)
    assert await db.get(SaleDocument, document.id) is None
    assert await db.get(Payment, payment.id) is None
    assert await stock.reverse_purchase(purchase_id, db=db)
    assert (item.stock_qty, item.avg_cost) == (50, 4)
    assert await ledger(db, kind, item) == [
        ("create_sale", 25, 50, 25), ("create_purchase", 25, 25, 50),
        ("reverse_sale", 25, 50, 75), ("reverse_purchase", 25, 75, 50),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,model,sale_model", KINDS)
async def test_later_payment_blocks_cancellation_before_stock_changes(db, kind, model, sale_model):
    item = model(name=uuid4().hex, stock_qty=40, avg_cost=2)
    client = Client(name=uuid4().hex)
    db.add_all([item, client])
    await db.flush()
    _, sale_id = await stock.create_sale_record(client.id, kind, item.id, 10, "kg", 6, "credit", "", "", db=db)
    payment = Payment(client_id=client.id, amount=10, payment_date=date.today(), sale_kind=kind)
    if kind == "finished":
        payment.sale_id = sale_id
    else:
        payment.allocation_meta = json.dumps([{"kind": kind, "id": sale_id, "amount": 10}])
    db.add(payment)
    await db.flush()
    with pytest.raises(ConflictError):
        await stock.reverse_sale(kind, sale_id, db=db)
    assert await db.get(sale_model, sale_id) is not None
    assert item.stock_qty == 30
    assert await ledger(db, kind, item) == [("create_sale", 10, 40, 30)]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,model,sale_model", KINDS)
async def test_catalog_price_edit_preserves_stock_and_explicit_revaluation_uses_actual_sack_weight(
    db, kind, model, sale_model
):
    item = model(name=uuid4().hex, stock_qty=40, avg_cost=2)
    db.add(item)
    await db.flush()
    _, sale_id = await stock.create_sale_record(None, kind, item.id, 2, "sac 12.5 kg", 50, "cash", "", "", db=db)
    catalog = service.CatalogService(db)
    values = {"name": uuid4().hex, "sale_price": "5,75"}
    if kind == "raw":
        await catalog.update_raw_material(item.id, schemas.RawMaterialUpdateSchema(**values, unit="kg"))
    else:
        await catalog.update_finished_product(item.id, schemas.FinishedProductUpdateSchema(**values, default_unit="kg"))
    assert (item.stock_qty, item.avg_cost, item.sale_price) == (15, 2, Decimal("5.75"))
    sale = await db.get(sale_model, sale_id)
    assert sale.profit_amount == 50
    await stock.refresh_sale_profits_for_item(kind, item.id, 3, db=db)
    await db.refresh(sale)
    assert (sale.profit_amount, sale.cost_price_snapshot) == (25, 3)


@pytest.mark.asyncio
async def test_purchase_replacement_and_document_payment_guard(db):
    supplier = Supplier(name=uuid4().hex)
    item = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=3)
    db.add_all([supplier, item])
    await db.flush()
    document = PurchaseDocument(supplier_id=supplier.id, doc_number=uuid4().hex, purchase_date=date.today())
    db.add(document)
    await db.flush()
    original = await stock.create_purchase_record(supplier.id, str(item.id), 1, 240, "", "", "sac 40 kg", document.id, db=db)
    replacement = await stock.create_purchase_record(supplier.id, item.id, 10, 6, "", "", document_id=document.id, db=db)
    assert await stock.reverse_purchase(original, db=db)
    assert not await stock.reverse_purchase(original, db=db)
    await db.refresh(document)
    assert (item.stock_qty, item.avg_cost, document.total) == (20, Decimal("4.5"), 60)
    payment = SupplierPayment(supplier_id=supplier.id, purchase_document_id=document.id, amount=5, payment_date=date.today())
    db.add(payment)
    await db.flush()
    with pytest.raises(ConflictError):
        await stock.reverse_purchase(replacement, db=db)
    assert await db.get(Purchase, replacement) is not None
    await db.delete(payment)
    await db.flush()
    assert await stock.reverse_purchase(replacement, db=db)
    assert (item.stock_qty, item.avg_cost) == (10, 3)
    assert await db.get(PurchaseDocument, document.id) is None


@pytest.mark.asyncio
async def test_production_reversal_after_restock_restores_consumption_at_original_cost(db):
    raw = RawMaterial(name=uuid4().hex, stock_qty=20, avg_cost=4)
    product = FinishedProduct(name=uuid4().hex, stock_qty=0, avg_cost=3)
    db.add_all([raw, product])
    await db.flush()
    batch = ProductionBatch(finished_product_id=product.id, production_date=date.today(), output_quantity=5, production_cost=40)
    db.add(batch)
    await db.flush()
    db.add(ProductionBatchItem(batch_id=batch.id, raw_material_id=raw.id, quantity=10, unit_cost_snapshot=4, line_cost=40))
    for identifier, qty, cost, reference in [
        (product.id, 5, 40, -1), (-1, 5, 40, batch.id), (product.id, 6, 40, batch.id),
        (product.id, 5, -1, batch.id),
    ]:
        with pytest.raises(ValidationError):
            await stock.apply_finished_production(identifier, qty, cost, reference, db=db, batch=batch)
    assert not await stock.reverse_production(batch.id, db=db)
    assert await ledger(db, "finished", product) == []
    await stock.apply_raw_material_consumption(raw, 10, "production", batch.id, db=db)
    await stock.apply_finished_production(product, 5, 40, batch.id, db=db, batch=batch)
    assert (product.stock_qty, product.avg_cost) == (5, 8)
    with pytest.raises(ValidationError, match="stock"):
        await stock.apply_finished_production(product, 5, 40, batch.id, db=db, batch=batch)
    await stock.create_purchase_record(None, raw.id, 10, 10, "", "", db=db)
    assert (raw.stock_qty, raw.avg_cost) == (20, 7)
    for start, end in [(datetime.now(), date.today()), ("  ", "invalid"), (date.today().isoformat(), None)]:
        rows, count = await repository.list_production_batches(product.name, start, end, db=db)
        assert count == 1 and rows[0]["id"] == batch.id
    assert await stock.reverse_production(batch.id, db=db)
    assert (product.stock_qty, product.avg_cost) == (0, 3)
    assert (raw.stock_qty, raw.avg_cost) == (30, 6)
    assert (await ledger(db, "raw", raw))[-1] == ("reverse_production", 10, 20, 30)


@pytest.mark.asyncio
async def test_velocity_and_deletion_guards_follow_sales(db, monkeypatch):
    catalog = service.CatalogService(db)
    prefix = uuid4().hex
    for kind, remaining in [("raw", 10), ("finished", 10), ("finished", 5)]:
        model = RawMaterial if kind == "raw" else FinishedProduct
        item = model(name=f"{prefix}-{kind}-{remaining}", stock_qty=30 + remaining, avg_cost=1)
        db.add(item)
        await db.flush()
        await stock.create_sale_record(None, kind, item.id, 1, "sac 30 kg", 60, "", "", "", db=db)
        remove = catalog.delete_raw_material if kind == "raw" else catalog.delete_finished_product
        with pytest.raises(ValidationError, match="historiques"):
            await remove(item.id)
        repo = catalog.raw_repo if kind == "raw" else catalog.finished_repo
        with monkeypatch.context() as patch:
            patch.setattr(repo, "is_linked", AsyncMock(return_value=False))
            with pytest.raises(ValidationError, match="historiques"):
                async with db.begin_nested():
                    await remove(item.id)
    context = await catalog._build_catalog_context()
    monkeypatch.setattr(service, "async_cached_result", AsyncMock(return_value=context))
    result = await catalog.catalog_context({"kind": "obsolete", "q": prefix})
    assert result["catalog_filters"]["kind"] == "all"
    assert sorted((row["row_kind"], row["days_left"], row["autonomy_status"]) for row in result["all_products"]) == [
        ("finished", 5, "CRITICAL"), ("finished", 10, "WARNING"), ("raw", 10, "WARNING")
    ]
    monkeypatch.setattr(catalog.recipe_repo, "get_all_with_products", AsyncMock(return_value=[]))
    assert await catalog.load_saved_recipes() == []


@pytest.mark.asyncio
async def test_other_item_requires_description_and_preserves_unit_on_reversal(db):
    item = await db.scalar(select(RawMaterial).where(RawMaterial.name == stock.OTHER_OPERATION_NAME))
    if item is None:
        item = RawMaterial(name=stock.OTHER_OPERATION_NAME, stock_qty=0, avg_cost=0)
        db.add(item)
        await db.flush()
    before = item.stock_qty
    with pytest.raises(ValidationError, match="AUTRE"):
        await stock.create_purchase_record(None, item.id, 3, 5, "", "", db=db)
    with pytest.raises(ValidationError, match="AUTRE"):
        await stock.create_sale_record(None, "raw", item.id, 1, "kg", 6, "cash", "", "", db=db)
    purchase_id = await stock.create_purchase_record(None, item.id, 3, 5, "", "", "tonne", custom_item_name="Kit", db=db)
    _, sale_id = await stock.create_sale_record(
        None, "raw", item.id, 1, "tonne", 6, "cash", "", "", custom_item_name="Kit", db=db
    )
    assert item.stock_qty == before + 2
    assert await stock.reverse_sale("raw", sale_id, db=db)
    assert await stock.reverse_purchase(purchase_id, db=db)
    assert item.stock_qty == before
    await db.flush()
    units = await db.scalars(select(StockMovement.unit).where(
        StockMovement.item_kind == "raw", StockMovement.item_id == item.id
    ).order_by(StockMovement.id.desc()).limit(4))
    assert units.all() == [stock.OTHER_OPERATION_UNIT] * 4


@pytest.mark.asyncio
async def test_consumed_purchase_stays_until_sale_is_returned(db, monkeypatch):
    item = RawMaterial(name=uuid4().hex, stock_qty=0, avg_cost=2)
    db.add(item)
    await db.flush()
    purchase_id = await stock.create_purchase_record(None, item.id, 1, 4000, "", "", "ton", db=db)
    assert (item.stock_qty, item.avg_cost) == (1000, 4)
    with monkeypatch.context() as patch:
        def disconnected_state(key):
            if key == "user":
                raise LookupError("expired session")
            return None

        patch.setattr(stock, "get_state_value", disconnected_state)
        _, sale_id = await stock.create_sale_record(None, "raw", item.id, 5, "kg", 1, "cash", "", "", db=db)
    assert not await stock.reverse_purchase(purchase_id, db=db)
    assert (item.stock_qty, item.avg_cost) == (995, 4)
    assert await db.get(Purchase, purchase_id) is not None
    assert await db.scalar(select(StockMovement.created_by_username).where(
        StockMovement.item_id == item.id, StockMovement.item_kind == "raw", StockMovement.reason == "create_sale"
    )) == "system"
    assert await stock.reverse_sale("raw", sale_id, db=db)
    assert await stock.reverse_purchase(purchase_id, db=db)
    assert (item.stock_qty, item.avg_cost) == (0, 2)


@pytest.mark.asyncio
async def test_unassigned_legacy_purchase_cannot_be_cancelled(db, monkeypatch):
    orphan = Purchase(id=101, quantity=1, unit_price=10, total=10, purchase_date=date.today())
    monkeypatch.setattr(stock, "load_reversible_purchase", AsyncMock(return_value=orphan))
    assert not await stock.reverse_purchase(orphan.id, db=db)
    assert not db.deleted


@pytest.mark.asyncio
async def test_removing_paid_stock_leaves_free_restock_at_zero_cost(db):
    item = RawMaterial(name=uuid4().hex, stock_qty=0, avg_cost=0)
    db.add(item)
    await db.flush()
    paid = await stock.create_purchase_record(None, item.id, 10, 4, "", "", db=db)
    await stock.create_purchase_record(None, item.id, 10, 0, "", "", db=db)
    assert (item.stock_qty, item.avg_cost) == (20, 2)
    assert await stock.reverse_purchase(paid, db=db)
    assert (item.stock_qty, item.avg_cost) == (10, 0)


@pytest.mark.asyncio
async def test_rejected_trades_and_missing_references(db):
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    for kind in ("raw", "finished"):
        with pytest.raises(NotFoundError):
            await stock.create_purchase_record(None, kind, 2, 1, "", "", item_id=-1, db=db)
        with pytest.raises(NotFoundError):
            await stock.create_sale_record(None, kind, -1, 1, "kg", 1, "cash", "", "", db=db)
        with pytest.raises(ValidationError, match="client"):
            await stock.create_sale_record(None, kind, -1, 1, "kg", 1, "credit", "", "", db=db)
        with pytest.raises(ValidationError, match="futur"):
            await stock.create_sale_record(None, kind, -1, 1, "kg", 1, "cash", tomorrow, "", db=db)
    with pytest.raises(ValueError, match="introuvable"):
        await stock.apply_finished_production(-1, 1, 1, 1, db=db)
    with pytest.raises(ValueError, match="introuvable"):
        await stock.apply_raw_material_consumption(-1, 1, "production", 1, db=db)
    await stock.recalc_raw_material_avg_cost(-1, db=db)
    await stock.recalc_finished_product_avg_cost(-1, db=db)
    await stock.recalc_purchase_document_totals(None, db=db)
    await stock.recalc_sale_document_totals(None, db=db)


@pytest.mark.asyncio
async def test_failed_movement_rolls_back_purchase_and_stock(db, monkeypatch):
    item = RawMaterial(name=uuid4().hex, stock_qty=10, avg_cost=4)
    db.add(item)
    await db.flush()
    monkeypatch.setattr(repository, "insert_stock_movement", AsyncMock(side_effect=RuntimeError("ledger offline")))
    with pytest.raises(RuntimeError, match="ledger offline"):
        async with db.begin_nested():
            await stock.create_purchase_record(None, item.id, 10, 8, "", "", db=db)
    await db.refresh(item)
    assert (item.stock_qty, item.avg_cost) == (10, 4)
    assert await db.scalar(select(Purchase).where(Purchase.raw_material_id == item.id)) is None


@pytest.mark.asyncio
async def test_search_provider_errors_leave_outer_transaction_usable(db, monkeypatch):
    execute = db.execute

    async def fail_query(statement):
        return await execute(text("SELECT 1 / 0"))

    failing = AsyncMock(side_effect=fail_query)
    monkeypatch.setattr(db, "execute", failing)
    results = [{"title": "prior result"}]
    await search_web._search_numeric_matches(db, "NaN", results)
    failing.assert_not_awaited()
    await search_web._search_numeric_matches(db, "125", results)
    await search_web._search_date_matches(db, "2025-01-15", results)
    await search_web._search_text_matches(db, "%grain%", results)
    assert failing.await_count == 15
    assert results == [{"title": "prior result"}]
    assert (await execute(text("SELECT 1"))).scalar_one() == 1


@pytest.mark.parametrize("kind,model,preset,edit", [
    ("raw", RawMaterial, "Orge", service.raw_material_edit_context),
    ("finished", FinishedProduct, "Aliment Finition", service.product_edit_context),
])
def test_catalog_edit_name_round_trip(kind, model, preset, edit):
    for name, display in [(preset, preset), ("Autre : Mélange", "Mélange")]:
        assert edit(model(name=name))["custom_name_value"] == display
        expected = preset if name == preset else "autre: Mélange"
        assert service.resolve_name_from_form({"kind": kind, "name": display}) == expected


def test_recipe_and_catalog_input_validation():
    recipe = schemas.RecipeCreateSchema(
        name=" Mix ", finished_product_id=1, items=[{"raw_material_id": 1, "quantity": "1,25"}]
    )
    assert recipe.name == "Mix" and recipe.items[0].quantity == Decimal("1.25")
    with pytest.raises(ValueError, match="quantité"):
        schemas.RecipeItemSchema(raw_material_id=1, quantity=0)
    with pytest.raises(ValueError, match="vide"):
        schemas.RecipeCreateSchema(name=" ", finished_product_id=1)
    for schema in (schemas.RawMaterialCreateSchema, schemas.FinishedProductCreateSchema, schemas.SupplierCreateSchema):
        with pytest.raises(ValueError, match="vide"):
            schema(name=" ")
    for schema in (schemas.RawMaterialCreateSchema, schemas.FinishedProductCreateSchema):
        with pytest.raises(ValueError, match="vide"):
            schema(name="Mix", unit=" ")
        for cost in ("NaN", "1e13"):
            with pytest.raises(ValueError):
                schema(name="Mix", avg_cost=cost)
    assert stock.unit_price_to_kg(7, None) == 7
    with pytest.raises(ValidationError, match="précision"):
        stock.qty_to_kg("0.00001", "kg")
    for qty, price in [("oops", 1), (0, 1), (1, "Infinity"), (1, "1.0000001")]:
        with pytest.raises(ValidationError):
            stock.trade_values(qty, price)
