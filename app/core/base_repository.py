from __future__ import annotations

import builtins
from typing import Any, Generic, TypeVar

from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel

T = TypeVar("T", bound=SQLModel)

MAX_LIST_LIMIT = 1000


class BaseRepository(Generic[T]):
    """Standardized asynchronous Base Repository providing safe CRUD operations."""

    def __init__(self, session: AsyncSession, model_cls: type[T]):
        self.session = session
        self.model_cls = model_cls

    def _apply_filters(self, statement: Any, kwargs: dict[str, Any]) -> Any:
        for key, val in kwargs.items():
            if not hasattr(self.model_cls, key):
                raise ValueError(f"Colonne inconnue '{key}' sur {self.model_cls.__name__}")
            statement = statement.where(getattr(self.model_cls, key) == val)
        return statement

    async def get(self, id_val: Any) -> T | None:
        """Fetch a single record by primary key."""
        return await self.session.get(self.model_cls, id_val)

    async def list(self, offset: int = 0, limit: int = 100) -> list[T]:
        """Fetch multiple records with deterministic ordering and bounded pagination."""
        safe_offset = max(0, int(offset))
        safe_limit = min(max(1, int(limit)), MAX_LIST_LIMIT)
        statement = select(self.model_cls)
        if hasattr(self.model_cls, "id"):
            statement = statement.order_by(self.model_cls.id)
        statement = statement.offset(safe_offset).limit(safe_limit)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def create(self, entity: T, *, refresh: bool = True) -> T:
        """Persist a new entity within the active Unit of Work (caller commits)."""
        self.session.add(entity)
        await self.session.flush()
        if refresh:
            await self.session.refresh(entity)
        return entity

    async def update(self, entity: T, *, refresh: bool = True) -> T:
        """Update an existing entity within the active Unit of Work. Raises ValueError if None."""
        if entity is None:
            raise ValueError(f"Cannot update a None entity for {self.model_cls.__name__}")
        self.session.add(entity)
        await self.session.flush()
        if refresh:
            await self.session.refresh(entity)
        return entity

    async def delete(self, id_val: Any) -> bool:
        """Remove a record by its primary key within the active Unit of Work."""
        entity = await self.get(id_val)
        if not entity:
            return False
        await self.session.delete(entity)
        await self.session.flush()
        return True

    async def count(self) -> int:
        """Count the total number of records in this table."""
        statement = select(func.count()).select_from(self.model_cls)
        results = await self.session.execute(statement)
        return int(results.scalar() or 0)

    async def find_by(self, **kwargs: Any) -> builtins.list[T]:
        """Fetch records matching keyword criteria (strict column validation)."""
        statement = self._apply_filters(select(self.model_cls), kwargs)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def create_many(self, entities: builtins.list[T], *, refresh: bool = False) -> builtins.list[T]:
        """Persist multiple entities in a single flush (avoids N+1 refresh queries)."""
        if not entities:
            return []
        if hasattr(self.session, "add_all"):
            self.session.add_all(entities)
        else:
            for entity in entities:
                self.session.add(entity)
        await self.session.flush()
        if refresh:
            for entity in entities:
                await self.session.refresh(entity)
        return entities

    async def find_one_by(self, **kwargs: Any) -> T | None:
        """Fetch the first record matching keyword criteria, or None."""
        statement = self._apply_filters(select(self.model_cls), kwargs).limit(1)
        results = await self.session.execute(statement)
        return results.scalars().first()

    async def exists(self, **kwargs: Any) -> bool:
        """Check if at least one record matching criteria exists using SELECT 1."""
        statement = self._apply_filters(select(literal(1)).select_from(self.model_cls), kwargs).limit(1)
        results = await self.session.execute(statement)
        return results.first() is not None


AsyncRepository = BaseRepository
__all__ = ["BaseRepository", "AsyncRepository", "MAX_LIST_LIMIT"]
