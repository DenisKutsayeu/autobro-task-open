import aiohttp
import backoff
import asyncio
import time

from typing import Any, Dict, List, Optional

from loguru import logger
from crud.credential import CredentialCRUD
from helpers.db_utils import short_session
from helpers.refresh_token import refresh_bitrix_token
from schemas.credential import Credential, CredentialCreate
from config import Config


# --- Пользовательские исключения ---
class Bitrix24Error(Exception):
    """Базовое исключение для ошибок API Битрикс24."""
    pass


class Bitrix24APIError(Bitrix24Error):
    """Исключение, если API вернул ошибку."""

    def __init__(self, method: str, error_code: str, description: str):
        super().__init__(f"API Error in {method}: {error_code} - {description}")
        self.error_code = error_code
        self.description = description


class Bitrix24HTTPError(Bitrix24Error):
    """Исключение для ошибок HTTP-запроса."""
    pass


class Bitrix24Client:
    """
    Клиент для взаимодействия с REST API Битрикс24.
    Инкапсулирует логику сессии, авторизации и обработки ошибок.
    """

    _rate_limiters: Dict[str, "_PortalRateLimiter"] = {}
    _rate_limiters_lock = asyncio.Lock()

    def __init__(self, credential: Credential | CredentialCreate, portal=None):
        self._credential = credential
        self._portal = portal
        self._domain = portal.domain
        self._session: Optional[aiohttp.ClientSession] = None
        self._timeout = aiohttp.ClientTimeout(
            total=Config.BITRIX_HTTP_TIMEOUT,
            connect=Config.BITRIX_HTTP_CONNECT_TIMEOUT,
        )

    # Использование контекстного менеджера для безопасного управления сессией
    async def __aenter__(self) -> 'Bitrix24Client':
        self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._session:
            await self._session.close()

    async def _rate_limit(self) -> None:
        """Ограничение частоты запросов: не более 2 в секунду на портал."""
        limiter = await self._get_rate_limiter()
        await limiter.acquire()

    async def _get_rate_limiter(self) -> "_PortalRateLimiter":
        """Возвращает лимитер для текущего портала, создавая при необходимости."""
        portal_key = self._domain or "unknown"
        async with Bitrix24Client._rate_limiters_lock:
            limiter = Bitrix24Client._rate_limiters.get(portal_key)
            if limiter is None:
                limiter = _PortalRateLimiter(rate=2.0, capacity=50)
                Bitrix24Client._rate_limiters[portal_key] = limiter
            return limiter

    @backoff.on_exception(
        backoff.expo,
        (aiohttp.ClientError, Bitrix24HTTPError),
        max_tries=3,
        logger=None,
    )
    async def call_method(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Приватный метод для выполнения вызова API."""
        api_url = f"https://{self._domain}/rest/{method}.json"
        params_with_auth = {**(params or {}), "auth": self._credential.access_token}

        if not self._session:
            raise Bitrix24Error("Не инициализирована сессия Битрикс клиента. Используйте async with Bitrix24Client(...)")

        try:
            await self._rate_limit()
            async with self._session.post(api_url, json=params_with_auth) as response:
                response_data = await self._read_json_response(response)

                if response.status == 401:
                    member_id = self._portal.member_id if self._portal else "unknown member_id"
                    logger.warning(f"Access token устарел для member_id: {member_id}. Обновляем.")
                    refreshed_credential = await refresh_bitrix_token(self._credential)
                    if not refreshed_credential:
                        raise Bitrix24APIError(method, "token_refresh_failed", "Не удалось обновить токен")
                    self._credential = refreshed_credential
                    if getattr(refreshed_credential, "user_id", None) is not None:
                        async with short_session() as session:
                            await CredentialCRUD.save_credential(
                                session,
                                refreshed_credential,
                                self._portal.id,
                            )

                    params_with_auth["auth"] = refreshed_credential.access_token
                    async with self._session.post(api_url, json=params_with_auth) as retry_response:
                        response_data = await self._read_json_response(retry_response)
                        self._raise_for_status(method, retry_response.status, response_data)
                        return response_data

                self._raise_for_status(method, response.status, response_data)
                return response_data
        except (Bitrix24Error, aiohttp.ClientError):
            raise
        except Exception as e:
            raise Bitrix24Error(f"Ошибка вызова Bitrix24 API: {e}")

    @staticmethod
    async def _read_json_response(response: aiohttp.ClientResponse) -> Dict[str, Any]:
        """
        Читает JSON-ответ Bitrix24 и превращает не-JSON ответ в HTTP-ошибку.
        """
        try:
            return await response.json()
        except aiohttp.ContentTypeError as exc:
            response_text = await response.text()
            raise Bitrix24HTTPError(
                f"Bitrix24 вернул не-JSON ответ со статусом {response.status}: {response_text}"
            ) from exc

    @staticmethod
    def _raise_for_status(method: str, status_code: int, response_data: Dict[str, Any]) -> None:
        """
        Преобразует ответ Bitrix24 в типизированное исключение.
        """
        if status_code < 400:
            return

        error_code = str(response_data.get("error", f"http_{status_code}"))
        error_description = str(response_data.get("error_description", response_data))

        if status_code in {429, 500, 502, 503, 504}:
            raise Bitrix24HTTPError(
                f"HTTP Error in {method}: {status_code} - {error_code} - {error_description}"
            )

        raise Bitrix24APIError(method, error_code, error_description)

    async def call_list_method(self, method: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        Выполняет списочный метод Bitrix24 API с автоматической обработкой пагинации.
        Возвращает полный список элементов.

        """
        if params is None:
            params = {}

        all_results = []
        start = 0

        while True:
            # Копируем параметры, чтобы не мутировать оригинал
            request_params = params.copy()
            request_params["start"] = start

            try:
                response_data = await self.call_method(method, request_params)
                if isinstance(response_data, list):
                    batch = response_data
                else:
                    batch = response_data.get('result', [])
                if not batch:
                    break

                all_results.extend(batch)

                # Определяем, есть ли следующая страница
                # Bitrix24 не всегда возвращает 'next', но лимит — 50 элементов на страницу
                if len(batch) < 50:
                    break

                start += 50

            except (Bitrix24Error, aiohttp.ClientError) as e:
                logger.error(f"Ошибка при получении данных методом {method}: {e}")
                break

        return all_results


class _PortalRateLimiter:
    """Лимитер на портал: до 2 запросов в секунду."""

    def __init__(self, rate: float, capacity: int) -> None:
        self._rate = rate
        self._capacity = capacity
        self._tokens = float(capacity)
        self._updated_at = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Ожидает доступный слот и списывает токен."""
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._updated_at
                if elapsed > 0:
                    self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                    self._updated_at = now

                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return

                wait_seconds = (1.0 - self._tokens) / self._rate

            await asyncio.sleep(wait_seconds)
