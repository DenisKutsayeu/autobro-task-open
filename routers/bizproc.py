from asyncio import get_running_loop
from datetime import UTC, datetime
from hmac import compare_digest
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Path,
    Request,
    Response,
    status,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from loguru import logger
from pydantic import BaseModel, ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from config import Config
from crud.portal import portal_crud
from helpers import db_utils
from schemas.bizproc import (
    MAX_BIZPROC_ID,
    BizprocCommand,
    BizprocCommandsRequest,
    BizprocOpenRequest,
    BizprocSessionRequest,
    BizprocSessionResponse,
)
from services.bitrix.worker_session import (
    WorkerSession,
    decode_worker_session,
    issue_worker_session,
)
from services.bizproc import (
    close_worker_command,
    get_worker_commands,
    process_open_request,
)


BIZPROC_WEBHOOK_PATH = "/api/bizproc/open"
bizproc_router = APIRouter(tags=["bizproc"])
_bearer = HTTPBearer(auto_error=False)
_NO_STORE_HEADERS = {"Cache-Control": "no-store"}


class BizprocWebhookPathMiddleware:
    """Убирает завершающие слеши вебхука до штатной маршрутизации."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send,
    ) -> None:
        if scope["type"] == "http" and scope["path"].endswith("/"):
            path = scope["path"].rstrip("/")
            if path == scope.get("root_path", "") + BIZPROC_WEBHOOK_PATH:
                scope = {**scope, "path": path}
        await self.app(scope, receive, send)


@bizproc_router.post(
    BIZPROC_WEBHOOK_PATH,
    status_code=status.HTTP_202_ACCEPTED,
    response_class=Response,
)
async def schedule_bizproc_open(
    request: Request, background_tasks: BackgroundTasks,
) -> None:
    """Проверяет вебхук и планирует поиск задания после ответа."""
    received_monotonic = get_running_loop().time()
    received_at = datetime.now(UTC)
    secret = Config.BIZPROC_WEBHOOK_SECRET
    domain = Config.BIZPROC_PORTAL_DOMAIN.strip()
    if not secret.strip() or not domain:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE)

    query = request.query_params
    keys = query.getlist("key")
    if len(keys) != 1 or not compare_digest(keys[0].encode(), secret.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN)

    try:
        (workflow_id,) = query.getlist("workflow_id")
        (user_id,) = query.getlist("user_id")
        payload = BizprocOpenRequest.model_validate({
            "workflow_id": workflow_id,
            "user_id": user_id,
        })
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None

    try:
        async with db_utils.short_session() as db:
            installation = await portal_crud.get_installer_context(db, domain)
    except Exception:
        logger.warning("bizproc_installer_lookup_failed")
        installation = None
    if installation is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE)

    portal, credential = installation
    background_tasks.add_task(
        process_open_request,
        payload,
        portal,
        credential,
        received_at=received_at,
        received_monotonic=received_monotonic,
    )


async def _parse_body[Body: BaseModel](
    request: Request, schema: type[Body],
) -> Body:
    """Проверяет JSON и скрывает содержимое запроса при ошибке валидации."""
    try:
        return schema.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, headers=_NO_STORE_HEADERS,
        ) from None


async def require_worker_session(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> WorkerSession:
    """Проверяет сессию сотрудника из заголовка Authorization."""
    session = decode_worker_session(auth.credentials) if auth else None
    if session is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            headers={**_NO_STORE_HEADERS, "WWW-Authenticate": "Bearer"},
        )
    return session


@bizproc_router.post("/api/bizproc/session")
async def create_bizproc_session(
    request: Request, response: Response,
) -> BizprocSessionResponse:
    """Выдаёт сессию после проверки access-токена сотрудника."""
    payload = await _parse_body(request, BizprocSessionRequest)
    session = await issue_worker_session(payload)
    if session is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, headers=_NO_STORE_HEADERS,
        )
    response.headers.update(_NO_STORE_HEADERS)
    return session


@bizproc_router.post("/api/bizproc/commands")
async def list_bizproc_commands(
    request: Request,
    response: Response,
    session: Annotated[WorkerSession, Depends(require_worker_session)],
) -> list[BizprocCommand]:
    """Возвращает активные команды, которые вкладка ещё не показала."""
    payload = await _parse_body(request, BizprocCommandsRequest)
    response.headers.update(_NO_STORE_HEADERS)
    return await get_worker_commands(session, payload.shown_task_ids)


@bizproc_router.post(
    "/api/bizproc/commands/{task_id}/close",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def close_bizproc_command(
    task_id: Annotated[int, Path(gt=0, le=MAX_BIZPROC_ID)],
    response: Response,
    session: Annotated[WorkerSession, Depends(require_worker_session)],
) -> None:
    """Прекращает будущие показы закрытой команды сотрудника."""
    await close_worker_command(session, task_id)
    response.headers.update(_NO_STORE_HEADERS)
