from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from db.database import AsyncSessionLocal


@asynccontextmanager
async def short_session() -> AsyncIterator[AsyncSession]:
    """
    Короткая сессия БД для точечных операций.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
