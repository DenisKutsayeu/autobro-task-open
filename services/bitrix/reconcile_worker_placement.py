"""Одноразовая проверка регистрации фонового обработчика Битрикс24."""

import asyncio

from loguru import logger

from b24.client import Bitrix24Client
from crud.portal import portal_crud
from helpers.db_utils import short_session
from services.bitrix.worker_placement import (
    WorkerPlacementError,
    ensure_worker_placement,
)
from services.installation import configured_worker_urls


_TIMEOUT_SECONDS = 45
_SLOW_LOAD_WARNING_COUNT = 5


async def reconcile_worker_placement() -> int:
    """Проверяет регистрацию и возвращает код завершения для cron."""
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            domain, base_url = configured_worker_urls()
            async with short_session() as db:
                installation = await portal_crud.get_installer_context(
                    db, domain,
                )
            if installation is None:
                logger.warning("Запись об установке приложения отсутствует")
                return 1

            portal, credential = installation
            async with Bitrix24Client(credential, portal) as client:
                result = await ensure_worker_placement(
                    client, base_url, verify_after_bind=True,
                )
    except WorkerPlacementError as exc:
        logger.warning("Проверка регистрации остановлена. {}", str(exc))
        return 1
    except TimeoutError:
        logger.error("Таймаут проверки регистрации фонового обработчика")
        return 1
    except Exception as exc:
        logger.error("Сбой проверки регистрации {}", type(exc).__name__)
        return 1

    status = "восстановлена" if result.restored else "подтверждена"
    count = result.slow_load_count
    log = (
        logger.warning
        if count is not None and count >= _SLOW_LOAD_WARNING_COUNT
        else logger.info
    )
    log(
        "Регистрация фонового обработчика Битрикс24 {}. maxTimeCount={}",
        status, count,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(reconcile_worker_placement()))
