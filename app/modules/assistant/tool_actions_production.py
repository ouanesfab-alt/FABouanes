# -*- coding: utf-8 -*-
from __future__ import annotations

from collections import defaultdict
import datetime
from decimal import Decimal
import logging
from typing import Any, Dict

from sqlalchemy.orm.util import identity_key
from sqlmodel import col, select

from app.core.models_pkg.catalog import FinishedProduct, RawMaterial
from app.core.models_pkg.production import (
    ProductionBatch,
    ProductionBatchItem,
    SavedRecipe,
    SavedRecipeItem,
)
from app.core.uow import unit_of_work
from app.modules.assistant.tool_actions import sanitize_numeric
from app.modules.catalog import stock_service
from app.modules.production import service as production_service
from app.modules.production import service as recipe_service

logger = logging.getLogger("fabouanes.assistant")


async def handle_production(
    func_name: str, func_args: dict, session_maker, user_role: str = "operator"
) -> Dict[str, Any] | None:

    if func_name == "add_production_batch":
        finished_product_id = int(func_args["finished_product_id"])
        quantity = sanitize_numeric(func_args.get("quantity"))
        notes = str(func_args.get("notes", "")).strip()

        async with unit_of_work(session_factory=lambda: session_maker) as session:
            # 1. Fetch & lock finished product
            prod_res = await session.execute(
                select(FinishedProduct).where(FinishedProduct.id == finished_product_id).with_for_update()
            )
            db_product = prod_res.scalar_one_or_none()
            if not db_product:
                return {"error": f"Produit final ID {finished_product_id} introuvable."}

            quantity_dec = Decimal(str(quantity))
            if quantity_dec <= Decimal("0"):
                return {"error": "La quantité produite doit être supérieure à zéro."}

            # 2. Check for a recipe (first match avoids MultipleResultsFound when several recipes exist)
            recipe_res = await session.execute(
                select(SavedRecipe)
                .where(SavedRecipe.finished_product_id == finished_product_id)
                .order_by(col(SavedRecipe.id).desc())
            )
            db_recipe = recipe_res.scalars().first()
            if not db_recipe:
                return {"error": "Aucune recette enregistrée pour ce produit final. Créez d'abord une recette."}

            recipe_lines = []
            total_cost = Decimal("0")
            total_raw_qty = Decimal("0")

            # Fetch recipe ingredients
            items_res = await session.execute(
                select(SavedRecipeItem).where(SavedRecipeItem.recipe_id == db_recipe.id)
            )
            recipe_items = items_res.scalars().all()
            if not recipe_items:
                return {"error": "La recette sélectionnée ne contient aucune matière première."}

            base_output_qty = getattr(db_recipe, "base_output_qty", None)
            if base_output_qty is not None and Decimal(str(base_output_qty)) > Decimal("0"):
                scale_factor = quantity_dec / Decimal(str(base_output_qty))
            else:
                scale_factor = Decimal("1")

            needed_stock: dict[int, Decimal] = defaultdict(lambda: Decimal("0"))
            for item in recipe_items:
                needed_stock[item.raw_material_id] += Decimal(str(item.quantity or 0)) * scale_factor

            materials_cache = {}
            for raw_id in sorted(needed_stock.keys()):
                total_needed = needed_stock[raw_id]
                mat_res = await session.execute(
                    select(RawMaterial).where(RawMaterial.id == raw_id).with_for_update()
                )
                material = mat_res.scalar_one_or_none()
                if not material:
                    return {"error": f"Matière première ID {raw_id} introuvable dans la recette."}
                current_stock = getattr(material, "stock_qty", None)
                if current_stock is not None and Decimal(str(current_stock)) < total_needed:
                    return {
                        "error": (
                            f"Stock insuffisant pour {material.name} : "
                            f"{Decimal(str(current_stock)):.2f} kg disponibles, "
                            f"{total_needed:.2f} kg requis pour produire {quantity_dec} unités."
                        )
                    }
                materials_cache[raw_id] = material

            for item in recipe_items:
                material = materials_cache[item.raw_material_id]
                req_qty = Decimal(str(item.quantity or 0)) * scale_factor
                unit_cost_dec = Decimal(str(material.avg_cost or 0))
                line_cost = req_qty * unit_cost_dec
                recipe_lines.append(
                    {
                        "material": material,
                        "qty": req_qty,
                        "unit_cost": unit_cost_dec,
                        "line_cost": line_cost,
                    }
                )
                total_cost += line_cost
                total_raw_qty += req_qty

            waste_qty = max(Decimal("0.00"), total_raw_qty - quantity_dec)
            raw_yield = (
                round((quantity_dec / total_raw_qty) * Decimal("100.00"), 2)
                if total_raw_qty > Decimal("0")
                else Decimal("100.00")
            )
            yield_rate = min(raw_yield, Decimal("9999.99"))

            # 3. Create the batch
            batch = ProductionBatch(
                finished_product_id=finished_product_id,
                output_quantity=quantity_dec,
                production_cost=total_cost,
                unit_cost=(total_cost / quantity_dec) if quantity_dec > Decimal("0") else Decimal("0"),
                total_raw_quantity=total_raw_qty,
                waste_quantity=waste_qty,
                yield_rate=yield_rate,
                production_date=datetime.date.today(),
                notes=notes,
            )
            session.add(batch)
            await session.flush()
            batch_id = identity_key(instance=batch)[1][0]

            # 4. Consume ingredients and add batch items
            for line in recipe_lines:
                item = ProductionBatchItem(
                    batch_id=batch_id,
                    raw_material_id=line["material"].id,
                    quantity=line["qty"],
                    unit_cost_snapshot=line["unit_cost"],
                    line_cost=line["line_cost"],
                )
                session.add(item)
                # Deduct from raw material stock and record movement
                await stock_service.apply_raw_material_consumption(
                    material={"id": line["material"].id},
                    qty=line["qty"],
                    reference_type="production",
                    reference_id=batch_id,
                    reason="production",
                    db=session,
                )

            # 5. Add finished product to stock and record movement
            await stock_service.apply_finished_production(
                product={"id": finished_product_id},
                output_qty=quantity_dec,
                total_cost=total_cost,
                reference_id=batch_id,
                db=session,
                batch=batch,
            )

        return {"success": True, "batch_id": batch_id}

    elif func_name == "delete_production":
        batch_id = int(func_args["batch_id"])

        async with unit_of_work(session_factory=lambda: session_maker) as session:
            deleted = await production_service.delete_production_by_id(batch_id, db=session)
        if not deleted:
            return {"success": False, "error": f"Production {batch_id} introuvable ou impossible à supprimer (stock insuffisant)."}
        return {"success": True, "message": f"Production {batch_id} supprimée."}

    elif func_name == "list_recipes":
        recipes = await recipe_service.load_saved_recipes()
        return {"recipes": recipes}

    elif func_name == "create_recipe":
        finished_id = int(func_args.get("finished_product_id") or 0)
        name = func_args.get("name", "").strip()
        notes = func_args.get("notes", "").strip()
        items = func_args.get("items", [])

        recipe_lines = []
        for it in items:
            raw_id = int(it.get("raw_material_id") or 0)
            qty = Decimal(str(it.get("quantity") or 0))
            recipe_lines.append({"material": {"id": raw_id}, "qty": qty})

        recipe_id = await recipe_service.save_recipe_definition(
            finished_id=finished_id, recipe_name=name, notes=notes, recipe_lines=recipe_lines
        )
        if recipe_id:
            return {
                "success": True,
                "recipe_id": recipe_id,
                "message": f"Recette '{name}' enregistrée avec succès (ID: {recipe_id}).",
            }
        return {"error": "Impossible d'enregistrer la recette. Vérifiez les composants."}

    elif func_name == "delete_recipe":
        recipe_id = int(func_args.get("recipe_id") or 0)
        from app.modules.production.service import delete_saved_recipe

        await delete_saved_recipe(recipe_id)
        return {"success": True, "message": f"Recette #{recipe_id} supprimée avec succès."}

    return None
