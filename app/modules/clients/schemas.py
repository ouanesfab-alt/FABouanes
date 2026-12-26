from __future__ import annotations

from decimal import Decimal
from typing import Any, List

from pydantic import BaseModel, Field, ValidationInfo, field_validator


class ClientBaseSchema(BaseModel):
    name: str = Field(..., min_length=1)
    phone: str | None = None
    address: str | None = None
    notes: str | None = None
    opening_credit: Decimal = Field(default=Decimal("0.00"), ge=0, max_digits=15, decimal_places=2)
    credit_limit: Decimal | None = Field(default=None, ge=0, max_digits=15, decimal_places=2)

    @field_validator("name")
    @classmethod
    def clean_name(cls, val: str) -> str:
        cleaned = str(val).strip()
        if not cleaned:
            raise ValueError("Le nom ne peut pas etre vide.")
        return cleaned

    @field_validator("phone", "address", "notes")
    @classmethod
    def clean_strings(cls, val: str | None) -> str | None:
        if val is None:
            return None
        cleaned = str(val).strip()
        return cleaned if cleaned else None

    @field_validator("opening_credit", "credit_limit", mode="before")
    @classmethod
    def normalize_amount(cls, value: Any, info: ValidationInfo) -> Any:
        if isinstance(value, str):
            value = "".join(value.split()).replace(",", ".")
        if value is None or value == "":
            return Decimal("0.00") if info.field_name == "opening_credit" else None
        return value


class ClientCreateSchema(ClientBaseSchema):
    pass


class ClientUpdateSchema(ClientBaseSchema):
    pass


ClientValidationSchema = ClientCreateSchema


class ClientHistoryRowSchema(BaseModel):
    operation_date: str
    designation: str
    montant_achat: Decimal
    montant_verse: Decimal
    solde_cumule: Decimal
    ordre_import: int
    source: str
    type_operation: str


class ClientHistoryResponseSchema(BaseModel):
    client_id: int
    rows: List[ClientHistoryRowSchema]
    total: int
    page: int
    page_size: int
    total_pages: int


__all__ = [
    "ClientBaseSchema",
    "ClientCreateSchema",
    "ClientUpdateSchema",
    "ClientValidationSchema",
    "ClientHistoryRowSchema",
    "ClientHistoryResponseSchema",
]
