from datetime import UTC, datetime, timedelta

from loguru import logger

from b24.client import Bitrix24Client
from config import Config
from crud import bizproc_commands
from crud.portal import portal_crud
from db.models import Credential, Portal
from helpers import db_utils
from schemas.bizproc import BizprocCommand, BizprocOpenRequest
from services.bitrix.bizproc_tasks import find_active_task, verify_active_tasks
from services.bitrix.worker_session import WorkerSession


async def process_open_request(
    payload: BizprocOpenRequest,
    portal: Portal,
    credential: Credential,
    *,
    received_at: datetime,
    received_monotonic: float,
) -> None:
    """Ищет задание, сохраняет команду и отправляет сигнал о её появлении."""
    failure = "task_lookup_failed"
    try:
        async with Bitrix24Client(credential, portal) as client:
            task_id = await find_active_task(
                client,
                workflow_id=payload.workflow_id,
                user_id=payload.user_id,
                received_monotonic=received_monotonic,
            )
            if task_id is None:
                return

            failure = "bizproc_command_save_failed"
            async with db_utils.short_session() as db:
                command = await bizproc_commands.create_command(
                    db,
                    portal_id=portal.id,
                    user_id=payload.user_id,
                    task_id=task_id,
                    workflow_id=payload.workflow_id,
                    received_at=received_at,
                )
            if command is None:
                return

            failure = "bizproc_pull_failed"
            response = await client.call_method(
                "pull.application.event.add",
                {
                    "MODULE_ID": "application",
                    "COMMAND": "bizproc_task_open",
                    "USER_ID": str(payload.user_id),
                    "PARAMS": {"task_id": task_id},
                },
            )
            if (
                isinstance(response, dict)
                and "error" not in response
                and response.get("result") is True
            ):
                logger.info("bizproc_pull_accepted")
            else:
                logger.warning(failure)
    except Exception:
        logger.warning(failure)


async def get_worker_commands(
    session: WorkerSession, shown_task_ids: list[int],
) -> list[BizprocCommand]:
    """Возвращает актуальные команды для сотрудника из подписанной сессии."""
    async with db_utils.short_session() as db:
        candidates = await bizproc_commands.list_open_commands(
            db,
            portal_id=session.portal_id,
            user_id=session.user_id,
            now=datetime.now(UTC),
            shown_task_ids=shown_task_ids,
        )
        if not candidates:
            return []
        installation = await portal_crud.get_installer_context(
            db, Config.BIZPROC_PORTAL_DOMAIN.strip(),
        )

    if installation is None or installation[0].id != session.portal_id:
        return []
    portal, credential = installation
    candidate_pairs = {
        (task_id, workflow_id) for task_id, workflow_id, _ in candidates
    }
    async with Bitrix24Client(credential, portal) as client:
        active_tasks = await verify_active_tasks(
            client, user_id=session.user_id, candidates=candidate_pairs,
        )
    if not active_tasks:
        return []

    async with db_utils.short_session() as db:
        commands = await bizproc_commands.list_open_commands(
            db,
            portal_id=session.portal_id,
            user_id=session.user_id,
            now=datetime.now(UTC),
            shown_task_ids=shown_task_ids,
        )
    now = datetime.now(UTC)
    millisecond = timedelta(milliseconds=1)
    result = []
    for task_id, workflow_id, received_at in commands:
        if (task_id, workflow_id) not in active_tasks:
            continue
        remaining = received_at + bizproc_commands.COMMAND_TTL - now
        remaining_ms = remaining // millisecond
        if remaining_ms > 0:
            result.append(
                BizprocCommand(task_id=task_id, remaining_ms=remaining_ms),
            )
    return result


async def close_worker_command(session: WorkerSession, task_id: int) -> None:
    """Закрывает конкретную команду для сотрудника из подписанной сессии."""
    async with db_utils.short_session() as db:
        await bizproc_commands.close_command(
            db,
            portal_id=session.portal_id,
            user_id=session.user_id,
            task_id=task_id,
            closed_at=datetime.now(UTC),
        )
