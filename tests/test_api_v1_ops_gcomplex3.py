"""Deep PostgreSQL integration tests for api/v1 purchases, production, and sales routers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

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
    SavedRecipe,
    SavedRecipeItem,
    StockMovement,
    Supplier,
)
from app.core.uow import unit_of_work


pytestmark = pytest.mark.integration


def test_api_v1_purchases_full_lifecycle(erp_client):
    marker = f"Apip{uuid4().hex[:6]}"

    async def seed():
        async with unit_of_work() as session:
            sup = Supplier(name=marker)
            raw1 = RawMaterial(name=f"{marker}-R1", unit="kg", stock_qty=10, avg_cost=5)
            raw2 = RawMaterial(name=f"{marker}-R2", unit="kg", stock_qty=10, avg_cost=8)
            session.add_all([sup, raw1, raw2])
            await session.flush()
            return sup.id, raw1.id, raw2.id

    sid, r1, r2 = erp_client.portal.call(seed)
    try:
        # 404 checks
        assert erp_client.get("/api/v1/purchases/99999999").status_code == 404
        assert erp_client.get("/api/v1/purchase-documents/99999999").status_code == 404

        # Single-line create -> list -> get -> put (invalid + upgrade to multi-line doc) -> delete
        c_line = erp_client.post(
            "/api/v1/purchases",
            json={
                "supplier_id": sid,
                "purchase_date": date.today().isoformat(),
                "notes": marker,
                "lines": [{"raw_material_id": f"raw:{r1}", "quantity": 2, "unit": "kg", "unit_price": 6}],
            },
        )
        assert c_line.status_code == 201
        pur_id = c_line.json()["data"]["purchase"]["id"]

        assert erp_client.get(f"/api/v1/purchases?q={marker}").status_code == 200
        assert erp_client.get(f"/api/v1/purchases/{pur_id}").status_code == 200
        assert erp_client.put(f"/api/v1/purchases/{pur_id}", json={"lines": []}).status_code == 400

        # Upgrade single-line purchase to 2-line document via PUT
        up_doc = erp_client.put(
            f"/api/v1/purchases/{pur_id}",
            json={
                "supplier_id": sid,
                "purchase_date": date.today().isoformat(),
                "notes": f"{marker}-DOC",
                "lines": [
                    {"raw_material_id": f"raw:{r1}", "quantity": 1, "unit": "kg", "unit_price": 6},
                    {"raw_material_id": f"raw:{r2}", "quantity": 2, "unit": "kg", "unit_price": 9},
                ],
            },
        )
        assert up_doc.status_code == 200 and up_doc.json()["data"]["mode"] == "document"
        doc_id = up_doc.json()["data"]["document_id"]

        # GET document & invalid PUT & valid PUT
        doc_get = erp_client.get(f"/api/v1/purchase-documents/{doc_id}")
        assert doc_get.status_code == 200

        async def get_doc_line():
            async with unit_of_work() as session:
                return (await session.execute(select(Purchase.id).where(Purchase.document_id == doc_id))).scalars().first()

        line_in_doc = erp_client.portal.call(get_doc_line)
        assert erp_client.put(f"/api/v1/purchases/{line_in_doc}", json={}).status_code == 409
        assert erp_client.put(f"/api/v1/purchase-documents/{doc_id}", json={"lines": []}).status_code == 400
        assert erp_client.put(
            f"/api/v1/purchase-documents/{doc_id}",
            json={
                "supplier_id": sid,
                "purchase_date": date.today().isoformat(),
                "notes": f"{marker}-DOC2",
                "lines": [
                    {"raw_material_id": f"raw:{r1}", "quantity": 2, "unit": "kg", "unit_price": 7},
                    {"raw_material_id": f"raw:{r2}", "quantity": 1, "unit": "kg", "unit_price": 10},
                ],
            },
        ).status_code == 200

        # Direct multi-line create
        c_doc = erp_client.post(
            "/api/v1/purchases",
            json={
                "supplier_id": sid,
                "purchase_date": date.today().isoformat(),
                "notes": f"{marker}-MULTI",
                "lines": [
                    {"raw_material_id": f"raw:{r1}", "quantity": 1, "unit": "kg", "unit_price": 5},
                    {"raw_material_id": f"raw:{r2}", "quantity": 1, "unit": "kg", "unit_price": 8},
                ],
            },
        )
        assert c_doc.status_code == 201 and c_doc.json()["data"]["mode"] == "document"

        # Single-line create + DELETE
        c_del = erp_client.post(
            "/api/v1/purchases",
            json={
                "supplier_id": sid,
                "purchase_date": date.today().isoformat(),
                "notes": f"{marker}-DEL",
                "lines": [{"raw_material_id": f"raw:{r1}", "quantity": 1, "unit": "kg", "unit_price": 5}],
            },
        )
        del_id = c_del.json()["data"]["purchase"]["id"]
        assert erp_client.delete(f"/api/v1/purchases/{del_id}").status_code == 200
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                await session.execute(delete(Purchase).where(Purchase.supplier_id == sid))
                await session.execute(delete(PurchaseDocument).where(PurchaseDocument.supplier_id == sid))
                await session.execute(
                    delete(StockMovement).where(
                        StockMovement.item_kind == "raw", StockMovement.item_id.in_([r1, r2])
                    )
                )
                await session.execute(delete(RawMaterial).where(RawMaterial.id.in_([r1, r2])))
                await session.execute(delete(Supplier).where(Supplier.id == sid))

        erp_client.portal.call(cleanup)


def test_api_v1_production_full_lifecycle(erp_client):
    marker = f"Apipr{uuid4().hex[:6]}"

    async def seed():
        async with unit_of_work() as session:
            raw = RawMaterial(name=f"{marker}-RAW", unit="kg", stock_qty=100, avg_cost=10)
            prod = FinishedProduct(name=f"{marker}-PRD", stock_qty=0, avg_cost=0)
            session.add_all([raw, prod])
            await session.flush()
            return raw.id, prod.id

    rid, pid = erp_client.portal.call(seed)
    created_batch_ids: list[int] = []
    created_recipe_ids: list[int] = []
    try:
        assert erp_client.get("/api/v1/production-batches").status_code == 200
        assert erp_client.get("/api/v1/production-batches/99999999").status_code == 404
        assert erp_client.delete("/api/v1/production-batches/99999999").status_code == 404
        assert erp_client.get("/api/v1/recipes").status_code == 200
        assert erp_client.get("/api/v1/recipes/99999999").status_code == 404

        # Invalid quantity -> 400
        bad = erp_client.post(
            "/api/v1/production-batches",
            json={
                "finished_product_id": pid,
                "output_quantity": 5,
                "production_date": date.today().isoformat(),
                "save_recipe": False,
                "items": [{"raw_material_id": rid, "quantity": 9999}],
            },
        )
        assert bad.status_code in (400, 409, 422)

        # Valid batch + save recipe
        ok = erp_client.post(
            "/api/v1/production-batches",
            json={
                "finished_product_id": pid,
                "output_quantity": 5,
                "production_date": date.today().isoformat(),
                "notes": marker,
                "save_recipe": True,
                "recipe_name": f"{marker}-REC",
                "items": [{"raw_material_id": rid, "quantity": 5}],
            },
        )
        assert ok.status_code == 201, ok.text
        batch_id = ok.json()["data"]["batch"]["id"]
        recipe_id = ok.json()["data"]["recipe_id"]
        created_batch_ids.append(batch_id)
        if recipe_id:
            created_recipe_ids.append(recipe_id)
            assert erp_client.get(f"/api/v1/recipes/{recipe_id}").status_code == 200

        detail = erp_client.get(f"/api/v1/production-batches/{batch_id}")
        assert detail.status_code == 200 and len(detail.json()["data"]["items"]) == 1

        assert erp_client.delete(f"/api/v1/production-batches/{batch_id}").status_code == 200
        created_batch_ids.remove(batch_id)
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                if created_batch_ids:
                    await session.execute(
                        delete(ProductionBatchItem).where(ProductionBatchItem.batch_id.in_(created_batch_ids))
                    )
                    await session.execute(delete(ProductionBatch).where(ProductionBatch.id.in_(created_batch_ids)))
                if created_recipe_ids:
                    await session.execute(
                        delete(SavedRecipeItem).where(SavedRecipeItem.recipe_id.in_(created_recipe_ids))
                    )
                    await session.execute(delete(SavedRecipe).where(SavedRecipe.id.in_(created_recipe_ids)))
                await session.execute(
                    delete(StockMovement).where(
                        ((StockMovement.item_kind == "finished") & (StockMovement.item_id == pid))
                        | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == rid))
                    )
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == pid))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == rid))

        erp_client.portal.call(cleanup)


def test_api_v1_sales_full_lifecycle(erp_client):
    marker = f"Apis{uuid4().hex[:6]}"

    async def seed():
        async with unit_of_work() as session:
            client = Client(name=marker)
            prod = FinishedProduct(name=f"{marker}-FP", stock_qty=50, avg_cost=10, sale_price=Decimal("20"))
            raw = RawMaterial(name=f"{marker}-RM", unit="kg", stock_qty=50, avg_cost=5, sale_price=Decimal("10"))
            session.add_all([client, prod, raw])
            await session.flush()
            return client.id, prod.id, raw.id

    cid, pid, rid = erp_client.portal.call(seed)
    try:
        assert erp_client.get("/api/v1/sellable-items").status_code == 200
        assert erp_client.get(f"/api/v1/recent-operations?q={marker}").status_code == 200
        assert erp_client.get("/api/v1/sales/finished/99999999").status_code == 404
        assert erp_client.get("/api/v1/sale-documents/99999999").status_code == 404

        # Single-line sale -> GET -> invalid PUT -> upgrade to document -> PUT document -> DELETE
        c_sale = erp_client.post(
            "/api/v1/sales",
            json={
                "client_id": cid,
                "sale_type": "credit",
                "sale_date": date.today().isoformat(),
                "notes": marker,
                "lines": [{"item_key": f"finished:{pid}", "quantity": 1, "unit": "kg", "unit_price": 25}],
            },
        )
        assert c_sale.status_code == 201
        sale_id = c_sale.json()["data"]["sale"]["id"]

        assert erp_client.get(f"/api/v1/sales?q={marker}").status_code == 200
        assert erp_client.get(f"/api/v1/sales/finished/{sale_id}").status_code == 200
        assert erp_client.put(f"/api/v1/sales/finished/{sale_id}", json={"lines": []}).status_code == 400

        up_doc = erp_client.put(
            f"/api/v1/sales/finished/{sale_id}",
            json={
                "client_id": cid,
                "sale_type": "credit",
                "sale_date": date.today().isoformat(),
                "notes": f"{marker}-DOC",
                "lines": [
                    {"item_key": f"finished:{pid}", "quantity": 1, "unit": "kg", "unit_price": 25},
                    {"item_key": f"raw:{rid}", "quantity": 1, "unit": "kg", "unit_price": 12},
                ],
            },
        )
        assert up_doc.status_code == 200 and up_doc.json()["data"]["mode"] == "document"
        doc_id = up_doc.json()["data"]["document_id"]

        doc_get = erp_client.get(f"/api/v1/sale-documents/{doc_id}")
        assert doc_get.status_code == 200

        async def get_sale_doc_line():
            async with unit_of_work() as session:
                return (await session.execute(select(Sale.id).where(Sale.document_id == doc_id))).scalars().first()

        doc_line_id = erp_client.portal.call(get_sale_doc_line)
        assert erp_client.put(f"/api/v1/sales/finished/{doc_line_id}", json={}).status_code == 409
        assert erp_client.put(f"/api/v1/sale-documents/{doc_id}", json={"lines": []}).status_code == 400
        assert erp_client.put(
            f"/api/v1/sale-documents/{doc_id}",
            json={
                "client_id": cid,
                "sale_type": "credit",
                "sale_date": date.today().isoformat(),
                "notes": f"{marker}-DOC2",
                "lines": [
                    {"item_key": f"finished:{pid}", "quantity": 2, "unit": "kg", "unit_price": 25},
                    {"item_key": f"raw:{rid}", "quantity": 1, "unit": "kg", "unit_price": 15},
                ],
            },
        ).status_code == 200

        # Direct multi-line create
        c_multi = erp_client.post(
            "/api/v1/sales",
            json={
                "client_id": cid,
                "sale_type": "cash",
                "sale_date": date.today().isoformat(),
                "notes": f"{marker}-MULTI",
                "lines": [
                    {"item_key": f"finished:{pid}", "quantity": 1, "unit": "kg", "unit_price": 20},
                    {"item_key": f"raw:{rid}", "quantity": 1, "unit": "kg", "unit_price": 10},
                ],
            },
        )
        assert c_multi.status_code == 201 and c_multi.json()["data"]["mode"] == "document"

        # Single-line create + DELETE
        c_del = erp_client.post(
            "/api/v1/sales",
            json={
                "client_id": cid,
                "sale_type": "cash",
                "sale_date": date.today().isoformat(),
                "notes": f"{marker}-DEL",
                "lines": [{"item_key": f"finished:{pid}", "quantity": 1, "unit": "kg", "unit_price": 20}],
            },
        )
        del_id = c_del.json()["data"]["sale"]["id"]
        assert erp_client.delete(f"/api/v1/sales/finished/{del_id}").status_code == 200
    finally:
        async def cleanup():
            async with unit_of_work() as session:
                await session.execute(delete(Payment).where(Payment.client_id == cid))
                await session.execute(delete(Sale).where(Sale.client_id == cid))
                await session.execute(delete(RawSale).where(RawSale.client_id == cid))
                await session.execute(delete(SaleDocument).where(SaleDocument.client_id == cid))
                await session.execute(
                    delete(StockMovement).where(
                        ((StockMovement.item_kind == "finished") & (StockMovement.item_id == pid))
                        | ((StockMovement.item_kind == "raw") & (StockMovement.item_id == rid))
                    )
                )
                await session.execute(delete(FinishedProduct).where(FinishedProduct.id == pid))
                await session.execute(delete(RawMaterial).where(RawMaterial.id == rid))
                await session.execute(delete(Client).where(Client.id == cid))

        erp_client.portal.call(cleanup)
