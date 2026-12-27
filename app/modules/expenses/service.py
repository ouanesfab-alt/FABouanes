"""Logique métier du module Dépenses — utilise l'Event Bus."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import DomainEvent, emit
from app.core.models import Expense
from app.infra.perf_cache import invalidate_cache_domains
from app.modules.expenses.repository import (
    EXPENSE_CATEGORIES,
    PAYMENT_METHODS,
    get_all_expenses,
    get_expense_by_id,
)
from app.modules.expenses.repository import (
    create_expense as _db_create,
)
from app.modules.expenses.repository import (
    delete_expense as _db_delete,
)
from app.modules.expenses.repository import (
    update_expense as _db_update,
)


async def list_expenses(db: AsyncSession, filters=None) -> list[Expense]:
    return await get_all_expenses(db, filters)


async def get_expense(db: AsyncSession, expense_id: int) -> Expense | None:
    return await get_expense_by_id(db, expense_id)


def _validate_expense_amount(amount: Decimal | float) -> Decimal:
    from decimal import InvalidOperation

    try:
        dec = Decimal(str(amount))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError("Le montant de la dépense est invalide.") from exc
    if dec.is_nan() or dec.is_infinite() or dec <= Decimal("0"):
        raise ValueError("Le montant de la dépense doit être strictement positif.")
    return dec


async def add_expense(
    db: AsyncSession, date: Any, category: str, description: str | None, amount: Decimal | float, method: str = "cash"
) -> int:
    valid_amount = _validate_expense_amount(amount)
    expense_id = await _db_create(db, date, category, description, valid_amount, method)
    created = await get_expense_by_id(db, expense_id)
    created_dict = created.model_dump() if created else None
    emit(
        DomainEvent(
            "create", "expense", expense_id, f"{category}: {description or '-'} ({valid_amount})", after=created_dict
        )
    )
    invalidate_cache_domains("dashboard")
    return expense_id


async def modify_expense(
    db: AsyncSession,
    expense_id: int,
    date: Any,
    category: str,
    description: str | None,
    amount: Decimal | float,
    method: str = "cash",
) -> bool:
    valid_amount = _validate_expense_amount(amount)
    before = await get_expense_by_id(db, expense_id)
    if before is None:
        return False
    before_dict = before.model_dump()
    await _db_update(db, expense_id, date, category, description, valid_amount, method)
    after = await get_expense_by_id(db, expense_id)
    after_dict = after.model_dump() if after else None
    emit(
        DomainEvent(
            "update",
            "expense",
            expense_id,
            f"{category}: {description or '-'} ({valid_amount})",
            before=before_dict,
            after=after_dict,
        )
    )
    invalidate_cache_domains("dashboard")
    return True


async def remove_expense(db: AsyncSession, expense_id: int) -> bool:
    before = await get_expense_by_id(db, expense_id)
    before_dict = before.model_dump() if before else None
    if not before:
        return False
    await _db_delete(db, expense_id)
    emit(DomainEvent("delete", "expense", expense_id, f"Suppression dépense #{expense_id}", before=before_dict))
    invalidate_cache_domains("dashboard")
    return True


def get_categories() -> list[tuple[str, str]]:
    return EXPENSE_CATEGORIES


def get_payment_methods() -> list[tuple[str, str]]:
    return PAYMENT_METHODS
