from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from loguru import logger
from db.models import Portal
from schemas.portal import PortalCreate


class PortalCRUD:
    @staticmethod
    async def create_portal(db: AsyncSession, portal: PortalCreate):
        try:
            db_portal = Portal(
                member_id=portal.member_id,
                domain=portal.domain,
            )
            db.add(db_portal)
            await db.flush()
            await db.refresh(db_portal)
            await db.commit()
            return db_portal
        except Exception as e:
            logger.error(e)
            await db.rollback()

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


portal_crud = PortalCRUD()