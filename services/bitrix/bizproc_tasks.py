from asyncio import get_running_loop, sleep, timeout_at
from collections.abc import AsyncIterator

from aiohttp import ClientError
from loguru import logger

from b24.client import Bitrix24Client, Bitrix24Error


_TASK_FIELDS = ("ID", "WORKFLOW_ID", "USER_ID", "STATUS", "USER_STATUS")
_PAGE_SIZE = 50
_LOOKUP_SECONDS = 15
_RETRY_SECONDS = 1


def _read_int(value: object) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _read_active_task(
    row: dict[str, object], user_id: int
) -> tuple[int, str] | None:
    if (
        _read_int(row.get("USER_ID")) != user_id
        or _read_int(row.get("STATUS")) != 0
        or _read_int(row.get("USER_STATUS")) != 0
    ):
        return None

    task_id = _read_int(row.get("ID"))
    workflow_id = row.get("WORKFLOW_ID")
    if task_id is None or task_id <= 0 or not isinstance(workflow_id, str):
        return None
    if not workflow_id:
        return None
    return task_id, workflow_id


def _read_page(
    response: object, start: int
) -> tuple[list[dict[str, object]], int | None]:
    if not isinstance(response, dict) or "error" in response:
        raise Bitrix24Error("Не удалось прочитать страницу заданий БП")
    rows = response.get("result")
    if (
        not isinstance(rows, list)
        or len(rows) > _PAGE_SIZE
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise Bitrix24Error("Некорректная страница заданий БП")

    if "total" not in response:
        return rows, None
    total = _read_int(response["total"])
    if total is None or total < 0:
        raise Bitrix24Error("Некорректное количество заданий БП")
    expected_size = min(_PAGE_SIZE, total - start)
    if len(rows) != expected_size:
        raise Bitrix24Error("Неполная или некорректная страница заданий БП")
    return rows, total


async def _iter_active_tasks(
    client: Bitrix24Client,
    user_id: int,
    filters: dict[str, object],
    *,
    deadline: float | None = None,
) -> AsyncIterator[tuple[int, str]]:
    params = {
        "SELECT": list(_TASK_FIELDS),
        "FILTER": {
            **filters,
            "USER_ID": user_id,
            "STATUS": 0,
            "USER_STATUS": 0,
        },
    }
    loop = get_running_loop()
    start = 0
    while True:
        if deadline is not None and loop.time() >= deadline:
            raise TimeoutError
        response = await client.call_method(
            "bizproc.task.list", {**params, "START": start}
        )
        rows, total = _read_page(response, start)
        for row in rows:
            task = _read_active_task(row, user_id)
            if task is not None:
                yield task

        start += _PAGE_SIZE
        if len(rows) < _PAGE_SIZE or (total is not None and start >= total):
            return


async def find_active_task(
    client: Bitrix24Client,
    *,
    workflow_id: str,
    user_id: int,
    received_monotonic: float,
) -> int | None:
    """Ищет единственное активное задание сотрудника в экземпляре БП.

    received_monotonic хранит секунды loop.time() в момент поступления POST.
    """
    loop = get_running_loop()
    deadline = received_monotonic + _LOOKUP_SECONDS
    filters = {"WORKFLOW_ID": workflow_id}
    try:
        while True:
            task_ids: set[int] = set()
            async with timeout_at(deadline):
                async for task_id, task_workflow_id in _iter_active_tasks(
                    client, user_id, filters, deadline=deadline
                ):
                    if task_workflow_id != workflow_id:
                        continue
                    task_ids.add(task_id)
                    if len(task_ids) == 2:
                        break
                if loop.time() >= deadline:
                    raise TimeoutError

            if len(task_ids) == 2:
                logger.warning("task_ambiguous")
                return None
            if task_ids:
                return task_ids.pop()

            remaining = deadline - loop.time()
            if remaining > 0:
                await sleep(min(_RETRY_SECONDS, remaining))
            if remaining <= _RETRY_SECONDS or loop.time() >= deadline:
                logger.info("task_not_found")
                return None
    except (Bitrix24Error, ClientError, TimeoutError):
        logger.warning("task_lookup_failed")
        return None


async def verify_active_tasks(
    client: Bitrix24Client,
    *,
    user_id: int,
    candidates: set[tuple[int, str]],
) -> set[tuple[int, str]]:
    """Однократно подтверждает пары ID задания и экземпляра БП сотрудника."""
    if not candidates:
        return set()

    filters = {"ID": sorted({task_id for task_id, _ in candidates})}
    active_tasks = _iter_active_tasks(client, user_id, filters)
    try:
        return {task async for task in active_tasks if task in candidates}
    except (Bitrix24Error, ClientError, TimeoutError):
        logger.warning("task_lookup_failed")
        return set()
