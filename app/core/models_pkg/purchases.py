"""Modèles SQLModel pour le module Purchases."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Column, Index, Numeric, text
from sqlalchemy.orm import relationship
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.core.models_pkg.catalog import FinishedProduct, RawMaterial


from app.core.model_utils import _now


class Supplier(SQLModel):
    model_config = {"table": True}
    __tablename__ = "suppliers"
    __table_args__ = (
        Index("idx_suppliers_name_lower", text("lower(name)")),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    phone: str | None = Field(default=None, index=True)
    address: str | None = Field(default=None)
    notes: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    purchases: list[Purchase] = Relationship(sa_relationship=relationship("Purchase", back_populates="supplier"))
    purchase_documents: list[PurchaseDocument] = Relationship(
        sa_relationship=relationship("PurchaseDocument", back_populates="supplier")
    )
    supplier_payments: list[SupplierPayment] = Relationship(
        sa_relationship=relationship("SupplierPayment", back_populates="supplier")
    )


class Purchase(SQLModel):
    model_config = {"table": True}
    __tablename__ = "purchases"
    __table_args__ = (
        Index("idx_purchases_supplier_date", "supplier_id", "purchase_date"),
        Index("idx_purchases_finished_product_id", "finished_product_id"),
        Index("idx_purchases_purchase_date", "purchase_date"),
    )

    id: int | None = Field(default=None, primary_key=True)
    supplier_id: int | None = Field(default=None, foreign_key="suppliers.id")
    document_id: int | None = Field(default=None)
    raw_material_id: int | None = Field(default=None, foreign_key="raw_materials.id")
    finished_product_id: int | None = Field(default=None, foreign_key="finished_products.id")
    stock_qty_before: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    avg_cost_before: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    avg_cost_after: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    quantity: Decimal = Field(sa_column=Column(Numeric(19, 6)))
    unit: str = Field(default="kg")
    unit_price: Decimal = Field(sa_column=Column(Numeric(19, 6)))
    total: Decimal = Field(sa_column=Column(Numeric(15, 2)))
    purchase_date: date
    notes: str | None = Field(default=None)
    custom_item_name: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    supplier: Supplier | None = Relationship(sa_relationship=relationship("Supplier", back_populates="purchases"))
    raw_material: RawMaterial | None = Relationship(
        sa_relationship=relationship("RawMaterial", back_populates="purchases")
    )
    finished_product: FinishedProduct | None = Relationship(
        sa_relationship=relationship("FinishedProduct", back_populates="purchases")
    )


class PurchaseDocument(SQLModel):
    model_config = {"table": True}
    __tablename__ = "purchase_documents"
    __table_args__ = (
        Index("idx_purchase_documents_supplier_date", "supplier_id", "purchase_date"),
        Index("idx_purchase_documents_date", "purchase_date"),
        Index("idx_purchase_documents_doc_number", "doc_number"),
    )

    id: int | None = Field(default=None, primary_key=True)
    supplier_id: int | None = Field(default=None, foreign_key="suppliers.id")
    doc_number: str = Field(unique=True)
    total: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(15, 2)))
    purchase_date: date
    notes: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    supplier: Supplier | None = Relationship(
        sa_relationship=relationship("Supplier", back_populates="purchase_documents")
    )


class SupplierPayment(SQLModel):
    model_config = {"table": True}
    __tablename__ = "supplier_payments"
    __table_args__ = (
        Index("idx_supplier_payments_supplier_date", "supplier_id", "payment_date"),
        Index("idx_supplier_payments_date", "payment_date"),
    )

    id: int | None = Field(default=None, primary_key=True)
    supplier_id: int = Field(foreign_key="suppliers.id")
    purchase_id: int | None = Field(default=None, foreign_key="purchases.id")
    purchase_document_id: int | None = Field(default=None, foreign_key="purchase_documents.id")
    payment_type: str = Field(default="versement")
    amount: Decimal = Field(sa_column=Column(Numeric(15, 2)))
    payment_date: date
    notes: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_now)

    supplier: Supplier | None = Relationship(
        sa_relationship=relationship("Supplier", back_populates="supplier_payments")
    )

