import asyncio
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.core.database import get_database_engine
from app.core.config import settings
from app.core.idempotency import check_idempotency
from app.infra.worker import enqueue_background_task, execute_job, process_offline_staging_task


pytestmark = pytest.mark.integration


@pytest.fixture
def database():
    return get_database_engine(settings.database_url)


@pytest.fixture
def advance(erp_client, database):
    marker = uuid4().hex
    response = erp_client.post("/api/v1/clients", json={"name": marker})
    assert response.status_code == 201
    client_id = response.json()["data"]["id"]
    try:
        yield {
            "type": "create_payment",
            "mutation_id": marker,
            "payload": {"client_id": client_id, "payment_type": "avance", "amount": "25.50", "notes": marker},
        }
    finally:
        with database.begin() as cleanup:
            cleanup.execute(text(
                "DELETE FROM idempotent_requests WHERE response_json::jsonb->'content'->>'mutation_id' IN (:key, :retry)"
            ), {"key": marker, "retry": marker + "-retry"})
            cleanup.execute(text("DELETE FROM payments WHERE client_id=:client"), {"client": client_id})
            cleanup.execute(text("DELETE FROM clients WHERE id=:client"), {"client": client_id})


def assert_one_advance(database, advance, payment_id):
    with database.connect() as observer:
        rows = observer.execute(text(
            "SELECT id, amount, payment_type FROM payments WHERE client_id=:client"
        ), {"client": advance["payload"]["client_id"]}).all()
        assert rows == [(payment_id, 25.50, "avance")]


def stage(erp_client, operation):
    with patch("app.api.v1.offline.enqueue_background_task"):
        response = erp_client.post("/api/mobile/v1/offline/sync/bulk",
                                   json={"staging": True, "operations": [operation]})
    assert response.status_code == 200
    result, = response.json()["results"]
    return result


def run_worker(erp_client):
    with patch("app.infra.worker.update_task_progress"):
        return erp_client.portal.call(process_offline_staging_task, {})


def test_staging_and_job_are_committed_together(erp_client, database, advance):
    endpoint = "/api/mobile/v1/offline/sync/bulk"
    body = {"staging": True, "operations": [advance]}
    params = {"key": advance["mutation_id"]}
    jobs = []

    async def record_job(*args, **kwargs):
        job = await enqueue_background_task(*args, **kwargs)
        jobs.append(int(job))
        return job

    try:
        with patch("app.api.v1.offline.enqueue_background_task", side_effect=HTTPException(503)):
            assert erp_client.post(endpoint, json=body).status_code == 503
        with database.connect() as observer:
            assert observer.scalar(text(
                "SELECT count(*) FROM offline_payments_staging WHERE idempotency_key=:key"
            ), params) == 0
        with patch("app.api.v1.offline.enqueue_background_task", record_job):
            assert erp_client.post(endpoint, json=body).json()["results"][0]["status"] == "staged"
        job_id, = jobs
        query = text("SELECT task_name, payload, status FROM background_jobs WHERE id=:job")
        with database.connect() as observer:
            job = observer.execute(query, {"job": job_id}).one()
            assert job.status == "pending" and job.task_name == "process_offline_staging_task"
        with patch("app.infra.worker.update_task_progress"):
            erp_client.portal.call(execute_job, job_id, job.task_name, job.payload)
        with database.connect() as observer:
            assert observer.execute(query, {"job": job_id}).one().status == "completed"
        replay = stage(erp_client, advance)
        assert replay["status"] == "synced"
        assert_one_advance(database, advance, replay["response"]["id"])
    finally:
        with database.begin() as cleanup:
            cleanup.execute(text("DELETE FROM offline_payments_staging WHERE idempotency_key=:key"), params)
            for job_id in jobs:
                cleanup.execute(text("DELETE FROM background_jobs WHERE id=:job"), {"job": job_id})


@pytest.mark.parametrize("interrupt", [False, True])
def test_staged_payment_receipt_and_recovery(erp_client, database, advance, interrupt):
    params = {"key": advance["mutation_id"], "client": advance["payload"]["client_id"]}
    try:
        assert stage(erp_client, advance)["status"] == "staged"
        if interrupt:
            with patch("app.core.idempotency.save_idempotency", side_effect=RuntimeError("receipt unavailable")) as save:
                assert run_worker(erp_client) == 0
            save.assert_awaited_once()
            with database.connect() as observer:
                assert observer.scalar(text("SELECT count(*) FROM payments WHERE client_id=:client"), params) == 0
                assert observer.scalar(text(
                    "SELECT status FROM offline_payments_staging WHERE idempotency_key=:key"
                ), params) == "failed"
            assert stage(erp_client, advance)["status"] == "staged"
        assert run_worker(erp_client) == 1
        replay = stage(erp_client, advance)
        assert replay["status"] == "synced"
        receipt = replay["response"]
        assert receipt["mutation_id"] == params["key"]
        assert receipt["payment_type"] == "avance"
        direct = erp_client.post("/api/mobile/v1/offline/sync", json=advance)
        assert direct.status_code == 200 and direct.json() == receipt
        assert run_worker(erp_client) == 0
        assert_one_advance(database, advance, receipt["id"])
    finally:
        with database.begin() as cleanup:
            cleanup.execute(text("DELETE FROM offline_payments_staging WHERE idempotency_key=:key"), params)
            cleanup.execute(text("DELETE FROM idempotent_requests WHERE key=:key"), params)


def test_payment_activity_only_after_receipt_commit(erp_client, database, advance):
    endpoint = "/api/mobile/v1/offline/sync"
    client_id = advance["payload"]["client_id"]

    def activity():
        with database.connect() as observer:
            return observer.scalars(text(
                "SELECT entity_id FROM activity_logs WHERE action='create_payment' "
                "AND entity_type='payment' AND details LIKE :client"
            ), {"client": f"client #{client_id} %"}).all()

    assert activity() == []
    with patch("app.api.v1.offline.save_idempotency", side_effect=RuntimeError("receipt unavailable")) as receipt:
        failure = erp_client.post(endpoint, json=advance)
    receipt.assert_awaited_once()
    assert failure.status_code == 500
    with database.connect() as observer:
        assert observer.scalar(text("SELECT count(*) FROM payments WHERE client_id=:client"), {"client": client_id}) == 0
    assert activity() == []
    checked_out = database.pool.checkedout()
    retry = erp_client.post(endpoint, json=advance)
    assert retry.status_code == 200
    assert database.pool.checkedout() == checked_out
    assert activity() == [retry.json()["id"]]
    assert_one_advance(database, advance, retry.json()["id"])


def test_identical_advance_with_new_key_is_rejected(erp_client, database, advance):
    endpoint = "/api/mobile/v1/offline/sync"
    first = erp_client.post(endpoint, json=advance)
    assert first.status_code == 200
    duplicate = erp_client.post(endpoint, json={**advance, "mutation_id": advance["mutation_id"] + "-retry"})
    assert duplicate.status_code == 422
    assert "paiement identique" in duplicate.text
    assert_one_advance(database, advance, first.json()["id"])


@pytest.mark.parametrize("bulk", [False, True])
def test_parallel_payment_returns_same_receipt(erp_client, database, advance, bulk):
    endpoint = "/api/mobile/v1/offline/sync"
    ready = asyncio.Event()
    arrivals = 0

    async def simultaneous_lookup(*args, **kwargs):
        nonlocal arrivals
        arrivals += 1
        if arrivals == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=5)
        return await check_idempotency(*args, **kwargs)

    async def send_payments():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=erp_client.app),
            base_url=erp_client.base_url,
            headers=erp_client.headers,
            cookies=erp_client.cookies,
        ) as client:
            return await asyncio.wait_for(asyncio.gather(
                client.post(endpoint, json=advance),
                client.post(endpoint + ("/bulk" if bulk else ""), json={"operations": [advance]} if bulk else advance),
            ), timeout=12)

    with patch("app.api.v1.offline.check_idempotency", simultaneous_lookup):
        first, second = erp_client.portal.call(send_payments)
    assert arrivals == 2
    assert first.status_code == second.status_code == 200
    receipt = second.json()
    if bulk:
        result, = receipt["results"]
        assert result["status"] == "synced"
        receipt = result["response"]
    assert receipt == first.json()
    assert receipt["mutation_id"] == advance["mutation_id"]
    assert_one_advance(database, advance, receipt["id"])


def test_customer_creation_and_duplicate_are_distinct(erp_client, database):
    name = "QA-" + uuid4().hex
    try:
        response = erp_client.post("/api/v1/clients", json={"name": name})
        assert response.status_code == 201
        created = response.json()["data"]
        assert created["name"] == name
        duplicate = erp_client.post("/api/v1/clients", json={"name": name})
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "conflict"
        with database.connect() as observer:
            assert observer.scalars(text("SELECT id FROM clients WHERE name=:name"), {"name": name}).all() == [created["id"]]
    finally:
        with database.begin() as cleanup:
            cleanup.execute(text("DELETE FROM clients WHERE name=:name"), {"name": name})


@pytest.mark.parametrize("operation, deferred", [("create_purchase", False), ("create_sale", False), ("create_sale", True)])
@pytest.mark.parametrize("line_count", [1, 2])
def test_interruption_before_sync_receipt_and_replay(erp_client, database, operation, deferred, line_count):
    mutation = uuid4().hex
    sale = operation == "create_sale"
    with database.begin() as setup:
        identifier = setup.scalar(text(
            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
            "VALUES (:name, 'kg', 10, 3, 5) RETURNING id"
        ), {"name": mutation})

    def snapshot():
        with database.connect() as observer:
            parameters = {"item": identifier}
            stock = observer.scalar(text("SELECT stock_qty FROM finished_products WHERE id=:item"), parameters)
            movements = observer.scalar(text(
                "SELECT count(*) FROM stock_movements WHERE item_kind='finished' AND item_id=:item"
            ), parameters)
            sales = observer.scalar(text("SELECT count(*) FROM sales WHERE finished_product_id=:item"), parameters)
            purchases = observer.scalar(text("SELECT count(*) FROM purchases WHERE finished_product_id=:item"), parameters)
            return stock, movements, sales, purchases

    line = {"item_key" if sale else "raw_material_id": f"finished:{identifier}", "quantity": 2, "unit_price": 5, "unit": "kg"}
    request = {"type": operation, "mutation_id": mutation, "payload": {"lines": [line] * line_count, "notes": mutation}}
    endpoint = "/api/mobile/v1/offline/sync"
    try:
        target = "app.core.idempotency" if deferred else "app.api.v1.offline"
        with patch(target + ".save_idempotency", side_effect=RuntimeError("receipt unavailable")) as receipt:
            if deferred:
                assert stage(erp_client, request)["status"] == "staged"
                assert run_worker(erp_client) == 0
            else:
                assert erp_client.post(endpoint, json=request).status_code == 500
        receipt.assert_awaited_once()
        assert snapshot() == (10, 0, 0, 0)
        if deferred:
            assert stage(erp_client, request)["status"] == "staged"
            assert run_worker(erp_client) == 1
            final = stage(erp_client, request)
            assert final["status"] == "synced"
        first = erp_client.post(endpoint, json=request)
        assert first.status_code == 200 and first.json()["ok"] is True
        assert first.json()["mutation_id"] == mutation
        if deferred:
            assert first.json() == final["response"]
        expected = (10 + (-2 if sale else 2) * line_count, line_count, line_count if sale else 0, 0 if sale else line_count)
        assert snapshot() == expected
        replay = erp_client.post(endpoint, json=request)
        assert replay.status_code == 200 and replay.json() == first.json()
        assert snapshot() == expected
    finally:
        with database.begin() as cleanup:
            for statement in (
                "DELETE FROM offline_sales_staging WHERE idempotency_key=:mutation",
                "DELETE FROM stock_movements WHERE item_kind='finished' AND item_id=:item",
                "DELETE FROM sales WHERE finished_product_id=:item",
                "DELETE FROM purchases WHERE finished_product_id=:item",
                "DELETE FROM sale_documents WHERE notes=:mutation",
                "DELETE FROM purchase_documents WHERE notes=:mutation",
                "DELETE FROM finished_products WHERE id=:item AND name=:mutation",
                "DELETE FROM idempotent_requests WHERE response_json::jsonb->'content'->>'mutation_id'=:mutation",
            ):
                cleanup.execute(text(statement), {"item": identifier, "mutation": mutation})
