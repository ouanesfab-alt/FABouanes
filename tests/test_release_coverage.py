from __future__ import annotations

import asyncio
import decimal
import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.async_db import async_database_url
from app.core.database import db_manager
from app.core.exceptions import ConflictError, ValidationError
from app.modules.catalog.schemas import (
    FinishedProductCreateSchema,
    FinishedProductUpdateSchema,
    RawMaterialCreateSchema,
    RawMaterialUpdateSchema,
)
from app.modules.catalog.service import (
    CatalogService,
    new_catalog_context,
    product_edit_context,
    quick_add_context,
    raw_material_edit_context,
    resolve_name_from_form,
)
from app.modules.catalog.stock_service import (
    _extract_weight_from_unit,
    apply_finished_production,
    apply_raw_material_consumption,
    qty_to_kg,
    reverse_production,
    unit_price_to_kg,
)
from app.modules.clients.directory_service import (
    contacts_context,
    create_supplier_from_form,
    delete_supplier_by_id,
    get_supplier,
    get_supplier_detail_context,
    has_supplier_operations,
    update_supplier_from_form,
)
from app.modules.clients.schemas import ClientCreateSchema, ClientUpdateSchema
from app.modules.clients.service import ClientService
from app.modules.purchases.repository import PurchaseDocumentRepository
from app.modules.purchases.service import PurchaseService


def _make_async_engine():
    return create_async_engine(async_database_url, future=True)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Catalog helpers & real CRUD
# ─────────────────────────────────────────────────────────────────────────────


def test_catalog_context_helpers_and_name_resolution():
    qa = quick_add_context("sale")
    assert qa["default_target"] == "sale"
    assert len(qa["options"]) >= 8

    nc_raw = new_catalog_context("raw")
    assert nc_raw["kind"] == "raw"
    assert len(nc_raw["raw_presets"]) > 0
    assert new_catalog_context("other")["kind"] == "raw"
    assert new_catalog_context("finished")["kind"] == "finished"

    assert resolve_name_from_form({"name": "Maïs"}, "raw") == "Maïs"
    assert resolve_name_from_form({"name": ""}, "raw") == "autre"
    assert resolve_name_from_form({"name": "autre: Luzerne"}, "raw") == "autre: Luzerne"
    assert resolve_name_from_form({"name": "autre : Luzerne"}, "raw") == "autre: Luzerne"
    assert resolve_name_from_form({"name": "Luzerne"}, "raw") == "autre: Luzerne"


def test_catalog_service_full_crud_and_recipes():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _make_async_engine()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                svc = CatalogService(session)

                rm = await svc.create_raw_material(
                    RawMaterialCreateSchema(
                        name=f"__rm_{suffix}",
                        unit="kg",
                        stock_qty=Decimal("200"),
                        avg_cost=Decimal("25"),
                        sale_price=Decimal("35"),
                        alert_threshold=Decimal("50"),
                    )
                )
                assert rm.id is not None
                assert (await svc.get_raw_material(rm.id)).name == rm.name

                rm_upd = await svc.update_raw_material(
                    rm.id,
                    RawMaterialUpdateSchema(
                        name=f"__rm_upd_{suffix}",
                        unit="kg",
                        stock_qty=Decimal("180"),
                        avg_cost=Decimal("26"),
                        sale_price=Decimal("36"),
                        alert_threshold=Decimal("40"),
                    ),
                )
                assert rm_upd.name == f"__rm_upd_{suffix}"
                assert (
                    await svc.update_raw_material(
                        999999999,
                        RawMaterialUpdateSchema(
                            name="x",
                            unit="kg",
                            stock_qty=Decimal("1"),
                            avg_cost=Decimal("1"),
                            sale_price=Decimal("1"),
                            alert_threshold=Decimal("0"),
                        ),
                    )
                    is None
                )
                assert raw_material_edit_context(rm_upd)["material"]["id"] == rm.id

                fp = await svc.create_finished_product(
                    FinishedProductCreateSchema(
                        name=f"__fp_{suffix}",
                        default_unit="kg",
                        stock_qty=Decimal("100"),
                        sale_price=Decimal("60"),
                        avg_cost=Decimal("40"),
                    )
                )
                assert fp.id is not None
                assert (await svc.get_product(fp.id)).name == fp.name

                fp_upd = await svc.update_finished_product(
                    fp.id,
                    FinishedProductUpdateSchema(
                        name=f"__fp_upd_{suffix}",
                        default_unit="kg",
                        stock_qty=Decimal("110"),
                        sale_price=Decimal("65"),
                        avg_cost=Decimal("42"),
                    ),
                )
                assert fp_upd.name == f"__fp_upd_{suffix}"
                assert (
                    await svc.update_finished_product(
                        999999999,
                        FinishedProductUpdateSchema(
                            name="x",
                            default_unit="kg",
                            stock_qty=Decimal("1"),
                            sale_price=Decimal("1"),
                            avg_cost=Decimal("1"),
                        ),
                    )
                    is None
                )
                assert product_edit_context(fp_upd)["product"]["id"] == fp.id

                ctx_all = await svc.catalog_context({"q": suffix}, "/catalog")
                assert len(ctx_all["all_products"]) >= 2
                ctx_raw = await svc.catalog_context({"kind": "raw", "q": suffix}, "/catalog")
                assert all(r["row_kind"] == "raw" for r in ctx_raw["all_products"])
                ctx_fin = await svc.catalog_context({"kind": "finished", "q": suffix}, "/catalog")
                assert all(r["row_kind"] == "finished" for r in ctx_fin["all_products"])

                assert await svc.save_recipe_definition(fp.id, "", "notes", []) is None
                recipe_id = await svc.save_recipe_definition(
                    fp.id,
                    f"Recette {suffix}",
                    "Initial",
                    [{"raw_material_id": rm.id, "quantity": Decimal("10")}],
                )
                assert recipe_id is not None
                recipe_id_2 = await svc.save_recipe_definition(
                    fp.id,
                    f"Recette {suffix}",
                    "Updated",
                    [{"raw_material_id": rm.id, "quantity": Decimal("15")}],
                )
                assert recipe_id_2 == recipe_id
                recipes = await svc.load_saved_recipes()
                matching = [r for r in recipes if r["id"] == recipe_id]
                assert len(matching) == 1
                assert len(matching[0]["items"]) == 1

                await session.execute(text("DELETE FROM saved_recipe_items WHERE recipe_id = :rid"), {"rid": recipe_id})
                await session.execute(text("DELETE FROM saved_recipes WHERE id = :rid"), {"rid": recipe_id})
                await session.commit()

                assert await svc.delete_raw_material(rm.id) is True
                assert await svc.delete_raw_material(rm.id) is False
                assert await svc.delete_finished_product(fp.id) is True
                assert await svc.delete_finished_product(fp.id) is False
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 2. ClientService encryption, stats, credit_limit, advance & deletion guards
# ─────────────────────────────────────────────────────────────────────────────


def test_client_service_full_lifecycle_and_total_advance():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _make_async_engine()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                svc = ClientService(session)
                created = await svc.create_client(
                    ClientCreateSchema(
                        name=f"__cli_{suffix}",
                        phone="0555123456",
                        address="Alger",
                        notes="Test note",
                        opening_credit=Decimal("0"),
                        credit_limit=Decimal("50000"),
                    )
                )
                assert created.id is not None
                assert created.phone == "+213555123456"
                assert created.address == "Alger"

                with pytest.raises(ConflictError):
                    await svc.create_client(
                        ClientCreateSchema(
                            name=f"__cli_{suffix}", phone="", address="", notes="", opening_credit=Decimal("0")
                        )
                    )

                upd = await svc.update_client(
                    created.id,
                    ClientUpdateSchema(
                        name=f"__cli_upd_{suffix}",
                        phone="0666987654",
                        address="Blida",
                        notes="Updated",
                        opening_credit=Decimal("1000"),
                        credit_limit=Decimal("75000"),
                    ),
                )
                assert upd.phone == "+213666987654"
                assert upd.address == "Blida"
                assert (
                    await svc.update_client(
                        999999999,
                        ClientUpdateSchema(name="x", phone="", address="", notes="", opening_credit=Decimal("0")),
                    )
                    is None
                )

                rows, total = await svc.list_clients(search=suffix)
                assert total >= 1
                assert rows[0].phone == "+213666987654"

                stat_rows, stat_total = await svc.list_clients_with_stats(search=suffix)
                assert stat_total >= 1
                assert Decimal(str(stat_rows[0]["credit_limit"])) == Decimal("75000")

                assert await svc.has_operations(created.id) is True
                with pytest.raises(ValidationError):
                    await svc.delete_client(created.id)

                await session.execute(
                    text(
                        "INSERT INTO payments (client_id, payment_type, amount, payment_date, notes) "
                        "VALUES (:cid, 'avance', 400.00, CURRENT_DATE, 'Avance test')"
                    ),
                    {"cid": created.id},
                )
                await session.commit()

                detail = await svc.get_client_detail_context(created.id)
                assert detail is not None
                assert detail["stats"]["total_advance"] == 400.0
                assert detail["stats"]["current_balance"] == 600.0

                assert await svc.shred_client(created.id) is True
                assert await svc.shred_client(999999999) is False
                shredded = await svc.get_client(created.id)
                assert shredded.phone == "[SHREDDED]"

                await session.execute(text("DELETE FROM client_history WHERE client_id = :cid"), {"cid": created.id})
                await session.execute(text("DELETE FROM payments WHERE client_id = :cid"), {"cid": created.id})
                await session.execute(text("DELETE FROM client_keys WHERE client_id = :cid"), {"cid": created.id})
                await session.execute(text("DELETE FROM clients WHERE id = :cid"), {"cid": created.id})
                await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 3. Migration 0010 regression: import_excel rows NOT double-counted
# ─────────────────────────────────────────────────────────────────────────────


def test_recalc_excludes_import_excel_rows_from_double_counting():
    """Regression: after importing Excel history with opening_credit=6000, a new +1000 sale must give 7000, not 13000."""
    eng = db_manager.get_database_engine(os.environ["DATABASE_URL"])
    with eng.begin() as conn:
        client_id = conn.execute(
            text("INSERT INTO clients (name, opening_credit) VALUES ('__test_import_recalc__', 6000.00) RETURNING id")
        ).scalar_one()
        fp_id = conn.execute(
            text(
                "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                "VALUES ('__test_fp_imp__', 'kg', 100.0, 10.0, 20.0) RETURNING id"
            )
        ).scalar_one()
        try:
            imp_id = conn.execute(
                text(
                    "INSERT INTO client_history (client_id, operation_date, designation, "
                    "montant_achat, montant_verse, solde_cumule, ordre_import, source, created_at) "
                    "VALUES (:cid, '2026-01-01', 'Historique Excel', 10000.00, 4000.00, 6000.00, 0, 'import_excel', CURRENT_TIMESTAMP) "
                    "RETURNING id"
                ),
                {"cid": client_id},
            ).scalar_one()

            sale_id = conn.execute(
                text(
                    "INSERT INTO sales (client_id, finished_product_id, quantity, unit, unit_price, total, "
                    "amount_paid, balance_due, sale_type, sale_date) "
                    "VALUES (:cid, :fpid, 10, 'kg', 100, 1000, 0, 1000, 'credit', CURRENT_DATE) RETURNING id"
                ),
                {"cid": client_id, "fpid": fp_id},
            ).scalar_one()

            imp_solde = conn.execute(
                text("SELECT solde_cumule FROM client_history WHERE id = :id"), {"id": imp_id}
            ).scalar_one()
            app_solde = conn.execute(
                text("SELECT solde_cumule FROM client_history WHERE sale_id = :sid"), {"sid": sale_id}
            ).scalar_one()
            assert Decimal(str(imp_solde)) == Decimal("6000.00")
            assert Decimal(str(app_solde)) == Decimal("7000.00")
        finally:
            conn.execute(text("DELETE FROM client_history WHERE client_id = :cid"), {"cid": client_id})
            conn.execute(text("DELETE FROM sales WHERE client_id = :cid"), {"cid": client_id})
            conn.execute(text("DELETE FROM finished_products WHERE id = :fpid"), {"fpid": fp_id})
            conn.execute(text("DELETE FROM clients WHERE id = :cid"), {"cid": client_id})


# ─────────────────────────────────────────────────────────────────────────────
# 4. Standard Decimal & unit helpers in stock_service + purchase list_lines
# ─────────────────────────────────────────────────────────────────────────────


def test_stock_service_uses_stdlib_decimal_and_guards_zero_weight():
    res = qty_to_kg(10, "sac (50kg)")
    assert type(res) is decimal.Decimal
    assert res == Decimal("500")
    assert qty_to_kg(2, "tonne") == Decimal("2000")
    assert qty_to_kg(3, "quintal") == Decimal("300")
    assert _extract_weight_from_unit("sac (0kg)") == Decimal("50.0")
    assert unit_price_to_kg(2500, "sac (50kg)") == Decimal("50")
    assert unit_price_to_kg(10000, "tonne") == Decimal("10")
    assert unit_price_to_kg(5000, "qt") == Decimal("50")


def test_purchase_document_list_lines_returns_unconverted_purchase_unit():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _make_async_engine()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                sup_id = (
                    await session.execute(
                        text("INSERT INTO suppliers (name) VALUES (:n) RETURNING id"),
                        {"n": f"__sup_{suffix}"},
                    )
                ).scalar_one()
                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 0, 0, 0) RETURNING id"
                        ),
                        {"n": f"__rm_pur_{suffix}"},
                    )
                ).scalar_one()
                doc_id = (
                    await session.execute(
                        text(
                            "INSERT INTO purchase_documents (supplier_id, doc_number, purchase_date, total) "
                            "VALUES (:sid, :dn, :d, 25000) RETURNING id"
                        ),
                        {"sid": sup_id, "dn": f"ACH-TEST-{suffix}", "d": date.today()},
                    )
                ).scalar_one()
                await session.execute(
                    text(
                        "INSERT INTO purchases (supplier_id, document_id, raw_material_id, quantity, unit, "
                        "unit_price, total, purchase_date) "
                        "VALUES (:sid, :did, :rmid, 10, 'sac (50kg)', 2500, 25000, :d)"
                    ),
                    {"sid": sup_id, "did": doc_id, "rmid": rm_id, "d": date.today()},
                )
                await session.commit()

                try:
                    lines = await PurchaseDocumentRepository(session).list_lines(doc_id)
                    assert len(lines) == 1
                    assert Decimal(str(lines[0]["display_quantity"])) == Decimal("10")
                    assert Decimal(str(lines[0]["display_unit_price"])) == Decimal("2500")
                    assert Decimal(str(lines[0]["quantity"])) == Decimal("10")
                    assert lines[0]["unit"] == "sac (50kg)"
                    assert Decimal(str(lines[0]["unit_price"])) == Decimal("2500")
                finally:
                    await session.execute(text("DELETE FROM purchases WHERE document_id = :did"), {"did": doc_id})
                    await session.execute(text("DELETE FROM purchase_documents WHERE id = :did"), {"did": doc_id})
                    await session.execute(text("DELETE FROM raw_materials WHERE id = :rid"), {"rid": rm_id})
                    await session.execute(text("DELETE FROM suppliers WHERE id = :sid"), {"sid": sup_id})
                    await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 5. Real PostgreSQL Supplier directory + PurchaseService PMP + reverse guards
# ─────────────────────────────────────────────────────────────────────────────


def test_supplier_directory_and_purchase_pmp_lifecycle():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _make_async_engine()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                sup_id = await create_supplier_from_form(
                    {"name": f"__sup_life_{suffix}", "phone": "0555000111", "address": "Setif", "notes": "n"},
                    db=session,
                )
                assert sup_id is not None
                assert await get_supplier(sup_id, db=session) is not None
                await update_supplier_from_form(
                    sup_id,
                    {"name": f"__sup_life_u_{suffix}", "phone": "0555000222", "address": "Oran", "notes": "u"},
                    db=session,
                )
                assert await has_supplier_operations(sup_id, db=session) is False

                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 100, 20, 40) RETURNING id"
                        ),
                        {"n": f"__rm_pmp_{suffix}"},
                    )
                ).scalar_one()
                await session.commit()

                p_svc = PurchaseService(session)
                p_id = await p_svc.create_purchase_record(
                    supplier_id=sup_id,
                    item_kind="raw",
                    item_id=rm_id,
                    qty=Decimal("100"),
                    unit="kg",
                    unit_price=Decimal("100"),
                    purchase_date=date.today(),
                    notes="PMP test",
                )
                assert p_id is not None
                assert await has_supplier_operations(sup_id, db=session) is True

                avg_after_buy = (
                    await session.execute(text("SELECT avg_cost FROM raw_materials WHERE id = :rid"), {"rid": rm_id})
                ).scalar_one()
                assert Decimal(str(avg_after_buy)) == Decimal("60.00")

                await session.execute(text("UPDATE raw_materials SET stock_qty = 110 WHERE id = :rid"), {"rid": rm_id})
                await session.flush()

                assert await p_svc.reverse_purchase(p_id) is True
                avg_after_rev = (
                    await session.execute(text("SELECT avg_cost FROM raw_materials WHERE id = :rid"), {"rid": rm_id})
                ).scalar_one()
                assert Decimal(str(avg_after_rev)) == Decimal("60.00")

                detail = await get_supplier_detail_context(sup_id, {}, f"/contacts/suppliers/{sup_id}", db=session)
                assert detail is not None
                c_ctx = await contacts_context("supplier", suffix, {}, "/contacts", db=session)
                assert len(c_ctx["contacts"]) >= 1

                await session.execute(
                    text(
                        "INSERT INTO supplier_payments (supplier_id, payment_type, amount, payment_date) "
                        "VALUES (:sid, 'avance', 500.00, CURRENT_DATE)"
                    ),
                    {"sid": sup_id},
                )
                await session.commit()
                assert await has_supplier_operations(sup_id, db=session) is True
                with pytest.raises(ValidationError):
                    await delete_supplier_by_id(sup_id, db=session)

                await session.execute(text("DELETE FROM supplier_payments WHERE supplier_id = :sid"), {"sid": sup_id})
                await session.execute(text("DELETE FROM stock_movements WHERE item_id = :rid"), {"rid": rm_id})
                await session.execute(text("DELETE FROM raw_materials WHERE id = :rid"), {"rid": rm_id})
                await session.commit()
                await delete_supplier_by_id(sup_id, db=session)
        finally:
            await eng.dispose()

    asyncio.run(_run())


def test_stock_service_production_and_reverse_preserves_pmp():
    suffix = uuid.uuid4().hex[:6]

    async def _run():
        eng = _make_async_engine()
        try:
            async with AsyncSession(eng, expire_on_commit=False) as session:
                rm_id = (
                    await session.execute(
                        text(
                            "INSERT INTO raw_materials (name, unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 100, 50, 80) RETURNING id"
                        ),
                        {"n": f"__rm_st_{suffix}"},
                    )
                ).scalar_one()
                fp_id = (
                    await session.execute(
                        text(
                            "INSERT INTO finished_products (name, default_unit, stock_qty, avg_cost, sale_price) "
                            "VALUES (:n, 'kg', 0, 0, 100) RETURNING id"
                        ),
                        {"n": f"__fp_st_{suffix}"},
                    )
                ).scalar_one()
                batch_id = (
                    await session.execute(
                        text(
                            "INSERT INTO production_batches (finished_product_id, output_quantity, production_cost, "
                            "unit_cost, total_raw_quantity, waste_quantity, yield_rate, production_date) "
                            "VALUES (:fpid, 20, 1000, 50, 20, 0, 100, CURRENT_DATE) RETURNING id"
                        ),
                        {"fpid": fp_id},
                    )
                ).scalar_one()
                await session.execute(
                    text(
                        "INSERT INTO production_batch_items (batch_id, raw_material_id, quantity, unit_cost_snapshot, line_cost) "
                        "VALUES (:bid, :rmid, 20, 50, 1000)"
                    ),
                    {"bid": batch_id, "rmid": rm_id},
                )
                await session.commit()

                await apply_raw_material_consumption(
                    {"id": rm_id}, Decimal("20"), "production", batch_id, "production", db=session
                )
                await apply_finished_production(
                    {"id": fp_id}, Decimal("20"), Decimal("1000"), batch_id, db=session
                )
                await session.commit()

                rm_qty = (
                    await session.execute(text("SELECT stock_qty FROM raw_materials WHERE id = :id"), {"id": rm_id})
                ).scalar_one()
                fp_qty = (
                    await session.execute(text("SELECT stock_qty FROM finished_products WHERE id = :id"), {"id": fp_id})
                ).scalar_one()
                assert Decimal(str(rm_qty)) == Decimal("80.00")
                assert Decimal(str(fp_qty)) == Decimal("20.00")

                assert await reverse_production(batch_id, db=session) is True
                await session.commit()

                rm_row = (
                    await session.execute(
                        text("SELECT stock_qty, avg_cost FROM raw_materials WHERE id = :id"), {"id": rm_id}
                    )
                ).one()
                assert Decimal(str(rm_row[0])) == Decimal("100.00")
                assert Decimal(str(rm_row[1])) == Decimal("50.00")

                await session.execute(text("DELETE FROM stock_movements WHERE reference_id = :bid"), {"bid": batch_id})
                await session.execute(text("DELETE FROM finished_products WHERE id = :id"), {"id": fp_id})
                await session.execute(text("DELETE FROM raw_materials WHERE id = :id"), {"id": rm_id})
                await session.commit()
        finally:
            await eng.dispose()

    asyncio.run(_run())
