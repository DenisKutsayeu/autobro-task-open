from b24.client import Bitrix24Client

from helpers.db_utils import short_session
from db.models import Credential, Portal
from schemas.users import BitrixUserCreate

from crud.user import user_crud

from loguru import logger



class InstallUsers:
    def __init__(
        self,
        credential: Credential,
        portal: Portal
    ):
        self._credential = credential
        self._portal = portal

    async def sync_users(self):
        """Синхронизация пользователей"""
        async with Bitrix24Client(self._credential, self._portal) as b24:
            try:
                users_data = await b24.call_list_method("user.get", {})
                async with short_session() as session:
                    for raw_user in users_data:
                        try:
                            user_schema = BitrixUserCreate.from_bitrix(raw_user)
                            await user_crud.create_or_update(
                                session,
                                user_schema,
                                self._portal.id,
                                commit=False,
                            )
                        except (ValueError, TypeError) as e:
                            logger.warning(f"Пропущен некорректный пользователь: {raw_user}. Ошибка: {e}")
                            continue

                    await session.commit()

                logger.info(
                    f"Синхронизация пользователей ({len(users_data)}) для портала {self._portal.domain} завершена.")
                return True
            except Exception as e:
                logger.error(f"Ошибка при синхронизации пользователей для портала {self._portal.domain}: {e}")
                return False