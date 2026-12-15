"""Запросы для получения авторизованного контекста Bitrix24."""

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import BitrixUser, Credential, Portal


async def get_authorized_bitrix_session_context(
    session: AsyncSession,
    portal_id: int,
    member_id: str,
    user_id: int,
) -> tuple[Portal, Credential] | None:
    """Возвращает портал и credential только для валидной пользовательской сессии."""
    statement = (
        select(Portal, Credential)
        .join(
            BitrixUser,
            and_(
                BitrixUser.portal_id == Portal.id,
                BitrixUser.id == user_id,
            ),
        )
        .join(
            Credential,
            and_(
                Credential.portal_id == Portal.id,
                Credential.user_id == user_id,
            ),
        )
        .where(
            Portal.id == portal_id,
            Portal.member_id == member_id,
        )
    )
    return (await session.execute(statement)).one_or_none()
