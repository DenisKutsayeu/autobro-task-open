from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Type

from b24.client import Bitrix24Client
from crud.credential import CredentialCRUD
from crud.user import user_crud
from helpers.db_utils import short_session
from helpers.mobile_session import create_mobile_session_token
from schemas.credential import CredentialCreate
from schemas.users import BitrixUserCreate


@dataclass(slots=True)
class BitrixAuthPayload:
    """Данные авторизации Bitrix24 из стартового или placement-запроса."""

    member_id: str
    access_token: str
    refresh_token: str


@dataclass(slots=True)
class BitrixSessionData:
    """Нормализованные данные сессии приложения."""

    portal_id: int
    member_id: str
    user_id: int
    domain: str


class BitrixSessionService:
    """Создает локальную сессию приложения по авторизационным данным Bitrix24."""

    def __init__(
        self,
        client_class: Type[Bitrix24Client] = Bitrix24Client,
        credential_crud: Any = CredentialCRUD,
        user_crud: Any = user_crud,
        session_factory: Any = short_session,
    ) -> None:
        self._client_class = client_class
        self._credential_crud = credential_crud
        self._user_crud = user_crud
        self._session_factory = session_factory

    async def bootstrap_from_bitrix(
        self,
        payload: BitrixAuthPayload,
        portal,
    ) -> BitrixSessionData:
        """Получает текущего пользователя Bitrix24 и сохраняет локальные данные."""
        credential = CredentialCreate(
            access_token=payload.access_token,
            refresh_token=payload.refresh_token,
        )

        async with self._client_class(credential, portal) as client:
            user_data = await client.call_method("user.current", {})

        return await self.bootstrap_from_current_user(
            payload,
            portal,
            user_data.get("result", {}),
            credential=credential,
        )

    async def bootstrap_from_current_user(
        self,
        payload: BitrixAuthPayload,
        portal,
        raw_current_user: dict[str, Any],
        credential: CredentialCreate | None = None,
    ) -> BitrixSessionData:
        """Сохраняет сессию по уже загруженному текущему пользователю Bitrix24."""
        credential = credential or CredentialCreate(
            access_token=payload.access_token,
            refresh_token=payload.refresh_token,
        )
        current_user = BitrixUserCreate.from_bitrix(raw_current_user)
        credential.user_id = current_user.id

        async with self._session_factory() as session:
            await self._credential_crud.save_credential(
                session,
                credential,
                portal.id,
                commit=False,
            )
            await self._user_crud.create_or_update(
                session,
                current_user,
                portal.id,
                commit=False,
            )
            await session.commit()

        return BitrixSessionData(
            portal_id=portal.id,
            member_id=payload.member_id,
            user_id=current_user.id,
            domain=portal.domain or "",
        )

    @staticmethod
    def store_request_session(
        request,
        session_data: BitrixSessionData,
        csrf_token: str,
    ) -> str:
        """Сохраняет данные Bitrix24 в cookie-сессии и возвращает mobile_sid."""
        mobile_sid = create_mobile_session_token(
            portal_id=session_data.portal_id,
            user_id=session_data.user_id,
            member_id=session_data.member_id,
            csrf_token=csrf_token,
        )
        request.session["portal_id"] = session_data.portal_id
        request.session["member_id"] = session_data.member_id
        request.session["user_id"] = session_data.user_id
        request.session["domain"] = session_data.domain
        request.session["mobile_sid"] = mobile_sid
        return mobile_sid
