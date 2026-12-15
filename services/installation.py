from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from b24.client import Bitrix24Client, Bitrix24Error
from crud.credential import CredentialCRUD
from crud.portal import portal_crud
from db.models import Portal
from helpers.db_utils import short_session
from helpers.sync_users import InstallUsers
from schemas.credential import CredentialCreate
from schemas.portal import PortalCreate


@dataclass(slots=True)
class InstallPayload:
    """Данные входящего запроса установки Bitrix24."""

    member_id: str | None
    access_token: str | None
    refresh_token: str | None
    domain: str | None


@dataclass(slots=True)
class InstallResult:
    """Результат сценария установки портала."""

    success: bool
    error_message: str | None = None
    users_synced: bool = False


class InstallationService:
    """Сервис сценария установки приложения на портал Bitrix24."""

    async def install(self, payload: InstallPayload) -> InstallResult:
        """Выполняет полный сценарий установки приложения."""
        validation_error = self._validate_payload(payload)
        if validation_error:
            return InstallResult(success=False, error_message=validation_error)

        try:
            portal = await self._get_portal_by_member_id(payload.member_id)
            if portal is None:
                validation_portal = Portal(
                    member_id=payload.member_id,
                    domain=payload.domain,
                )
                credential = await self._build_credential(
                    payload,
                    validation_portal,
                )
                portal = await self._create_portal(
                    payload.member_id,
                    payload.domain,
                )
            else:
                credential = await self._build_credential(payload, portal)

            await self._save_credential(credential, portal.id)

            users_synced = await self._sync_users(credential, portal)

            return InstallResult(
                success=True,
                users_synced=users_synced,
            )
        except Bitrix24Error as exc:
            logger.error(f"Ошибка установки Bitrix24: {exc}")
            return InstallResult(
                success=False,
                error_message="Отсутствуют данные для установки",
            )
        except Exception as exc:
            logger.exception(f"Непредвиденная ошибка установки: {exc}")
            return InstallResult(
                success=False,
                error_message="Отсутствуют данные для установки",
            )

    @staticmethod
    def _validate_payload(payload: InstallPayload) -> str | None:
        """Проверяет обязательные поля install-запроса."""
        if not payload.member_id:
            return "Отсутствует member_id для установки"
        if not payload.access_token:
            return "Отсутствует access token для установки"
        if not payload.refresh_token:
            return "Отсутствует refresh token для установки"
        if not payload.domain:
            return "Отсутствует domain для установки"
        return None

    @staticmethod
    async def _get_portal_by_member_id(member_id: str) -> Portal | None:
        """Ищет портал по идентификатору участника без изменения БД."""
        async with short_session() as session:
            return await portal_crud.get_portal_by_member_id(session, member_id)

    @staticmethod
    async def _create_portal(member_id: str, domain: str) -> Portal:
        """Сохраняет новый портал после успешной проверки токена."""
        portal_schema = PortalCreate(member_id=member_id, domain=domain)
        async with short_session() as session:
            portal = await portal_crud.create_portal(session, portal_schema)

        if not portal:
            raise ValueError("Не удалось получить портал для установки")
        return portal

    async def _build_credential(self, payload: InstallPayload, portal) -> CredentialCreate:
        """Получает текущего пользователя установки и собирает credential."""
        credential = CredentialCreate(
            access_token=payload.access_token,
            refresh_token=payload.refresh_token,
        )

        async with Bitrix24Client(credential, portal) as client:
            user_data = await client.call_method("user.current", {})

        current_user_id = int(user_data.get("result", {}).get("ID"))
        credential.user_id = current_user_id
        return credential

    @staticmethod
    async def _save_credential(credential: CredentialCreate, portal_id: int) -> None:
        """Сохраняет токены пользователя установки."""
        async with short_session() as session:
            await CredentialCRUD.save_credential(session, credential, portal_id)

    @staticmethod
    async def _sync_users(credential: CredentialCreate, portal) -> bool:
        """Запускает первичную синхронизацию пользователей портала."""
        installation_task = InstallUsers(credential, portal)
        return await installation_task.sync_users()
