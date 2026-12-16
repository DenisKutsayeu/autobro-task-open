from aiohttp import ClientError
from itsdangerous import BadData, URLSafeTimedSerializer
from loguru import logger
from pydantic import BaseModel, ValidationError

from b24.client import Bitrix24Client, Bitrix24Error
from config import Config
from crud.portal import portal_crud
from helpers import db_utils
from schemas.bizproc import (
    BizprocId,
    BizprocSessionRequest,
    BizprocSessionResponse,
)
from schemas.credential import CredentialCreate


_SESSION_SALT = "bizproc-worker-session"
_SESSION_MAX_AGE = 3 * 60 * 60


class WorkerSession(BaseModel, frozen=True):
    """Подтверждённые идентификаторы портала и сотрудника."""

    portal_id: BizprocId
    user_id: BizprocId


def _serializer() -> URLSafeTimedSerializer | None:
    key = Config.SECRET_KEY
    if not key.strip():
        return None
    return URLSafeTimedSerializer(key, salt=_SESSION_SALT)


async def issue_worker_session(
    payload: BizprocSessionRequest,
) -> BizprocSessionResponse | None:
    """Подтверждает сотрудника на доверенном портале и выдаёт сессию."""
    serializer = _serializer()
    domain = Config.BIZPROC_PORTAL_DOMAIN.strip()
    if serializer is None or not domain:
        return None

    try:
        async with db_utils.short_session() as db:
            portal = await portal_crud.get_portal_by_member_id(
                db, payload.member_id,
            )
    except Exception:
        logger.warning("bizproc_worker_portal_lookup_failed")
        return None
    if portal is None or portal.domain != domain:
        return None

    credential = CredentialCreate(
        access_token=payload.access_token.get_secret_value(), refresh_token="",
    )
    try:
        async with Bitrix24Client(credential, portal) as client:
            response = await client.call_method("user.current")
    except (Bitrix24Error, ClientError, TimeoutError):
        logger.warning("bizproc_worker_auth_failed")
        return None
    if not isinstance(response, dict) or "error" in response:
        return None

    result = response.get("result")
    user_id = result.get("ID") if isinstance(result, dict) else None
    try:
        if (
            isinstance(user_id, str) and user_id.isascii() and user_id.isdecimal()
        ):
            user_id = int(user_id)
        session = WorkerSession(portal_id=portal.id, user_id=user_id)
    except ValueError:
        return None

    return BizprocSessionResponse(
        user_id=session.user_id,
        session_token=serializer.dumps(session.model_dump()),
    )


def decode_worker_session(token: str) -> WorkerSession | None:
    """Проверяет подпись и срок сессии фоновой страницы."""
    serializer = _serializer()
    if serializer is None:
        return None

    try:
        return WorkerSession.model_validate(
            serializer.loads(token, max_age=_SESSION_MAX_AGE),
        )
    except (BadData, ValidationError):
        return None
