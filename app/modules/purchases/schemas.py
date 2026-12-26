from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, List

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.catalog.schemas import parse_decimal


class SupplierValidationSchema(BaseModel):
    name: str = Field(..., min_length=1)
    phone: str | None = Field(default="")
    address: str | None = Field(default="")
    notes: str | None = Field(default="")

    @field_validator("name", mode="before")
    @classmethod
    def clean_name(cls, value: str) -> str:
        if not value or not str(value).strip():
            raise ValueError("Le nom du fournisseur ne peut pas être vide.")
        return str(value).strip()


class PurchaseLineSchema(BaseModel):
    raw_material_id: str = Field(..., min_length=3)
    quantity: Decimal
    unit: str = Field("kg", min_length=1)
    unit_price: Decimal
    custom_item_name: str | None = Field(default="")

    @field_validator("quantity", "unit_price", mode="before")
    @classmethod
    def parse_fields(cls, val: Any) -> Decimal:
        return parse_decimal(val)

    @field_validator("raw_material_id")
    @classmethod
    def validate_raw_material_id(cls, val: str) -> str:
        if ":" not in val:
            raise ValueError("L'article sélectionné est invalide.")
        parts = val.split(":", 1)
        if parts[0] not in {"finished", "raw"} or not parts[1].isdigit():
            raise ValueError("L'article sélectionné est invalide.")
        return val


class PurchaseFormSchema(BaseModel):
    supplier_id: int | None = Field(default=None, gt=0, le=9223372036854775807)
    purchase_date: date = Field(default_factory=date.today)
    notes: str | None = Field(default="")
    lines: List[PurchaseLineSchema] = Field(default_factory=list)

    @field_validator("supplier_id", mode="before")
    @classmethod
    def parse_supplier_id(cls, value: Any) -> int | None:
        if value is None or value == "":
            return None
        identifier = str(value).strip()
        if not identifier.isascii() or not identifier.isdecimal() or len(identifier) > 19:
            raise ValueError("Identifiant de fournisseur invalide.")
        return int(identifier)

    @model_validator(mode="before")
    @classmethod
    def pre_validate(cls, data: Any) -> Any:
        if isinstance(data, dict) or hasattr(data, "get"):
            if not isinstance(data, dict):
                if hasattr(data, "getlist"):
                    new_data = {}
                    for k in data.keys():
                        if k.endswith("[]") or k in {
                            "raw_material_id",
                            "quantity",
                            "unit",
                            "unit_price",
                            "custom_item_name",
                        }:
                            new_data[k] = data.getlist(k)
                        else:
                            new_data[k] = data.get(k)
                    data = new_data
                else:
                    data = dict(data)

            p_date = data.get("purchase_date")
            if not p_date:
                data["purchase_date"] = date.today()

            if "raw_material_id[]" in data or "raw_material_id" in data:
                raw_material_ids = data.get("raw_material_id[]") or data.get("raw_material_id")
                if not isinstance(raw_material_ids, list):
                    raw_material_ids = [raw_material_ids] if raw_material_ids else []
                quantities = data.get("quantity[]") or data.get("quantity")
                if not isinstance(quantities, list):
                    quantities = [quantities] if quantities else []
                units = data.get("unit[]") or data.get("unit")
                if not isinstance(units, list):
                    units = [units] if units else []
                unit_prices = data.get("unit_price[]") or data.get("unit_price")
                if not isinstance(unit_prices, list):
                    unit_prices = [unit_prices] if unit_prices else []
                custom_names = data.get("custom_item_name[]") or data.get("custom_item_name")
                if not isinstance(custom_names, list):
                    custom_names = [custom_names] if custom_names else []

                lines = []
                line_count = max(
                    len(raw_material_ids), len(quantities), len(units), len(unit_prices), len(custom_names)
                )
                for idx in range(line_count):
                    ik = raw_material_ids[idx] if idx < len(raw_material_ids) else None
                    q = quantities[idx] if idx < len(quantities) else None
                    u = units[idx] if idx < len(units) else "kg"
                    up = unit_prices[idx] if idx < len(unit_prices) else None
                    cn = custom_names[idx] if idx < len(custom_names) else ""

                    if ik or q or up:
                        lines.append(
                            {"raw_material_id": ik, "quantity": q, "unit": u, "unit_price": up, "custom_item_name": cn}
                        )
                data["lines"] = lines
        return data

    @field_validator("purchase_date", mode="before")
    @classmethod
    def parse_purchase_date(cls, val: Any) -> date:
        if isinstance(val, date):
            return val
        if isinstance(val, str) and val.strip():
            try:
                return date.fromisoformat(val.strip())
            except ValueError:
                pass
        return date.today()

    @field_validator("purchase_date")
    @classmethod
    def validate_date(cls, val: date) -> date:
        if val > date.today():
            raise ValueError("La date d'achat ne peut pas être dans le futur.")
        return val


__all__ = [
    "SupplierValidationSchema",
    "PurchaseLineSchema",
    "PurchaseFormSchema",
]
