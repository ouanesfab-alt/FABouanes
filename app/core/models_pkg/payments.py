"""Modèles SQLModel pour le module Payments."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Column, Index, Numeric, String
from sqlalchemy.orm import relationship
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.core.models_pkg.clients import Client
    from app.core.models_pkg.sales import RawSale, Sale


from app.core.model_utils import _now


class PaymentType(str, Enum):
    VERSEMENT = "versement"
    AVANCE = "avance"


class Payment(SQLModel, table=True):
    __tablename__ = "payments"
    __table_args__ = (
        Index("idx_payments_client_date", "client_id", "payment_date"),
        Index("idx_payments_date", "payment_date"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="clients.id")
    sale_id: Optional[int] = Field(default=None, foreign_key="sales.id")
    raw_sale_id: Optional[int] = Field(default=None, foreign_key="raw_sales.id")
    sale_kind: Optional[str] = Field(default=None)
    payment_type: PaymentType = Field(
        default=PaymentType.VERSEMENT, sa_column=Column(String, nullable=False, server_default="versement")
    )
    allocation_meta: Optional[str] = Field(default=None)
    amount: Decimal = Field(sa_column=Column(Numeric(15, 2)))
    payment_date: date
    notes: Optional[str] = Field(default=None)
    is_initial_payment: bool = Field(default=False)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    client: Optional["Client"] = Relationship(sa_relationship=relationship("Client", back_populates="payments"))
    sale: Optional["Sale"] = Relationship(sa_relationship=relationship("Sale", back_populates="payments"))
    raw_sale: Optional["RawSale"] = Relationship(sa_relationship=relationship("RawSale", back_populates="payments"))
