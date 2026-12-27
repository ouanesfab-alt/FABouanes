from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.catalog.schemas import parse_decimal


class PaymentCreate(BaseModel):
    client_id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0, le=Decimal("99999999.99"), decimal_places=2)
    payment_type: str = Field("versement", pattern=r"^(versement|avance)$")
    payment_date: str = Field(..., description="Format YYYY-MM-DD")
    sale_id: int | None = Field(None, gt=0)
    raw_sale_id: int | None = Field(None, gt=0)
    sale_kind: str | None = Field(None, pattern=r"^(finished|raw)$")
    notes: str | None = Field(None, max_length=2000)

    @field_validator("payment_date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            raise ValueError("Format de date invalide. Attendu: YYYY-MM-DD")
        if date.fromisoformat(v) > date.today():
            raise ValueError("La date de versement ne peut pas être dans le futur.")
        return v

    @model_validator(mode="after")
    def validate_sale(self) -> PaymentCreate:
        if self.sale_id is not None and self.raw_sale_id is not None:
            raise ValueError("Une seule créance peut être ciblée.")
        if self.payment_type == "avance" and self.sale_link:
            raise ValueError("Une avance ne peut pas cibler une vente.")
        if self.sale_kind and not self.sale_link.startswith(self.sale_kind + ":"):
            raise ValueError("Type de créance incohérent.")
        return self

    @property
    def sale_link(self) -> str:
        if self.sale_id is not None:
            return f"finished:{self.sale_id}"
        if self.raw_sale_id is not None:
            return f"raw:{self.raw_sale_id}"
        return ""


class PaymentUpdate(BaseModel):
    amount: Decimal | None = Field(None, gt=0, le=Decimal("99999999.99"))
    payment_type: str | None = Field(None, pattern=r"^(versement|avance)$")
    notes: str | None = Field(None, max_length=2000)


class PaymentCreateSchema(BaseModel):
    client_id: int = Field(gt=0, description="ID du client")
    amount: Decimal = Field(gt=0, max_digits=15, decimal_places=2, description="Montant du paiement")
    payment_date: date = Field(default_factory=date.today)
    payment_type: Literal["versement", "avance"] = "versement"
    sale_link: str | None = ""
    notes: str | None = Field(default="", max_length=2000)

    @field_validator("amount", mode="before")
    @classmethod
    def parse_amount(cls, value: Any) -> Decimal:
        return parse_decimal(value)

    @field_validator("payment_date", mode="before")
    @classmethod
    def parse_payment_date(cls, value: Any) -> date:
        if value is None or value == "":
            return date.today()
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value).strip())
        except ValueError as exc:
            raise ValueError("Date de versement invalide.") from exc

    @field_validator("payment_date")
    @classmethod
    def validate_date(cls, value: date) -> date:
        if value > date.today():
            raise ValueError("La date de versement ne peut pas être dans le futur.")
        return value


class PaymentFormSchema(PaymentCreateSchema):

    @model_validator(mode="before")
    @classmethod
    def pre_validate(cls, data: Any) -> Any:
        if isinstance(data, dict) or hasattr(data, "get"):
            if not isinstance(data, dict):
                data = dict(data)

            c_id = data.get("client_id")
            if c_id == "" or c_id is None:
                raise ValueError("Choisis un client.")
            try:
                data["client_id"] = int(c_id)
            except ValueError as exc:
                raise ValueError("Choisis un client.") from exc

            p_type = data.get("payment_type")
            if p_type:
                cleaned_type = str(p_type).strip().lower()
                if cleaned_type not in {"versement", "avance"}:
                    raise ValueError("Type de paiement invalide (attendu : versement ou avance).")
                data["payment_type"] = cleaned_type
            else:
                data["payment_type"] = "versement"

        return data


__all__ = [
    "PaymentCreate",
    "PaymentUpdate",
    "PaymentCreateSchema",
    "PaymentFormSchema",
]
