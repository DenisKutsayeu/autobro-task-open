from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request

from b24.client import Bitrix24Error
from crud.portal import portal_crud
from helpers.db_utils import short_session
from services.bitrix.session import (
    BitrixAuthPayload,
    BitrixSessionData,
    BitrixSessionService,
)


@dataclass(frozen=True, slots=True)
class BitrixAuthFormData:
    """Auth- и placement-данные из запроса Bitrix24."""

    member_id: str
    access_token: str
    refresh_token: str
    placement_options: str | None
    fallback_item_id: str | None


@dataclass(frozen=True, slots=True)
class BitrixAuthResult:
    """Результат авторизации placement-запроса."""

    session_data: BitrixSessionData
    mobile_sid: str
    placement_options: str | None
    fallback_item_id: str | None


class BitrixAuthHelper:
    """Авторизует placement-запрос и создает локальную сессию."""

    def __init__(
        self,
        bitrix_session_service: BitrixSessionService,
        portal_repository: Any = portal_crud,
        session_factory: Any = short_session,
    ) -> None:
        self._bitrix_session_service = bitrix_session_service
        self._portal_repository = portal_repository
        self._session_factory = session_factory

    async def authorize(
        self,
        request: Request,
        csrf_token: str,
    ) -> BitrixAuthResult:
        """Проверяет placement-авторизацию и сохраняет локальную сессию."""
        form_data = await self.parse_form(request)
        portal = await self.get_installed_portal(form_data.member_id)

        try:
            session_data = await (
                self._bitrix_session_service.bootstrap_from_bitrix(
                    BitrixAuthPayload(
                        member_id=form_data.member_id,
                        access_token=form_data.access_token,
                        refresh_token=form_data.refresh_token,
                    ),
                    portal,
                )
            )
        except (Bitrix24Error, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=401,
                detail="Не удалось авторизоваться",
            ) from exc

        mobile_sid = self._bitrix_session_service.store_request_session(
            request,
            session_data,
            csrf_token,
        )
        return BitrixAuthResult(
            session_data=session_data,
            mobile_sid=mobile_sid,
            placement_options=form_data.placement_options,
            fallback_item_id=form_data.fallback_item_id,
        )

    async def parse_form(self, request: Request) -> BitrixAuthFormData:
        """Извлекает auth- и placement-параметры из GET или POST."""
        query = getattr(request, "query_params", {})
        form: Mapping[str, Any] = {}

        if request.method.upper() == "POST":
            try:
                form = await request.form()
            except Exception:
                form = {}

        member_id = self._first_text(
            form,
            query,
            "member_id",
            "MEMBER_ID",
            "auth[member_id]",
        )
        access_token = self._first_text(
            form,
            query,
            "AUTH_ID",
            "access_token",
            "auth[access_token]",
        )
        refresh_token = self._first_text(
            form,
            query,
            "REFRESH_ID",
            "refresh_token",
            "auth[refresh_token]",
        )

        if not member_id or not access_token or not refresh_token:
            raise HTTPException(status_code=401, detail="Не авторизовано")

        return BitrixAuthFormData(
            member_id=member_id,
            access_token=access_token,
            refresh_token=refresh_token,
            placement_options=self._first_text(
                form,
                query,
                "PLACEMENT_OPTIONS",
                "placement_options",
            ),
            fallback_item_id=self._first_text(
                form,
                query,
                "entity_id",
            ),
        )

    async def get_installed_portal(self, member_id: str) -> Any:
        """Возвращает установленный портал в короткой сессии БД."""
        async with self._session_factory() as session:
            portal = await self._portal_repository.get_portal_by_member_id(
                session,
                member_id,
            )

        if not portal:
            raise HTTPException(
                status_code=401,
                detail="Портал не установлен",
            )
        return portal

    @staticmethod
    def _first_text(
        form: Mapping[str, Any],
        query: Mapping[str, Any],
        *names: str,
    ) -> str | None:
        """Возвращает первое непустое значение из form или query."""
        for source in (form, query):
            for name in names:
                value = source.get(name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None
