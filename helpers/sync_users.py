from loguru import logger

from b24.client import Bitrix24Client
from crud.user import user_crud
from db.models import Portal
from helpers.db_utils import short_session
from schemas.credential import CredentialCreate
from schemas.users import BitrixUserCreate


class InstallUsers:
    def __init__(self, credential: CredentialCreate, portal: Portal) -> None:
        self._credential = credential
        self._portal = portal

    async def sync_users(self) -> bool:
        """Синхронизирует пользователей после чтения всех страниц Битрикс24."""
        try:
            async with Bitrix24Client(self._credential, self._portal) as b24:
                users_data = await b24.call_list_method("user.get", {})
            async with short_session() as session:
                for raw_user in users_data:
                    try:
                        user_schema = BitrixUserCreate.from_bitrix(raw_user)
                    except (ValueError, TypeError):
                        logger.warning("Пропущён некорректный пользователь")
                        continue
                    await user_crud.create_or_update(
                        session, user_schema, self._portal.id, commit=False,
                    )
                await session.commit()
        except Exception as exc:
            logger.error(
                "Ошибка синхронизации пользователей Битрикс24 {}",
                type(exc).__name__,
            )
            return False
        logger.info("Синхронизация пользователей Битрикс24 завершена")
        return True
