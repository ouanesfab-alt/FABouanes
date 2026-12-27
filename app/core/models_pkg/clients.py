"""Modèles SQLModel pour le module Clients."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pydantic import field_validator
from sqlalchemy import Column, Index, Numeric, text
from sqlalchemy.orm import relationship
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.core.models_pkg.payments import Payment
    from app.core.models_pkg.sales import RawSale, Sale, SaleDocument


from app.core.model_utils import _now


class Client(SQLModel):
    model_config = {"table": True}
    __tablename__ = "clients"
    __table_args__ = (
        Index("idx_clients_name_lower", text("lower(name)")),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    phone: str | None = Field(default=None, index=True)
    address: str | None = Field(default=None)
    notes: str | None = Field(default=None)
    opening_credit: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    credit_limit: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 2), nullable=True))
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    imported_histories: list[ImportedClientHistory] = Relationship(
        sa_relationship=relationship("ImportedClientHistory", back_populates="client")
    )
    histories: list[ClientHistory] = Relationship(
        sa_relationship=relationship("ClientHistory", back_populates="client")
    )
    sales: list[Sale] = Relationship(sa_relationship=relationship("Sale", back_populates="client"))
    raw_sales: list[RawSale] = Relationship(sa_relationship=relationship("RawSale", back_populates="client"))
    payments: list[Payment] = Relationship(sa_relationship=relationship("Payment", back_populates="client"))
    sale_documents: list[SaleDocument] = Relationship(
        sa_relationship=relationship("SaleDocument", back_populates="client")
    )

    @field_validator("opening_credit", "credit_limit", mode="before")
    @classmethod
    def _coerce_opening_credit(cls, v: Any) -> Decimal | None:
        """Coerce float/str retournés par SQLite en Decimal."""
        if v is None:
            return None
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v


class ImportedClientHistory(SQLModel):
    model_config = {"table": True}
    __tablename__ = "imported_client_history"

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="clients.id")
    source_file: str | None = Field(default=None)

    # Relationships
    client: Client = Relationship(sa_relationship=relationship("Client", back_populates="imported_histories"))
    entry_date: date  # Migré TEXT→DATE (migration 0035)
    designation: str | None = Field(default=None)
    debit_amount: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    credit_amount: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    running_balance: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    imported_by_user_id: int | None = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=_now)


class ClientHistory(SQLModel):
    model_config = {"table": True}
    __tablename__ = "client_history"
    __table_args__ = (
        Index("idx_ch_client_id", "client_id"),
        Index("idx_ch_date", "client_id", "operation_date"),
    )

    id: int | None = Field(default=None, primary_key=True)
    client_id: int = Field(foreign_key="clients.id")
    operation_date: date

    # Relationships
    client: Client = Relationship(sa_relationship=relationship("Client", back_populates="histories"))
    designation: str = Field(default="")
    montant_achat: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    montant_verse: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    solde_cumule: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    ordre_import: int = Field(default=0)
    source: str = Field(default="import_excel")
    sale_id: int | None = Field(default=None)
    raw_sale_id: int | None = Field(default=None)
    payment_id: int | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)


class ClientKey(SQLModel):
    model_config = {"table": True}
    __tablename__ = "client_keys"

    client_id: int = Field(primary_key=True)
    encryption_key: str
