from __future__ import annotations

import inspect
from typing import Any, Generic, List, Optional, Type, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import SQLModel

T = TypeVar("T", bound=SQLModel)


class BaseRepository(Generic[T]):
    """Standardized asynchronous Base Repository providing full CRUD operations."""

    def __init__(self, session: AsyncSession, model_cls: Type[T]):
        self.session = session
        self.model_cls = model_cls

    async def _safe_add(self, entity: T) -> None:
        res = self.session.add(entity)
        if inspect.isawaitable(res):
            await res

    async def get(self, id_val: Any) -> Optional[T]:
        """Fetch a single record by primary key."""
        return await self.session.get(self.model_cls, id_val)

    async def list(self, offset: int = 0, limit: int = 100) -> List[T]:
        """Fetch multiple records with optional pagination."""
        statement = select(self.model_cls).offset(offset).limit(limit)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def create(self, entity: T) -> T:
        """Persist a new entity within the active Unit of Work (caller commits)."""
        await self._safe_add(entity)
        await self.session.flush()
        await self.session.refresh(entity)
        return entity

    async def update(self, entity: T) -> T:
        """Update an existing entity within the active Unit of Work. Raises ValueError if None."""
        if entity is None:
            raise ValueError(f"Cannot update a None entity for {self.model_cls.__name__}")
        await self._safe_add(entity)
        await self.session.flush()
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
        from sqlalchemy import func

        statement = select(func.count()).select_from(self.model_cls)
        results = await self.session.execute(statement)
        return results.scalar() or 0

    async def find_by(self, **kwargs) -> List[T]:
        """Fetch records matching keyword criteria."""
        statement = select(self.model_cls)
        for key, val in kwargs.items():
            if hasattr(self.model_cls, key):
                statement = statement.where(getattr(self.model_cls, key) == val)
        results = await self.session.execute(statement)
        return list(results.scalars().all())

    async def create_many(self, entities: List[T]) -> List[T]:
        """Persist multiple entities within the active Unit of Work."""
        for entity in entities:
            await self._safe_add(entity)
        await self.session.flush()
        for entity in entities:
            await self.session.refresh(entity)
        return entities

    async def find_one_by(self, **kwargs) -> Optional[T]:
        """Fetch the first record matching keyword criteria, or None."""
        statement = select(self.model_cls)
        for key, val in kwargs.items():
            if hasattr(self.model_cls, key):
                statement = statement.where(getattr(self.model_cls, key) == val)
        statement = statement.limit(1)
        results = await self.session.execute(statement)
        return results.scalars().first()

    async def exists(self, **kwargs) -> bool:
        """Check if at least one record matching criteria exists."""
        return (await self.find_one_by(**kwargs)) is not None


AsyncRepository = BaseRepository
__all__ = ["BaseRepository", "AsyncRepository"]
