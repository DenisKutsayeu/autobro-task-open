from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger
from db.models import Credential, Portal
from schemas.portal import PortalCreate


class PortalCRUD:
    @staticmethod
    async def create_portal(
        db: AsyncSession, portal: PortalCreate, *, commit: bool = True,
    ) -> Portal | None:
        """Создаёт портал и по умолчанию фиксирует его в БД."""
        try:
            db_portal = Portal(
                member_id=portal.member_id,
                domain=portal.domain,
            )
            db.add(db_portal)
            await db.flush()
            if commit:
                await db.refresh(db_portal)
                await db.commit()
            return db_portal
        except Exception as exc:
            if not commit:
                raise
            logger.error("Не удалось создать портал {}", type(exc).__name__)
            await db.rollback()
            return None

    @staticmethod
    async def get_portal_by_member_id(db: AsyncSession, member_id: str):
        result = await db.execute(
            select(Portal).filter_by(member_id=member_id)
        )
        return result.scalars().first()

    @staticmethod
    async def get_by_id(db: AsyncSession, portal_id: int):
        result = await db.execute(
            select(Portal).filter_by(id=portal_id)
        )
        return result.scalars().first()

    @staticmethod
    async def get_installer_context(
        db: AsyncSession, domain: str,
    ) -> tuple[Portal, Credential] | None:
        """Возвращает портал и токены установщика для однозначного домена."""
        # Учитываем установки без токенов при проверке однозначности домена.
        statement = (
            select(Portal, Credential)
            .outerjoin(
                Credential,
                and_(
                    Credential.portal_id == Portal.id,
                    Credential.user_id == Portal.installer_user_id,
                ),
            )
            .where(Portal.domain == domain)
            .limit(2)
        )
        installations = (await db.execute(statement)).all()
        if len(installations) != 1:
            return None

        portal, credential = installations[0]
        if credential is None:
            return None
        return portal, credential


portal_crud = PortalCRUD()
