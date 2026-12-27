"""Modèles SQLModel pour le module Production."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pydantic import field_validator
from sqlalchemy import Column, Index, Numeric
from sqlalchemy.orm import relationship
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.core.models_pkg.catalog import FinishedProduct, RawMaterial


from app.core.model_utils import _now


class ProductionBatch(SQLModel):
    model_config = {"table": True}
    __tablename__ = "production_batches"
    __table_args__ = (
        Index("idx_production_batches_date", "production_date"),
        Index("idx_production_batches_product_id", "finished_product_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    finished_product_id: int = Field(foreign_key="finished_products.id")
    output_quantity: Decimal = Field(sa_column=Column(Numeric(17, 4)))
    stock_qty_before: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    avg_cost_before: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    avg_cost_after: Decimal | None = Field(default=None, sa_column=Column(Numeric(15, 4)))
    production_cost: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(21, 8)))
    unit_cost: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4)))
    total_raw_quantity: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4), nullable=True))
    waste_quantity: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4), nullable=True))
    yield_rate: Decimal = Field(default=Decimal("100.00"), sa_column=Column(Numeric(6, 2), nullable=True))
    production_date: date
    notes: str | None = Field(default=None)
    created_at: datetime | None = Field(default_factory=_now)

    # Relationships
    finished_product: FinishedProduct | None = Relationship(sa_relationship=relationship("FinishedProduct"))
    items: list[ProductionBatchItem] = Relationship(
        sa_relationship=relationship("ProductionBatchItem", back_populates="batch")
    )

    @field_validator("production_date", mode="before")
    @classmethod
    def _coerce_production_date(cls, v: Any) -> date:
        """Coerce une chaîne ISO retournée par SQLite en objet date."""
        if isinstance(v, str):
            return date.fromisoformat(v)
        return v

    @field_validator("output_quantity", "production_cost", "unit_cost", mode="before")
    @classmethod
    def _coerce_required_decimals(cls, v: Any) -> Decimal:
        """Coerce float/str retournés par Postgres en Decimal sur les colonnes requises."""
        if v is None:
            return Decimal("0.00")
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v

    @field_validator("total_raw_quantity", "waste_quantity", "yield_rate", mode="before")
    @classmethod
    def _coerce_optional_decimals(cls, v: Any) -> Decimal | None:
        """Préserve None sur les colonnes nullables de rendement/freinte."""
        if v is None:
            return None
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v


class ProductionBatchItem(SQLModel):
    model_config = {"table": True}
    __tablename__ = "production_batch_items"
    __table_args__ = (
        Index("idx_prod_items_material_id", "raw_material_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    batch_id: int = Field(foreign_key="production_batches.id")
    raw_material_id: int = Field(foreign_key="raw_materials.id")
    quantity: Decimal = Field(sa_column=Column(Numeric(17, 4)))
    unit_cost_snapshot: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(17, 4)))
    line_cost: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(21, 8)))

    # Relationships
    batch: ProductionBatch | None = Relationship(
        sa_relationship=relationship("ProductionBatch", back_populates="items")
    )
    raw_material: RawMaterial | None = Relationship(sa_relationship=relationship("RawMaterial"))

    @field_validator("quantity", "unit_cost_snapshot", "line_cost", mode="before")
    @classmethod
    def _coerce_decimals(cls, v: Any) -> Decimal:
        """Coerce float/str retournés par SQLite/Postgres en Decimal."""
        if v is None:
            return Decimal("0.00")
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v


class SavedRecipe(SQLModel):
    model_config = {"table": True}
    __tablename__ = "saved_recipes"

    id: int | None = Field(default=None, primary_key=True)
    finished_product_id: int = Field(foreign_key="finished_products.id")
    name: str
    notes: str | None = Field(default=None)
    created_by_user_id: int | None = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    # Relationships
    finished_product: FinishedProduct | None = Relationship(sa_relationship=relationship("FinishedProduct"))
    items: list[SavedRecipeItem] = Relationship(
        sa_relationship=relationship("SavedRecipeItem", back_populates="recipe")
    )


class SavedRecipeItem(SQLModel):
    model_config = {"table": True}
    __tablename__ = "saved_recipe_items"
    __table_args__ = (
        Index("idx_saved_recipe_items_material_id", "raw_material_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    recipe_id: int = Field(foreign_key="saved_recipes.id")
    raw_material_id: int = Field(foreign_key="raw_materials.id")
    quantity: Decimal = Field(sa_column=Column(Numeric(17, 4)))
    position: int = Field(default=0)

    # Relationships
    recipe: SavedRecipe | None = Relationship(sa_relationship=relationship("SavedRecipe", back_populates="items"))
    raw_material: RawMaterial | None = Relationship(sa_relationship=relationship("RawMaterial"))

    @field_validator("quantity", mode="before")
    @classmethod
    def _coerce_decimals(cls, v: Any) -> Decimal:
        """Coerce float/str retournés par SQLite/Postgres en Decimal."""
        if v is None:
            return Decimal("0.00")
        if not isinstance(v, Decimal):
            return Decimal(str(v))
        return v
