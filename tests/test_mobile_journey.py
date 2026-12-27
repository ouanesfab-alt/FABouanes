import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.models import Client, ClientHistory
from app.core.uow import unit_of_work
from app.modules.reports.repository import get_dashboard_snapshot

pytestmark = pytest.mark.integration
ROOT = "/api/mobile/v1"


@pytest.mark.asyncio
async def test_rotation_persists_revocation_and_one_replacement(erp_client, erp_credentials):
    from hashlib import sha256

    from fastapi import Request
    from app.api.v1.mobile_api import mobile_login, mobile_refresh
    from app.core.database import query_db
    from app.core.request_state import isolated_connection_scope

    def request(path, fields):
        async def receive():
            return {"type": "http.request", "body": json.dumps(fields).encode(), "more_body": False}

        return Request({"type": "http", "path": ROOT + path, "method": "POST",
                        "headers": [(b"content-type", b"application/json")]}, receive)

    with isolated_connection_scope():
        login = await mobile_login(request=request("/auth/token", erp_credentials))
        old = login["refresh_token"]
        refresh = await mobile_refresh(request=request("/auth/refresh", {"refresh_token": old}))
        digests = tuple(sha256(token.encode()).hexdigest() for token in (old, refresh["refresh_token"]))
        rows = query_db(
            "SELECT token_hash, revoked_at, last_used_at FROM api_refresh_tokens "
            "WHERE token_hash IN (%s, %s) AND user_id = %s ORDER BY id",
            (*digests, login["user"]["id"]),
        )
        previous, current = rows
        assert previous["token_hash"] == digests[0]
        assert previous["revoked_at"] is not None and previous["last_used_at"] is not None
        assert current["token_hash"] == digests[1] and current["revoked_at"] is None


@pytest.mark.parametrize("encoding", ["json", "form", "multipart", "unlabelled"])
def test_login_rotate_and_fetch_dashboard(erp_client, erp_credentials, encoding):
    def send(path, fields):
        if encoding == "json":
            return erp_client.post(ROOT + path, json=fields)
        if encoding == "form":
            return erp_client.post(ROOT + path, data=fields)
        if encoding == "multipart":
            return erp_client.post(ROOT + path, files={key: (None, value) for key, value in fields.items()})
        return erp_client.post(ROOT + path, content=json.dumps(fields))

    login = send("/auth/token", erp_credentials)
    assert login.status_code == 200
    user = login.json()["user"]
    assert user["username"] == erp_credentials["username"]
    assert set(user) == {"id", "username", "role"}
    refresh = login.json()["refresh_token"]
    rotated = send("/auth/refresh", {"refresh_token": refresh})
    assert rotated.status_code == 200
    assert rotated.json()["refresh_token"] != refresh
    assert rotated.json()["token_type"] == "bearer"
    headers = {"Authorization": "Bearer " + rotated.json()["access_token"]}
    daily = erp_client.get(ROOT + "/dashboard", headers=headers)
    assert daily.status_code == 200
    expected = erp_client.portal.call(get_dashboard_snapshot, date.today().isoformat())
    fields = {"sales_today", "cash_today", "profit_today", "total_receivables"}
    assert set(daily.json()) == fields
    for field in fields:
        assert Decimal(str(daily.json()[field])) == Decimal(str(expected[field]))
    headers["If-None-Match"] = daily.headers["etag"]
    unchanged = erp_client.get(ROOT + "/dashboard", headers=headers)
    assert unchanged.status_code == 304 and unchanged.content == b""


@pytest.mark.parametrize("content_type, body", [
    ("application/json", "{"), ("application/json", "[]"),
    ("multipart/form-data", "missing-boundary"), ("text/plain", "not-json"),
])
@pytest.mark.parametrize("path", ["/auth/token", "/auth/refresh"])
def test_unreadable_auth_body_never_issues_session(erp_client, content_type, body, path):
    response = erp_client.post(ROOT + path, headers={"Content-Type": content_type}, content=body)
    assert response.status_code == 401
    assert "access_token" not in response.json()
    assert "refresh_token" not in response.json()


def test_mobile_invalid_credentials_and_untyped_values(erp_client, erp_credentials):
    assert erp_client.get(ROOT + "/ping").json() == {"ok": True, "service": "FABOuanes"}
    for password in ("wrong", int(erp_credentials["password"])):
        response = erp_client.post(ROOT + "/auth/token", json={**erp_credentials, "password": password})
        assert response.status_code == 401


def test_mobile_imported_history_then_partial_payment(erp_client, erp_credentials):
    name = "Mobile-" + uuid4().hex

    async def seed():
        async with unit_of_work() as session:
            client = Client(name=name)
            session.add(client)
            await session.flush()
            for order, (label, debit, credit, balance) in enumerate((
                ("Ancien solde", "100", "0", "100"), ("Achat", "30.25", "0", "130.25"),
                ("Versement", "0", "10.10", "120.15"), ("Comptant", "20", "20", "120.15"),
                ("Partiel", "12", "8", "124.15"),
            )):
                session.add(ClientHistory(
                    client_id=client.id, operation_date=date.today(), designation=label,
                    montant_achat=Decimal(debit), montant_verse=Decimal(credit),
                    solde_cumule=Decimal(balance), ordre_import=order,
                ))
            return client.id

    async def cleanup(identifier):
        async with unit_of_work() as session:
            await session.execute(delete(ClientHistory).where(ClientHistory.client_id == identifier))
            await session.execute(delete(Client).where(Client.id == identifier))

    login = erp_client.post(ROOT + "/auth/token", json=erp_credentials)
    headers = {"Authorization": "Bearer " + login.json()["access_token"]}
    identifier = erp_client.portal.call(seed)
    try:
        path = f"{ROOT}/clients/{identifier}/history"
        operations = []
        for page in (0, 2, 3, 4):
            response = erp_client.get(path, params={"page": page, "page_size": 2}, headers=headers)
            assert response.status_code == 200
            data = response.json()
            assert data["page"] == max(1, page) and data["total"] == 5
            assert len(data["rows"]) == {0: 2, 2: 2, 3: 1, 4: 0}[page]
            operations.extend(data["rows"])
        assert [row["type_operation"] for row in operations] == [
            "ouverture", "achat", "versement", "immediat", "mixte",
        ]
        assert [row["solde_cumule"] for row in operations] == [100, 130.25, 120.15, 120.15, 124.15]
        clients = erp_client.get(ROOT + "/clients", params={"q": name, "page_size": 500}, headers=headers)
        assert clients.json()["page_size"] == 100
    finally:
        erp_client.portal.call(cleanup, identifier)
