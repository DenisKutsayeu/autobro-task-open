from dataclasses import dataclass

from b24.client import Bitrix24Client


_PLACEMENT = "PAGE_BACKGROUND_WORKER"
_READ_FAILED = (
    "Не удалось проверить регистрацию фонового обработчика. "
    "Проверьте право placement и повторите установку."
)


class WorkerPlacementError(Exception):
    """Действие для администратора при ошибке регистрации обработчика."""


@dataclass(frozen=True, slots=True)
class WorkerPlacementResult:
    """Результат проверки общей регистрации фонового обработчика."""

    restored: bool
    slow_load_count: int | None


async def _read_matching_options(
    client: Bitrix24Client, handler_url: str, error_url: str,
) -> dict[str, object] | None:
    response = await client.call_method("placement.get", {})
    if not isinstance(response, dict) or "error" in response:
        raise WorkerPlacementError(_READ_FAILED)
    registrations = response.get("result")
    if not isinstance(registrations, list):
        raise WorkerPlacementError(_READ_FAILED)

    for registration in registrations:
        if not isinstance(registration, dict):
            raise WorkerPlacementError(_READ_FAILED)
        placement = registration.get("placement")
        if not isinstance(placement, str) or not placement:
            raise WorkerPlacementError(_READ_FAILED)
        if placement != _PLACEMENT:
            continue

        user_id = registration.get("userId")
        if type(user_id) is not int or user_id < 0:
            raise WorkerPlacementError(_READ_FAILED)
        if user_id > 0:
            continue

        options = registration.get("options")
        if (
            registration.get("handler") == handler_url
            and isinstance(options, dict)
            and options.get("errorHandlerUrl") == error_url
        ):
            return options
        raise WorkerPlacementError(
            "Обновите регистрацию фонового обработчика в Битрикс24 "
            "и повторите установку."
        )
    return None


async def ensure_worker_placement(
    client: Bitrix24Client,
    base_url: str,
    *,
    verify_after_bind: bool = False,
) -> WorkerPlacementResult:
    """Проверяет и при необходимости создаёт общий фоновый обработчик."""
    handler_url = f"{base_url}/bizproc/worker"
    error_url = f"{handler_url}/error"
    options = await _read_matching_options(client, handler_url, error_url)
    restored = options is None
    if restored:
        response = await client.call_method("placement.bind", {
            "PLACEMENT": _PLACEMENT,
            "HANDLER": handler_url,
            "OPTIONS": {"errorHandlerUrl": error_url},
        })
        if (
            not isinstance(response, dict)
            or "error" in response
            or response.get("result") is not True
        ):
            raise WorkerPlacementError(
                "Не удалось зарегистрировать фоновый обработчик. "
                "Проверьте право placement и повторите установку."
            )

        if verify_after_bind:
            options = await _read_matching_options(
                client, handler_url, error_url,
            )
            if options is None:
                raise WorkerPlacementError(
                    "Подтверждение регистрации фонового "
                    "обработчика отсутствует."
                )

    slow_load_count = (
        options.get("maxTimeCount") if options is not None else None
    )
    if type(slow_load_count) is not int or slow_load_count < 0:
        slow_load_count = None
    return WorkerPlacementResult(
        restored=restored, slow_load_count=slow_load_count,
    )
