from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from typing import List, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProductionBatchItemInput(BaseModel):
    raw_material_id: int = Field(..., gt=0)
    quantity: Decimal = Field(..., gt=0, decimal_places=4, le=Decimal("999999.99"))


class ProductionBatchCreate(BaseModel):
    finished_product_id: int = Field(..., gt=0)
    output_quantity: Decimal = Field(..., gt=0, decimal_places=4, le=Decimal("999999.99"))
    production_date: str = Field(..., description="Format YYYY-MM-DD")
    notes: str | None = Field(None, max_length=2000)
    items: list[ProductionBatchItemInput] = Field(..., min_length=1)

    @field_validator("production_date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("Format de date invalide. Attendu: YYYY-MM-DD")
        return v


class ProductionCreateSchema(BaseModel):
    finished_product_id: int = Field(..., description="ID du produit fini")
    output_quantity: Decimal = Field(..., gt=0, decimal_places=4, description="Quantité produite")
    production_date: date | None = Field(default=None, description="Date de production (YYYY-MM-DD)")
    notes: str | None = Field(default="", description="Notes additionnelles")
    recipe_name: str | None = Field(default="", description="Nom de la recette optionnel")
    save_recipe: Union[bool, int, str] | None = Field(default=0, description="Sauvegarder comme recette")
    raw_material_ids: List[int] | None = Field(
        default=None, alias="raw_material_id[]", description="Liste des IDs de matières premières"
    )
    quantities: List[Decimal] | None = Field(
        default=None, alias="quantity[]", description="Liste des quantités consommées"
    )

    items: list[ProductionBatchItemInput] | None = None

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="after")
    def validate_recipe(self) -> ProductionCreateSchema:
        if self.items is not None:
            if self.raw_material_ids is not None or self.quantities is not None:
                raise ValueError("Utilisez un seul format de recette.")
        else:
            identifiers = self.raw_material_ids or []
            amounts = self.quantities or []
            if len(identifiers) != len(amounts):
                raise ValueError("Chaque matière doit avoir une quantité.")
            self.items = [
                ProductionBatchItemInput(raw_material_id=identifier, quantity=amount)
                for identifier, amount in zip(identifiers, amounts, strict=True)
            ]
        if not self.items:
            raise ValueError("Ajoutez au moins une matière première.")
        return self


__all__ = [
    "ProductionBatchItemInput",
    "ProductionBatchCreate",
    "ProductionCreateSchema",
]
