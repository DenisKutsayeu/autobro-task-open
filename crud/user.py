from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_
from sqlalchemy.dialects.postgresql import insert
from db.models import BitrixUser
from schemas.users import BitrixUserCreate
from loguru import logger


class UserCRUD:

    @staticmethod
    async def create_or_update(
            db: AsyncSession,
            user_schema: BitrixUserCreate,
            portal_id: int,
            commit: bool = True,
    ) -> None:
        """
        Создаёт или обновляет пользователя по данным из Pydantic-схемы.
        """
        try:
            statement = insert(BitrixUser).values(
                id=user_schema.id,
                name=user_schema.name,
                last_name=user_schema.last_name,
                portal_id=portal_id,
            )
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                index_elements=[BitrixUser.portal_id, BitrixUser.id],
                set_={
                    "name": excluded.name,
                    "last_name": excluded.last_name,
                },
                where=or_(
                    BitrixUser.name.is_distinct_from(excluded.name),
                    BitrixUser.last_name.is_distinct_from(excluded.last_name),
                ),
            )
            await db.execute(statement)
            if commit:
                await db.commit()
        except Exception as e:
            logger.error(f"Ошибка при создании или обновлении пользователя: {e}")
            await db.rollback()
            raise

    @staticmethod
    async def get_by_id(db: AsyncSession, user_id: int, portal_id: int):
        """
        Получает пользователя по идентификатору.
        """
        result = await db.execute(
            select(BitrixUser).where(BitrixUser.id == user_id, BitrixUser.portal_id == portal_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_by_ids(db: AsyncSession, user_ids: set[int], portal_id: int):
        if not user_ids:
            return []
        result = await db.execute(
            select(BitrixUser).where(
                BitrixUser.portal_id == portal_id,
                BitrixUser.id.in_(user_ids),
            )
        )
        return result.scalars().all()

    @staticmethod
    async def get_by_portal_id(db: AsyncSession, portal_id: int):
        result = await db.execute(select(BitrixUser).filter_by(portal_id=portal_id))
        return result.scalars().all()

    @staticmethod
    async def search_by_portal_id(db: AsyncSession, portal_id: int, query: str, limit: int = 20):
        if not query:
            return []
        result = await db.execute(
            select(BitrixUser)
            .where(
                BitrixUser.portal_id == portal_id,
                or_(
                    BitrixUser.name.ilike(f"%{query}%"),
                    BitrixUser.last_name.ilike(f"%{query}%")
                )
            )
            .limit(limit)
        )
        return result.scalars().all()

user_crud = UserCRUD()
