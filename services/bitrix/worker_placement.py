from b24.client import Bitrix24Client


_PLACEMENT = "PAGE_BACKGROUND_WORKER"
_READ_FAILED = (
    "Не удалось проверить регистрацию фонового обработчика. "
    "Проверьте право placement и повторите установку."
)


class WorkerPlacementError(Exception):
    """Действие для администратора при ошибке регистрации обработчика."""


async def ensure_worker_placement(
    client: Bitrix24Client, base_url: str,
) -> None:
    """Проверяет и при необходимости создаёт общий фоновый обработчик."""
    handler_url = f"{base_url}/bizproc/worker"
    error_url = f"{handler_url}/error"
    response = await client.call_method("placement.get", {})
    if not isinstance(response, dict) or "error" in response:
        raise WorkerPlacementError(_READ_FAILED)
    registrations = response.get("result")
    if not isinstance(registrations, list):
        raise WorkerPlacementError(_READ_FAILED)

    for registration in registrations:
        if not isinstance(registration, dict) or "placement" not in registration:
            raise WorkerPlacementError(_READ_FAILED)
        if registration["placement"] != _PLACEMENT:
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
            return
        raise WorkerPlacementError(
            "Обновите регистрацию фонового обработчика в Битрикс24 "
            "и повторите установку."
        )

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
