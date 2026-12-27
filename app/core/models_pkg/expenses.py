"""Modèles SQLModel pour le module Expenses."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import field_validator
from sqlalchemy import BigInteger, Column, Index, Numeric
from sqlmodel import Field, SQLModel

from app.core.model_utils import _now


class Expense(SQLModel):
    model_config = {"table": True}
    __tablename__ = "expenses"
    __table_args__ = (
        Index("idx_expenses_date", "date"),
        Index("idx_expenses_category", "category"),
    )

    id: int | None = Field(default=None, sa_column=Column(BigInteger, primary_key=True))
    date: date
    category: str = Field(default="general")
    description: str | None = Field(default=None)
    amount: Decimal = Field(
        default=Decimal("0.00"), sa_column=Column(Numeric(15, 2))
    )  # Migré float→Decimal (migration 0035)
    payment_method: str = Field(default="cash")
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    @field_validator("amount", mode="before")
    @classmethod
    def _coerce_amount(cls, v: Any) -> Decimal:
        """Coerce float/str retournés par SQLite en Decimal."""
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v
