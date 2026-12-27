"""Modèles SQLModel pour le module Catalog (matières premières, produits finis, stock)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Column, Index, Numeric
from sqlalchemy.orm import relationship
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.core.models_pkg.purchases import Purchase
    from app.core.models_pkg.sales import RawSale, Sale

from app.core.model_utils import _now


class RawMaterial(SQLModel):
    model_config = {"table": True}
    __tablename__ = "raw_materials"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    unit: str = Field(default="kg")
    stock_qty: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 4)))
    avg_cost: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 4)))
    sale_price: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    alert_threshold: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    threshold_qty: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    raw_sales: list[RawSale] = Relationship(sa_relationship=relationship("RawSale", back_populates="raw_material"))
    purchases: list[Purchase] = Relationship(sa_relationship=relationship("Purchase", back_populates="raw_material"))


class FinishedProduct(SQLModel):
    model_config = {"table": True}
    __tablename__ = "finished_products"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True)
    default_unit: str = Field(default="kg")
    stock_qty: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 4)))
    sale_price: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    avg_cost: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 4)))
    alert_threshold: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    sales: list[Sale] = Relationship(sa_relationship=relationship("Sale", back_populates="finished_product"))
    purchases: list[Purchase] = Relationship(
        sa_relationship=relationship("Purchase", back_populates="finished_product")
    )


class StockMovement(SQLModel):
    model_config = {"table": True}
    __tablename__ = "stock_movements"
    __table_args__ = (
        Index("idx_stock_movements_item", "item_kind", "item_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    item_kind: str
    item_id: int
    direction: str
    quantity: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4)))
    unit: str | None = Field(default=None)
    stock_before: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4)))
    stock_after: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4)))
    reason: str | None = Field(default=None)
    reference_type: str | None = Field(default=None)
    reference_id: int | None = Field(default=None)
    created_by_username: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)


class StockAlert(SQLModel):
    model_config = {"table": True}
    __tablename__ = "stock_alerts"
    __table_args__ = (
        Index("idx_stock_alerts_product", "product_type", "product_id"),
        Index("idx_stock_alerts_triggered_at", "triggered_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    product_type: str
    product_id: int
    product_name: str
    current_qty: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    threshold_qty: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    triggered_at: datetime = Field(default_factory=_now)
    acknowledged_at: datetime | None = Field(default=None)
