"""Real HTTP + PostgreSQL coverage tests for catalog and payments HTML routes (G-COV-2)."""

from __future__ import annotations

import re
import secrets
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.core.models import Client, FinishedProduct, Payment, Purchase, RawMaterial, Sale, Supplier
from app.core.uow import unit_of_work


def _get_csrf(client) -> str:
    res = client.get("/")
    assert res.status_code == 200
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', res.text)
    assert m, "Missing csrf-token meta tag"
    return m.group(1)


def test_catalog_html_routes_crud_and_validation(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    # List, compatibility redirects, new form, quick-add
    assert erp_client.get("/catalog").status_code == 200
    assert erp_client.get("/raw-materials", follow_redirects=False).status_code == 303
    assert erp_client.get("/products", follow_redirects=False).status_code == 303
    assert erp_client.get("/catalog/new?kind=raw").status_code == 200
    assert erp_client.get("/catalog/new?kind=finished").status_code == 200
    assert erp_client.get("/quick-add?target=client").status_code == 200

    # Create invalid raw material (negative stock) -> stays on form without DB write
    bad_raw = erp_client.post(
        "/catalog/new",
        data={"csrf_token": csrf, "kind": "raw", "name": f"Bad {tag}", "unit": "kg", "stock_qty": "-5", "avg_cost": "0"},
        follow_redirects=False,
    )
    assert bad_raw.status_code == 200

    # Create valid raw material (non-preset names are prefixed with "autre: ")
    rm_name = f"GCOV2 Matiere {tag}"
    stored_rm_name = f"autre: {rm_name}"
    ok_raw = erp_client.post(
        "/catalog/new",
        data={
            "csrf_token": csrf,
            "kind": "raw",
            "name": rm_name,
            "unit": "kg",
            "stock_qty": "15.5",
            "avg_cost": "42.00",
        },
        follow_redirects=False,
    )
    assert ok_raw.status_code == 303
    assert ok_raw.headers["location"] == "/catalog"

    async def _find_rm():
        async with unit_of_work() as s:
            return (await s.execute(select(RawMaterial).where(RawMaterial.name == stored_rm_name))).scalar_one_or_none()

    rm = erp_client.portal.call(_find_rm)
    assert rm is not None and rm.stock_qty == Decimal("15.5000")

    # Edit raw material: missing -> 303, GET -> 200, invalid -> 200, valid -> 303
    assert erp_client.get("/raw-materials/999999/edit", follow_redirects=False).status_code == 303
    assert (
        erp_client.post(
            "/raw-materials/999999/edit", data={"csrf_token": csrf, "name": "X"}, follow_redirects=False
        ).status_code
        == 303
    )
    assert erp_client.get(f"/raw-materials/{rm.id}/edit").status_code == 200
    bad_edit_rm = erp_client.post(
        f"/raw-materials/{rm.id}/edit",
        data={"csrf_token": csrf, "name": "", "unit": "kg", "stock_qty": "-5", "avg_cost": "10"},
        follow_redirects=False,
    )
    assert bad_edit_rm.status_code == 200

    rm_name_2 = f"GCOV2 Matiere Edit {tag}"
    ok_edit_rm = erp_client.post(
        f"/raw-materials/{rm.id}/edit",
        data={"csrf_token": csrf, "name": rm_name_2, "unit": "kg", "stock_qty": "20.0", "avg_cost": "45.00"},
        follow_redirects=False,
    )
    assert ok_edit_rm.status_code == 303

    # Create valid finished product + invalid attempt
    fp_name = f"GCOV2 Produit {tag}"
    stored_fp_name = f"autre: {fp_name}"
    ok_fp = erp_client.post(
        "/catalog/new",
        data={
            "csrf_token": csrf,
            "kind": "finished",
            "name": fp_name,
            "default_unit": "kg",
            "stock_qty": "8",
            "avg_cost": "60.00",
            "sale_price": "95.00",
        },
        follow_redirects=False,
    )
    assert ok_fp.status_code == 303

    async def _find_fp():
        async with unit_of_work() as s:
            return (await s.execute(select(FinishedProduct).where(FinishedProduct.name == stored_fp_name))).scalar_one_or_none()

    fp = erp_client.portal.call(_find_fp)
    assert fp is not None

    # Edit finished product: missing -> 303, GET -> 200, invalid -> 200, valid -> 303
    assert erp_client.get("/products/999999/edit", follow_redirects=False).status_code == 303
    assert (
        erp_client.post("/products/999999/edit", data={"csrf_token": csrf, "name": "X"}, follow_redirects=False).status_code
        == 303
    )
    assert erp_client.get(f"/products/{fp.id}/edit").status_code == 200
    assert (
        erp_client.post(
            f"/products/{fp.id}/edit",
            data={"csrf_token": csrf, "name": "", "default_unit": "kg", "sale_price": "-1"},
            follow_redirects=False,
        ).status_code
        == 200
    )
    assert (
        erp_client.post(
            f"/products/{fp.id}/edit",
            data={
                "csrf_token": csrf,
                "name": f"GCOV2 Produit Edit {tag}",
                "default_unit": "kg",
                "stock_qty": "8",
                "avg_cost": "60.00",
                "sale_price": "99.00",
            },
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Delete raw material & finished product (success then missing/fail)
    assert erp_client.post(f"/raw-materials/{rm.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/raw-materials/{rm.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/products/{fp.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post(f"/products/{fp.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.portal.call(_find_rm) is None


def test_payments_html_routes_create_edit_validation_and_delete(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    async def _seed_client():
        async with unit_of_work() as s:
            c = Client(name=f"GCOV2 Client {tag}", opening_credit=Decimal("100.00"))
            s.add(c)
            await s.flush()
            return c.id

    cid = erp_client.portal.call(_seed_client)

    # Compatibility redirects
    assert erp_client.get("/payments", follow_redirects=False).status_code == 303
    assert erp_client.get("/payments/new?mode=avance", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/payments/new?mode=avance", follow_redirects=False).status_code == 303
    assert erp_client.get("/payments/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/payments/999999/edit", follow_redirects=False).status_code == 303

    # Legacy POST /payments (valid & invalid)
    r_bad_legacy = erp_client.post(
        "/payments",
        data={"csrf_token": csrf, "client_id": str(cid), "amount": "-5", "payment_date": date.today().isoformat()},
        follow_redirects=False,
    )
    assert r_bad_legacy.status_code == 303

    r_ok_legacy = erp_client.post(
        "/payments",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "payment_type": "versement",
            "amount": "15.00",
            "payment_date": date.today().isoformat(),
            "notes": "legacy pay",
        },
        follow_redirects=False,
    )
    assert r_ok_legacy.status_code == 303

    # POST /operations/payments/new (invalid -> redirect back, avance with print_after -> /print/payment/{id})
    r_bad_new = erp_client.post(
        "/operations/payments/new",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "payment_type": "avance",
            "amount": "1.234",
            "payment_date": date.today().isoformat(),
        },
        follow_redirects=False,
    )
    assert r_bad_new.status_code == 303
    assert "mode=avance" in r_bad_new.headers["location"]

    r_ok_print = erp_client.post(
        "/operations/payments/new",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "payment_type": "avance",
            "amount": "20.50",
            "payment_date": date.today().isoformat(),
            "print_after": "1",
            "notes": "avance test",
        },
        follow_redirects=False,
    )
    assert r_ok_print.status_code == 303
    assert r_ok_print.headers["location"].startswith("/print/payment/")
    pid = int(r_ok_print.headers["location"].split("/")[-1])

    # GET edit page, invalid 422 preserving form, valid edit -> 303
    assert erp_client.get(f"/operations/payments/{pid}/edit").status_code == 200
    r_422 = erp_client.post(
        f"/operations/payments/{pid}/edit",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "payment_type": "avance",
            "amount": "20.555",
            "payment_date": date.today().isoformat(),
            "notes": "keep-me",
        },
        follow_redirects=False,
    )
    assert r_422.status_code == 422
    assert "keep-me" in r_422.text

    r_edit_ok = erp_client.post(
        f"/operations/payments/{pid}/edit",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "payment_type": "versement",
            "amount": "25.00",
            "payment_date": date.today().isoformat(),
            "notes": "updated-pay",
        },
        follow_redirects=False,
    )
    assert r_edit_ok.status_code == 303

    # Missing payment edit POST -> 303
    assert (
        erp_client.post(
            "/operations/payments/999999/edit",
            data={
                "csrf_token": csrf,
                "client_id": str(cid),
                "payment_type": "versement",
                "amount": "5.00",
                "payment_date": date.today().isoformat(),
            },
            follow_redirects=False,
        ).status_code
        == 303
    )

    async def _get_updated_pay():
        async with unit_of_work() as s:
            return (
                await s.execute(
                    select(Payment).where(Payment.client_id == cid, Payment.notes == "updated-pay")
                )
            ).scalar_one_or_none()

    pay = erp_client.portal.call(_get_updated_pay)
    assert pay is not None and pay.amount == Decimal("25.00")

    # Delete payment (valid then missing)
    assert erp_client.post(f"/operations/payments/{pay.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.portal.call(_get_updated_pay) is None
    assert erp_client.post(f"/operations/payments/{pay.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303


def test_sales_html_routes_create_edit_validation_and_delete(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    async def _seed():
        async with unit_of_work() as s:
            c = Client(name=f"GCOV2 Sale Client {tag}", opening_credit=Decimal("0.00"), credit_limit=Decimal("50.00"))
            fp = FinishedProduct(
                name=f"GCOV2 Sale FP {tag}",
                default_unit="kg",
                stock_qty=Decimal("20.0000"),
                avg_cost=Decimal("10.0000"),
                sale_price=Decimal("20.0000"),
            )
            s.add_all([c, fp])
            await s.flush()
            return c.id, fp.id

    cid, fp_id = erp_client.portal.call(_seed)

    # Compatibility redirects
    assert erp_client.get("/sales", follow_redirects=False).status_code == 303
    assert erp_client.get("/sales/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/sales/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/sales/document/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/sales/document/999999/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/sales/finished/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/sales/finished/999999/edit", follow_redirects=False).status_code == 303

    # Legacy POST /sales (invalid then valid without print)
    assert (
        erp_client.post(
            "/sales",
            data={"csrf_token": csrf, "client_id": str(cid), "sale_type": "credit", "item_key[]": f"finished:{fp_id}", "quantity[]": "-1", "unit[]": "kg", "unit_price[]": "20", "sale_date": date.today().isoformat()},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        erp_client.post(
            "/sales",
            data={"csrf_token": csrf, "client_id": str(cid), "sale_type": "credit", "item_key[]": f"finished:{fp_id}", "quantity[]": "1", "unit[]": "kg", "unit_price[]": "20.00", "sale_date": date.today().isoformat()},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # POST /operations/sales/new overlimit -> 422 preserving form
    r_422 = erp_client.post(
        "/operations/sales/new",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "sale_type": "credit",
            "item_key[]": f"finished:{fp_id}",
            "quantity[]": "2",
            "unit[]": "kg",
            "unit_price[]": "20.00",
            "sale_date": date.today().isoformat(),
            "notes": "keep-sale-422",
        },
        follow_redirects=False,
    )
    assert r_422.status_code == 422
    assert "keep-sale-422" in r_422.text

    # POST /operations/sales/new valid with print_after -> /print/...
    r_ok = erp_client.post(
        "/operations/sales/new",
        data={
            "csrf_token": csrf,
            "client_id": str(cid),
            "sale_type": "cash",
            "item_key[]": f"finished:{fp_id}",
            "quantity[]": "1",
            "unit[]": "kg",
            "unit_price[]": "20.00",
            "sale_date": date.today().isoformat(),
            "print_after": "1",
            "notes": "sale-ok",
        },
        follow_redirects=False,
    )
    assert r_ok.status_code == 303
    assert r_ok.headers["location"].startswith("/print/")

    async def _find_sale():
        async with unit_of_work() as s:
            return (await s.execute(select(Sale).where(Sale.client_id == cid, Sale.notes == "sale-ok"))).scalar_one_or_none()

    sale = erp_client.portal.call(_find_sale)
    assert sale is not None

    # Edit sale document or single sale
    if sale.document_id:
        assert erp_client.get(f"/operations/sales/document/{sale.document_id}/edit").status_code == 200
        assert (
            erp_client.post(
                f"/operations/sales/document/{sale.document_id}/edit",
                data={"csrf_token": csrf, "client_id": str(cid), "sale_type": "cash", "item_key[]": f"finished:{fp_id}", "quantity[]": "-1", "unit[]": "kg", "unit_price[]": "20", "sale_date": date.today().isoformat()},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert (
            erp_client.post(
                f"/operations/sales/document/{sale.document_id}/edit",
                data={"csrf_token": csrf, "client_id": str(cid), "sale_type": "cash", "item_key[]": f"finished:{fp_id}", "quantity[]": "1.5", "unit[]": "kg", "unit_price[]": "20", "sale_date": date.today().isoformat()},
                follow_redirects=False,
            ).status_code
            == 303
        )
    else:
        assert erp_client.get(f"/operations/sales/finished/{sale.id}/edit").status_code == 200

    # Delete sale (valid then missing)
    async def _any_sale_id():
        async with unit_of_work() as s:
            row = (await s.execute(select(Sale).where(Sale.client_id == cid).order_by(Sale.id.desc()))).scalars().first()
            return row.id if row else None

    sid = erp_client.portal.call(_any_sale_id)
    assert sid is not None
    assert erp_client.post(f"/operations/sales/finished/{sid}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post("/operations/sales/finished/999999/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303


def test_purchases_html_routes_create_edit_validation_and_delete(erp_client):
    csrf = _get_csrf(erp_client)
    tag = secrets.token_hex(3)

    async def _seed():
        async with unit_of_work() as s:
            sup = Supplier(name=f"GCOV2 Sup {tag}")
            rm = RawMaterial(name=f"GCOV2 Pur RM {tag}", unit="kg", stock_qty=Decimal("10.0000"), avg_cost=Decimal("15.0000"))
            s.add_all([sup, rm])
            await s.flush()
            return sup.id, rm.id

    sup_id, rm_id = erp_client.portal.call(_seed)

    # Compatibility redirects
    assert erp_client.get("/purchases", follow_redirects=False).status_code == 303
    assert erp_client.get("/purchases/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/purchases/new", follow_redirects=False).status_code == 303
    assert erp_client.get("/purchases/document/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/purchases/document/999999/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/purchases/1/edit", follow_redirects=False).status_code == 303
    assert erp_client.get("/operations/purchases/999999/edit", follow_redirects=False).status_code == 303

    # Legacy POST /purchases (invalid then valid)
    assert (
        erp_client.post(
            "/purchases",
            data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "-1", "unit[]": "kg", "unit_price[]": "15", "purchase_date": date.today().isoformat()},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        erp_client.post(
            "/purchases",
            data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "2", "unit[]": "kg", "unit_price[]": "15", "purchase_date": date.today().isoformat()},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # POST /operations/purchases/new (invalid then valid with print_after)
    assert (
        erp_client.post(
            "/operations/purchases/new",
            data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "0", "unit[]": "kg", "unit_price[]": "15", "purchase_date": date.today().isoformat()},
            follow_redirects=False,
        ).status_code
        == 303
    )
    r_ok = erp_client.post(
        "/operations/purchases/new",
        data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "3", "unit[]": "kg", "unit_price[]": "20", "purchase_date": date.today().isoformat(), "print_after": "1", "notes": "pur-ok"},
        follow_redirects=False,
    )
    assert r_ok.status_code == 303
    assert r_ok.headers["location"].startswith("/print/")

    async def _find_pur():
        async with unit_of_work() as s:
            return (await s.execute(select(Purchase).where(Purchase.supplier_id == sup_id).order_by(Purchase.id.desc()))).scalars().first()

    pur = erp_client.portal.call(_find_pur)
    assert pur is not None

    if pur.document_id:
        assert erp_client.get(f"/operations/purchases/document/{pur.document_id}/edit").status_code == 200
        # FE-04-C invalid -> 422 preserving line
        r_422 = erp_client.post(
            f"/operations/purchases/document/{pur.document_id}/edit",
            data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "-1", "unit[]": "kg", "unit_price[]": "20", "purchase_date": date.today().isoformat(), "notes": "keep-pur"},
            follow_redirects=False,
        )
        assert r_422.status_code == 422
        assert "keep-pur" in r_422.text
        assert (
            erp_client.post(
                f"/operations/purchases/document/{pur.document_id}/edit",
                data={"csrf_token": csrf, "supplier_id": str(sup_id), "raw_material_id[]": f"raw:{rm_id}", "quantity[]": "4", "unit[]": "kg", "unit_price[]": "20", "purchase_date": date.today().isoformat()},
                follow_redirects=False,
            ).status_code
            == 303
        )

    # Delete purchase (valid then missing)
    pur2 = erp_client.portal.call(_find_pur)
    assert erp_client.post(f"/operations/purchases/{pur2.id}/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert erp_client.post("/operations/purchases/999999/delete", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
