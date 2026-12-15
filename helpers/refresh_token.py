import aiohttp

from loguru import logger
from config import Config


async def refresh_bitrix_token(credential):
    token_url = "https://oauth.bitrix.info/oauth/token/"

    timeout = aiohttp.ClientTimeout(
        total=Config.BITRIX_HTTP_TIMEOUT,
        connect=Config.BITRIX_HTTP_CONNECT_TIMEOUT,
    )
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.post(token_url, data={
                "grant_type": "refresh_token",
                "client_id": Config.CLIENT_ID,
                "client_secret": Config.CLIENT_SECRET,
                "refresh_token": credential.refresh_token,
            }) as resp:
                if resp.status != 200:
                    logger.error(
                        "Не удалось обновить токен Bitrix24: status={} user_id={}",
                        resp.status,
                        getattr(credential, "user_id", None),
                    )
                    return None

                try:
                    tokens = await resp.json()
                except Exception:
                    logger.error(
                        "Bitrix24 вернул некорректный ответ обновления токена: "
                        "status={} user_id={}",
                        resp.status,
                        getattr(credential, "user_id", None),
                    )
                    return None

        except aiohttp.ClientError as e:
            logger.error(
                "Ошибка HTTP при обновлении токена Bitrix24: "
                "error_type={} user_id={}",
                type(e).__name__,
                getattr(credential, "user_id", None),
            )
            return None

    access = tokens.get("access_token")
    refresh = tokens.get("refresh_token")
    if not access or not refresh:
        logger.error(
            "Bitrix24 не вернул обязательные токены: user_id={}",
            getattr(credential, "user_id", None),
        )
        return None

    credential.access_token = access
    credential.refresh_token = refresh

    logger.info(f"Token refreshed successfully for user_id={credential.user_id}")
    return credential
