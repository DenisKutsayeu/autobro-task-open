from __future__ import annotations

from dataclasses import dataclass

from aiohttp import ClientError
from loguru import logger
from pydantic import HttpUrl, TypeAdapter, ValidationError

from b24.client import Bitrix24Client, Bitrix24Error
from config import Config
from crud.credential import CredentialCRUD
from crud.portal import portal_crud
from db.models import Portal
from helpers.db_utils import short_session
from helpers.sync_users import InstallUsers
from schemas.bizproc import MAX_BIZPROC_ID
from schemas.credential import CredentialCreate
from schemas.portal import PortalCreate
from services.bitrix.worker_placement import (
    WorkerPlacementError,
    ensure_worker_placement,
)


_HTTP_URL = TypeAdapter(HttpUrl)


class _InstallationError(Exception):
    """Действие для администратора при ошибке установки."""


def _parse_url(value: str) -> HttpUrl | None:
    try:
        return _HTTP_URL.validate_python(value, strict=True)
    except ValidationError:
        return None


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
        try:
            self._require_payload(payload)
            portal_domain, worker_base_url = self._configured_urls()
            portal = await self._get_portal_by_member_id(payload.member_id)
            if portal is None:
                portal = Portal(
                    member_id=payload.member_id,
                    domain=payload.domain,
                )
            if portal.domain != portal_domain:
                raise _InstallationError(
                    "Запустите установку на портале, указанном "
                    "в BIZPROC_PORTAL_DOMAIN."
                )
            credential = CredentialCreate(
                access_token=payload.access_token,
                refresh_token=payload.refresh_token,
            )
            async with Bitrix24Client(credential, portal) as client:
                user_id = await self._require_installer(client)
                await ensure_worker_placement(client, worker_base_url)

            # Обновление OAuth в REST не сохраняет токены до установки user_id.
            credential.user_id = user_id
            portal = await self._save_installation(credential, portal)
            if not await InstallUsers(credential, portal).sync_users():
                raise _InstallationError(
                    "Не удалось синхронизировать пользователей. "
                    "Повторите установку."
                )

            return InstallResult(success=True, users_synced=True)
        except (_InstallationError, WorkerPlacementError) as exc:
            logger.warning("Установка Битрикс24 остановлена. {}", str(exc))
            return InstallResult(success=False, error_message=str(exc))
        except (Bitrix24Error, ClientError, TimeoutError) as exc:
            logger.warning(
                "Ошибка REST при установке Битрикс24 {}", type(exc).__name__,
            )
            return InstallResult(
                success=False, error_message=(
                    "Проверьте доступ приложения к Битрикс24 "
                    "и повторите установку."
                ),
            )
        except Exception as exc:
            logger.error(
                "Не удалось завершить установку Битрикс24 {}", type(exc).__name__,
            )
            return InstallResult(
                success=False, error_message=(
                    "Не удалось завершить установку. Повторите её из Битрикс24."
                ),
            )

    @staticmethod
    def _require_payload(payload: InstallPayload) -> None:
        """Проверяет обязательные поля install-запроса."""
        fields = (
            payload.member_id, payload.access_token,
            payload.refresh_token, payload.domain,
        )
        if not all(isinstance(value, str) and value.strip() for value in fields):
            raise _InstallationError("Повторите установку из Битрикс24.")

    @staticmethod
    def _configured_urls() -> tuple[str, str]:
        """Проверяет доверенный домен и публичный адрес приложения."""
        domain = Config.BIZPROC_PORTAL_DOMAIN.strip()
        portal_url = _parse_url(f"https://{domain}")
        if portal_url is None or portal_url.host != domain.lower():
            raise _InstallationError(
                "Укажите домен портала в BIZPROC_PORTAL_DOMAIN."
            )

        base_url = _parse_url(Config.BIZPROC_PUBLIC_BASE_URL.strip())
        if (
            base_url is None or base_url.scheme != "https" or not base_url.host
            or any(part is not None for part in (
                base_url.username, base_url.password,
                base_url.query, base_url.fragment,
            ))
        ):
            raise _InstallationError(
                "Укажите публичный HTTPS-адрес приложения "
                "в BIZPROC_PUBLIC_BASE_URL."
            )
        return domain, str(base_url).rstrip("/")

    @staticmethod
    async def _get_portal_by_member_id(member_id: str) -> Portal | None:
        """Ищет портал по идентификатору участника без изменения БД."""
        async with short_session() as session:
            return await portal_crud.get_portal_by_member_id(session, member_id)

    @staticmethod
    async def _require_installer(client: Bitrix24Client) -> int:
        """Возвращает подтверждённый ID администратора установки."""
        response = await client.call_method("user.current", {})
        user = (
            response.get("result")
            if isinstance(response, dict) and "error" not in response else None
        )
        user_id = user.get("ID") if isinstance(user, dict) else None
        if isinstance(user_id, str) and user_id.isdecimal():
            user_id = int(user_id)
        if type(user_id) is not int or not 0 < user_id <= MAX_BIZPROC_ID:
            raise _InstallationError(
                "Не удалось подтвердить пользователя Битрикс24. "
                "Повторите установку из Битрикс24."
            )

        response = await client.call_method("user.admin", {})
        if (
            not isinstance(response, dict)
            or "error" in response
            or response.get("result") is not True
        ):
            raise _InstallationError(
                "Запустите установку под администратором портала Битрикс24."
            )
        return user_id

    @staticmethod
    async def _save_installation(
        credential: CredentialCreate, portal: Portal,
    ) -> Portal:
        """Сохраняет портал, установщика и OAuth в одной транзакции."""
        async with short_session() as session, session.begin():
            if portal.id is None:
                portal = await portal_crud.create_portal(
                    session,
                    PortalCreate(member_id=portal.member_id, domain=portal.domain),
                    commit=False,
                )
            else:
                session.add(portal)
            await CredentialCRUD.save_credential(
                session, credential, portal.id, commit=False,
            )
            portal.installer_user_id = credential.user_id
        return portal
