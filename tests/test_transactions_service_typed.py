import pytest
from app.modules.accounting.service import transactions_context


@pytest.mark.asyncio
@pytest.mark.integration
async def test_custom_designations_are_searchable_in_purchase_and_sale_history():
    from datetime import date
    from uuid import uuid4
    from app.core.async_db import get_async_sessionmaker
    from app.core.models import Purchase, RawMaterial, RawSale

    marker = "Transport " + uuid4().hex
    async with get_async_sessionmaker()() as session:
        material = RawMaterial(name=uuid4().hex)
        session.add(material)
        await session.flush()
        line = dict(raw_material_id=material.id, custom_item_name=marker, quantity=2, unit="unite",
                    unit_price=10, total=20)
        session.add(Purchase(**line, purchase_date=date.today()))
        session.add(RawSale(**line, sale_date=date.today(), sale_type="cash", amount_paid=20))
        await session.flush()
        result = await transactions_context(filter_name=marker, db=session)
        rows = result["transactions"]
        assert len(rows) == 2
        assert {row["tx_type"] for row in rows} == {"Achat", "Vente"}
        assert all(row["designation"] == marker and row["total"] == 20 for row in rows)


@pytest.mark.asyncio
async def test_transactions_context_all():
    ctx = await transactions_context(filter_type="all")
    assert "transactions" in ctx
    assert "pagination" in ctx
    assert ctx["filter_type"] == "all"
    assert isinstance(ctx["transactions"], list)


@pytest.mark.asyncio
async def test_transactions_context_filters():
    # Filter purchase
    p_ctx = await transactions_context(filter_type="purchase", filter_name="test", filter_date="2026-05-01")
    assert p_ctx["filter_type"] == "purchase"
    assert p_ctx["filter_name"] == "test"
    assert p_ctx["filter_date"] == "2026-05-01"

    # Filter sale
    s_ctx = await transactions_context(filter_type="sale", filter_operation="vente")
    assert s_ctx["filter_type"] == "sale"

    # Filter payment
    pay_ctx = await transactions_context(filter_type="payment", filter_name="client")
    assert pay_ctx["filter_type"] == "payment"


@pytest.mark.asyncio
async def test_transactions_context_empty_type():
    ctx = await transactions_context(filter_type="unknown")
    assert ctx["transactions"] == []
    assert ctx["pagination"]["total"] == 0
