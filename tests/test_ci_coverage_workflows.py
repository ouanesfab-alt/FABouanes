from __future__ import annotations

import asyncio
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.core.exceptions import NotFoundError
from app.modules.catalog import stock_service
from app.modules.payments.schemas import PaymentFormSchema
from app.modules.payments.service import PaymentsService, client_balance, new_payment_context
from app.modules.purchases.service import PurchaseService, create_supplier_payment
from app.modules.users.service import attempt_login, validate_new_user_payload, verify_credentials


def _eng():
    return create_async_engine(async_database_url, future=True)


# ─────────────────────────────────────────────────────────────────────────────
# 1. stock_service real PostgreSQL end-to-end: purchase, sale, reverse, totals
# ─────────────────────────────────────────────────────────────────────────────


def test_stock_service_full_purchase_sale_and_reverse_workflow():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                assert stock_service.is_other_operation_name("AUTRE") is True
                assert stock_service.is_other_operation_name("Maïs") is False

                sup_id = (
                    await session.execute(
                        text("INSERT INTO suppliers (name) VALUES (:n) RETURNING id"),
                        {"n": f"__st_sup_{suffix}"},
                    )
                ).scalar_one()
                cli_id = (
                    await session.execute(
                        text("INSERT INTO clients (name, opening_credit) VALUES (:n, 0) RETURNING id"),
                        {"n": f"__st_cli_{suffix}"},
                    )
                ).scalar_one()
                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 100, 20, 40) RETURNING id"
                        ),
                        {"n": f"__st_rm_{suffix}"},
                    )
                ).scalar_one()
                fp_id = (
                    await session.execute(
                        text(
                            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 50, 30, 60) RETURNING id"
                        ),
                        {"n": f"__st_fp_{suffix}"},
                    )
                ).scalar_one()
                await session.commit()

                try:
                    # Purchase raw material (1 sac 50kg @ 1500 DA = 30 DA/kg)
                    p_raw_id = await stock_service.create_purchase_record(
                        supplier_id=sup_id,
                        item_kind_or_raw_id="raw",
                        item_id=rm_id,
                        qty=1,
                        unit="sac (50kg)",
                        unit_price=1500,
                        purchase_date=date.today().isoformat(),
                        notes="raw buy",
                        db=session,
                    )
                    assert p_raw_id is not None

                    # Purchase finished product (10 kg @ 35 DA/kg)
                    p_fin_id = await stock_service.create_purchase_record(
                        supplier_id=sup_id,
                        item_kind_or_raw_id="finished",
                        item_id=fp_id,
                        qty=10,
                        unit="kg",
                        unit_price=35,
                        purchase_date=date.today().isoformat(),
                        notes="fin buy",
                        db=session,
                    )
                    assert p_fin_id is not None

                    # Sale finished product (cash, 10 kg @ 60)
                    s_kind1, s_id1 = await stock_service.create_sale_record(
                        client_id=cli_id,
                        item_kind="finished",
                        item_id=fp_id,
                        qty=10,
                        unit="kg",
                        unit_price=60,
                        sale_type="cash",
                        sale_date=date.today().isoformat(),
                        notes="cash fin",
                        amount_paid_input=600,
                        db=session,
                    )
                    assert s_kind1 == "finished" and s_id1 is not None

                    # Sale raw material (credit, 10 kg @ 40, initial paid 100)
                    s_kind2, s_id2 = await stock_service.create_sale_record(
                        client_id=cli_id,
                        item_kind="raw",
                        item_id=rm_id,
                        qty=10,
                        unit="kg",
                        unit_price=40,
                        sale_type="credit",
                        sale_date=date.today().isoformat(),
                        notes="credit raw",
                        amount_paid_input=100,
                        db=session,
                    )
                    assert s_kind2 == "raw" and s_id2 is not None
                    await session.commit()

                    # Verify recalc helpers run cleanly
                    await stock_service.recalc_raw_material_avg_cost(rm_id, db=session)
                    await stock_service.recalc_finished_product_avg_cost(fp_id, db=session)

                    # Reverse sales and purchases
                    assert await stock_service.reverse_sale("finished", s_id1, db=session) is True
                    assert await stock_service.reverse_sale("raw", s_id2, db=session) is True
                    assert await stock_service.reverse_purchase(p_raw_id, db=session) is True
                    assert await stock_service.reverse_purchase(p_fin_id, db=session) is True
                    assert await stock_service.reverse_purchase(999999999, db=session) is False
                    assert await stock_service.reverse_sale("finished", 999999999, db=session) is False
                    assert await stock_service.reverse_sale("raw", 999999999, db=session) is False
                    await session.commit()
                finally:
                    await session.execute(text("DELETE FROM client_history WHERE client_id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM payments WHERE client_id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM sales WHERE finished_product_id = :id"), {"id": fp_id})
                    await session.execute(text("DELETE FROM raw_sales WHERE raw_material_id = :id"), {"id": rm_id})
                    await session.execute(text("DELETE FROM purchases WHERE supplier_id = :id"), {"id": sup_id})
                    await session.execute(
                        text("DELETE FROM stock_movements WHERE item_id IN (:r, :f)"), {"r": rm_id, "f": fp_id}
                    )
                    await session.execute(text("DELETE FROM finished_products WHERE id = :id"), {"id": fp_id})
                    await session.execute(text("DELETE FROM raw_materials WHERE id = :id"), {"id": rm_id})
                    await session.execute(text("DELETE FROM clients WHERE id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM suppliers WHERE id = :id"), {"id": sup_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 2. PaymentsService real PostgreSQL workflow: FIFO, linked, edit, delete
# ─────────────────────────────────────────────────────────────────────────────


def test_payments_service_full_real_db_workflow():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                cli_id = (
                    await session.execute(
                        text("INSERT INTO clients (name, opening_credit) VALUES (:n, 500) RETURNING id"),
                        {"n": f"__pay_cli_{suffix}"},
                    )
                ).scalar_one()
                fp_id = (
                    await session.execute(
                        text(
                            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 100, 20, 50) RETURNING id"
                        ),
                        {"n": f"__pay_fp_{suffix}"},
                    )
                ).scalar_one()
                sale_id = (
                    await session.execute(
                        text(
                            "INSERT INTO sales (client_id, finished_product_id, quantity, unit, unit_price, total, "
                            "amount_paid, balance_due, sale_type, sale_date) "
                            "VALUES (:cid, :fpid, 20, 'kg', 50, 1000, 0, 1000, 'credit', CURRENT_DATE) RETURNING id"
                        ),
                        {"cid": cli_id, "fpid": fp_id},
                    )
                ).scalar_one()
                await session.commit()

                try:
                    svc = PaymentsService(session)
                    bal0 = await svc.get_client_balance(cli_id)
                    assert Decimal(str(bal0)) == Decimal("1500.00")
                    assert Decimal(str(await client_balance(cli_id, db=session))) == Decimal("1500.00")

                    open_entries = await svc.get_open_credit_entries(cli_id)
                    assert len(open_entries) == 1

                    # Context helper
                    ctx = await new_payment_context(db=session)
                    assert "clients" in ctx

                    # Create linked versement (400 DA)
                    p_id = await svc.create_payment_record(
                        cli_id, Decimal("400"), date.today(), "partiel", sale_link=f"finished:{sale_id}"
                    )
                    assert p_id is not None
                    await session.commit()

                    # Edit context & edit payment (500 DA)
                    edit_ctx = await svc.get_edit_payment_context(p_id)
                    assert edit_ctx is not None
                    new_p_id = await svc.edit_payment_from_form(
                        p_id,
                        PaymentFormSchema(
                            client_id=cli_id,
                            sale_link=f"finished:{sale_id}",
                            amount=Decimal("500"),
                            payment_date=date.today(),
                            payment_type="versement",
                            notes="modifié",
                        ),
                    )
                    assert new_p_id is not None

                    # FIFO auto-allocated versement (300 DA)
                    fifo_id = await svc.create_payment_record(cli_id, Decimal("300"), date.today(), "fifo auto")
                    assert fifo_id is not None
                    await session.commit()

                    # Advance payment (200 DA)
                    adv_id = await svc.create_payment_record(
                        cli_id, Decimal("200"), date.today(), "avance test", payment_type="avance"
                    )
                    assert adv_id is not None
                    await session.commit()

                    # Check updated balance: 1500 - 500 - 300 - 200 = 500
                    bal_after = await svc.get_client_balance(cli_id)
                    assert Decimal(str(bal_after)) == Decimal("500.00")

                    # Delete payments cleanly
                    assert await svc.delete_payment_by_id(new_p_id) is True
                    assert await svc.delete_payment_by_id(fifo_id) is True
                    assert await svc.delete_payment_by_id(adv_id) is True
                    assert await svc.delete_payment_by_id(999999999) is False
                finally:
                    await session.execute(text("DELETE FROM client_history WHERE client_id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM payments WHERE client_id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM sales WHERE client_id = :id"), {"id": cli_id})
                    await session.execute(text("DELETE FROM finished_products WHERE id = :id"), {"id": fp_id})
                    await session.execute(text("DELETE FROM clients WHERE id = :id"), {"id": cli_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 3. PurchaseService real PostgreSQL helpers & supplier payment
# ─────────────────────────────────────────────────────────────────────────────


def test_purchase_service_queries_finished_and_supplier_payment():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                sup_id = (
                    await session.execute(
                        text("INSERT INTO suppliers (name) VALUES (:n) RETURNING id"),
                        {"n": f"__ps_sup_{suffix}"},
                    )
                ).scalar_one()
                fp_id = (
                    await session.execute(
                        text(
                            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 20, 40, 80) RETURNING id"
                        ),
                        {"n": f"__ps_fp_{suffix}"},
                    )
                ).scalar_one()
                doc_id = (
                    await session.execute(
                        text(
                            "INSERT INTO purchase_documents (supplier_id, doc_number, purchase_date, total) "
                            "VALUES (:sid, :dn, CURRENT_DATE, 0) RETURNING id"
                        ),
                        {"sid": sup_id, "dn": f"DOC-PS-{suffix}"},
                    )
                ).scalar_one()
                await session.commit()

                try:
                    svc = PurchaseService(session)
                    rows_list, total_list = await svc.list_purchases(search=suffix)
                    assert isinstance(rows_list, list) and total_list >= 0
                    ctx_form = await svc.purchase_form_context()
                    assert "suppliers" in ctx_form

                    p_id = await svc.create_purchase_record(
                        sup_id, "finished", fp_id, Decimal("10"), "kg", Decimal("50"), date.today(), "pf", doc_id
                    )
                    await session.commit()
                    await svc.recalc_purchase_document_totals(doc_id)

                    doc_ctx = await svc.get_purchase_document_context(doc_id)
                    assert doc_ctx is not None
                    edit_ctx = await svc.get_purchase_edit_context(p_id)
                    assert edit_ctx is not None
                    assert await svc.get_purchase_edit_context(999999999) is None

                    # Real supplier payment + NotFoundError guard
                    sp_id = await create_supplier_payment(
                        sup_id, Decimal("200"), "versement", "acompte", p_id, date.today().isoformat(), db=session
                    )
                    assert sp_id is not None
                    with pytest.raises(NotFoundError):
                        await create_supplier_payment(999999999, Decimal("100"), db=session)
                    await session.commit()

                    # Delete payment then reverse purchase
                    await session.execute(text("DELETE FROM supplier_payments WHERE id = :id"), {"id": sp_id})
                    await session.commit()
                    assert await svc.reverse_purchase(p_id) is True
                    await session.commit()
                finally:
                    await session.execute(text("DELETE FROM supplier_payments WHERE supplier_id = :id"), {"id": sup_id})
                    await session.execute(text("DELETE FROM purchases WHERE supplier_id = :id"), {"id": sup_id})
                    await session.execute(text("DELETE FROM purchase_documents WHERE id = :id"), {"id": doc_id})
                    await session.execute(text("DELETE FROM stock_movements WHERE item_id = :id"), {"id": fp_id})
                    await session.execute(text("DELETE FROM finished_products WHERE id = :id"), {"id": fp_id})
                    await session.execute(text("DELETE FROM suppliers WHERE id = :id"), {"id": sup_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 4. Users service validation & credential checks
# ─────────────────────────────────────────────────────────────────────────────


def test_users_service_validations_and_login_failures():
    assert validate_new_user_payload("", "5823", "operator")["ok"] is False
    assert validate_new_user_payload("nouveau_user", "123", "operator")["ok"] is False
    assert validate_new_user_payload("nouveau_user", "5823", "role_invalide")["ok"] is False
    valid = validate_new_user_payload("nouveau_user", "5823", "operator")
    assert valid["ok"] is True and valid["username"] == "nouveau_user"

    async def _run():
        eng = _eng()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                assert await verify_credentials("utilisateur_inexistant_xyz", "5823") is None
                res = await attempt_login("utilisateur_inexistant_xyz", "5823", "127.0.0.1")
                assert res.get("ok") is False
        finally:
            await eng.dispose()

    asyncio.run(_run())
