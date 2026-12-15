from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger
from db.models import Credential


class CredentialCRUD:
    @staticmethod
    async def save_credential(
        db: AsyncSession,
        credential,
        portal_id: int,
        commit: bool = True,
    ) -> None:
        """Сохраняет токены пользователя или пробрасывает ошибку БД."""
        try:
            statement = insert(Credential).values(
                access_token=credential.access_token,
                refresh_token=credential.refresh_token,
                user_id=credential.user_id,
                portal_id=portal_id,
            )
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                constraint="uq_credentials_portal_user",
                set_={
                    "access_token": excluded.access_token,
                    "refresh_token": excluded.refresh_token,
                },
                where=or_(
                    Credential.access_token.is_distinct_from(excluded.access_token),
                    Credential.refresh_token.is_distinct_from(excluded.refresh_token),
                ),
            )
            await db.execute(statement)
            if commit:
                await db.commit()
        except Exception as exc:
            logger.error(
                "Credential save failed: portal_id={} user_id={} error_type={}",
                portal_id,
                credential.user_id,
                type(exc).__name__,
            )
            await db.rollback()
            raise

    @staticmethod
    async def get_by_portalId_userId(db: AsyncSession, portal_id: int, user_id: int):
        result = await db.execute(
            select(Credential).filter_by(portal_id=portal_id, user_id=user_id)
        )
        return result.scalars().first()
