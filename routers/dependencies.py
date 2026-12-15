from __future__ import annotations

import hmac
from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Any

from fastapi import HTTPException, Request
from loguru import logger

from crud.portal import portal_crud
from crud.session_context import get_authorized_bitrix_session_context
from crud.user import user_crud
from db.models import Credential, Portal
from helpers.db_utils import short_session
from helpers.mobile_session import (
    MOBILE_SESSION_COOKIE,
    MOBILE_SESSION_HEADER,
    MOBILE_SESSION_QUERY_PARAM,
    create_mobile_session_token,
    decode_mobile_session_token,
)

CSRF_SESSION_KEY = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "_csrf"
UNSAFE_HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@dataclass(frozen=True, slots=True)
class BitrixSessionContext:
    """Проверенный контекст сессии для коротких вызовов Bitrix24."""

    session_data: dict[str, Any]
    portal: Portal
    credential: Credential


async def _extract_explicit_mobile_sid(request: Request) -> str | None:
    """Извлекает mobile_sid из явных источников запроса."""
    mobile_sid = (
        request.headers.get(MOBILE_SESSION_HEADER)
        or request.query_params.get(MOBILE_SESSION_QUERY_PARAM)
    )
    if mobile_sid:
        return str(mobile_sid)

    content_type = request.headers.get("content-type", "").lower()
    if request.method in UNSAFE_HTTP_METHODS and (
        "application/x-www-form-urlencoded" in content_type
        or "multipart/form-data" in content_type
    ):
        try:
            form = await request.form()
        except Exception:
            return None
        form_mobile_sid = form.get(MOBILE_SESSION_QUERY_PARAM)
        if not isinstance(form_mobile_sid, str):
            return None
        return form_mobile_sid

    return None


def _extract_cookie_mobile_sid(request: Request) -> str | None:
    """Извлекает mobile_sid из cookie как fallback для пустой сессии."""
    mobile_sid = request.cookies.get(MOBILE_SESSION_COOKIE)
    return str(mobile_sid) if mobile_sid else None


def _parse_mobile_session_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Проверяет и нормализует payload мобильной сессии."""
    try:
        portal_id = int(payload["portal_id"])
        user_id = int(payload["user_id"])
        member_id = str(payload["member_id"]).strip()
    except (KeyError, TypeError, ValueError):
        return None

    if not member_id:
        return None

    raw_csrf_token = payload.get("csrf_token")
    csrf_token = str(raw_csrf_token).strip() if isinstance(raw_csrf_token, str) else ""

    return {
        "portal_id": portal_id,
        "member_id": member_id,
        "user_id": user_id,
        "csrf_token": csrf_token,
    }


def _has_session_changed(
    session: dict[str, Any],
    mobile_session: dict[str, Any],
) -> bool:
    """Проверяет, отличается ли текущая cookie-сессия от mobile_sid."""
    return (
        str(session.get("portal_id") or "") != str(mobile_session["portal_id"])
        or str(session.get("member_id") or "") != str(mobile_session["member_id"])
        or str(session.get("user_id") or "") != str(mobile_session["user_id"])
    )


def _store_session(request: Request, session_data: dict[str, Any]) -> None:
    """Сохраняет нормализованные данные сессии в cookie-сессии."""
    csrf_token = session_data.get("csrf_token")
    if not isinstance(csrf_token, str) or not csrf_token:
        csrf_token = ensure_csrf_token(request)

    request.session["portal_id"] = int(session_data["portal_id"])
    request.session["member_id"] = str(session_data["member_id"])
    request.session["user_id"] = int(session_data["user_id"])
    request.session[CSRF_SESSION_KEY] = csrf_token
    request.session["mobile_sid"] = create_mobile_session_token(
        portal_id=int(session_data["portal_id"]),
        user_id=int(session_data["user_id"]),
        member_id=str(session_data["member_id"]),
        csrf_token=csrf_token,
    )


def _is_session_complete(
    portal_id: Any,
    member_id: Any,
    user_id: Any,
) -> bool:
    """Проверяет, достаточно ли данных в cookie-сессии."""
    return bool(portal_id and member_id and user_id)


def ensure_csrf_token(request: Request) -> str:
    """Гарантирует наличие CSRF-токена в server-side сессии."""
    token = request.session.get(CSRF_SESSION_KEY)
    if isinstance(token, str) and token:
        return token

    token = token_urlsafe(32)
    request.session[CSRF_SESSION_KEY] = token
    return token


async def _validate_request_csrf(
    request: Request,
) -> None:
    """Проверяет CSRF-токен для state-changing запросов."""
    if request.method.upper() not in UNSAFE_HTTP_METHODS:
        return

    session_csrf_token = request.session.get(CSRF_SESSION_KEY)
    if not isinstance(session_csrf_token, str) or not session_csrf_token:
        raise HTTPException(status_code=403, detail="CSRF token отсутствует")

    provided_csrf_token = await _get_provided_csrf_token(request)

    if not provided_csrf_token or not hmac.compare_digest(
        provided_csrf_token,
        session_csrf_token,
    ):
        raise HTTPException(status_code=403, detail="CSRF token недействителен")


async def _get_provided_csrf_token(request: Request) -> str:
    """Извлекает CSRF-токен из заголовка или формы текущего запроса."""
    provided_csrf_token = request.headers.get(CSRF_HEADER_NAME, "").strip()
    if provided_csrf_token:
        return provided_csrf_token

    content_type = request.headers.get("content-type", "").lower()
    if (
        "application/x-www-form-urlencoded" not in content_type
        and "multipart/form-data" not in content_type
    ):
        return ""

    try:
        form = await request.form()
    except Exception:
        return ""

    form_csrf_token = form.get(CSRF_FORM_FIELD)
    if isinstance(form_csrf_token, str):
        return form_csrf_token.strip()
    return ""


async def _resolve_session_data(
    request: Request,
    member_id: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Нормализует и проверяет идентификаторы текущей сессии."""
    session = getattr(request, "session", None) or {}
    portal_id = session.get("portal_id")
    session_member_id = session.get("member_id")
    session_user_id = session.get("user_id")

    explicit_mobile_sid = await _extract_explicit_mobile_sid(request)
    cookie_mobile_sid = (
        None
        if explicit_mobile_sid or _is_session_complete(
            portal_id,
            session_member_id,
            session_user_id,
        )
        else _extract_cookie_mobile_sid(request)
    )
    mobile_sid = explicit_mobile_sid or cookie_mobile_sid
    if mobile_sid:
        payload = decode_mobile_session_token(mobile_sid)
        mobile_session = _parse_mobile_session_payload(payload) if payload else None
        if not mobile_session:
            if explicit_mobile_sid and _is_session_complete(
                portal_id,
                session_member_id,
                session_user_id,
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Откройте приложение заново из нужного портала",
                )
            if explicit_mobile_sid:
                request.session.clear()
            raise HTTPException(status_code=401, detail="Сессия недействительна")

        if (
            _is_session_complete(portal_id, session_member_id, session_user_id)
            and _has_session_changed(session, mobile_session)
        ):
            logger.warning(
                "Mobile session conflicts with cookie session: "
                "old_portal_id={} new_portal_id={} old_member_id={} new_member_id={}",
                session.get("portal_id"),
                mobile_session["portal_id"],
                session.get("member_id"),
                mobile_session["member_id"],
            )
            raise HTTPException(
                status_code=403,
                detail="Откройте приложение заново из нужного портала",
            )

        _store_session(request, mobile_session)
        portal_id = mobile_session["portal_id"]
        session_member_id = mobile_session["member_id"]
        session_user_id = mobile_session["user_id"]

    if not portal_id or not session_member_id or not session_user_id:
        raise HTTPException(status_code=401, detail="Не авторизовано")

    try:
        portal_id = int(portal_id)
        session_user_id = int(session_user_id)
        session_member_id = str(session_member_id)
    except (TypeError, ValueError):
        request.session.clear()
        raise HTTPException(status_code=401, detail="Сессия недействительна")

    if not request.session.get("mobile_sid"):
        _store_session(
            request,
            {
                "portal_id": portal_id,
                "member_id": session_member_id,
                "user_id": session_user_id,
            },
        )

    if member_id is not None and session_member_id != member_id:
        raise HTTPException(status_code=403, detail="Недостаточно прав")
    if user_id is not None and session_user_id != user_id:
        raise HTTPException(status_code=403, detail="Недостаточно прав")

    return {
        "portal_id": portal_id,
        "member_id": session_member_id,
        "user_id": session_user_id,
    }


async def _complete_session_validation(request: Request) -> None:
    """Завершает общую проверку сессии и CSRF-защиту запроса."""
    ensure_csrf_token(request)
    await _validate_request_csrf(request)


async def require_session(
    request: Request,
    member_id: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Проверяет, что в сессии есть валидные портал и пользователь."""
    session_data = await _resolve_session_data(request, member_id, user_id)

    async with short_session() as session_db:
        portal = await portal_crud.get_portal_by_member_id(
            session_db,
            session_data["member_id"],
        )
        if not portal or portal.id != session_data["portal_id"]:
            request.session.clear()
            raise HTTPException(status_code=401, detail="Сессия недействительна")
        user = await user_crud.get_by_id(
            session_db,
            session_data["user_id"],
            session_data["portal_id"],
        )
        if not user:
            request.session.clear()
            raise HTTPException(status_code=401, detail="Сессия недействительна")

    await _complete_session_validation(request)

    return session_data


async def require_bitrix_session_context(
    request: Request,
    member_id: str | None = None,
    user_id: int | None = None,
) -> BitrixSessionContext:
    """Возвращает проверенные portal и credential одним SQL-запросом."""
    session_data = await _resolve_session_data(request, member_id, user_id)

    async with short_session() as session_db:
        context = await get_authorized_bitrix_session_context(
            session_db,
            portal_id=session_data["portal_id"],
            member_id=session_data["member_id"],
            user_id=session_data["user_id"],
        )
    if not context:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Сессия недействительна")

    await _complete_session_validation(request)
    portal, credential = context
    return BitrixSessionContext(
        session_data=session_data,
        portal=portal,
        credential=credential,
    )
