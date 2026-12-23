from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from typing import Any, Union

from pydantic import BaseModel, Field, field_validator, model_validator

from app.modules.catalog.schemas import parse_decimal


class PaymentCreate(BaseModel):
    client_id: int = Field(..., gt=0)
    amount: Decimal = Field(..., gt=0, le=Decimal("99999999.99"))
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
        return v


class PaymentUpdate(BaseModel):
    amount: Decimal | None = Field(None, gt=0, le=Decimal("99999999.99"))
    payment_type: str | None = Field(None, pattern=r"^(versement|avance)$")
    notes: str | None = Field(None, max_length=2000)


class PaymentCreateSchema(BaseModel):
    client_id: Union[int, str] = Field(..., description="ID du client")
    amount: Union[Decimal, str] = Field(..., description="Montant du paiement")
    payment_date: str | None = Field(default=None, description="Date du versement (YYYY-MM-DD)")
    payment_type: str | None = Field(default="versement", description="Type de paiement")
    sale_link: str | None = Field(default="", description="Lien de la vente liée (kind:id)")
    notes: str | None = Field(default="", description="Notes additionnelles")

    @field_validator("client_id", mode="before")
    @classmethod
    def clean_client_id(cls, value: object) -> int:
        if value is None or value == "":
            raise ValueError("Choisis un client.")
        try:
            return int(str(value).strip())
        except ValueError as exc:
            raise ValueError("ID de client invalide.") from exc

    @field_validator("amount", mode="before")
    @classmethod
    def clean_amount(cls, value: object) -> Decimal:
        if value is None or value == "":
            raise ValueError("Le montant est requis.")
        if isinstance(value, (int, float, Decimal)):
            return Decimal(str(value))
        cleaned = str(value).replace(" ", "").replace("\xa0", "").replace(",", ".")
        try:
            return Decimal(cleaned)
        except Exception as exc:
            raise ValueError("Montant invalide.") from exc


class PaymentFormSchema(BaseModel):
    client_id: int
    sale_link: str | None = Field(default="")
    amount: Decimal
    payment_date: date = Field(default_factory=date.today)
    payment_type: str = Field(default="versement")
    notes: str | None = Field(default="")

    @field_validator("amount", mode="before")
    @classmethod
    def parse_amount(cls, val: Any) -> Decimal:
        return parse_decimal(val)

    @field_validator("payment_date", mode="before")
    @classmethod
    def parse_payment_date(cls, val: Any) -> date:
        if isinstance(val, date):
            return val
        if isinstance(val, str) and val.strip():
            try:
                return date.fromisoformat(val.strip())
            except ValueError:
                pass
        return date.today()

    @field_validator("payment_date")
    @classmethod
    def validate_date(cls, val: date) -> date:
        if val > date.today():
            raise ValueError("La date de versement ne peut pas être dans le futur.")
        return val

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
