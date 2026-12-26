import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.models import SupplierPayment
from app.core.uow import unit_of_work


pytestmark = pytest.mark.integration


@pytest.mark.parametrize("resource", ["finished-products", "raw-materials"])
@pytest.mark.parametrize("field,value", [
    ("sale_price", "1.235"), ("avg_cost", "3,45678"), ("stock_qty", "2.00001"), ("stock_qty", True),
])
def test_catalog_rejects_lossy_numbers_on_create_and_edit(erp_client, resource, field, value):
    collection = "/api/v1/" + resource
    valid = {"name": uuid4().hex, "unit": "kg", "stock_qty": "1.0001", "avg_cost": "3.1234", "sale_price": "5.21"}
    invalid = {**valid, field: value}
    response = erp_client.post(collection, json=invalid)
    if response.status_code == 201:
        erp_client.delete(f"{collection}/{response.json()['data']['id']}")
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["loc"] == ["body", field]
    original = erp_client.post(collection, json=valid)
    assert original.status_code == 201
    endpoint = f"{collection}/{original.json()['data']['id']}"
    try:
        assert erp_client.put(endpoint, json=invalid).status_code == 422
        assert Decimal(str(erp_client.get(endpoint).json()["data"][field])) == Decimal(valid[field])
    finally:
        assert erp_client.delete(endpoint).status_code == 200


@pytest.mark.parametrize("resource", ["finished-products", "raw-materials"])
def test_rename_keeps_inventory_until_explicit_change(erp_client, resource):
    collection = "/api/v1/" + resource
    name = uuid4().hex
    payload = {"name": name, "unit": "kg", "stock_qty": "12.5", "sale_price": "9.50", "avg_cost": "3.4567"}
    if resource == "raw-materials":
        payload["alert_threshold"] = "2"
    created = erp_client.post(collection, json=payload)
    assert created.status_code == 201, created.text
    identifier = created.json()["data"]["id"]
    endpoint = f"{collection}/{identifier}"
    try:
        renamed = erp_client.put(endpoint, json={"name": name + " bis", "unit": "kg"})
        assert renamed.status_code == 200
        detail = erp_client.get(endpoint).json()["data"]
        assert detail["name"] == name + " bis"
        for field in payload.keys() - {"name", "unit"}:
            assert Decimal(str(detail[field])) == Decimal(payload[field]), field
        results = erp_client.get(collection, params={"q": name}).json()["data"]
        assert [row["id"] for row in results] == [identifier]
        changed = erp_client.put(endpoint, json={"name": name, "unit": "kg", "sale_price": 0})
        assert changed.status_code == 200
        assert changed.json()["data"]["sale_price"] == 0
        assert changed.json()["data"]["stock_qty"] == 12.5
    finally:
        assert erp_client.delete(endpoint).status_code == 200
    assert erp_client.get(endpoint).status_code == 404
    assert erp_client.delete(endpoint).status_code == 404


def test_supplier_rename_preserves_contact_and_payment_blocks_deletion(erp_client):
    name = uuid4().hex
    collection = "/api/v1/suppliers"
    created = erp_client.post(collection, json={"name": name, "address": "Alger", "notes": "Fournisseur local"})
    assert created.status_code == 201
    identifier = created.json()["data"]["id"]
    endpoint = f"{collection}/{identifier}"

    async def record_payment():
        async with unit_of_work() as session:
            session.add(SupplierPayment(supplier_id=identifier, payment_date=date.today(), amount=15))

    async def remove_payment():
        async with unit_of_work() as session:
            await session.execute(delete(SupplierPayment).where(SupplierPayment.supplier_id == identifier))

    try:
        assert erp_client.put(endpoint, json={"name": name + " bis"}).status_code == 200
        detail = erp_client.get(endpoint).json()["data"]
        assert detail["address"] == "Alger"
        assert detail["notes"] == "Fournisseur local"
        assert detail["name"] == name + " bis"
        erp_client.portal.call(record_payment)
        assert erp_client.delete(endpoint).status_code == 409
        assert erp_client.get(endpoint).status_code == 200
    finally:
        erp_client.portal.call(remove_payment)
        assert erp_client.delete(endpoint).status_code == 200
    assert erp_client.get(endpoint).status_code == 404


def test_supplier_web_form_and_api_use_same_record(erp_client):
    name = uuid4().hex
    page = erp_client.get("/contacts/suppliers/new", follow_redirects=True)
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    form = {"csrf_token": token, "name": name, "address": "Oran"}
    assert erp_client.post("/contacts/suppliers/new", data=form).status_code == 303
    rows = erp_client.get("/api/v1/suppliers", params={"q": name}).json()["data"]
    supplier, = [row for row in rows if row["name"] == name]
    identifier = supplier["id"]
    path = f"/contacts/suppliers/{identifier}"
    try:
        assert name in erp_client.get(path).text
        assert "Oran" in erp_client.get(path + "/edit").text
        response = erp_client.post(path + "/edit", data={**form, "address": "Alger"})
        assert response.status_code == 303
        assert erp_client.get(f"/api/v1/suppliers/{identifier}").json()["data"]["address"] == "Alger"
    finally:
        assert erp_client.post(path + "/delete", data=form).status_code == 303
    assert erp_client.get(f"/api/v1/suppliers/{identifier}").status_code == 404
