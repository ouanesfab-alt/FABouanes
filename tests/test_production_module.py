# -*- coding: utf-8 -*-
"""
Tests fonctionnels et unitaires pour le module Production (Lot 3).
"""
from __future__ import annotations

import pytest
from app.modules.production.repository import (
    list_production_page_context,
    production_form_context,
)
from app.modules.production.service import (
    new_production_context,
)
from app.modules.production.web import parse_production_form


@pytest.mark.asyncio
async def test_production_repository_and_service_contexts():
    """Vérifie la récupération des contextes de production et formulaires."""
    from unittest.mock import patch, MagicMock, AsyncMock


    mock_scalars = MagicMock()
    mock_scalars.all.return_value = []
    mock_res = MagicMock()
    mock_res.scalars.return_value = mock_scalars
    mock_res.fetchall.return_value = []
    mock_res.scalar.return_value = 0

    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=mock_res)

    with patch("app.modules.production.repository.get_async_sessionmaker") as mock_sm:
        mock_sm.return_value.return_value.__aenter__.return_value = mock_session

        form_ctx = await production_form_context()
        assert isinstance(form_ctx, dict)
        assert "raw_materials" in form_ctx
        assert "products" in form_ctx
        assert "recipes" in form_ctx

        new_ctx = await new_production_context()
        assert "raw_materials" in new_ctx

        list_ctx = await list_production_page_context({"page": "1", "q": ""})
        assert "productions" in list_ctx
        assert "pagination" in list_ctx



def test_parse_production_form_helper():
    """Vérifie le parsing des formulaires HTML de production."""
    class DummyForm(dict):
        def getlist(self, key):
            if key == "raw_material_id[]":
                return ["1", "2"]
            if key == "quantity[]":
                return ["10.5", "5.0"]
            return []

    form_data = DummyForm({
        "finished_product_id": "5",
        "output_quantity": "100.0",
        "production_date": "2026-07-31",
        "notes": "Test production lot 3",
    })

    parsed = parse_production_form(form_data)
    assert parsed["finished_product_id"] == 5
    assert parsed["output_quantity"] == 100.0
    assert parsed["production_date"] == "2026-07-31"
    assert len(parsed["items"]) == 2
    assert parsed["items"][0]["raw_material_id"] == 1
    assert parsed["items"][0]["quantity"] == 10.5


@pytest.mark.asyncio
@pytest.mark.integration
async def test_production_yield_and_shrinkage_calculation():
    from decimal import Decimal
    from uuid import uuid4
    from app.core.models import FinishedProduct, ProductionBatch, RawMaterial
    from app.core.uow import unit_of_work
    from app.modules.production.service import _create_production_from_form_impl

    async with unit_of_work(auto_commit=False) as session:
        product = FinishedProduct(name=uuid4().hex, stock_qty=500, avg_cost=40)
        maize = RawMaterial(name=uuid4().hex, stock_qty=600, avg_cost=30)
        soy = RawMaterial(name=uuid4().hex, stock_qty=400, avg_cost=50)
        session.add_all([product, maize, soy])
        await session.flush()
        result = await _create_production_from_form_impl({
            "finished_product_id": product.id, "output_quantity": "980", "save_recipe": "0",
            "raw_material_id[]": [maize.id, soy.id], "quantity[]": ["600", "400"],
        }, session)
        batch = await session.get(ProductionBatch, result["batch_id"])
        assert result["total_raw_quantity"] == batch.total_raw_quantity == Decimal("1000")
        assert result["waste_quantity"] == batch.waste_quantity == Decimal("20")
        assert result["yield_rate"] == batch.yield_rate == Decimal("98.00")
        assert batch.production_cost == 38000
        assert maize.stock_qty == soy.stock_qty == 0
        assert product.stock_qty == 1480

