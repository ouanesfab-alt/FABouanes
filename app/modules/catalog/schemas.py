from __future__ import annotations

from decimal import Decimal
from typing import Any, List

from pydantic import BaseModel, Field, field_validator, model_validator


def parse_decimal(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal("0.00")
    if isinstance(val, bool):
        raise ValueError("La valeur doit être un nombre valide.")
    if isinstance(val, Decimal):
        d_val = val
    elif isinstance(val, (int, float)):
        d_val = Decimal(str(val))
    else:
        try:
            cleaned = str(val).replace(",", ".").replace(" ", "").replace("\xa0", "").strip()
            d_val = Decimal(cleaned)
        except Exception as e:
            raise ValueError("La valeur doit être un nombre valide.") from e
    if d_val.is_nan() or d_val.is_infinite():
        raise ValueError("La valeur doit être un nombre fini.")
    if d_val < 0:
        raise ValueError("La valeur ne peut pas être négative.")
    if d_val > Decimal("1e12"):
        raise ValueError("La valeur dépasse la limite autorisée.")
    return d_val


class RawMaterialCreateSchema(BaseModel):
    name: str = Field(..., min_length=1)
    unit: str = Field("kg", min_length=1)
    stock_qty: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=4)
    avg_cost: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=4)
    sale_price: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=2)
    alert_threshold: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=2)

    @field_validator("name")
    @classmethod
    def clean_name(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("Le nom ne peut pas être vide.")
        return cleaned

    @field_validator("unit")
    @classmethod
    def clean_unit(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("L'unité ne peut pas être vide.")
        return cleaned

    @field_validator("stock_qty", "avg_cost", "sale_price", "alert_threshold", mode="before")
    @classmethod
    def parse_fields(cls, val: any) -> Decimal:
        return parse_decimal(val)


class RawMaterialUpdateSchema(RawMaterialCreateSchema):
    unit: str = Field(..., min_length=1)


class FinishedProductCreateSchema(BaseModel):
    name: str = Field(..., min_length=1)
    default_unit: str = Field("kg", min_length=1)
    stock_qty: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=4)
    sale_price: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=2)
    avg_cost: Decimal = Field(default=Decimal("0.00"), max_digits=15, decimal_places=4)

    @model_validator(mode="before")
    @classmethod
    def populate_default_unit(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "unit" in data and "default_unit" not in data:
                data["default_unit"] = data["unit"]
        return data

    @field_validator("name")
    @classmethod
    def clean_name(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("Le nom ne peut pas être vide.")
        return cleaned

    @field_validator("default_unit")
    @classmethod
    def clean_unit(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("L'unité ne peut pas être vide.")
        return cleaned

    @field_validator("stock_qty", "sale_price", "avg_cost", mode="before")
    @classmethod
    def parse_fields(cls, val: any) -> Decimal:
        return parse_decimal(val)


class FinishedProductUpdateSchema(FinishedProductCreateSchema):
    default_unit: str = Field(..., min_length=1)


class RecipeItemSchema(BaseModel):
    raw_material_id: int
    quantity: Decimal

    @field_validator("quantity", mode="before")
    @classmethod
    def parse_quantity(cls, val: any) -> Decimal:
        d_val = parse_decimal(val)
        if d_val <= Decimal("0.00"):
            raise ValueError("La quantité doit être supérieure à 0.")
        return d_val


class RecipeCreateSchema(BaseModel):
    finished_product_id: int
    name: str = Field(..., min_length=1)
    notes: str | None = Field(default="")
    items: List[RecipeItemSchema] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def clean_name(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("Le nom de la recette ne peut pas être vide.")
        return cleaned


class SupplierCreateSchema(BaseModel):
    name: str = Field(..., min_length=1)
    phone: str | None = Field(default="")
    address: str | None = Field(default="")
    notes: str | None = Field(default="")

    @field_validator("name")
    @classmethod
    def clean_name(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("Le nom du fournisseur ne peut pas être vide.")
        return cleaned


class SupplierUpdateSchema(SupplierCreateSchema):
    phone: str | None = None
    address: str | None = None
    notes: str | None = None
